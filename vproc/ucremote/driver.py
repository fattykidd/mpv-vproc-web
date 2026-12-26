"""The integration driver: ucapi entities wired to vproc."""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.parse
from pathlib import Path
from typing import Any

import ucapi
from ucapi import button, remote, select, sensor, switch

from . import entities as e
from .bridge import VprocBridge, VprocError

log = logging.getLogger("vproc.ucremote")

DRIVER_ID = "mpv_vproc_web"


def driver_metadata(version: str, port: int) -> dict[str, Any]:
    """The driver.json ucapi publishes to the remote."""
    return {
        "driver_id": DRIVER_ID,
        "version": version,
        "min_core_api": "0.20.0",
        "name": {"en": "mpv-vproc-web"},
        "description": {
            "en": "HDR video processor: choose picture presets and capture inputs, switch game mode, and see "
                  "the input signal and output mode."
        },
        "port": port,
        "developer": {"name": "mpv-vproc-web contributors", "url": "https://github.com/fattykidd/mpv-vproc-web"},
        "home_page": "https://github.com/fattykidd/mpv-vproc-web",
        "release_date": "2026-11-16",
        "setup_data_schema": {
            "title": {"en": "mpv-vproc-web"},
            "settings": [
                {
                    "id": "info",
                    "label": {"en": "Ready to connect"},
                    "field": {
                        "label": {
                            "value": {
                                "en": "No settings are needed. Finish the setup and choose the entities you want."
                            }
                        }
                    },
                }
            ],
        },
    }


class Driver:
    def __init__(self, api: ucapi.IntegrationAPI, bridge: VprocBridge):
        self.api = api
        self.bridge = bridge
        self._sent: dict[str, dict[str, Any]] = {}

        for entity in self._build_entities():
            api.available_entities.add(entity)

        api.add_listener(ucapi.Events.CONNECT, self._on_connect)

    # ------------------------------------------------------------------ entities

    def _build_entities(self) -> list[ucapi.Entity]:
        initial = e.attributes_for(None)
        return [
            ucapi.Select(e.PRESET, e.NAMES[e.PRESET], {**initial[e.PRESET], e.OPTIONS: [], e.CURRENT_OPTION: ""},
                         cmd_handler=self._on_preset),
            ucapi.Sensor(e.INPUT, e.NAMES[e.INPUT], [], {**initial[e.INPUT], e.VALUE: ""},
                         device_class=sensor.DeviceClasses.CUSTOM),
            ucapi.Sensor(e.OUTPUT, e.NAMES[e.OUTPUT], [], {**initial[e.OUTPUT], e.VALUE: ""},
                         device_class=sensor.DeviceClasses.CUSTOM),
            ucapi.Switch(e.AUTO_SWITCH, e.NAMES[e.AUTO_SWITCH],
                         [switch.Features.ON_OFF, switch.Features.TOGGLE], initial[e.AUTO_SWITCH],
                         device_class=switch.DeviceClasses.SWITCH, cmd_handler=self._on_auto_switch),
            ucapi.Switch(e.GAME_MODE, e.NAMES[e.GAME_MODE],
                         [switch.Features.ON_OFF, switch.Features.TOGGLE], initial[e.GAME_MODE],
                         device_class=switch.DeviceClasses.SWITCH, cmd_handler=self._on_game_mode),
            ucapi.Sensor(e.GAME_STATUS, e.NAMES[e.GAME_STATUS], [], {**initial[e.GAME_STATUS], e.VALUE: ""},
                         device_class=sensor.DeviceClasses.CUSTOM),
            ucapi.Select(e.GAME_SETTING, e.NAMES[e.GAME_SETTING],  # its options never change, so they're here
                         {**initial[e.GAME_SETTING], e.OPTIONS: list(e.GAME_SETTINGS), e.CURRENT_OPTION: ""},
                         cmd_handler=self._on_game_setting),
            ucapi.Select(e.DIMMING, e.NAMES[e.DIMMING],  # its options never change either
                         {**initial[e.DIMMING], e.OPTIONS: list(e.DIMMING_SETTINGS), e.CURRENT_OPTION: ""},
                         cmd_handler=self._on_dimming),
            ucapi.Select(e.PATTERN, e.NAMES[e.PATTERN], {**initial[e.PATTERN], e.OPTIONS: [], e.CURRENT_OPTION: ""},
                         cmd_handler=self._on_pattern),
            ucapi.Select(e.PICTURE_SIZE, e.NAMES[e.PICTURE_SIZE],
                         {**initial[e.PICTURE_SIZE], e.OPTIONS: [], e.CURRENT_OPTION: ""}, cmd_handler=self._on_size),
            ucapi.Button(e.SHOW_INFO, e.NAMES[e.SHOW_INFO], cmd_handler=self._on_button),
            ucapi.Button(e.STATS, e.NAMES[e.STATS], cmd_handler=self._on_button),
            ucapi.Button(e.RESTART_OUTPUT, e.NAMES[e.RESTART_OUTPUT], cmd_handler=self._on_button),
            ucapi.Button(e.COMPARE_LIVE, e.NAMES[e.COMPARE_LIVE], cmd_handler=self._on_button),
            ucapi.Button(e.COMPARE_SPLIT, e.NAMES[e.COMPARE_SPLIT], cmd_handler=self._on_button),
            ucapi.Sensor(e.DROPPED, e.NAMES[e.DROPPED], [], {**initial[e.DROPPED], e.VALUE: ""},
                         device_class=sensor.DeviceClasses.CUSTOM),
            ucapi.Sensor(e.LATENCY, e.NAMES[e.LATENCY], [], {**initial[e.LATENCY], e.VALUE: ""},
                         device_class=sensor.DeviceClasses.CUSTOM),
            ucapi.Sensor(e.LIPSYNC, e.NAMES[e.LIPSYNC], [], {**initial[e.LIPSYNC], e.VALUE: ""},
                         device_class=sensor.DeviceClasses.CUSTOM),
            ucapi.Button(e.LIPSYNC_UP, e.NAMES[e.LIPSYNC_UP], cmd_handler=self._on_button),
            ucapi.Button(e.LIPSYNC_DOWN, e.NAMES[e.LIPSYNC_DOWN], cmd_handler=self._on_button),
            ucapi.Remote(e.MENU, e.NAMES[e.MENU], [remote.Features.SEND_CMD], initial[e.MENU],
                         simple_commands=list(e.MENU_KEYS), button_mapping=e.menu_buttons(),
                         ui_pages=[e.menu_page()], cmd_handler=self._on_menu),
            ucapi.Select(e.CAPTURE_INPUT, e.NAMES[e.CAPTURE_INPUT],
                         {**initial[e.CAPTURE_INPUT], e.OPTIONS: [], e.CURRENT_OPTION: ""},
                         cmd_handler=self._on_capture_input),
        ]

    async def publish(self, status: dict[str, Any] | None) -> None:
        """Pushes changed attributes to the remote.

        ucapi shares one entity object between its available and configured lists,
        so updating both keeps the state the remote reads on subscribe current and
        sends an entity_change event for configured entities.
        """
        for entity_id, attributes in e.attributes_for(status).items():
            delta = e.changed(self._sent.get(entity_id), attributes)
            if not delta:
                continue
            self._sent[entity_id] = {**self._sent.get(entity_id, {}), **delta}
            self.api.available_entities.update_attributes(entity_id, delta)
            if self.api.configured_entities.contains(entity_id):
                self.api.configured_entities.update_attributes(entity_id, delta)

    # ------------------------------------------------------------------ remote events

    async def _on_connect(self) -> None:
        await self.api.set_device_state(ucapi.DeviceStates.CONNECTED)

    # ------------------------------------------------------------------ commands

    async def _send(self, method: str, path: str, body: dict[str, Any] | None = None) -> ucapi.StatusCodes:
        try:
            await self.bridge.call(method, path, body)
            return ucapi.StatusCodes.OK
        except VprocError as exc:
            log.warning("command failed: %s", exc)
            return ucapi.StatusCodes.SERVICE_UNAVAILABLE if exc.unreachable else ucapi.StatusCodes.BAD_REQUEST

    async def _on_preset(self, entity: ucapi.Entity, cmd_id: str, params: dict[str, Any] | None) -> ucapi.StatusCodes:
        current = self._sent.get(e.PRESET, {})
        options = current.get(e.OPTIONS, [])
        if cmd_id == select.Commands.SELECT_OPTION:
            name = (params or {}).get("option")
        else:
            name = e.step_option(options, current.get(e.CURRENT_OPTION, ""), cmd_id)
        if not name or name not in options:
            return ucapi.StatusCodes.BAD_REQUEST
        return await self._send("POST", f"/api/presets/{urllib.parse.quote(name, safe='')}/activate")

    async def _on_capture_input(self, entity: ucapi.Entity, cmd_id: str,
                                params: dict[str, Any] | None) -> ucapi.StatusCodes:
        current = self._sent.get(e.CAPTURE_INPUT, {})
        options = current.get(e.OPTIONS, [])
        if cmd_id == select.Commands.SELECT_OPTION:
            name = (params or {}).get("option")
        else:
            name = e.step_option(options, current.get(e.CURRENT_OPTION, ""), cmd_id)
        selector = e.input_selector(self.bridge.status or {}, name) if name in options else None
        if not selector:
            return ucapi.StatusCodes.BAD_REQUEST
        return await self._send("PUT", "/api/input", {"device": selector})

    async def _on_pattern(self, entity: ucapi.Entity, cmd_id: str, params: dict[str, Any] | None) -> ucapi.StatusCodes:
        current = self._sent.get(e.PATTERN, {})
        options = current.get(e.OPTIONS, [])
        if cmd_id == select.Commands.SELECT_OPTION:
            label = (params or {}).get("option")
        else:
            label = e.step_option(options, current.get(e.CURRENT_OPTION, ""), cmd_id)
        if not label or label not in options:
            return ucapi.StatusCodes.BAD_REQUEST
        return await self._send("PUT", "/api/pattern", {"name": e.pattern_name(self.bridge.status or {}, label)})

    async def _on_size(self, entity: ucapi.Entity, cmd_id: str, params: dict[str, Any] | None) -> ucapi.StatusCodes:
        """Steps the picture size up or down (going round from Fill to Off), or chooses one."""
        current = self._sent.get(e.PICTURE_SIZE, {})
        options = current.get(e.OPTIONS, [])
        if cmd_id == select.Commands.SELECT_OPTION:
            name = (params or {}).get("option")
        else:
            name = e.step_option(options, current.get(e.CURRENT_OPTION, ""), cmd_id)
        if not name or name not in options:
            return ucapi.StatusCodes.BAD_REQUEST
        return await self._send("PUT", "/api/picture-size", {"size": name})

    async def _on_menu(self, entity: ucapi.Entity, cmd_id: str, params: dict[str, Any] | None) -> ucapi.StatusCodes:
        """A key for the on-screen menu, from the menu's page, a mapped button or an activity."""
        params = params or {}
        if cmd_id in (remote.Commands.ON, remote.Commands.OFF, remote.Commands.TOGGLE):
            return ucapi.StatusCodes.OK  # an activity starting or ending: nothing to switch
        if cmd_id == remote.Commands.SEND_CMD:
            commands = [params.get("command")]
        elif cmd_id == remote.Commands.SEND_CMD_SEQUENCE:
            commands = list(params.get("sequence") or [])
        else:
            commands = [cmd_id]  # a page's item names its command directly
        keys = [e.MENU_KEYS.get(str(c).upper()) for c in commands]
        if not keys or None in keys:
            return ucapi.StatusCodes.BAD_REQUEST
        for key in keys:
            result = await self._send("POST", "/api/menu", {"key": key})
            if result != ucapi.StatusCodes.OK:
                return result
        return ucapi.StatusCodes.OK

    def _switch_target(self, entity_id: str, cmd_id: str) -> bool | None:
        """The state an on/off/toggle command asks for, or None for any other command."""
        if cmd_id == switch.Commands.ON:
            return True
        if cmd_id == switch.Commands.OFF:
            return False
        if cmd_id == switch.Commands.TOGGLE:
            return self._sent.get(entity_id, {}).get(e.STATE) != e.ON
        return None

    async def _on_auto_switch(self, entity: ucapi.Entity, cmd_id: str, params: dict[str, Any] | None) -> ucapi.StatusCodes:
        enabled = self._switch_target(e.AUTO_SWITCH, cmd_id)
        if enabled is None:
            return ucapi.StatusCodes.BAD_REQUEST
        return await self._send("PUT", "/api/auto-switch", {"enabled": enabled})

    async def _on_game_mode(self, entity: ucapi.Entity, cmd_id: str, params: dict[str, Any] | None) -> ucapi.StatusCodes:
        on = self._switch_target(e.GAME_MODE, cmd_id)
        if on is None:
            return ucapi.StatusCodes.BAD_REQUEST
        return await self._send("PUT", "/api/game-mode", {"on": on})

    async def _on_game_setting(self, entity: ucapi.Entity, cmd_id: str,
                               params: dict[str, Any] | None) -> ucapi.StatusCodes:
        """Off, On or Auto, chosen by name or stepped through; an activity can put it back on Auto."""
        options = list(e.GAME_SETTINGS)
        if cmd_id == select.Commands.SELECT_OPTION:
            label = (params or {}).get("option")
        else:
            label = e.step_option(options, self._sent.get(e.GAME_SETTING, {}).get(e.CURRENT_OPTION, ""), cmd_id)
        if label not in e.GAME_SETTINGS:
            return ucapi.StatusCodes.BAD_REQUEST
        return await self._send("PUT", "/api/game-mode", {"mode": e.GAME_SETTINGS[label]})

    async def _on_dimming(self, entity: ucapi.Entity, cmd_id: str, params: dict[str, Any] | None) -> ucapi.StatusCodes:
        """Dim for dark scenes off, or on at a strength: saved, as on the Settings page, so it stays."""
        if cmd_id == select.Commands.SELECT_OPTION:
            label = (params or {}).get("option")
        else:
            label = e.step_option(list(e.DIMMING_SETTINGS), self._sent.get(e.DIMMING, {}).get(e.CURRENT_OPTION, ""),
                                  cmd_id)
        changes = e.dimming_changes(label) if isinstance(label, str) else None
        if changes is None:
            return ucapi.StatusCodes.BAD_REQUEST
        return await self._send("PUT", "/api/service-settings", {"changes": changes})

    async def _on_button(self, entity: ucapi.Entity, cmd_id: str, params: dict[str, Any] | None) -> ucapi.StatusCodes:
        if cmd_id != button.Commands.PUSH:
            return ucapi.StatusCodes.BAD_REQUEST
        if entity.id == e.SHOW_INFO:
            text = e.input_text(self.bridge.status or {})
            return await self._send("POST", "/api/osd", {"message": text, "duration_ms": 5000})
        if entity.id == e.STATS:
            return await self._send("POST", "/api/stats-overlay", {})
        if entity.id == e.RESTART_OUTPUT:
            return await self._send("POST", "/api/restart/output")
        if entity.id in (e.COMPARE_LIVE, e.COMPARE_SPLIT):  # each press flips it on or off
            kind = "live" if entity.id == e.COMPARE_LIVE else "split"
            on = ((self.bridge.status or {}).get("compare") or {}).get(kind, False)
            return await self._send("PUT", "/api/compare", {kind: not on})
        if entity.id in (e.LIPSYNC_UP, e.LIPSYNC_DOWN):
            return await self._step_lipsync(e.LIPSYNC_STEP if entity.id == e.LIPSYNC_UP else -e.LIPSYNC_STEP)
        return ucapi.StatusCodes.NOT_FOUND

    async def _step_lipsync(self, step_ms: int) -> ucapi.StatusCodes:
        """Moves the offset, then shows the result on screen so it can be judged while watching."""
        try:
            lipsync = await self.bridge.call("POST", "/api/lipsync/offset", {"step_ms": step_ms})
        except VprocError as exc:
            log.warning("command failed: %s", exc)
            return ucapi.StatusCodes.SERVICE_UNAVAILABLE if exc.unreachable else ucapi.StatusCodes.BAD_REQUEST
        message = f"Lip-sync offset {e.lipsync_text({'lipsync': lipsync})}"
        return await self._send("POST", "/api/osd", {"message": message, "duration_ms": 2000})


async def _setup(request: ucapi.SetupDriver) -> ucapi.SetupAction:
    """There's nothing to configure: vproc is on the same machine."""
    if isinstance(request, ucapi.DriverSetupRequest):
        return ucapi.SetupComplete()
    return ucapi.SetupError()


async def run(*, version: str, port: int, vproc_url: str, token: str, config_dir: Path,
              ws_url: str | None = None) -> None:
    config_dir.mkdir(parents=True, exist_ok=True)
    metadata = config_dir / "driver.json"
    metadata.write_text(json.dumps(driver_metadata(version, port), indent=2))

    loop = asyncio.get_running_loop()
    api = ucapi.IntegrationAPI(loop)
    bridge = VprocBridge(vproc_url, token, ws_url)
    driver = Driver(api, bridge)

    await api.init(str(metadata), _setup)
    await bridge.follow(driver.publish)
