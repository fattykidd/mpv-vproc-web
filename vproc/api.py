"""HTTP API and web UI."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import secrets
import time
from collections.abc import AsyncIterator, Callable
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect, status
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from . import __version__
from .config import OFFSET_MAX, OFFSET_MIN, Config, ConfigError
from .diagnostics import build_bundle, bundle_name, find_grab, keep_recent_log, list_grabs
from .luts import MAX_BYTES as MAX_LUT_BYTES
from .mpv import MpvError
from .processor import Processor
from .service_settings import LIVE, ServiceSettings
from .settings import SCHEMA, PresetStore
from .setup_state import SetupState
from .simple import controls as simple_controls


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SettingsUpdate(Strict):
    values: dict[str, Any]
    preset: str | None = None


class PresetCreate(Strict):
    name: str
    copy_from: str | None = None
    values: dict[str, Any] = Field(default_factory=dict)


class PresetRename(Strict):
    name: str


class AutoSwitch(Strict):
    auto: dict[str, str | None] = Field(default_factory=dict)
    enabled: bool | None = None


class CompareUpdate(Strict):
    live: bool | None = None  # the picture without tone mapping (for a minute), or back to the curve
    split: bool | None = None  # Freeze & split: the frame frozen, half each way, or back to the source


class GameModeUpdate(Strict):
    on: bool | None = None  # the switch: sets the mode to On or Off
    mode: Literal["off", "on", "auto"] | None = None
    inputs: list[int] | None = Field(default=None, max_length=7)  # the Hyperion inputs that turn on Auto
    changes: dict[str, bool] = Field(default_factory=dict)


class PatternSelect(Strict):
    name: str | None = Field(max_length=40)


class PatternGenerator(Strict):
    connect: bool  # connect to the calibration software (and keep trying), or stop
    host: str = Field(default="", max_length=253)
    port: int = Field(default=20002, ge=1, le=65535)
    hdr: bool = False  # patches as HDR10 (PQ, BT.2020) rather than SDR
    skip_lut: bool = True  # leave the preset's calibration LUT out while measuring


class SizeSelect(Strict):
    size: str | None = Field(max_length=20)


class SetupDone(Strict):
    done: bool


class MenuStep(Strict):
    by: int = Field(ge=-50, le=50)


class MenuKey(Strict):
    key: str = Field(min_length=1, max_length=10)


class AlignmentUpdate(Strict):
    x: int | None = None
    y: int | None = None
    size: int | None = None


class GeometryUpdate(Strict):
    point: str
    x: int | None = None
    y: int | None = None


class OsdMessage(Strict):
    message: str = Field(min_length=1, max_length=200)
    duration_ms: int = Field(default=3000, ge=100, le=60000)


class IntegrationToggle(Strict):
    enabled: bool


class InputSelect(Strict):
    device: str | None = Field(max_length=40)


class RecorderControl(Strict):
    recording: bool


class RecorderReplay(Strict):
    # Peak detection settings to replay with; any left out are mpv's current ones.
    settings: dict[str, float] = Field(default_factory=dict, max_length=8)


class FrameGrab(Strict):
    kind: Literal["display", "source"] = "display"


class LipSyncStep(Strict):
    step_ms: int = Field(ge=-100, le=100)


class ServiceSettingsUpdate(Strict):
    changes: dict[str, str | None] = Field(max_length=32)


class StatsToggle(Strict):
    page: int | None = Field(default=None, ge=0, le=9)


def create_app(
    config: Config,
    settings: ServiceSettings | None = None,
    request_restart: Callable[[], None] | None = None,
    startup_warning: str | None = None,
) -> FastAPI:
    """The web app. settings and request_restart come from __main__; without them the settings page is read-only."""
    keep_recent_log()
    store = PresetStore(config.data_dir / "presets.json")
    processor = Processor(config, store)
    settings = settings or ServiceSettings(config.data_dir)
    setup = SetupState(config.data_dir / "setup.json")
    if startup_warning:
        processor.report("settings", startup_warning)

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await processor.start()
        try:
            yield
        finally:
            await processor.stop()

    app = FastAPI(title="vproc", version="1.0.0", lifespan=lifespan, docs_url="/api/docs", redoc_url=None)
    app.state.processor = processor

    def token_ok(supplied: str | None) -> bool:
        return not config.api_token or (
            supplied is not None and secrets.compare_digest(supplied.encode(), config.api_token.encode())
        )

    async def require_token(request: Request) -> None:
        header = request.headers.get("authorization", "")
        supplied = header[7:] if header.lower().startswith("bearer ") else None
        if not token_ok(supplied):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing or wrong API token",
                                headers={"WWW-Authenticate": "Bearer"})

    @app.exception_handler(ValueError)
    async def bad_value(_: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(KeyError)
    async def not_found(_: Request, exc: KeyError) -> JSONResponse:
        return JSONResponse({"detail": f"not found: {exc.args[0] if exc.args else ''}"}, status_code=404)

    @app.exception_handler(MpvError)
    async def output_down(_: Request, exc: MpvError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=503)

    # ------------------------------------------------------------- UI & health

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(config.web_dir / "index.html", headers={"Cache-Control": "no-cache"})

    app.mount("/assets", StaticFiles(directory=config.web_dir), name="assets")

    @app.middleware("http")
    async def revalidate_assets(request: Request, call_next):
        # Without this, browsers keep using an old app.js/style.css after an update.
        # Revalidating is cheap: unchanged files get a 304 thanks to their ETag.
        response = await call_next(request)
        if request.url.path.startswith("/assets/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/healthz", include_in_schema=False)
    async def health() -> dict[str, Any]:
        s = processor.status()
        return {"ok": True, "output": s["output"]["running"], "capture": s["capture"]["running"]}

    # ------------------------------------------------------------------- API

    api = [Depends(require_token)]

    @app.get("/api/status", dependencies=api)
    async def get_status() -> dict[str, Any]:
        return processor.status()

    @app.get("/api/schema", dependencies=api)
    async def get_schema() -> list[dict[str, Any]]:
        return [o.to_dict() for o in SCHEMA]

    @app.get("/api/simple", dependencies=api)
    async def get_simple() -> dict[str, Any]:
        """The Simple controls for this screen, and mpv's defaults for the settings they move."""
        found = simple_controls(config.screen_peak, config.screen_contrast)
        names = {name for c in found for step in c.steps for name in step}
        return {"controls": [c.to_dict() for c in found], "defaults": processor.option_defaults(names)}

    @app.get("/api/presets", dependencies=api)
    async def get_presets() -> dict[str, Any]:
        return store.state.to_dict()

    @app.patch("/api/settings", dependencies=api)
    async def patch_settings(body: SettingsUpdate) -> dict[str, Any]:
        applied = await processor.update_settings(body.values, body.preset)
        return {"applied": applied}

    @app.delete("/api/settings/{option}", dependencies=api)
    async def reset_setting(option: str, preset: str | None = None) -> dict[str, Any]:
        await processor.reset_setting(option, preset)
        return {"reset": option}

    @app.post("/api/presets", dependencies=api, status_code=201)
    async def create_preset(body: PresetCreate) -> dict[str, Any]:
        name = store.create(body.name, body.values, body.copy_from)
        await processor.presets_changed()
        return {"created": name}

    @app.post("/api/presets/{name}/activate", dependencies=api)
    async def activate_preset(name: str) -> dict[str, Any]:
        await processor.activate_preset(name)
        return {"active": name}

    @app.patch("/api/presets/{name}", dependencies=api)
    async def rename_preset(name: str, body: PresetRename) -> dict[str, Any]:
        new = store.rename(name, body.name)
        await processor.presets_changed()
        return {"renamed": new}

    @app.delete("/api/presets/{name}", dependencies=api)
    async def delete_preset(name: str) -> dict[str, Any]:
        store.delete(name)
        await processor.presets_changed()
        return {"deleted": name}

    @app.put("/api/auto-switch", dependencies=api)
    async def set_auto(body: AutoSwitch) -> dict[str, Any]:
        store.set_auto(body.auto, body.enabled)
        await processor.presets_changed()
        return {"auto": store.state.auto, "enabled": store.state.auto_switch}

    @app.put("/api/game-mode", dependencies=api)
    async def set_game_mode(body: GameModeUpdate) -> dict[str, Any]:
        """Turns game mode on or off or to Auto, chooses Auto's game inputs, or chooses what it changes."""
        try:
            await processor.set_game_mode(body.on, body.changes, body.mode, body.inputs)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return processor.status()["game"]

    @app.put("/api/compare", dependencies=api)
    async def set_compare(body: CompareUpdate) -> dict[str, Any]:
        """Compare live: the HDR picture without tone mapping, against the curve. Freeze & split: the
        frame frozen, without tone mapping on the left and with it on the right."""
        try:
            if body.split is not None:
                await processor.set_split(body.split)
            if body.live is not None:
                await processor.set_compare(body.live)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return processor.status()["compare"]

    @app.put("/api/pattern", dependencies=api)
    async def show_pattern(body: PatternSelect) -> dict[str, Any]:
        """Shows a test pattern in place of the source; null goes back to the source."""
        try:
            await processor.show_pattern(body.name)
        except KeyError:
            raise HTTPException(404, f"no test pattern called {body.name!r}") from None
        return processor.status()["pattern"]

    @app.put("/api/pattern-generator", dependencies=api)
    async def set_pattern_generator(body: PatternGenerator) -> dict[str, Any]:
        """Lets calibration software show its patches through vproc (see vproc/pgen.py), or stops it."""
        if body.connect and not body.host.strip():
            raise HTTPException(400, "the calibration software's address is needed to connect")
        await processor.set_pattern_generator(body.host, body.port, body.connect, body.hdr, body.skip_lut)
        return processor.status()["pattern"]["generator"]

    @app.put("/api/picture-size", dependencies=api)
    async def set_picture_size(body: SizeSelect) -> dict[str, Any]:
        """Chooses a picture size for the signal now playing; null goes back to the settings' limits."""
        try:
            await processor.set_size(body.size)
        except KeyError:
            raise HTTPException(404, f"no picture size called {body.size!r}") from None
        return processor.status()["size"]

    @app.get("/api/luts", dependencies=api)
    async def list_luts() -> dict[str, Any]:
        return {"luts": processor.luts.names()}

    @app.put("/api/luts/{name}", dependencies=api)
    async def upload_lut(name: str, request: Request) -> dict[str, Any]:
        """Keeps an uploaded .cube 3D LUT (the request body is the file), replacing one of the same name."""
        if int(request.headers.get("content-length") or 0) > MAX_LUT_BYTES:
            raise HTTPException(413, "the LUT is too large")
        try:
            size = processor.luts.save(name, await request.body())
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        await processor.lut_changed(name)
        return {"name": name, "size": size, "luts": processor.luts.names()}

    @app.delete("/api/luts/{name}", dependencies=api)
    async def delete_lut(name: str) -> dict[str, Any]:
        users = [preset for preset, values in store.state.presets.items() if values.get("target-lut") == name]
        if users:
            raise HTTPException(409, f"{name} is used by {', '.join(users)}; choose another LUT there first")
        try:
            processor.luts.delete(name)
        except KeyError:
            raise HTTPException(404, f"no LUT called {name!r}") from None
        return {"luts": processor.luts.names()}

    @app.post("/api/osd", dependencies=api)
    async def osd(body: OsdMessage) -> dict[str, Any]:
        await processor.show_message(body.message, body.duration_ms)
        return {"shown": body.message}

    @app.get("/api/describe", dependencies=api)
    async def describe() -> dict[str, Any]:
        """What vproc is and what it can be asked: its version, every endpoint, the picture settings with
        their ranges, the Simple controls and the on-screen menu's rows. For remotes and apps that build
        their screens from vproc."""
        endpoints = []
        for route in app.routes:
            methods = sorted(getattr(route, "methods", None) or ())
            path = getattr(route, "path", "")
            if path.startswith("/api/") and getattr(route, "include_in_schema", True):
                about = (getattr(route, "description", "") or "").strip().split("\n")[0]
                endpoints += [{"method": m, "path": path, "about": about} for m in methods if m != "HEAD"]
        if any(r.path == "/api/ws" for r in app.routes):
            endpoints.append({"method": "WEBSOCKET", "path": "/api/ws", "about": "The status, sent again on every change."})
        found = simple_controls(*processor.screen)
        return {
            "name": "vproc", "version": __version__, "describe_version": 1,
            "endpoints": sorted(endpoints, key=lambda e: (e["path"], e["method"])),
            "settings": [o.to_dict() for o in SCHEMA],
            "simple": [c.to_dict() for c in found],
            "menu": processor.osd_menu.describe(),
        }

    @app.get("/api/menu", dependencies=api)
    async def get_menu() -> dict[str, Any]:
        """The on-screen menu's rows: each with its id, label, value and how it moves."""
        return processor.osd_menu.describe()

    @app.put("/api/menu/rows/{row_id}", dependencies=api)
    async def step_menu_row(row_id: str, body: MenuStep) -> dict[str, Any]:
        """Moves one of the menu's rows by steps (right is +), without opening the menu."""
        await processor.osd_menu.step(row_id, body.by)  # KeyError: 404
        return processor.osd_menu.describe()

    @app.put("/api/alignment", dependencies=api)
    async def set_alignment(body: AlignmentUpdate) -> dict[str, Any]:
        """Moves or resizes the picture by display pixels: x across (right +), y up/down (down +), size (wider +)."""
        try:
            await processor.set_alignment(**body.model_dump(exclude_none=True))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return processor.alignment.to_dict()

    @app.put("/api/geometry", dependencies=api)
    async def set_geometry(body: GeometryUpdate) -> dict[str, Any]:
        """Moves one of geometry's eight points (tl, t, tr, r, br, b, bl, l) to x across (right +) and y
        down (down +), in display pixels."""
        try:
            await processor.set_geometry(body.point, body.x, body.y)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return processor.geometry.to_dict()

    @app.delete("/api/geometry", dependencies=api)
    async def reset_geometry() -> dict[str, Any]:
        """Puts all eight of geometry's points back."""
        await processor.set_geometry(reset=True)
        return processor.geometry.to_dict()

    @app.post("/api/menu", dependencies=api)
    async def menu_key(body: MenuKey) -> dict[str, Any]:
        """A key for the on-screen menu: menu opens or closes it, up and down choose, left and right change."""
        try:
            await processor.menu_key(body.key)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return {"open": processor.osd_menu.open}

    @app.post("/api/stats-overlay", dependencies=api)
    async def stats_overlay(body: StatsToggle) -> dict[str, Any]:
        await processor.toggle_stats(body.page)
        return {"ok": True}

    @app.post("/api/frame-grab", dependencies=api)
    async def frame_grab(body: FrameGrab) -> dict[str, Any]:
        path = await processor.grab_frame(body.kind)
        return {"name": path.name, "kind": body.kind}

    @app.get("/api/frame-grabs", dependencies=api)
    async def get_frame_grabs() -> dict[str, Any]:
        return {"grabs": [p.name for p in list_grabs(config.data_dir)]}

    @app.get("/api/frame-grabs/{name}", dependencies=api)
    async def get_frame_grab(name: str) -> FileResponse:
        return FileResponse(find_grab(config.data_dir, name), media_type="image/png", filename=name)

    @app.get("/api/recorder", dependencies=api)
    async def recorder_status() -> dict[str, Any]:
        return processor.recorder.status()

    @app.put("/api/recorder", dependencies=api)
    async def recorder_control(body: RecorderControl) -> dict[str, Any]:
        """Starts or stops recording the HDR film playing (up to five minutes)."""
        if body.recording:
            try:
                await processor.start_recording()
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
        else:
            processor.stop_recording()
        return processor.recorder.status()

    @app.get("/api/recorder/download", dependencies=api)
    async def recorder_download() -> Response:
        if not processor.recorder.frames:
            raise HTTPException(404, "nothing recorded yet")
        data = json.dumps(processor.recorder.export(), separators=(",", ":"))
        name = time.strftime("vproc-recording-%Y%m%d-%H%M%S.json")
        return Response(data, media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.put("/api/recorder/recording", dependencies=api)
    async def recorder_upload(request: Request) -> dict[str, Any]:
        """Loads a downloaded recording, to replay it here."""
        if processor.recorder.recording:
            raise HTTPException(409, "stop the recording first")
        body = await request.body()
        if len(body) > 64 * 1024 * 1024:
            raise HTTPException(413, "that recording is too large")
        try:
            processor.recorder.load(json.loads(body))
        except (ValueError, TypeError, KeyError) as exc:
            raise HTTPException(400, f"not a vproc recording: {exc}") from None
        return processor.recorder.status()

    @app.post("/api/recorder/replay", dependencies=api)
    async def recorder_replay(body: RecorderReplay) -> dict[str, Any]:
        """The recording replayed with the current peak detection settings, or those given."""
        if processor.recorder.recording:
            raise HTTPException(409, "stop the recording first")
        settings = {**await processor.peak_settings(), **body.settings}
        try:
            return processor.recorder.replay(settings)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.get("/api/diagnostics", dependencies=api)
    async def diagnostics() -> Response:
        page = settings.describe(config)
        data = await asyncio.to_thread(build_bundle, processor.status(), config, page)
        return Response(data, media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{bundle_name()}"'})

    @app.post("/api/restart/{target}", dependencies=api)
    async def restart(target: Literal["capture", "output"]) -> dict[str, Any]:
        await (processor.restart_capture() if target == "capture" else processor.restart_output())
        return {"restarted": target}

    @app.get("/api/service-settings", dependencies=api)
    async def get_service_settings() -> dict[str, Any]:
        return {**settings.describe(config), "can_restart": request_restart is not None}

    async def save_service_settings(changes: dict[str, str | None]) -> None:
        """Saves changes, and puts the ones that need no restart into effect."""
        nonlocal config
        try:
            settings.update(changes)
        except ConfigError as exc:
            raise HTTPException(400, str(exc)) from None
        saved, _ = settings.config()
        live = {f.attr: getattr(saved, f.attr) for f in LIVE if getattr(saved, f.attr) != getattr(config, f.attr)}
        if live:
            config = dataclasses.replace(config, **live)
        framing = {"fill_windowbox", "reframe_shots", "enlarge_letterbox", "letterbox_cut", "letterbox_stretch"}
        if framing & live.keys():
            await processor.set_framing(config)
        if {"screen_peak", "screen_contrast"} & live.keys():
            processor.screen = (config.screen_peak, config.screen_contrast)
        if "screen_colour" in live:
            await processor.set_screen_colour(config.screen_colour)
        if {"hyperion_host", "osd_volume", "osd_audio", "osd_video", "osd_corner"} & live.keys():
            await processor.set_on_screen_info(config.hyperion_host, config.osd_volume, config.osd_audio,
                                               config.osd_video, config.osd_corner)
        if "nls" in live:
            await processor.set_nls(config.nls)
        if "widen" in live:
            await processor.set_widen(config.widen)
        if {"projector_host", "light_sdr", "light_hdr", "light_dimming", "dimming_strength"} & live.keys():
            await processor.set_projector(config.projector_host, config.projector_password, config.light_sdr,
                                          config.light_hdr, config.light_dimming, config.dimming_strength)
        if "lookahead" in live:
            await processor.set_lookahead(config.lookahead)
        if "highlight_guard" in live:
            await processor.set_highlight_guard(config.highlight_guard)
        if "subtitles" in live:
            await processor.set_subtitles(config.subtitles)
        if {"screen_shape", "anamorphic_lens"} & live.keys():
            await processor.set_screen_shape(config.screen_shape, config.anamorphic_lens)
        if "announce" in live:
            await processor.announcer.set(config.announce)
        if any(attr.startswith("lipsync_") for attr in live):
            await processor.update_lipsync(config.lipsync_urls, config.lipsync_offset, config.lipsync_method)

    @app.put("/api/service-settings", dependencies=api)
    async def update_service_settings(body: ServiceSettingsUpdate) -> dict[str, Any]:
        await save_service_settings(body.changes)
        return {**settings.describe(config), "can_restart": request_restart is not None}

    @app.get("/api/setup", dependencies=api)
    async def get_setup() -> dict[str, Any]:
        """What the first-run setup needs: whether it's been done, and the display's modes."""
        return {"done": setup.done, "display_modes": processor.display_modes()}

    @app.put("/api/setup", dependencies=api)
    async def set_setup(body: SetupDone) -> dict[str, Any]:
        setup.set_done(body.done)
        return {"done": setup.done}

    @app.post("/api/lipsync/offset", dependencies=api)
    async def step_lipsync_offset(body: LipSyncStep) -> dict[str, Any]:
        """Moves the lip-sync offset by a few ms, e.g. from a remote's buttons, and saves it."""
        offset = max(OFFSET_MIN, min(OFFSET_MAX, config.lipsync_offset + body.step_ms))
        await save_service_settings({"LIPSYNC_OFFSET": str(offset)})
        return processor.lipsync.status()

    @app.post("/api/service-settings/apply", dependencies=api)
    async def apply_service_settings() -> dict[str, Any]:
        if request_restart is None:
            raise HTTPException(409, "restarting is only possible when vproc runs as a service")
        asyncio.get_running_loop().call_later(0.3, request_restart)  # after this response is sent
        return {"restarting": True}

    @app.put("/api/input", dependencies=api)
    async def select_input(body: InputSelect) -> dict[str, Any]:
        await processor.select_input(body.device)
        return {"selected": processor.inputs.device, "selected_in": "web" if processor.inputs.chosen else "env"}

    @app.put("/api/integrations/uc-remote", dependencies=api)
    async def toggle_uc_remote(body: IntegrationToggle) -> dict[str, Any]:
        await processor.remote.set_enabled(body.enabled)
        return processor.remote.status()

    @app.websocket("/api/ws")
    async def ws(socket: WebSocket) -> None:
        if not token_ok(socket.query_params.get("token")):
            await socket.close(code=4401)
            return
        await socket.accept()
        queue = processor.subscribe()
        try:
            await socket.send_json(processor.status())
            while True:
                # Wake up regularly so a dead client is noticed even when idle.
                try:
                    snapshot = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    snapshot = processor.status()
                await socket.send_json(snapshot)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            processor.unsubscribe(queue)

    return app
