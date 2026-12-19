"""What the display's clock really does, and whether the driver will make a mode to order.

    docker compose stop vproc
    docker compose run --rm vproc python3 -m vproc.displayprobe 3840x2160@23.976
    docker compose start vproc

The display must be free, so vproc is stopped first. The probe:

1. lists the display's modes with their rates as the driver gives them, in millihertz;
2. uses the asked-for mode if the display has it at exactly that rate, and otherwise asks the driver to make
   one (Vulkan's vkCreateDisplayModeKHR), which is the question: can vproc run the display at a rate it
   chooses, such as 23.976 Hz exactly, or a hair faster or slower to follow a source?
3. shows black in that mode and times every refresh against the server's clock (the one dlcap measures the
   source's frame rate with), then reports the display's real rate.

Compared with the source's real rate (Status › Source clock), that says how often a frame repeats or is
skipped, and whether a mode made to order is worth building on. `--create` asks the driver for the mode even
when the display lists it, `--seconds` sets how long to time it (default 120), `--list` only lists.

It talks to the Vulkan loader directly (ctypes), the way mpv's direct-display output does, so it needs nothing
mpv doesn't.
"""

from __future__ import annotations

import argparse
import ctypes as C
import itertools
import re
import statistics
import sys
import time
from dataclasses import dataclass

# ------------------------------------------------------------------ timing, separate so it can be tested


@dataclass(frozen=True)
class Refresh:
    hz: float  # the display's real refresh rate, by the server's clock
    ppm: float  # how far that is from the rate asked for
    jitter_ms: float  # how scattered the refreshes were, as the CPU saw them
    refreshes: int
    missed: int  # refreshes the probe didn't see (counted from the gaps), not ones the display skipped


def fit_refresh(times: list[float], asked_hz: float) -> Refresh:
    """The refresh rate from when each new image became free (about once per refresh, sometimes late or with
    one missed): each time is numbered by refreshes since the first, then a straight line is fitted."""
    if len(times) < 20:
        raise ValueError("too few refreshes to time")
    period = statistics.median(b - a for a, b in itertools.pairwise(times))
    counts, n = [0], 0
    for a, b in itertools.pairwise(times):
        n += max(1, round((b - a) / period))
        counts.append(n)
    mean_n, mean_t = statistics.fmean(counts), statistics.fmean(times)
    slope = sum((k - mean_n) * (t - mean_t) for k, t in zip(counts, times, strict=True)) / sum(
        (k - mean_n) ** 2 for k in counts)
    residuals = [t - (mean_t + slope * (k - mean_n)) for k, t in zip(counts, times, strict=True)]
    hz = 1 / slope
    return Refresh(hz=hz, ppm=(hz / asked_hz - 1) * 1e6, jitter_ms=statistics.pstdev(residuals) * 1000,
                   refreshes=counts[-1], missed=counts[-1] - (len(times) - 1))


def parse_mode(text: str) -> tuple[int, int, int]:
    """'3840x2160@23.976' -> (3840, 2160, 23976): the rate in millihertz, as Vulkan takes it."""
    m = re.fullmatch(r"(\d+)x(\d+)@(\d+(?:\.\d+)?)", text.strip())
    if not m:
        raise ValueError(f"a mode is written like 3840x2160@23.976, not {text!r}")
    return int(m.group(1)), int(m.group(2)), round(float(m.group(3)) * 1000)


# ------------------------------------------------------------------ Vulkan, as much as this needs

u32, u64, f32, ptr = C.c_uint32, C.c_uint64, C.c_float, C.c_void_p
Handle = u64  # non-dispatchable handles are 64-bit everywhere this runs

SUCCESS, SUBOPTIMAL, TIMEOUT = 0, 1000001003, 2
ST_APP, ST_INSTANCE, ST_QUEUE, ST_DEVICE, ST_SUBMIT, ST_FENCE, ST_SEMAPHORE = 0, 1, 2, 3, 4, 8, 9
ST_POOL, ST_ALLOC, ST_BEGIN, ST_BARRIER = 39, 40, 42, 45
ST_SWAPCHAIN, ST_PRESENT, ST_MODE, ST_DISPLAY_SURFACE = 1000001000, 1000001001, 1000002000, 1000002001
RESULTS = {-1: "out of host memory", -2: "out of device memory", -3: "initialization failed", -4: "device lost",
           -7: "extension not present", -9: "incompatible driver", -13: "unknown error", -1000000000: "surface lost",
           -1000001004: "out of date"}


class Extent(C.Structure):
    _fields_ = [("width", u32), ("height", u32)]


class AppInfo(C.Structure):
    _fields_ = [("sType", u32), ("pNext", ptr), ("pApplicationName", C.c_char_p), ("applicationVersion", u32),
                ("pEngineName", C.c_char_p), ("engineVersion", u32), ("apiVersion", u32)]


class InstanceInfo(C.Structure):
    _fields_ = [("sType", u32), ("pNext", ptr), ("flags", u32), ("pApplicationInfo", C.POINTER(AppInfo)),
                ("enabledLayerCount", u32), ("ppEnabledLayerNames", C.POINTER(C.c_char_p)),
                ("enabledExtensionCount", u32), ("ppEnabledExtensionNames", C.POINTER(C.c_char_p))]


class DisplayProps(C.Structure):
    _fields_ = [("display", Handle), ("displayName", C.c_char_p), ("physicalDimensions", Extent),
                ("physicalResolution", Extent), ("supportedTransforms", u32), ("planeReorderPossible", u32),
                ("persistentContent", u32)]


class ModeParams(C.Structure):
    _fields_ = [("visibleRegion", Extent), ("refreshRate", u32)]


class ModeProps(C.Structure):
    _fields_ = [("displayMode", Handle), ("parameters", ModeParams)]


class ModeInfo(C.Structure):
    _fields_ = [("sType", u32), ("pNext", ptr), ("flags", u32), ("parameters", ModeParams)]


class PlaneProps(C.Structure):
    _fields_ = [("currentDisplay", Handle), ("currentStackIndex", u32)]


class DisplaySurfaceInfo(C.Structure):
    _fields_ = [("sType", u32), ("pNext", ptr), ("flags", u32), ("displayMode", Handle), ("planeIndex", u32),
                ("planeStackIndex", u32), ("transform", u32), ("globalAlpha", f32), ("alphaMode", u32),
                ("imageExtent", Extent)]


class SurfaceCaps(C.Structure):
    _fields_ = [("minImageCount", u32), ("maxImageCount", u32), ("currentExtent", Extent),
                ("minImageExtent", Extent), ("maxImageExtent", Extent), ("maxImageArrayLayers", u32),
                ("supportedTransforms", u32), ("currentTransform", u32), ("supportedCompositeAlpha", u32),
                ("supportedUsageFlags", u32)]


class SurfaceFormat(C.Structure):
    _fields_ = [("format", u32), ("colorSpace", u32)]


class QueueFamily(C.Structure):
    _fields_ = [("queueFlags", u32), ("queueCount", u32), ("timestampValidBits", u32), ("granularity", u32 * 3)]


class QueueInfo(C.Structure):
    _fields_ = [("sType", u32), ("pNext", ptr), ("flags", u32), ("queueFamilyIndex", u32), ("queueCount", u32),
                ("pQueuePriorities", C.POINTER(f32))]


class DeviceInfo(C.Structure):
    _fields_ = [("sType", u32), ("pNext", ptr), ("flags", u32), ("queueCreateInfoCount", u32),
                ("pQueueCreateInfos", C.POINTER(QueueInfo)), ("enabledLayerCount", u32),
                ("ppEnabledLayerNames", C.POINTER(C.c_char_p)), ("enabledExtensionCount", u32),
                ("ppEnabledExtensionNames", C.POINTER(C.c_char_p)), ("pEnabledFeatures", ptr)]


class SwapchainInfo(C.Structure):
    _fields_ = [("sType", u32), ("pNext", ptr), ("flags", u32), ("surface", Handle), ("minImageCount", u32),
                ("imageFormat", u32), ("imageColorSpace", u32), ("imageExtent", Extent), ("imageArrayLayers", u32),
                ("imageUsage", u32), ("imageSharingMode", u32), ("queueFamilyIndexCount", u32),
                ("pQueueFamilyIndices", C.POINTER(u32)), ("preTransform", u32), ("compositeAlpha", u32),
                ("presentMode", u32), ("clipped", u32), ("oldSwapchain", Handle)]


class SimpleInfo(C.Structure):  # fences and semaphores: sType, pNext, flags
    _fields_ = [("sType", u32), ("pNext", ptr), ("flags", u32)]


class PoolInfo(C.Structure):
    _fields_ = [("sType", u32), ("pNext", ptr), ("flags", u32), ("queueFamilyIndex", u32)]


class AllocInfo(C.Structure):
    _fields_ = [("sType", u32), ("pNext", ptr), ("commandPool", Handle), ("level", u32), ("commandBufferCount", u32)]


class BeginInfo(C.Structure):
    _fields_ = [("sType", u32), ("pNext", ptr), ("flags", u32), ("pInheritanceInfo", ptr)]


class Range(C.Structure):
    _fields_ = [("aspectMask", u32), ("baseMipLevel", u32), ("levelCount", u32), ("baseArrayLayer", u32),
                ("layerCount", u32)]


class Barrier(C.Structure):
    _fields_ = [("sType", u32), ("pNext", ptr), ("srcAccessMask", u32), ("dstAccessMask", u32), ("oldLayout", u32),
                ("newLayout", u32), ("srcQueueFamilyIndex", u32), ("dstQueueFamilyIndex", u32), ("image", Handle),
                ("subresourceRange", Range)]


class Clear(C.Union):
    _fields_ = [("float32", f32 * 4), ("uint32", u32 * 4)]


class SubmitInfo(C.Structure):
    _fields_ = [("sType", u32), ("pNext", ptr), ("waitSemaphoreCount", u32), ("pWaitSemaphores", C.POINTER(Handle)),
                ("pWaitDstStageMask", C.POINTER(u32)), ("commandBufferCount", u32), ("pCommandBuffers", C.POINTER(ptr)),
                ("signalSemaphoreCount", u32), ("pSignalSemaphores", C.POINTER(Handle))]


class PresentInfo(C.Structure):
    _fields_ = [("sType", u32), ("pNext", ptr), ("waitSemaphoreCount", u32), ("pWaitSemaphores", C.POINTER(Handle)),
                ("swapchainCount", u32), ("pSwapchains", C.POINTER(Handle)), ("pImageIndices", C.POINTER(u32)),
                ("pResults", ptr)]


class VulkanError(RuntimeError):
    pass


def names(*items: bytes):
    return len(items), (C.c_char_p * len(items))(*items)


class Vulkan:
    """The loader, with each call checked."""

    def __init__(self) -> None:
        try:
            self.lib = C.CDLL("libvulkan.so.1")
        except OSError as exc:
            raise VulkanError(f"no Vulkan loader: {exc}") from None

    def __call__(self, name: str, *args, ok=(SUCCESS,)) -> int:
        result = getattr(self.lib, name)(*args)
        if result not in ok:
            raise VulkanError(f"{name} failed: {RESULTS.get(result, result)}")
        return result

    def listed(self, name: str, kind, *args, returns_result: bool = True) -> list:
        """A Vulkan list, asked for twice: how many, then the items. A few of these calls return nothing."""
        call = self if returns_result else lambda n, *a, **_: getattr(self.lib, n)(*a)
        count = u32()
        call(name, *args, C.byref(count), None, ok=(SUCCESS, 5))
        items = (kind * count.value)()
        if count.value:
            call(name, *args, C.byref(count), items, ok=(SUCCESS, 5))
        return list(items)[: count.value]


@dataclass
class Display:
    vk: Vulkan
    instance: ptr
    gpu: ptr
    handle: int
    name: str

    def modes(self) -> list[tuple[int, int, int, int]]:
        """(handle, width, height, millihertz), in the driver's order (mpv's mode numbers)."""
        return [(m.displayMode, m.parameters.visibleRegion.width, m.parameters.visibleRegion.height,
                 m.parameters.refreshRate)
                for m in self.vk.listed("vkGetDisplayModePropertiesKHR", ModeProps, self.gpu, Handle(self.handle))]

    def create_mode(self, width: int, height: int, mhz: int) -> int:
        info = ModeInfo(ST_MODE, None, 0, ModeParams(Extent(width, height), mhz))
        mode = Handle()
        self.vk("vkCreateDisplayModeKHR", self.gpu, Handle(self.handle), C.byref(info), None, C.byref(mode))
        return mode.value


def open_display(index: int) -> Display:
    vk = Vulkan()
    for name, kind in (("vkCreateInstance", C.c_int32), ("vkCreateDisplayModeKHR", C.c_int32)):
        getattr(vk.lib, name).restype = kind
    app = AppInfo(ST_APP, None, b"vproc display probe", 1, b"vproc", 1, (1 << 22) | (1 << 12))  # Vulkan 1.1
    count, exts = names(b"VK_KHR_surface", b"VK_KHR_display")
    info = InstanceInfo(ST_INSTANCE, None, 0, C.pointer(app), 0, None, count, exts)
    instance = ptr()
    vk("vkCreateInstance", C.byref(info), None, C.byref(instance))
    for gpu in vk.listed("vkEnumeratePhysicalDevices", ptr, instance):
        gpu = ptr(gpu)
        displays = vk.listed("vkGetPhysicalDeviceDisplayPropertiesKHR", DisplayProps, gpu)
        if displays:
            if index >= len(displays):
                raise VulkanError(f"there are {len(displays)} displays; numbered from 0")
            d = displays[index]
            name = (d.displayName or b"").decode(errors="replace") or f"display {index}"
            return Display(vk, instance, gpu, d.display, name)
    raise VulkanError("no display found: is one connected, and vproc (or anything else) not using it?")


def time_refreshes(display: Display, mode: int, width: int, height: int, seconds: float) -> list[float]:
    """Shows black in `mode` and returns when each new image became free: about once per refresh."""
    vk, gpu = display.vk, display.gpu
    planes = vk.listed("vkGetPhysicalDeviceDisplayPlanePropertiesKHR", PlaneProps, gpu)
    plane = next((i for i in range(len(planes)) if display.handle in [
        int(h) for h in vk.listed("vkGetDisplayPlaneSupportedDisplaysKHR", Handle, gpu, u32(i))]), None)
    if plane is None:
        raise VulkanError("no display plane can show on this display")
    surface = Handle()
    info = DisplaySurfaceInfo(ST_DISPLAY_SURFACE, None, 0, Handle(mode), plane, planes[plane].currentStackIndex,
                              1, 1.0, 1, Extent(width, height))  # identity transform, opaque
    vk("vkCreateDisplayPlaneSurfaceKHR", display.instance, C.byref(info), None, C.byref(surface))

    families = vk.listed("vkGetPhysicalDeviceQueueFamilyProperties", QueueFamily, gpu, returns_result=False)
    family = None
    for i, f in enumerate(families):
        supported = u32()
        vk("vkGetPhysicalDeviceSurfaceSupportKHR", gpu, u32(i), surface, C.byref(supported))
        if supported.value and f.queueFlags & 1:  # graphics, which can clear an image
            family = i
            break
    if family is None:
        raise VulkanError("no queue can present to this display")
    priority = f32(1.0)
    queue_info = QueueInfo(ST_QUEUE, None, 0, family, 1, C.pointer(priority))
    count, exts = names(b"VK_KHR_swapchain")
    device = ptr()
    vk("vkCreateDevice", gpu, C.byref(DeviceInfo(ST_DEVICE, None, 0, 1, C.pointer(queue_info), 0, None, count, exts,
                                                 None)), None, C.byref(device))
    queue = ptr()
    vk.lib.vkGetDeviceQueue(device, u32(family), u32(0), C.byref(queue))

    caps = SurfaceCaps()
    vk("vkGetPhysicalDeviceSurfaceCapabilitiesKHR", gpu, surface, C.byref(caps))
    formats = vk.listed("vkGetPhysicalDeviceSurfaceFormatsKHR", SurfaceFormat, gpu, surface)
    images_wanted = max(caps.minImageCount, 2)
    if caps.maxImageCount:
        images_wanted = min(images_wanted, caps.maxImageCount)
    clear = bool(caps.supportedUsageFlags & 0x2)  # transfer destination: can be cleared to black
    swap_info = SwapchainInfo(ST_SWAPCHAIN, None, 0, surface, images_wanted, formats[0].format, formats[0].colorSpace,
                              Extent(width, height), 1, 0x2 if clear else 0x10, 0, 0, None, 1, 1, 2, 1, 0)  # FIFO
    swapchain = Handle()
    vk("vkCreateSwapchainKHR", device, C.byref(swap_info), None, C.byref(swapchain))
    images = vk.listed("vkGetSwapchainImagesKHR", Handle, device, swapchain)

    # One command buffer per image, recorded once: clear to black (where allowed), then ready to show.
    pool = Handle()
    vk("vkCreateCommandPool", device, C.byref(PoolInfo(ST_POOL, None, 0, family)), None, C.byref(pool))
    buffers = (ptr * len(images))()
    vk("vkAllocateCommandBuffers", device, C.byref(AllocInfo(ST_ALLOC, None, pool, 0, len(images))), buffers)
    colour = Range(1, 0, 1, 0, 1)
    black = Clear()
    for image, buffer in zip(images, buffers, strict=True):
        vk("vkBeginCommandBuffer", ptr(buffer), C.byref(BeginInfo(ST_BEGIN, None, 0, None)))
        if clear:
            to_clear = Barrier(ST_BARRIER, None, 0, 0x1000, 0, 7, ~0 & 0xFFFFFFFF, ~0 & 0xFFFFFFFF, image, colour)
            vk.lib.vkCmdPipelineBarrier(ptr(buffer), u32(0x1), u32(0x1000), u32(0), u32(0), None, u32(0), None,
                                        u32(1), C.byref(to_clear))
            vk.lib.vkCmdClearColorImage(ptr(buffer), Handle(image), u32(7), C.byref(black), u32(1), C.byref(colour))
            to_show = Barrier(ST_BARRIER, None, 0x1000, 0, 7, 1000001002, ~0 & 0xFFFFFFFF, ~0 & 0xFFFFFFFF, image,
                              colour)
            vk.lib.vkCmdPipelineBarrier(ptr(buffer), u32(0x1000), u32(0x2000), u32(0), u32(0), None, u32(0), None,
                                        u32(1), C.byref(to_show))
        else:
            to_show = Barrier(ST_BARRIER, None, 0, 0, 0, 1000001002, ~0 & 0xFFFFFFFF, ~0 & 0xFFFFFFFF, image, colour)
            vk.lib.vkCmdPipelineBarrier(ptr(buffer), u32(0x1), u32(0x2000), u32(0), u32(0), None, u32(0), None,
                                        u32(1), C.byref(to_show))
        vk("vkEndCommandBuffer", ptr(buffer))

    def made(kind: str, info) -> Handle:
        h = Handle()
        vk(f"vkCreate{kind}", device, C.byref(info), None, C.byref(h))
        return h

    acquired, done = made("Semaphore", SimpleInfo(ST_SEMAPHORE, None, 0)), made("Fence", SimpleInfo(ST_FENCE, None, 0))
    free = made("Fence", SimpleInfo(ST_FENCE, None, 0))
    ready = [made("Semaphore", SimpleInfo(ST_SEMAPHORE, None, 0)) for _ in images]
    stage = u32(0x1000 if clear else 0x1)
    times: list[float] = []
    end = time.monotonic() + seconds
    try:
        while time.monotonic() < end:
            index = u32()
            vk("vkAcquireNextImageKHR", device, swapchain, u64(10**9), acquired, free, C.byref(index),
               ok=(SUCCESS, SUBOPTIMAL))
            vk("vkWaitForFences", device, u32(1), C.byref(free), u32(1), u64(10**9))
            times.append(time.monotonic())  # the image is free: a refresh has just gone by
            vk("vkResetFences", device, u32(1), C.byref(free))
            buffer = ptr(buffers[index.value])
            submit = SubmitInfo(ST_SUBMIT, None, 1, C.pointer(acquired), C.pointer(stage), 1, C.pointer(buffer),
                                1, C.pointer(ready[index.value]))
            vk("vkQueueSubmit", queue, u32(1), C.byref(submit), done)
            vk("vkWaitForFences", device, u32(1), C.byref(done), u32(1), u64(10**9))
            vk("vkResetFences", device, u32(1), C.byref(done))
            present = PresentInfo(ST_PRESENT, None, 1, C.pointer(ready[index.value]), 1, C.pointer(swapchain),
                                  C.pointer(index), None)
            vk("vkQueuePresentKHR", queue, C.byref(present), ok=(SUCCESS, SUBOPTIMAL))
    finally:
        vk.lib.vkDeviceWaitIdle(device)
    return times[len(times) // 20:]  # the first moments, while the display locks on, are left out


# ------------------------------------------------------------------ the command


def rate(mhz: int) -> str:
    return f"{mhz / 1000:.3f} Hz ({mhz} mHz)"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m vproc.displayprobe",
                                     description=__doc__.split("\n\n")[0])
    parser.add_argument("mode", nargs="?", default="3840x2160@23.976", help="e.g. 3840x2160@23.976 (the default)")
    parser.add_argument("--display", type=int, default=0, help="which display, as VPROC_VULKAN_DISPLAY numbers them")
    parser.add_argument("--create", action="store_true", help="ask the driver for the mode even if it's listed")
    parser.add_argument("--seconds", type=float, default=120, help="how long to time the display (default 120)")
    parser.add_argument("--list", action="store_true", help="only list the display's modes")
    args = parser.parse_args(argv)
    try:
        width, height, mhz = parse_mode(args.mode)
    except ValueError as exc:
        parser.error(str(exc))

    try:
        display = open_display(args.display)
        modes = display.modes()
        print(f"{display.name}: {len(modes)} modes")
        for n, (_, w, h, r) in enumerate(modes):
            print(f"  {n:3}  {w}x{h} @ {rate(r)}")
        if args.list:
            return 0

        listed = next((m for m in modes if m[1:] == (width, height, mhz)), None)
        if listed and not args.create:
            mode = listed[0]
            print(f"\nThe display lists {width}x{height} @ {rate(mhz)}: timing that.")
        else:
            print(f"\nAsking the driver to make {width}x{height} @ {rate(mhz)} ... ", end="", flush=True)
            try:
                mode = display.create_mode(width, height, mhz)
            except VulkanError as exc:
                print(f"refused ({exc}).")
                print("A mode made to order isn't possible with this driver: vproc can only use the listed modes.")
                return 1
            print("made.")
            again = [m for m in display.modes() if m[1:3] == (width, height)]
            print("  The display's modes at that size now: " + ", ".join(rate(m[3]) for m in again))

        print(f"Showing black and timing the display for {args.seconds:.0f} s ...", flush=True)
        times = time_refreshes(display, mode, width, height, args.seconds)
    except VulkanError as exc:
        print(f"\n{exc}", file=sys.stderr)
        return 1

    try:
        result = fit_refresh(times, mhz / 1000)
    except ValueError as exc:
        print(f"Couldn't time the display: {exc}.", file=sys.stderr)
        return 1
    print(f"\nThe display refreshes at {result.hz:.6f} Hz: {result.ppm:+.1f} ppm from {mhz / 1000:.3f} Hz")
    print(f"  ({result.refreshes} refreshes; {result.missed} not seen by the probe; "
          f"timing scatter {result.jitter_ms:.2f} ms)")
    print("Compare it with the source's real rate under Status › Source clock: their difference sets how often")
    print("a frame repeats (display faster) or is skipped (source faster).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
