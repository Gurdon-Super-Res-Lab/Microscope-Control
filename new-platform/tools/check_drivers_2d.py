"""Check the real laser, AOTF and stage drivers against the rig. READ-ONLY.

Runs each driver's identity check and reads its state. It deliberately does not call
``connect()``: on the lasers and AOTF that switches emission off and sets the mode.
"""
from microscope_core.config.loader import load_config
from microscope_core.drivers import driver_class
from system_2d import FACTORY_CONFIG

cfg = load_config(FACTORY_CONFIG)


def build(spec, name):
    return driver_class(spec.driver, False)(name, getattr(spec, "role", ""), port=spec.port, **spec.settings)


def lasers(d):
    return d.get_power_mw(), d.get_emission(), d.laser_status()


READ = {"laser_405": lasers, "laser_488": lasers, "laser_546": lasers, "laser_560": lasers,
        "laser_642": lasers, "xy": lambda d: (d.get_position_um(), d.is_moving()),
        "z": lambda d: d.get_position_um()}

if __name__ == "__main__":
    for name, read in READ.items():
        dev = build(cfg.devices[name], name)
        try:
            if name == "z":
                dev._handle()            # opens and checks identity
            else:
                dev.check_identity()
            print(f"{name:10s} ok  {read(dev)}")
        except Exception as exc:  # noqa: BLE001
            print(f"{name:10s} FAILED  {exc}")
        finally:
            dev.disconnect()
    box = build(cfg.controllers["aotf"], "aotf")
    try:
        box.check_identity()
        print("aotf       ok")
    except Exception as exc:  # noqa: BLE001
        print(f"aotf       FAILED  {exc}")
    finally:
        box.disconnect()
