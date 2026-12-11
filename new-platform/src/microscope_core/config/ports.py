"""Find serial ports by USB serial number or VID:PID, so re-plugging never breaks a setup."""
from __future__ import annotations

from serial.tools import list_ports

from .schema import PortSpec


class PortNotFound(LookupError):
    pass


def resolve_port(spec: PortSpec) -> str:
    ports = list(list_ports.comports())
    if spec.usb_serial:
        matches = [p.device for p in ports if (p.serial_number or "") == spec.usb_serial]
    elif spec.vid_pid:
        vid, pid = (int(x, 16) for x in spec.vid_pid.split(":"))
        matches = [p.device for p in ports if p.vid == vid and p.pid == pid]
        if len(matches) > 1:
            raise PortNotFound(f"{spec.vid_pid} matches several ports {matches}; use usb_serial")
    else:
        return spec.port  # type: ignore[return-value]
    if not matches:
        known = ", ".join(f"{p.device} (serial={p.serial_number}, {p.description})" for p in ports)
        raise PortNotFound(f"no port for {spec.usb_serial or spec.vid_pid}; present: {known}")
    return matches[0]
