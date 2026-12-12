"""Ask every 2D-rig device who it is. READ-ONLY: only the queries listed here are sent.

Nothing in this file moves hardware or changes a laser. Keep it that way.
Close LabVIEW and vendor programs first (a port can only be open once).
"""
import ctypes as C
import sys
import time

import serial

OBIS = ["SYST:INF:MOD?", "SYST:INF:SNUM?", "SYST:INF:FVER?", "SYST:INF:WAV?", "SYST:INF:POW?",
        "SOUR:POW:LIM:LOW?", "SOUR:POW:LIM:HIGH?", "SOUR:POW:LEV:IMM:AMPL?", "SOUR:POW:LEV?",
        "SOUR:AM:SOUR?", "SOUR:AM:STAT?", "SYST:LOCK?", "SYST:STAT?", "SYST:FAUL?"]
MPB = ["GETMODEL", "GETSN", "GETFWREV", "GETPOWERSETPTLIM 0", "GETPOWER 0", "GETPOWERENABLE",
       "GETLDENABLE", "GETLASERSTATE", "POWER 0", "GETINPUT 2"]
PORTS = {
    "slider":    ("COM18", 9600,   "",     ["0in", "0gs", "0gp"]),
    "wheel":     ("COM17", 115200, "\r",   ["*idn?", "pos?", "pcount?", "speed?"]),
    "disk box":  ("COM16", 115200, "\r",   ["v", "rD", "rN"]),
    "tango":     ("COM15", 57600,  "\r",   ["?version", "?readsn", "?det", "?dim", "?pos", "?lim"]),
    "OBIS 405":  ("COM19", 115200, "\r\n", OBIS),
    "OBIS 488":  ("COM6",  115200, "\r\n", OBIS),
    "MPB 546":   ("COM9",  9600,   "\r",   MPB),
    "MPB 560":   ("COM11", 9600,   "\r",   MPB),
    "MPB 642":   ("COM8",  9600,   "\r",   MPB),
}


def ask(s, text, wait=1.5, quiet=0.15):
    s.reset_input_buffer()
    s.write(text.encode("ascii"))
    out, t0, last = b"", time.monotonic(), None
    while time.monotonic() - t0 < wait:
        chunk = s.read(s.in_waiting or 1)
        if chunk:
            out, last = out + chunk, time.monotonic()
        elif last and time.monotonic() - last > quiet:
            break
    return out


def serial_devices(only):
    for name, (port, baud, term, queries) in PORTS.items():
        if only and name not in only:
            continue
        print(f"== {name} ({port}, {baud})")
        try:
            with serial.Serial(port, baud, timeout=0.05, write_timeout=2) as s:
                time.sleep(0.2)
                for q in queries:
                    print(f"  {q:26s} {ask(s, q + term)!r}")
        except Exception as exc:  # noqa: BLE001
            print("  ERROR", exc)


def aotf():
    print("== AOTF")
    d = C.WinDLL(r"C:\Program Files\Crystal Technology\Developer\AotfLibrary\Dll\AotfLibrary.dll")
    d.AotfOpen.restype = C.c_void_p
    for f in ("AotfWrite", "AotfRead", "AotfIsReadDataAvailable", "AotfClose"):
        getattr(d, f).argtypes = {"AotfWrite": [C.c_void_p, C.c_uint, C.c_char_p],
                                  "AotfRead": [C.c_void_p, C.c_uint, C.c_void_p, C.POINTER(C.c_uint)],
                                  }.get(f, [C.c_void_p])
    h = d.AotfOpen(0)
    if not h:
        return print("  could not open")
    try:
        cmd = b"BoardId Serial\r"
        d.AotfWrite(h, len(cmd), cmd)
        out, t0 = b"", time.monotonic()
        while time.monotonic() - t0 < 1.5:
            if d.AotfIsReadDataAvailable(h):
                b, n = C.create_string_buffer(1), C.c_uint()
                d.AotfRead(h, 1, b, C.byref(n))
                out += b.raw[:n.value]
            else:
                time.sleep(0.01)
        print("  BoardId Serial ->", out)
    finally:
        d.AotfClose(h)


def z_stage():
    print("== Z stage")
    d = C.CDLL(r"C:\Program Files\Mad City Labs\NanoDrive\Madlib.dll")
    d.MCL_SingleReadN.restype = d.MCL_GetCalibration.restype = C.c_double
    h = d.MCL_InitHandle()
    if not h:
        return print("  no handle")
    try:
        print("  serial", d.MCL_GetSerialNumber(h))
        for ax in (1, 2, 3):
            print("  axis", ax, "range", d.MCL_GetCalibration(ax, h), "position", d.MCL_SingleReadN(ax, h))
    finally:
        d.MCL_ReleaseHandle(h)


def ids():
    print("== IDS cameras")

    class Info(C.Structure):
        _fields_ = [("cam", C.c_uint32), ("dev", C.c_uint32), ("sensor", C.c_uint32), ("in_use", C.c_uint32),
                    ("ser", C.c_char * 16), ("model", C.c_char * 16), ("status", C.c_uint32),
                    ("r", C.c_uint32 * 2), ("full", C.c_char * 32), ("r2", C.c_uint32 * 5)]
    d = C.CDLL(r"C:\Windows\System32\uEye_api_64.dll")
    n = C.c_int()
    print("  status", d.is_GetNumberOfCameras(C.byref(n)), "count", n.value)

    class Lst(C.Structure):
        _fields_ = [("count", C.c_uint32), ("cams", Info * max(1, n.value))]
    lst = Lst(count=n.value)
    if n.value:
        d.is_GetCameraList(C.byref(lst))
        for c in lst.cams:
            print("  camera id", c.cam, "device id", c.dev, c.model, c.full, "serial", c.ser, "in use", c.in_use)


if __name__ == "__main__":
    wanted = sys.argv[1:]
    serial_devices(wanted)
    for nm, fn in (("aotf", aotf), ("z", z_stage), ("ids", ids)):
        if not wanted or nm in wanted:
            try:
                fn()
            except Exception as exc:  # noqa: BLE001
                print("  ERROR", exc)
