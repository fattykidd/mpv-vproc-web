"""The display probe's timing: the display's real rate from when each image became free."""

import random

import pytest

from vproc.displayprobe import fit_refresh, parse_mode


def refreshes(hz: float, seconds: float, scatter: float, miss_every: int = 0, seed: int = 1) -> list[float]:
    rng = random.Random(seed)
    times, n = [], 0
    while n / hz < seconds:
        if not (miss_every and n and n % miss_every == 0):
            # Seen a little after each refresh, never before it, sometimes later still.
            times.append(1000.0 + n / hz + abs(rng.gauss(0, scatter)) + (0.004 if rng.random() < 0.02 else 0))
        n += 1
    return times


def test_the_display_rate_is_found_to_a_few_ppm():
    hz = 24000 / 1001 * (1 + 12e-6)  # 12 ppm fast
    result = fit_refresh(refreshes(hz, 120, 0.0005), 23.976)
    assert result.hz == pytest.approx(hz, rel=2e-6)
    assert result.ppm == pytest.approx((hz / 23.976 - 1) * 1e6, abs=2)
    assert result.missed == 0 and result.jitter_ms < 2


def test_refreshes_the_probe_missed_are_counted_not_mistaken_for_a_slower_display():
    hz = 24.0
    result = fit_refresh(refreshes(hz, 60, 0.0003, miss_every=97), 24.0)
    assert result.hz == pytest.approx(hz, rel=2e-6)
    assert result.missed == pytest.approx(60 * 24 / 97, abs=2)


def test_modes_are_read_in_millihertz():
    assert parse_mode("3840x2160@23.976") == (3840, 2160, 23976)
    assert parse_mode("1920x1080@60") == (1920, 1080, 60000)
    with pytest.raises(ValueError):
        parse_mode("4k")
    with pytest.raises(ValueError):
        fit_refresh([1.0, 2.0], 24)


def test_a_list_call_that_returns_nothing_is_not_mistaken_for_a_failure():
    import ctypes

    from vproc.displayprobe import QueueFamily, Vulkan

    def families(gpu, count, items):  # like vkGetPhysicalDeviceQueueFamilyProperties: no result
        count._obj.value = 2
        if items is not None:
            ctypes.cast(items, ctypes.POINTER(QueueFamily))[1].queueFlags = 1

    vk = Vulkan.__new__(Vulkan)
    vk.lib = type("Lib", (), {"vkGetPhysicalDeviceQueueFamilyProperties": staticmethod(families)})()
    listed = vk.listed("vkGetPhysicalDeviceQueueFamilyProperties", QueueFamily, None, returns_result=False)
    assert [f.queueFlags for f in listed] == [0, 1]
