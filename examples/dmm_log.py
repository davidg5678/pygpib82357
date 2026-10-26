#!/usr/bin/env python3
"""Live-plot and log DC current from an Agilent/HP 34401A over GPIB.

Default transport is the 82357A Python driver (pygpib82357, no VISA needed);
--backend "" or "@py" uses PyVISA instead.

  python dmm_log.py                              # GPIB address 22, autorange
  python dmm_log.py -r GPIB0::22::INSTR --range 1 --nplc 1 --window 120
  python dmm_log.py --backend @py --list         # PyVISA resources
  python dmm_log.py --sim                        # no hardware, fake data

Wiring: DC current uses the I (3 A) and LO/COM terminals; check the
front/rear terminal switch. CSV is flushed every sample; Ctrl+C or closing
the plot window stops cleanly. If the adapter or meter drops out, it keeps
retrying and resumes logging (the gap shows in elapsed_s).
"""
import argparse, csv, datetime as dt, math, queue, random, threading, time

import matplotlib.pyplot as plt
from matplotlib.animation import FuncAnimation


def open_dmm(args):
    if args.backend == "82357":
        from pygpib82357 import Agilent82357A
        pad = int(args.resource.split("::")[1]) if "::" in args.resource else int(args.resource)
        inst = Agilent82357A().instrument(pad)
    else:
        import pyvisa
        rm = pyvisa.ResourceManager(args.backend) if args.backend else pyvisa.ResourceManager()
        if args.list:
            print(rm.list_resources()); raise SystemExit
        inst = rm.open_resource(args.resource)
        inst.read_termination = "\n"
        inst.write_termination = "\n"
    inst.timeout = 10_000                       # ms; a 100 NPLC reading takes ~2 s
    inst.clear()
    print("IDN:", inst.query("*IDN?").strip())
    inst.write("*RST; *CLS")
    rng = "AUTO" if args.range is None else f"{args.range}"
    inst.write(f"CONF:CURR:DC {rng}")           # also sets TRIG:SOUR IMM, 1 sample
    inst.write(f"CURR:DC:NPLC {args.nplc}")     # 0.02 0.2 1 10 100
    inst.write("ZERO:AUTO ON")
    err = inst.query("SYST:ERR?").strip()
    if not err.startswith("+0"):
        print("Instrument error:", err)
    return inst


def close_dmm(inst):
    try:
        if hasattr(inst, "bus"):                            # pygpib82357
            inst.local(); inst.bus.close()
        else:
            import pyvisa.constants as c
            inst.control_ren(c.RenLineOperation.address_gtl)   # back to front-panel control
            inst.close()
    except Exception:
        pass


def acquire(conn, args, q, stop):
    """Read until stopped. If the adapter or meter drops out (USB unplug, a
    transient when connecting the circuit), keep retrying instead of exiting."""
    t0 = time.perf_counter()
    while not stop.is_set():
        if args.sim:
            time.sleep(0.05)
            t = time.perf_counter() - t0
            amps = 0.120 + 0.05 * math.sin(t / 3) + random.gauss(0, 0.002)
        else:
            try:
                amps = float(conn["inst"].query("READ?"))   # 9.9E37 = overload
            except Exception as e:
                print(f"{dt.datetime.now():%H:%M:%S} read failed ({e}); reconnecting...")
                close_dmm(conn["inst"])
                while not stop.is_set():
                    try:
                        conn["inst"] = open_dmm(args)
                        print(f"{dt.datetime.now():%H:%M:%S} reconnected")
                        break
                    except Exception as e2:
                        print(f"  still down: {e2}")
                        stop.wait(2.0)
                continue
            t = time.perf_counter() - t0
        q.put((dt.datetime.now().isoformat(timespec="milliseconds"), t, amps))
        if args.interval:
            time.sleep(args.interval)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-r", "--resource", default="GPIB0::22::INSTR")
    p.add_argument("--backend", default="82357", help='"82357" = pygpib82357, "" = system VISA, "@py" = pyvisa-py')
    p.add_argument("--range", type=float, help="A: 0.01 0.1 1 3 (default autorange)")
    p.add_argument("--nplc", default="1")
    p.add_argument("--interval", type=float, default=0.0, help="extra delay between readings, s")
    p.add_argument("--window", type=float, default=0, help="plot last N s (0 = all)")
    p.add_argument("-o", "--out", default=f"current_{dt.datetime.now():%Y%m%d_%H%M%S}.csv")
    p.add_argument("--list", action="store_true")
    p.add_argument("--sim", action="store_true")
    args = p.parse_args()

    conn = {"inst": None if args.sim else open_dmm(args)}
    q, stop = queue.Queue(), threading.Event()
    th = threading.Thread(target=acquire, args=(conn, args, q, stop), daemon=True)

    f = open(args.out, "w", newline="")
    w = csv.writer(f); w.writerow(["timestamp", "elapsed_s", "current_A"])
    ts, ys = [], []

    fig, ax = plt.subplots(figsize=(10, 5))
    line, = ax.plot([], [], lw=1)
    ax.set_xlabel("Elapsed (s)"); ax.set_ylabel("Current (A)"); ax.grid(True, alpha=0.3)
    stats = ax.text(0.01, 0.98, "", transform=ax.transAxes, va="top", family="monospace")
    fig.canvas.manager.set_window_title(f"34401A → {args.out}")

    def update(_):
        n = 0
        while not q.empty():
            stamp, t, a = q.get_nowait()
            w.writerow([stamp, f"{t:.3f}", f"{a:.7e}"]); n += 1
            ts.append(t); ys.append(a)
        if n:
            f.flush()
        if not ts:
            return line, stats
        if args.window:
            i0 = next(i for i, t in enumerate(ts) if t >= ts[-1] - args.window)
            xv, yv = ts[i0:], ys[i0:]
        else:
            xv, yv = ts, ys
        line.set_data(xv, yv)
        ax.relim(); ax.autoscale_view()
        rate = len(ts) / ts[-1] if ts[-1] > 0 else 0
        stats.set_text(f"now {ys[-1]*1e3:9.3f} mA   mean {sum(yv)/len(yv)*1e3:9.3f} mA   "
                       f"max {max(yv)*1e3:9.3f} mA   n={len(ts)}  {rate:.1f} S/s")
        return line, stats

    th.start()
    anim = FuncAnimation(fig, update, interval=200, cache_frame_data=False)
    try:
        plt.show()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set(); th.join(timeout=15)
        update(None); f.close()
        if conn["inst"] is not None:
            close_dmm(conn["inst"])
        print(f"Saved {len(ts)} samples to {args.out}")


if __name__ == "__main__":
    main()
