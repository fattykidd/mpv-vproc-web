#!/usr/bin/env python3
"""Plays the calibration software's part, to check vproc's pattern generator without a meter.

Run it on any computer on your network, then connect vproc's pattern generator (Tools) to that
computer's address. It waits for vproc, then shows a short run of patches: a greyscale in 10 %
windows, the primaries and secondaries, and a full white field, each held for a few seconds.

    python3 scripts/pattern-test.py            # 10-bit patches, 3 seconds each
    python3 scripts/pattern-test.py --hold 1 --bits 8

Only Python's standard library is needed.
"""

import argparse
import socket

PORT = 20002


def patch(rgb: tuple[float, float, float], bits: int, window: float) -> bytes:
    """One patch as calibration software sends it: a length, then the XML. rgb is 0-1; window is
    the share of the screen's width and height, centred."""
    top = (1 << bits) - 1
    r, g, b = (round(c * top) for c in rgb)
    edge = (1 - window) / 2
    xml = (f'<?xml version="1.0" encoding="utf-8"?><calibration>'
           f'<color red="{r}" green="{g}" blue="{b}" bits="{bits}"/>'
           f'<background red="0" green="0" blue="0" bits="{bits}"/>'
           f'<geometry x="{edge:.4f}" y="{edge:.4f}" cx="{window:.4f}" cy="{window:.4f}"/>'
           f"</calibration>").encode()
    return len(xml).to_bytes(4, "big") + xml


def run() -> list[tuple[str, tuple[float, float, float], float]]:
    steps = [(f"{level} % grey", (level / 100,) * 3, 0.1) for level in range(0, 101, 10)]
    steps += [(name, rgb, 0.1) for name, rgb in (
        ("red", (1, 0, 0)), ("green", (0, 1, 0)), ("blue", (0, 0, 1)),
        ("cyan", (0, 1, 1)), ("magenta", (1, 0, 1)), ("yellow", (1, 1, 0)))]
    steps.append(("white, full field", (1, 1, 1), 1.0))
    return steps


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--hold", type=float, default=3.0, help="seconds each patch stays up")
    parser.add_argument("--bits", type=int, choices=(8, 10), default=10)
    args = parser.parse_args()

    with socket.create_server(("", args.port)) as server:
        print(f"Waiting for vproc on port {args.port}: connect its pattern generator to this computer.")
        connection, (address, _) = server.accept()
        with connection:
            print(f"vproc connected from {address}.")
            steps = run()
            for number, (name, rgb, window) in enumerate(steps, 1):
                connection.sendall(patch(rgb, args.bits, window))
                print(f"  {number:2}/{len(steps)}  {name}")
                # Real software waits for its meter here; this waits for nothing but the clock.
                connection.settimeout(args.hold)
                try:
                    if connection.recv(1) == b"":
                        print("vproc let go.")
                        return
                except TimeoutError:
                    pass
            print("Done. Disconnecting: vproc goes back to the source.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
