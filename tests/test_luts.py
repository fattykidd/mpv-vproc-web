"""Uploaded 3D LUTs: checked before they're kept."""

import pytest

from vproc.luts import LutStore, check_cube, check_name
from vproc.settings import OPTIONS


def cube(size: int = 2, entries: int | None = None, header: str = "") -> bytes:
    rows = [f"{r / (size - 1):.4f} {g / (size - 1):.4f} {b / (size - 1):.4f}"
            for b in range(size) for g in range(size) for r in range(size)]
    rows = rows[:entries] if entries is not None else rows
    return (f'TITLE "test"\n# made for a test\n{header}LUT_3D_SIZE {size}\n' + "\n".join(rows) + "\n").encode()


def test_a_complete_3d_lut_is_accepted():
    assert check_cube(cube(2)) == 2
    assert check_cube(cube(17, header="DOMAIN_MIN 0 0 0\nDOMAIN_MAX 1 1 1\n")) == 17


@pytest.mark.parametrize(("data", "problem"), [
    (cube(3, entries=20), "needs 27"),
    (b"LUT_1D_SIZE 4\n0 0 0\n", "1D LUT"),
    (b"0 0 0\n1 1 1\n", "LUT_3D_SIZE is missing"),
    (b"LUT_3D_SIZE 2\n" + b"0 0\n" * 8, "three values"),
    (b"LUT_3D_SIZE 999\n", "between 2 and 256"),
])
def test_broken_luts_are_refused(data, problem):
    with pytest.raises(ValueError, match=problem):
        check_cube(data)


def test_names():
    check_name("Projector SDR (2026).cube")
    for bad in ("../evil.cube", "lut.txt", ".hidden.cube", "a/b.cube", ""):
        with pytest.raises(ValueError):
            check_name(bad)
    assert OPTIONS["target-lut"].validate("") == ""
    assert OPTIONS["target-lut"].validate("Projector SDR.cube") == "Projector SDR.cube"
    with pytest.raises(ValueError):
        OPTIONS["target-lut"].validate("../../etc/passwd")


def test_store(tmp_path):
    store = LutStore(tmp_path / "luts")
    assert store.names() == [] and store.path("a.cube") is None
    assert store.save("b.cube", cube(2)) == 2
    store.save("a.cube", cube(3))
    assert store.names() == ["a.cube", "b.cube"]
    assert store.path("a.cube") == tmp_path / "luts" / "a.cube"
    with pytest.raises(ValueError):
        store.save("c.cube", b"nonsense")
    assert store.names() == ["a.cube", "b.cube"]  # a refused upload leaves nothing behind
    store.delete("a.cube")
    with pytest.raises(KeyError):
        store.delete("a.cube")
