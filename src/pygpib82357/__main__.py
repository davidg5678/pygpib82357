# SPDX-License-Identifier: GPL-2.0-only
"""python -m pygpib82357 [address] [--scan]: load firmware and query *IDN?."""
import argparse

from .driver import Agilent82357A, GPIBError


def main():
    p = argparse.ArgumentParser(prog="python -m pygpib82357",
                                description="Load adapter firmware and query *IDN? on a GPIB address")
    p.add_argument("pad", type=int, nargs="?", default=22, help="GPIB primary address (default 22)")
    p.add_argument("--scan", action="store_true", help="try *IDN? on addresses 1-30")
    a = p.parse_args()
    try:
        bus = Agilent82357A()
    except GPIBError as e:
        raise SystemExit(f"error: {e}")
    with bus:
        bus.timeout = 1.0
        for pad in (range(1, 31) if a.scan else [a.pad]):
            try:
                print(f"{pad:2d}: {bus.instrument(pad).query('*IDN?')}")
            except GPIBError as e:
                if not a.scan:
                    print(f"{pad:2d}: {e}")


if __name__ == "__main__":
    main()
