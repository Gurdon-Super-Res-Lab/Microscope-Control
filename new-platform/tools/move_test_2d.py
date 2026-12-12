"""Movement test: filter wheel, ELL9 slider, spinning-disk box. THIS MOVES HARDWARE.

Only with the laser keys off and the rig free. Visits every position, spins the disk
briefly with it out of the beam, then puts everything back where it was.
"""
import logging
import sys
import time

from microscope_core.config.loader import load_config
from microscope_core.drivers import driver_class
from system_2d import FACTORY_CONFIG

cfg = load_config(FACTORY_CONFIG)


def build(spec, name, **kw):
    if spec.port:
        kw["port"] = spec.port
    return driver_class(spec.driver, False)(name, getattr(spec, "role", ""), **spec.settings, **kw)


def visit(dev):
    start = dev.get_position()
    names = dev.position_names()
    print(f"{dev.name}: starts at {start} ({names[start - 1]})")
    try:
        for p in [*range(1, dev.num_positions() + 1)]:
            t = time.monotonic()
            dev.set_position(p)
            print(f"  -> {p} ({names[p - 1]}) reads {dev.get_position()}  {time.monotonic() - t:.2f} s", flush=True)
            time.sleep(0.5)
    finally:
        dev.set_position(start)
        print(f"  back at {dev.get_position()}", flush=True)


def attempt(label, fn):
    try:
        fn()
        return True
    except Exception as exc:  # noqa: BLE001 - report and carry on with the next device
        print(f"  {label} FAILED: {type(exc).__name__}: {exc}", flush=True)
        return False


def single(name):
    dev = build(cfg.devices[name], name)
    dev.connect()
    try:
        visit(dev)
    finally:
        dev.disconnect()


def disk_box():
    box = build(cfg.controllers["disk_box"], "disk_box")
    box.connect()
    try:
        disk = build(cfg.devices["disk"], "disk", controller=box)
        motor = build(cfg.devices["disk_motor"], "disk_motor", controller=box)
        if motor.get_on():
            raise RuntimeError("disk is already spinning; not touching it")
        visit(disk)
        print("disk_motor:")
        try:
            t = time.monotonic()
            motor.set_on(True)
            print(f"  on, reads {motor.get_on()}  {time.monotonic() - t:.2f} s", flush=True)
            time.sleep(5)
        finally:
            t = time.monotonic()
            motor.set_on(False)
            print(f"  off, reads {motor.get_on()}  {time.monotonic() - t:.2f} s", flush=True)
    finally:
        box.disconnect()


TESTS = {"wheel": lambda: single("filter_wheel"), "slider": lambda: single("excitation_slider"),
         "disk": disk_box}

if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="  %(levelname)s %(message)s")
    ok = [attempt(n, TESTS[n]) for n in (sys.argv[1:] or TESTS)]
    sys.exit(0 if all(ok) else 1)
