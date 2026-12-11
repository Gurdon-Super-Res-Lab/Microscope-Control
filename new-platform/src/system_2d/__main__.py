"""Start the 2D system's hardware server.

    python -m system_2d                 # simulated (default until drivers are in)
    python -m system_2d --real          # real hardware
    python -m system_2d --dev-identity  # use a test instrument/user (no ProgramData files)
"""
from __future__ import annotations

import argparse
import logging
import signal
from pathlib import Path

from microscope_core.config.loader import UserDefaults, load_config
from microscope_core.data.layout import load_active_user, load_instrument
from microscope_core.experiments.runner import Runner
from microscope_core.server.hardware import Hardware
from microscope_core.server.rpc import HardwareServer

from . import FACTORY_CONFIG


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="system_2d")
    ap.add_argument("--config", type=Path, default=FACTORY_CONFIG)
    ap.add_argument("--real", action="store_true", help="use real drivers")
    ap.add_argument("--dev-identity", type=Path, metavar="DATA_ROOT",
                    help="test instrument and user writing to DATA_ROOT")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    overrides = None
    if args.dev_identity:
        overrides = {"system": {"state_dir": str(args.dev_identity / "_state")}}
    config = load_config(args.config, simulate=not args.real, overrides=overrides)

    def identity():
        if args.dev_identity:
            return ({"id": "00000000-0000-0000-0000-000000000000", "code": "sd99",
                     "name": "2D (development)", "data_root": str(args.dev_identity)},
                    {"id": "00000000-0000-0000-0000-000000000001", "code": "test0",
                     "name": "Test user"})
        inst = load_instrument(config.system.instrument_file)
        return inst, load_active_user(config.system.instrument_file.parent)

    hw = Hardware(config)
    hw.start()
    runner = Runner(hw, config.system.state_dir / config.system.name, identity,
                    xy_stage="xy", z_stage="z")
    server = HardwareServer(hw, runner, UserDefaults(config))
    signal.signal(signal.SIGINT, lambda *_: server.stop())
    try:
        server.serve_forever()
    finally:
        runner.abort()
        runner.wait(30)
        hw.stop()


if __name__ == "__main__":
    main()
