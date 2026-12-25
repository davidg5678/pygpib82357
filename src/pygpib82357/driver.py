# SPDX-License-Identifier: GPL-2.0-only
#
# pygpib82357 - userspace driver for Agilent 82357A/B USB-GPIB adapters
# Copyright (C) 2026 davidg5678
#
# Protocol and register definitions are ported from the Linux kernel driver
# drivers/gpib/agilent_82357a and drivers/gpib/include/tms9914.h
# (linux-gpib), Copyright (C) 2002, 2004 Frank Mori Hess, GPL-2.0.
"""Userspace driver for the Agilent 82357A (and 82357B) USB-GPIB adapter.

This module does in Python, via pyusb + libusb, what Linux does with fxload +
the linux-gpib kernel driver, so the adapter works on macOS without VISA:

  1. Upload firmware into the adapter's EZ-USB chip (needed after every
     plug-in; the 82357A enumerates as 0957:0007 before, 0957:0107 after).
  2. Speak the adapter's bulk protocol to act as GPIB system controller.

    from pygpib82357 import Agilent82357A
    with Agilent82357A() as bus:
        dmm = bus.instrument(22)
        print(dmm.query("*IDN?"))

Firmware files (firmware/) come from github.com/fmhess/linux_gpib_firmware.
"""
import errno, functools, os, sys, time

import usb.core, usb.util
import usb.backend.libusb1

VID = 0x0957
# product id before firmware: (hex file, CPUCS register address)
PREINIT = {0x0007: ("82357a_fw.hex", 0x7F92),           # 82357A: original EZ-USB
           0x0518: ("measat_releaseX1.8.hex", 0xE600)}  # 82357B: EZ-USB FX2
# product id after firmware: (bulk out, interrupt in) endpoints
READY = {0x0107: (0x04, 0x86), 0x0718: (0x06, 0x88)}
BULK_IN = 0x82
FW_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "firmware")

# bulk pipe commands
CMD_WRITE, CMD_READ, CMD_WR_REGS, CMD_RD_REGS = 0x1, 0x3, 0x4, 0x5
ARF_END_ON_EOI, ARF_NO_ADDRESS, ARF_END_ON_EOS_CHAR = 0x1, 0x2, 0x4
ATRF_EOI, ATRF_EOS = 0x1, 0x8
AWF_SEND_EOI, AWF_NO_FAST_TALKER_FIRST_BYTE, AWF_NO_FAST_TALKER = 0x1, 0x2, 0x4
AWF_NO_ADDRESS, AWF_ATN = 0x8, 0x10
AIF_SRQ, AIF_WRITE_COMPLETE, AIF_READ_COMPLETE = 0x1, 0x2, 0x4
CONTROL_REQUEST, XFER_ABORT, XFER_STATUS, XA_FLUSH = 0x4, 0xA0, 0xB0, 0x1
UGP_ERR_FLUSHING = 6

# firmware registers
HW_CONTROL, LED_CONTROL, RESET_TO_POWERUP, PROTOCOL_CONTROL, FAST_TALKER_T1 = 0xA, 0xB, 0xC, 0xD, 0xE
NOT_TI_RESET, SYSTEM_CONTROLLER, NOT_PARALLEL_POLL = 0x1, 0x2, 0x4
FIRMWARE_LED_CONTROL, FAIL_LED_ON = 0x1, 0x20
RESET_SPACEBALL, WRITE_COMPLETE_INTERRUPT_EN = 0x1, 0x1

# TMS9914 registers (write side / read side) and aux commands
IMR0, IMR1, AUXCR, ADR, SPMR, PPR = 0, 1, 3, 4, 5, 6
ADSR, BSR = 2, 3
HR_BOIE, HR_BIIE, HR_SRQIE = 0x10, 0x20, 0x02
HR_TA, HR_LA, HR_ATN = 0x02, 0x04, 0x20
BSR_NRFD, BSR_NDAC, BSR_ATN = 0x10, 0x20, 0x80
AUX_CS, AUX_CHIP_RESET, AUX_INVAL, AUX_HLDE, AUX_NBAF = 0x80, 0x0, 0x1, 0x4, 0x5
AUX_LON, AUX_TON, AUX_GTS, AUX_TCA, AUX_RPP, AUX_SIC, AUX_SRE = 0x9, 0xA, 0xB, 0xC, 0xE, 0xF, 0x10
AUX_RQC, AUX_STDL, AUX_VSTDL, AUX_RSV2 = 0x11, 0x15, 0x17, 0x18

# GPIB multiline commands (sent with ATN)
GTL, SDC, UNL, UNT = 0x01, 0x04, 0x3F, 0x5F
LAD = lambda pad: 0x20 | pad
TAD = lambda pad: 0x40 | pad


class GPIBError(IOError):
    pass


def _usb_errors(method):
    """Raise USB failures (adapter unplugged, stalled, ...) as GPIBError."""
    @functools.wraps(method)
    def wrapper(*args, **kw):
        try:
            return method(*args, **kw)
        except usb.core.USBError as e:
            raise GPIBError(f"USB error talking to the adapter (unplugged?): {e}") from e
    return wrapper


def _not_ours(e):
    """Message if a USB error means we may not use the adapter, rather than that
    it is hung; else None. Resetting it then would disrupt whoever owns it."""
    code = getattr(e, "errno", None)
    if code == errno.EACCES and not sys.platform.startswith("darwin"):
        return "No permission to open the adapter (on Linux, add a udev rule for USB vendor 0957)"
    if code in (errno.EACCES, errno.EBUSY):     # macOS reports a claimed interface as EACCES
        return "Adapter is in use by another program or another Agilent82357A() that was not closed"
    return None


def _backend():
    """libusb backend; Homebrew's libusb is not on the default macOS search path.
    Override with PYGPIB82357_LIBUSB=/path/to/libusb-1.0.dylib."""
    for p in (os.environ.get("PYGPIB82357_LIBUSB", ""),
              "/opt/homebrew/lib/libusb-1.0.dylib", "/usr/local/lib/libusb-1.0.dylib"):
        if os.path.exists(p):
            return usb.backend.libusb1.get_backend(find_library=lambda _: p)
    return None   # let pyusb search


def _find(pids, backend):
    try:
        for d in usb.core.find(find_all=True, idVendor=VID, backend=backend):
            if d.idProduct in pids:
                return d
    except usb.core.NoBackendError as e:
        raise GPIBError("libusb not found; install it (macOS: brew install libusb) "
                        "or set PYGPIB82357_LIBUSB") from e
    return None


def _parse_hex(path):
    """Intel HEX -> list of (address, bytes), contiguous records merged."""
    blocks = []
    for line in open(path):
        line = line.strip()
        if not line.startswith(":"):
            continue
        raw = bytes.fromhex(line[1:])
        n, addr, rtype, data = raw[0], (raw[1] << 8) | raw[2], raw[3], raw[4:4 + raw[0]]
        if sum(raw) & 0xFF:
            raise ValueError(f"bad checksum in {path}: {line}")
        if rtype == 1:
            break
        if rtype != 0:
            continue
        if blocks and blocks[-1][0] + len(blocks[-1][1]) == addr:
            blocks[-1][1].extend(data)
        else:
            blocks.append([addr, bytearray(data)])
    return blocks


def load_firmware(dev, verbose=True):
    """EZ-USB RAM upload (what fxload does): hold CPU in reset, write RAM with
    vendor request 0xA0, release reset. The device then re-enumerates."""
    hexfile, cpucs = PREINIT[dev.idProduct]
    blocks = _parse_hex(os.path.join(FW_DIR, hexfile))
    ram = lambda addr, data: dev.ctrl_transfer(0x40, 0xA0, addr, 0, data, timeout=1000)
    ram(cpucs, b"\x01")
    for addr, data in blocks:
        for i in range(0, len(data), 64):
            ram(addr + i, bytes(data[i:i + 64]))
    if verbose:
        print(f"82357: uploaded {hexfile} ({sum(len(d) for _, d in blocks)} bytes), starting CPU")
    try:
        ram(cpucs, b"\x00")
    except usb.core.USBError:
        pass   # device may drop off the bus immediately


class Agilent82357A:
    """GPIB system controller on an Agilent 82357A/B. Not thread-safe."""

    def __init__(self, board_pad=0, timeout=3.0, verbose=True):
        self.pad = board_pad
        self.timeout = timeout
        self.verbose = verbose
        self.eos = None          # read terminator byte, or None = EOI only
        self._be = _backend()
        self._attach()
        try:
            self._open()
        except (usb.core.USBError, GPIBError) as e:
            self._release()
            if _not_ours(e):
                raise GPIBError(_not_ours(e)) from e
            # Firmware hung, typically because a previous process was killed mid-transfer.
            # Endpoint 0 may not answer either, so abort can't reach it; a USB port reset can.
            if verbose:
                print(f"82357: adapter not responding ({e}); resetting its USB port")
            try:
                self.dev.reset()
            except usb.core.USBError:
                pass
            usb.util.dispose_resources(self.dev)
            time.sleep(1.0)
            self._attach()
            try:
                self._open()
            except (usb.core.USBError, GPIBError) as e2:
                self._release()
                raise GPIBError("Adapter not responding even after a USB reset; unplug and replug it") from e2

    def _release(self):
        try:
            usb.util.release_interface(self.dev, 0)
        except usb.core.USBError:
            pass
        usb.util.dispose_resources(self.dev)

    def _attach(self):
        """Find the adapter, uploading firmware first if it is in its pre-init state."""
        dev = _find(READY, self._be)
        for attempt in range(3):          # 82357B may need two uploads
            if dev is not None:
                break
            pre = _find(PREINIT, self._be)
            if pre is None:
                raise GPIBError("No Agilent 82357A/B found on USB (vendor 0x0957)")
            try:
                load_firmware(pre, self.verbose)
            except usb.core.USBError as e:
                raise GPIBError(_not_ours(e) or f"Firmware upload failed: {e}") from e
            time.sleep(1.0)                    # let the old device drop off the bus
            t0 = time.time()
            while dev is None and time.time() - t0 < 8:
                time.sleep(0.25)
                dev = _find(READY, self._be)
        if dev is None:
            raise GPIBError("Firmware loaded but adapter did not come back as 0957:0107/0718")
        time.sleep(0.3)
        self.dev = dev
        self.ep_out, self.ep_int = READY[dev.idProduct]

    def _open(self):
        try:
            self.dev.set_configuration()
        except usb.core.USBError:
            pass
        usb.util.claim_interface(self.dev, 0)
        self._recover()
        self._init()
        self.request_system_control()
        self.interface_clear()
        self.remote_enable(True)

    # ---- low level -------------------------------------------------------
    def _drain(self):
        for ep in (BULK_IN, self.ep_int):
            try:
                while self.dev.read(ep, 64, timeout=20):
                    pass
            except usb.core.USBError:
                pass

    def _bulk_out(self, data, timeout_ms=1000):
        n = self.dev.write(self.ep_out, bytes(data), timeout=timeout_ms)
        if n != len(data):
            raise GPIBError(f"short bulk write {n}/{len(data)}")

    def _bulk_in(self, size, timeout_ms=1000):
        return bytes(self.dev.read(BULK_IN, size, timeout=timeout_ms))

    def _reply(self, cmd, timeout_ms):
        """Next register-command reply for `cmd`. Skips empty packets and stale
        replies left over from an earlier command (e.g. one that timed out)."""
        deadline = time.time() + timeout_ms / 1000
        while True:
            left = int((deadline - time.time()) * 1000)
            if left <= 0:
                raise GPIBError(f"no reply from adapter to command 0x{cmd:02x}")
            try:
                r = self._bulk_in(0x20, left)
            except usb.core.USBTimeoutError:
                continue
            if len(r) >= 2 and r[0] == (~cmd & 0xFF):
                return r

    @_usb_errors
    def write_regs(self, pairs):
        out = bytearray([CMD_WR_REGS, len(pairs)])
        for a, v in pairs:
            out += bytes([a, v & 0xFF])
        self._bulk_out(out)
        r = self._reply(CMD_WR_REGS, 1000)
        if r[1]:
            raise GPIBError(f"WR_REGS failed: {r.hex()}")

    @_usb_errors
    def read_regs(self, addrs):
        self._bulk_out(bytes([CMD_RD_REGS, len(addrs)]) + bytes(addrs))
        r = self._reply(CMD_RD_REGS, 10000)
        if r[1] or len(r) < 2 + len(addrs):
            raise GPIBError(f"RD_REGS failed: {r.hex()}")
        return list(r[2:2 + len(addrs)])

    def _abort(self, flush):
        r = self.dev.ctrl_transfer(0xC0, CONTROL_REQUEST, XFER_ABORT, XA_FLUSH if flush else 0, 2, timeout=100)
        if r[0] != (~XFER_ABORT & 0xFF) or (r[1] and not (flush and r[1] == UGP_ERR_FLUSHING)):
            raise GPIBError(f"abort failed: {bytes(r).hex()}")

    def _recover(self):
        """Unstick the firmware after a failed/timed-out transfer (or a previous
        crashed session): abort+flush, abort, clear endpoint halts, drain."""
        for flush in (True, False):
            try:
                self._abort(flush)
            except (usb.core.USBError, GPIBError):
                pass
        for ep in (self.ep_out, BULK_IN, self.ep_int):
            try:
                self.dev.clear_halt(ep)
            except usb.core.USBError:
                pass
        self._drain()

    def _init(self):
        self.write_regs([(LED_CONTROL, FAIL_LED_ON), (RESET_TO_POWERUP, RESET_SPACEBALL)])
        time.sleep(0.002)
        # A previous close() leaves the TMS9914 held in reset (NOT_TI_RESET=0); release
        # it first or the register writes below are silently ignored.
        hw = self.read_regs([HW_CONTROL])[0]
        self.write_regs([(HW_CONTROL, (hw & ~SYSTEM_CONTROLLER) | NOT_TI_RESET | NOT_PARALLEL_POLL)])
        t1 = max(0x11, min(0x72, round(800 / 21)))    # 800 ns T1 delay
        self.write_regs([
            (AUXCR, AUX_NBAF), (AUXCR, AUX_HLDE), (AUXCR, AUX_TON), (AUXCR, AUX_LON),
            (AUXCR, AUX_RSV2), (AUXCR, AUX_INVAL), (AUXCR, AUX_RPP), (AUXCR, AUX_STDL),
            (AUXCR, AUX_VSTDL), (FAST_TALKER_T1, t1), (ADR, self.pad & 0x1F), (PPR, 0),
            (SPMR, 0), (PROTOCOL_CONTROL, WRITE_COMPLETE_INTERRUPT_EN),
            (IMR0, HR_BOIE | HR_BIIE), (IMR1, HR_SRQIE),
            (AUXCR, AUX_CHIP_RESET), (LED_CONTROL, FIRMWARE_LED_CONTROL)])
        hw = self.read_regs([HW_CONTROL])[0]
        self.hw_control = (hw & ~0x7) | NOT_TI_RESET | NOT_PARALLEL_POLL

    def request_system_control(self):
        self.hw_control |= SYSTEM_CONTROLLER
        self.write_regs([(AUXCR, AUX_RQC), (HW_CONTROL, self.hw_control)])

    def interface_clear(self):
        """Pulse IFC (>100 us): become controller-in-charge, reset all devices' interfaces."""
        self.write_regs([(AUXCR, AUX_SIC | AUX_CS)])
        time.sleep(0.001)
        self.write_regs([(AUXCR, AUX_SIC)])

    def remote_enable(self, on):
        self.write_regs([(AUXCR, AUX_SRE | (AUX_CS if on else 0))])

    def take_control(self):
        self.write_regs([(AUXCR, AUX_TCA)])

    def go_to_standby(self):
        self.write_regs([(AUXCR, AUX_GTS)])

    def _raw_write(self, data, atn=False, eoi=True):
        flags = AWF_NO_ADDRESS | AWF_NO_FAST_TALKER_FIRST_BYTE
        if atn:
            flags |= AWF_ATN | AWF_NO_FAST_TALKER
        if eoi:
            flags |= AWF_SEND_EOI
        n = len(data)
        self._bulk_out(bytes([CMD_WRITE, 0, 0, flags]) + n.to_bytes(4, "little") + bytes(data),
                       int(self.timeout * 1000))
        deadline = time.time() + self.timeout
        while time.time() < deadline:                  # wait for write-complete interrupt
            try:
                r = self.dev.read(self.ep_int, 8, timeout=max(1, int((deadline - time.time()) * 1000)))
            except usb.core.USBTimeoutError:
                break
            if r and r[0] & AIF_WRITE_COMPLETE:
                st = bytes(self.dev.ctrl_transfer(0xC0, CONTROL_REQUEST, XFER_STATUS, 0, 8, timeout=100))
                return int.from_bytes(st[2:6], "little")
        self._recover()
        bsr, adsr = self.read_regs([BSR, ADSR])
        self.take_control()
        if not (bsr & (BSR_NDAC | BSR_NRFD)):
            if atn:
                raise GPIBError("No device on the bus (instrument off, cable, or interface set to RS-232?)")
            raise GPIBError("No listener at that address (wrong GPIB address?)")
        raise GPIBError(f"GPIB write timed out (BSR 0x{bsr:02x} ADSR 0x{adsr:02x})")

    def _raw_read(self, length=4096):
        flags = ARF_NO_ADDRESS | ARF_END_ON_EOI
        if self.eos is not None:
            flags |= ARF_END_ON_EOS_CHAR
        self._bulk_out(bytes([CMD_READ, 0, 0, flags]) + length.to_bytes(4, "little")
                       + bytes([self.eos or 0]))
        buf, end = bytearray(), False
        try:
            buf += self._bulk_in(length + 1, int(self.timeout * 1000))
        except usb.core.USBTimeoutError:
            self._recover()
            self.take_control()
            raise GPIBError("GPIB read timed out (nothing to read? query not sent?)")
        if buf:
            end = bool(buf[-1] & (ATRF_EOI | ATRF_EOS))
            buf = buf[:-1]
        self.take_control()
        return bytes(buf), end

    @_usb_errors
    def command(self, cmd_bytes):
        """Send bus commands with ATN asserted."""
        self.take_control()
        return self._raw_write(cmd_bytes, atn=True, eoi=False)

    # ---- device level ----------------------------------------------------
    @_usb_errors
    def write(self, pad, data, eoi=True):
        if isinstance(data, str):
            data = data.encode("ascii")
        self.command([UNL, UNT, TAD(self.pad), LAD(pad)])
        self.go_to_standby()
        return self._raw_write(data, eoi=eoi)

    @_usb_errors
    def read(self, pad, max_bytes=65536, chunk=4096):
        self.command([UNL, UNT, TAD(pad), LAD(self.pad)])
        self.go_to_standby()
        out = bytearray()
        while len(out) < max_bytes:
            data, end = self._raw_read(min(chunk, max_bytes - len(out)))
            out += data
            if end:
                break
            self.command([UNL, UNT, TAD(pad), LAD(self.pad)])
            self.go_to_standby()
        return bytes(out)

    def clear(self, pad):
        """Selected Device Clear: aborts the instrument's pending I/O."""
        self.command([UNL, LAD(pad), SDC, UNL])

    def local(self, pad):
        """Go To Local: return the instrument to front-panel control."""
        self.command([UNL, LAD(pad), GTL, UNL])

    def instrument(self, pad, **kw):
        return Instrument(self, pad, **kw)

    def close(self):
        try:
            self.remote_enable(False)
            self.hw_control &= ~NOT_TI_RESET
            self.write_regs([(AUXCR, AUX_CS | AUX_CHIP_RESET), (HW_CONTROL, self.hw_control),
                             (PROTOCOL_CONTROL, 0), (IMR0, 0), (IMR1, 0), (LED_CONTROL, 0)])
        except Exception:
            pass
        self._release()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class Instrument:
    """Minimal PyVISA-like message-based resource on one GPIB address."""

    def __init__(self, bus, pad, write_termination="\n", read_termination="\n"):
        self.bus, self.pad = bus, pad
        self.write_termination, self.read_termination = write_termination, read_termination

    @property
    def timeout(self):           # ms, like PyVISA
        return self.bus.timeout * 1000

    @timeout.setter
    def timeout(self, ms):
        self.bus.timeout = ms / 1000

    def write(self, s):
        self.bus.write(self.pad, s + self.write_termination)

    def read(self):
        s = self.bus.read(self.pad).decode("ascii", "replace")
        return s[:-len(self.read_termination)] if self.read_termination and s.endswith(self.read_termination) else s

    def query(self, s):
        self.write(s)
        return self.read()

    def clear(self):
        self.bus.clear(self.pad)

    def local(self):
        self.bus.local(self.pad)

    def close(self):
        pass


