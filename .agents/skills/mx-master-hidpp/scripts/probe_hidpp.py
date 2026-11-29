#!/usr/bin/env python3
"""
Read-only diagnostic probe for Logitech HID++ receivers and devices on macOS.
Enumerates Logi Bolt / Unifying slots (1..6) over UsagePage 0xFF00 and dumps
DeviceName (0x0005) and ReprogControlsV4 (0x1B04) control states.
"""

from __future__ import annotations

import argparse
import ctypes
import sys
import time

if sys.platform != "darwin":
    raise SystemExit("probe_hidpp.py requires macOS (IOKit / CoreFoundation).")

iokit = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/IOKit.framework/IOKit")
cf = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")

CFIndex = ctypes.c_long
CFAllocatorRef = ctypes.c_void_p
CFDictionaryRef = ctypes.c_void_p
CFSetRef = ctypes.c_void_p
CFStringRef = ctypes.c_void_p
CFNumberRef = ctypes.c_void_p
CFTypeRef = ctypes.c_void_p
CFRunLoopRef = ctypes.c_void_p
IOHIDManagerRef = ctypes.c_void_p
IOHIDDeviceRef = ctypes.c_void_p
IOReturn = ctypes.c_int

LOGITECH_VID = 0x046D

kCFNumberSInt32Type = 3
kCFNumberSInt64Type = 4
kCFStringEncodingUTF8 = 0x08000100

cf.CFStringCreateWithCString.restype = CFStringRef
cf.CFStringCreateWithCString.argtypes = [CFAllocatorRef, ctypes.c_char_p, ctypes.c_uint32]
cf.CFStringGetCString.restype = ctypes.c_bool
cf.CFStringGetCString.argtypes = [CFStringRef, ctypes.c_char_p, CFIndex, ctypes.c_uint32]
cf.CFGetTypeID.restype = ctypes.c_ulong
cf.CFGetTypeID.argtypes = [CFTypeRef]
cf.CFStringGetTypeID.restype = ctypes.c_ulong
cf.CFStringGetTypeID.argtypes = []
cf.CFNumberGetTypeID.restype = ctypes.c_ulong
cf.CFNumberGetTypeID.argtypes = []
cf.CFNumberCreate.restype = CFNumberRef
cf.CFNumberCreate.argtypes = [CFAllocatorRef, CFIndex, ctypes.c_void_p]
cf.CFNumberGetValue.restype = ctypes.c_bool
cf.CFNumberGetValue.argtypes = [CFNumberRef, CFIndex, ctypes.c_void_p]
cf.CFDictionaryCreate.restype = CFDictionaryRef
cf.CFDictionaryCreate.argtypes = [
    CFAllocatorRef,
    ctypes.POINTER(ctypes.c_void_p),
    ctypes.POINTER(ctypes.c_void_p),
    CFIndex,
    ctypes.c_void_p,
    ctypes.c_void_p,
]
cf.CFSetGetCount.restype = CFIndex
cf.CFSetGetCount.argtypes = [CFSetRef]
cf.CFSetGetValues.restype = None
cf.CFSetGetValues.argtypes = [CFSetRef, ctypes.POINTER(ctypes.c_void_p)]
cf.CFRunLoopGetCurrent.restype = CFRunLoopRef
cf.CFRunLoopGetCurrent.argtypes = []
cf.CFRunLoopRunInMode.restype = ctypes.c_int32
cf.CFRunLoopRunInMode.argtypes = [CFStringRef, ctypes.c_double, ctypes.c_bool]
cf.CFRelease.restype = None
cf.CFRelease.argtypes = [CFTypeRef]

iokit.IOHIDManagerCreate.restype = IOHIDManagerRef
iokit.IOHIDManagerCreate.argtypes = [CFAllocatorRef, ctypes.c_uint32]
iokit.IOHIDManagerSetDeviceMatching.restype = None
iokit.IOHIDManagerSetDeviceMatching.argtypes = [IOHIDManagerRef, CFDictionaryRef]
iokit.IOHIDManagerCopyDevices.restype = CFSetRef
iokit.IOHIDManagerCopyDevices.argtypes = [IOHIDManagerRef]
iokit.IOHIDDeviceGetProperty.restype = CFTypeRef
iokit.IOHIDDeviceGetProperty.argtypes = [IOHIDDeviceRef, CFStringRef]
iokit.IOHIDDeviceOpen.restype = IOReturn
iokit.IOHIDDeviceOpen.argtypes = [IOHIDDeviceRef, ctypes.c_uint32]
iokit.IOHIDDeviceClose.restype = IOReturn
iokit.IOHIDDeviceClose.argtypes = [IOHIDDeviceRef, ctypes.c_uint32]
iokit.IOHIDDeviceSetReport.restype = IOReturn
iokit.IOHIDDeviceSetReport.argtypes = [
    IOHIDDeviceRef, ctypes.c_int, CFIndex, ctypes.POINTER(ctypes.c_uint8), CFIndex
]

REPORT_CALLBACK = ctypes.CFUNCTYPE(
    None,
    ctypes.c_void_p,
    IOReturn,
    ctypes.c_void_p,
    ctypes.c_int,
    ctypes.c_uint32,
    ctypes.POINTER(ctypes.c_uint8),
    CFIndex,
)
iokit.IOHIDDeviceRegisterInputReportCallback.restype = None
iokit.IOHIDDeviceRegisterInputReportCallback.argtypes = [
    IOHIDDeviceRef, ctypes.POINTER(ctypes.c_uint8), CFIndex, REPORT_CALLBACK, ctypes.c_void_p
]
iokit.IOHIDDeviceScheduleWithRunLoop.restype = None
iokit.IOHIDDeviceScheduleWithRunLoop.argtypes = [IOHIDDeviceRef, CFRunLoopRef, CFStringRef]
iokit.IOHIDDeviceUnscheduleFromRunLoop.restype = None
iokit.IOHIDDeviceUnscheduleFromRunLoop.argtypes = [IOHIDDeviceRef, CFRunLoopRef, CFStringRef]


def cfstr(s: str) -> CFStringRef:
    return cf.CFStringCreateWithCString(None, s.encode("utf-8"), kCFStringEncodingUTF8)


def make_vendor_matching_dict(vendor_id: int) -> CFDictionaryRef:
    key = cfstr("VendorID")
    val_num = ctypes.c_int32(vendor_id)
    val = cf.CFNumberCreate(None, kCFNumberSInt32Type, ctypes.byref(val_num))
    try:
        if not key or not val:
            return None
        keys = (ctypes.c_void_p * 1)(key)
        vals = (ctypes.c_void_p * 1)(val)
        key_cb = ctypes.addressof(ctypes.c_byte.in_dll(cf, "kCFTypeDictionaryKeyCallBacks"))
        val_cb = ctypes.addressof(ctypes.c_byte.in_dll(cf, "kCFTypeDictionaryValueCallBacks"))
        return cf.CFDictionaryCreate(None, keys, vals, 1, key_cb, val_cb)
    finally:
        if key:
            cf.CFRelease(key)
        if val:
            cf.CFRelease(val)


def get_int_prop(dev: IOHIDDeviceRef, key: str) -> int:
    key_ref = cfstr(key)
    if not key_ref:
        return 0
    try:
        ref = iokit.IOHIDDeviceGetProperty(dev, key_ref)
        if not ref or cf.CFGetTypeID(ref) != cf.CFNumberGetTypeID():
            return 0
        val = ctypes.c_int64(0)
        return val.value if cf.CFNumberGetValue(ref, kCFNumberSInt64Type, ctypes.byref(val)) else 0
    finally:
        cf.CFRelease(key_ref)


def get_str_prop(dev: IOHIDDeviceRef, key: str) -> str | None:
    key_ref = cfstr(key)
    if not key_ref:
        return None
    try:
        ref = iokit.IOHIDDeviceGetProperty(dev, key_ref)
        if not ref or cf.CFGetTypeID(ref) != cf.CFStringGetTypeID():
            return None
        buf = ctypes.create_string_buffer(256)
        if cf.CFStringGetCString(ref, buf, 256, kCFStringEncodingUTF8):
            return buf.value.decode("utf-8", errors="replace")
        return None
    finally:
        cf.CFRelease(key_ref)


def is_hidpp_error(pkt: bytes | None) -> bool:
    return pkt is None or len(pkt) < 4 or pkt[2] in (0x8F, 0xFF)


def sanitize_text(s: str) -> str:
    return "".join(ch for ch in s if ord(ch) >= 0x20 and not (0x7F <= ord(ch) <= 0x9F))


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Read-only HID++ diagnostic probe for Logitech receivers on macOS. "
            "Lists paired Logi Bolt slots (1..6) and Feature 0x1B04 control states."
        )
    )
    parser.parse_args()

    mgr = iokit.IOHIDManagerCreate(None, 0)
    if not mgr:
        print("Failed to create IOHIDManager.")
        return 2

    matching = None
    dev_set = None
    try:
        matching = make_vendor_matching_dict(LOGITECH_VID)
        if not matching:
            print("Failed to create HID matching dictionary.")
            return 2
        iokit.IOHIDManagerSetDeviceMatching(mgr, matching)
        dev_set = iokit.IOHIDManagerCopyDevices(mgr)
        if not dev_set:
            print("No HID devices visible (if running inside a sandbox, re-run unsandboxed).")
            return 2

        count = cf.CFSetGetCount(dev_set)
        devs = (ctypes.c_void_p * count)()
        if count > 0:
            cf.CFSetGetValues(dev_set, devs)

        vendor_devs = []
        for i in range(count):
            d = devs[i]
            vid = get_int_prop(d, "VendorID")
            pid = get_int_prop(d, "ProductID")
            up = get_int_prop(d, "PrimaryUsagePage")
            u = get_int_prop(d, "PrimaryUsage")
            if vid == LOGITECH_VID:
                prod = get_str_prop(d, "Product")
                trans = get_str_prop(d, "Transport")
                loc = get_int_prop(d, "LocationID") & 0xFFFFFFFF
                print(
                    f"Found Logitech interface: Product={prod!r} Transport={trans!r} "
                    f"VID=0x{vid:04x} PID=0x{pid:04x} Loc=0x{loc:08x} UsagePage=0x{up:04x} Usage=0x{u:04x}"
                )
                if up == 0xFF00 and u == 0x0001:
                    vendor_devs.append(d)

        if not vendor_devs:
            print("No Logi HID++ vendor interface (0x046d / 0xff00) found.")
            return 1

        mode = CFStringRef.in_dll(cf, "kCFRunLoopDefaultMode")
        run_loop = cf.CFRunLoopGetCurrent()
        rx: list[bytes] = []

        @REPORT_CALLBACK
        def on_rep(_ctx, _res, _snd, _rt, _rid, ptr, ln):
            if _res != 0 or not ptr or ln <= 0 or ln > 64:
                return
            rx.append(ctypes.string_at(ptr, ln))

        device_kinds = {
            0x01: "Keyboard",
            0x02: "Mouse",
            0x03: "Numpad",
            0x04: "Presenter",
            0x08: "Trackball",
            0x09: "Touchpad",
        }

        for dev in vendor_devs:
            loc = get_int_prop(dev, "LocationID") & 0xFFFFFFFF
            print(f"\n=== Probing HID++ Receiver at LocationID=0x{loc:08x} ===")
            rc = iokit.IOHIDDeviceOpen(dev, 0)
            if rc != 0:
                print(f"IOHIDDeviceOpen failed: 0x{rc & 0xFFFFFFFF:08x}")
                continue
            buf = (ctypes.c_uint8 * 64)()
            try:
                iokit.IOHIDDeviceRegisterInputReportCallback(dev, buf, 64, on_rep, None)
                iokit.IOHIDDeviceScheduleWithRunLoop(dev, run_loop, mode)

                def read_bolt_reg(reg: int, p0: int = 0, p1: int = 0, p2: int = 0) -> bytes | None:
                    rx.clear()
                    arr = (ctypes.c_uint8 * 7)(0x10, 0xFF, 0x83, reg, p0, p1, p2)
                    if iokit.IOHIDDeviceSetReport(dev, 1, 0x10, arr, 7) != 0:
                        return None
                    deadline = time.monotonic() + 0.3
                    while time.monotonic() < deadline:
                        cf.CFRunLoopRunInMode(mode, 0.02, True)
                        for m in list(rx):
                            rx.remove(m)
                            if len(m) >= 7 and m[1] == 0xFF and (m[2] == 0x8F or (m[2] == 0x83 and m[3] == reg)):
                                return m
                    return None

                def xfer(slot: int, feat: int, func: int, params: list[int], timeout: float = 0.45) -> bytes | None:
                    rx.clear()
                    pkt = [0x11, slot, feat, ((func & 0x0F) << 4) | 0x0E] + params
                    pkt.extend([0] * (20 - len(pkt)))
                    arr = (ctypes.c_uint8 * 20)(*pkt[:20])
                    if iokit.IOHIDDeviceSetReport(dev, 1, 0x11, arr, 20) != 0:
                        return None
                    deadline = time.monotonic() + timeout
                    while time.monotonic() < deadline:
                        cf.CFRunLoopRunInMode(mode, 0.02, True)
                        for m in list(rx):
                            rx.remove(m)
                            if len(m) >= 4 and m[1] == slot:
                                if m[2] == feat and (m[3] & 0x0F) == 0x0E:
                                    return m
                                if m[2] in (0x8F, 0xFF):
                                    return m
                    return None

                for slot in range(1, 7):
                    paired_desc = ""
                    pinfo = read_bolt_reg(0xB5, 0x50 + slot, 0x00, 0x00)
                    if pinfo and pinfo[2] == 0x83 and len(pinfo) >= 8:
                        wpid = f"0x{pinfo[7]:02x}{pinfo[6]:02x}"
                        kind = device_kinds.get(pinfo[5] & 0x0F, f"kind=0x{pinfo[5] & 0x0F:02x}")
                        pname = read_bolt_reg(0xB5, 0x60 + slot, 0x01, 0x00)
                        codename = ""
                        if pname and pname[2] == 0x83 and len(pname) >= 8:
                            nlen = pname[6]
                            raw_n = bytearray(pname[7:20])
                            if nlen > len(raw_n):
                                pname2 = read_bolt_reg(0xB5, 0x60 + slot, 0x02, 0x00)
                                if pname2 and pname2[2] == 0x83 and len(pname2) > 7:
                                    raw_n.extend(pname2[7:20])
                            codename = sanitize_text(
                                bytes(raw_n[:nlen]).rstrip(b"\x00").decode("utf-8", errors="replace")
                            ).strip()
                        paired_desc = f" [paired: {codename or 'Unknown'} ({kind}, WPID={wpid})]"

                    ping = xfer(slot, 0x00, 0x01, [0x00, 0x00, 0x55])
                    if is_hidpp_error(ping) or len(ping) < 6:
                        err = f"err=0x{ping[5]:02x}" if ping and len(ping) >= 6 else "asleep/no-reply"
                        print(f"  Slot {slot}: offline ({err}){paired_desc}")
                        continue

                    name = "Unknown"
                    r_nf = xfer(slot, 0x00, 0x00, [0x00, 0x05])
                    if not is_hidpp_error(r_nf) and len(r_nf) >= 5 and r_nf[4] != 0:
                        nidx = r_nf[4]
                        r_nl = xfer(slot, nidx, 0x00, [])
                        if not is_hidpp_error(r_nl) and len(r_nl) >= 5:
                            nlen = r_nl[4]
                            if 0 < nlen <= 255:
                                raw_name = bytearray()
                                while len(raw_name) < nlen:
                                    rc_chunk = xfer(slot, nidx, 0x01, [len(raw_name)])
                                    if is_hidpp_error(rc_chunk) or len(rc_chunk) <= 4:
                                        break
                                    chunk = rc_chunk[4:20]
                                    if not chunk:
                                        break
                                    raw_name.extend(chunk)
                                if raw_name:
                                    decoded_name = sanitize_text(
                                        bytes(raw_name[:nlen]).rstrip(b"\x00").decode("utf-8", errors="replace")
                                    ).strip()
                                    if decoded_name:
                                        name = decoded_name

                    print(f"\n  Slot {slot}: {name} (HID++ {ping[4]}.{ping[5]}){paired_desc}")
                    r_1b04 = xfer(slot, 0x00, 0x00, [0x1B, 0x04])
                    if is_hidpp_error(r_1b04) or len(r_1b04) < 5 or r_1b04[4] == 0:
                        print("    Feature 0x1B04 not supported")
                        continue

                    fidx = r_1b04[4]
                    r_cnt = xfer(slot, fidx, 0x00, [])
                    cnt = r_cnt[4] if (not is_hidpp_error(r_cnt) and len(r_cnt) >= 5) else 0
                    print(f"    Feature 0x1B04 index=0x{fidx:02x}, controls={cnt}:")
                    for ci in range(cnt):
                        ri = xfer(slot, fidx, 0x01, [ci])
                        if is_hidpp_error(ri) or len(ri) < 13:
                            continue
                        cid = (ri[4] << 8) | ri[5]
                        tid = (ri[6] << 8) | ri[7]
                        f1, pos, grp, gmask, f2 = ri[8], ri[9], ri[10], ri[11], ri[12]
                        rr = xfer(slot, fidx, 0x02, [ri[4], ri[5]])
                        rep = rr[4:10].hex(" ") if (not is_hidpp_error(rr) and len(rr) >= 10) else "n/a"
                        print(
                            f"      [{ci}] CID=0x{cid:04x} TID=0x{tid:04x} "
                            f"f1=0x{f1:02x} f2=0x{f2:02x} grp={grp} gmask=0x{gmask:02x} | rep={rep}"
                        )
            finally:
                iokit.IOHIDDeviceRegisterInputReportCallback(dev, None, 0, REPORT_CALLBACK(0), None)
                iokit.IOHIDDeviceUnscheduleFromRunLoop(dev, run_loop, mode)
                iokit.IOHIDDeviceClose(dev, 0)
        return 0
    finally:
        if dev_set:
            cf.CFRelease(dev_set)
        if matching:
            cf.CFRelease(matching)
        cf.CFRelease(mgr)


if __name__ == "__main__":
    raise SystemExit(main())
