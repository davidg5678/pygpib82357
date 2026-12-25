# pygpib82357

A pure-Python, userspace driver for the **Agilent/Keysight 82357A** (and
82357B) USB-GPIB adapter. It runs on **macOS** (including Apple Silicon), where
I found no vendor driver for it. No VISA, no kernel extension: just `pyusb` +
`libusb`.

```python
from pygpib82357 import Agilent82357A

with Agilent82357A() as bus:
    dmm = bus.instrument(22)              # GPIB primary address
    print(dmm.query("*IDN?"))             # HEWLETT-PACKARD,34401A,0,11-5-2
    dmm.write("CONF:CURR:DC AUTO")
    print(float(dmm.query("READ?")))
```

## Status

| | |
|---|---|
| Tested | One 82357A, possibly a clone (`0957:0007` → `0957:0107`), macOS 26 on an M1 MacBook Pro, Python 3.14, HP 34401A |
| Untested | 82357B (code path is there: FX2 firmware, endpoints and product IDs from linux-gpib), Linux, Windows; on the 82357A, `--scan` and the automatic USB reset |
| Speed | 34401A `READ?` loop: ~18 readings/s at NPLC 1, ~34/s at NPLC 0.2 |

Reports for other adapters, clones and instruments are welcome.

Other projects that list 82357A/B support on macOS:
[macosx_gpib_lib](https://sourceforge.net/projects/macosx-gpib-lib/)
(Objective-C library) and
[ugpibd](https://www.eevblog.com/forum/projects/ugpibd-a-simple-way-to-use-gpib-devices-from-linux-and-macos/).

## Install

```bash
brew install libusb
pip install git+https://github.com/davidg5678/pygpib82357
```

For the logger example also `pip install matplotlib` (or `pip install "pygpib82357[examples] @ git+https://github.com/davidg5678/pygpib82357"`).

Plug in the adapter and check it:

```bash
python -m pygpib82357 22        # *IDN? on address 22
python -m pygpib82357 --scan    # try addresses 1-30
```

The first call after plugging the adapter in uploads its firmware and takes
about 5 s while the adapter re-enumerates; its LEDs turn on when it is ready.

## API

`Agilent82357A(board_pad=0, timeout=3.0, verbose=True)` finds the adapter,
uploads firmware if needed, and becomes GPIB system controller (IFC + REN).
Use it as a context manager or call `close()`.

| Bus method | |
|---|---|
| `instrument(pad)` | returns an `Instrument` for that address |
| `write(pad, data)` / `read(pad)` | raw bytes to/from one device (EOI-terminated) |
| `clear(pad)` | Selected Device Clear |
| `local(pad)` | Go To Local (front panel back to the user) |
| `interface_clear()`, `remote_enable(on)` | bus management |
| `timeout` | seconds, per transfer |

`Instrument` mimics the parts of a PyVISA message-based resource that most
scripts use: `write(str)`, `read()`, `query(str)`, `clear()`, `close()`,
`timeout` (milliseconds), `write_termination` / `read_termination`
(default `"\n"`), plus `local()`. Scripts written for PyVISA usually only need
the `open_resource` line changed. Errors raise `pygpib82357.GPIBError`.

## Example: live current logger for a 34401A

[`examples/dmm_log.py`](examples/dmm_log.py) logs DC current to CSV and shows
a live plot (reading thread + matplotlib animation).

```bash
python examples/dmm_log.py --nplc 1 --window 120     # last 120 s on screen
python examples/dmm_log.py --range 1 --nplc 10       # fixed 1 A range, low noise
python examples/dmm_log.py --sim                     # no hardware
```

It can also run on PyVISA (`--backend ""` or `--backend @py`) with other adapters.

## Troubleshooting

- **`No Agilent 82357A/B found`**: check that the adapter is on
  USB: `system_profiler SPUSBHostDataType | grep 0x0957` (`SPUSBDataType` on
  older macOS).
- **`Adapter is in use`**: another program, or an `Agilent82357A()` that was
  never closed, holds the adapter. Close it first.
- **`libusb not found`**: install libusb (`brew install libusb`), or set
  `PYGPIB82357_LIBUSB=/path/to/libusb-1.0.dylib`.
- **`No device on the bus`**: no instrument handshook a bus command, so this
  is not an address problem. Check power and cable, and that the
  instrument's interface is set to GPIB/HP-IB, not RS-232. On a 34401A:
  Shift + `<` (Menu) → `E: I/O MENU` → `2: INTERFACE` → `HP-IB / 488`.
  Also `5: LANGUAGE` → `SCPI`.
- **`No listener at that address`**: an instrument is on the bus but not at
  that address. Try `--scan`.
- **Read timed out**: the instrument had nothing to say. Send a query first,
  or check the instrument's error queue (`SYST:ERR?`).
- A crashed or killed session can leave the adapter's firmware mid-transfer,
  or hung. The next `Agilent82357A()` aborts, flushes and skips stale replies.
  If the adapter doesn't answer at all, it resets the adapter's USB port and
  tries again. Only if that also fails do you need to unplug and replug.

## How it works

1. **Firmware.** The adapter has no firmware of its own. Like `fxload`, the
   driver holds the EZ-USB CPU in reset (`CPUCS`), writes the Intel-HEX image
   into RAM with vendor request `0xA0`, and releases it. The adapter
   disconnects and comes back with a new product ID. The firmware files are
   bundled (see [firmware/README.md](src/pygpib82357/firmware/README.md)).
2. **Protocol.** The firmware drives a TI TMS9914 GPIB controller. Commands go
   over a bulk OUT pipe: register writes and reads, plus GPIB write and read
   with flags for ATN/EOI/EOS. Write completion arrives on an interrupt IN
   pipe. Aborts and status go over vendor control requests. The driver
   addresses devices itself (UNL, UNT, talk and listen addresses) with ATN
   asserted, then goes to standby to move data, exactly as linux-gpib does.

## Limitations

The adapter is always system controller and controller-in-charge. Not
implemented: serial poll and SRQ handling, parallel poll, secondary
addresses, EOS-terminated reads (EOI only by default), device mode. One
`Agilent82357A` per process; not thread-safe.

## Credits and license

The protocol, register maps and init sequence are ported from the Linux kernel
GPIB driver (`drivers/gpib/agilent_82357a`, `drivers/gpib/include/tms9914.h`,
linux-gpib), Copyright (C) 2002, 2004 Frank Mori Hess, licensed GPL-2.0. This
project is therefore licensed under the **GNU General Public License v2.0
only**; see [LICENSE](LICENSE).

The bundled adapter firmware is Agilent's and is redistributed unchanged from
[linux_gpib_firmware](https://github.com/fmhess/linux_gpib_firmware). It is not
covered by the GPL.

Not affiliated with Agilent or Keysight. "Agilent" and "Keysight" are
trademarks of their owners.
