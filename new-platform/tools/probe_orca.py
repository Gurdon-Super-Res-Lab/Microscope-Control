"""List the Orca's identity and every DCAM property with its current value. READ-ONLY.

Close HCImage and LabVIEW first. Uses dcamapi.dll as installed with the camera driver.
"""
import ctypes as C

I, D, P = C.c_int32, C.c_double, C.c_void_p


class Init(C.Structure):
    _fields_ = [("size", I), ("count", I), ("r", I), ("optbytes", I), ("opt", P), ("guid", P)]


class Open(C.Structure):
    _fields_ = [("size", I), ("index", I), ("h", P)]


class Str(C.Structure):
    _fields_ = [("size", I), ("id", I), ("text", C.c_char_p), ("bytes", I)]


class ValText(C.Structure):
    _fields_ = [("size", I), ("prop", I), ("value", D), ("text", C.c_char_p), ("bytes", I)]


d = C.WinDLL("dcamapi.dll")
for fn, args in {"dcamapi_init": [P], "dcamdev_open": [P], "dcamdev_close": [P], "dcamdev_getstring": [P, P],
                 "dcamprop_getnextid": [P, P, I], "dcamprop_getname": [P, I, P, I],
                 "dcamprop_getvalue": [P, I, P], "dcamprop_getvaluetext": [P, P]}.items():
    getattr(d, fn).argtypes, getattr(d, fn).restype = args, I


def check(err, what):
    if err < 0:
        raise RuntimeError(f"{what}: DCAM error 0x{err & 0xFFFFFFFF:08X}")


init = Init(size=C.sizeof(Init))
try:
    check(d.dcamapi_init(C.byref(init)), "dcamapi_init")
    print("cameras:", init.count)
    dev = Open(size=C.sizeof(Open), index=0)
    check(d.dcamdev_open(C.byref(dev)), "dcamdev_open")
    try:
        for name, sid in (("bus", 0x04000101), ("camera id", 0x04000102), ("vendor", 0x04000103),
                          ("model", 0x04000104), ("camera version", 0x04000105),
                          ("driver version", 0x04000106), ("module version", 0x04000107),
                          ("dcam-api version", 0x04000108)):
            buf = C.create_string_buffer(256)
            s = Str(C.sizeof(Str), sid, C.cast(buf, C.c_char_p), 256)
            print(f"  {name:18s}", buf.value.decode() if d.dcamdev_getstring(dev.h, C.byref(s)) >= 0 else "-")
        prop = I(0)
        while d.dcamprop_getnextid(dev.h, C.byref(prop), 0) >= 0 and prop.value:
            buf, val = C.create_string_buffer(128), D()
            d.dcamprop_getname(dev.h, prop.value, buf, 128)
            if d.dcamprop_getvalue(dev.h, prop.value, C.byref(val)) < 0:
                continue
            tb = C.create_string_buffer(128)
            t = ValText(C.sizeof(ValText), prop.value, val.value, C.cast(tb, C.c_char_p), 128)
            txt = tb.value.decode() if d.dcamprop_getvaluetext(dev.h, C.byref(t)) >= 0 else ""
            print(f"  0x{prop.value:08X} {buf.value.decode():36s} {val.value:g} {txt}")
    finally:
        d.dcamdev_close(dev.h)
finally:
    d.dcamapi_uninit()
