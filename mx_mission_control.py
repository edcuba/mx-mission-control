#!/usr/bin/env python3
"""
Lightweight, zero-permission macOS daemon that activates the Logitech MX Master 3S
thumb rest (gesture) button (CID 0x00C3) over Logi Bolt HID++ 2.0 (Feature 0x1B04)
and maps it to macOS Mission Control via CoreDockSendNotification.

Permissions required: NONE (no Accessibility, no Input Monitoring, no root).
Idle CPU usage: 0.0% (pure event-driven CFRunLoop).
"""

from __future__ import annotations

import argparse
import ctypes
import os
import plistlib
import signal
import subprocess
import sys
import time
from collections import deque
from pathlib import Path

__version__ = "1.0.0"

if sys.platform != "darwin":
    raise SystemExit("mx-mission-control requires macOS (IOKit / CoreFoundation).")

# --- Logitech / HID++ constants ---
LOGITECH_VID = 0x046D
VENDOR_USAGE_PAGE = 0xFF00
HIDPP_SHORT_USAGE = 0x0001

REPORT_ID_SHORT = 0x10
REPORT_ID_LONG = 0x11
SHORT_LEN = 7
LONG_LEN = 20

FEAT_ROOT = 0x0000
FEAT_REPROG_V4 = 0x1B04          # SpecialKeysMseButtons v4
FEAT_WIRELESS_STATUS = 0x1D4B    # WirelessDeviceStatus (reconfig broadcast on wake)

CID_THUMB_GESTURE = 0x00C3       # MX Master 3S thumb rest button

# Software IDs (1..15) used to tag our requests (0 is reserved for device events)
SWID_FIND_1B04 = 0x0A
SWID_FIND_1D4B = 0x0B
SWID_SET_DIVERT = 0x0C

# CoreDock notifications supported by /System/Applications/Mission Control.app
DOCK_ACTIONS = {
    "mission-control": "com.apple.expose.awake",
    "app-expose": "com.apple.expose.front.awake",
    "show-desktop": "com.apple.showdesktop.awake",
}

DOCK_FALLBACK_ARGS = {
    "mission-control": [],
    "app-expose": ["--args", "2"],
    "show-desktop": ["--args", "1"],
}

TX_TIMEOUT_SEC = 0.45

LAUNCH_AGENT_LABEL = "com.local.mx-mission-control"
LAUNCH_AGENT_PATH = Path.home() / "Library" / "LaunchAgents" / f"{LAUNCH_AGENT_LABEL}.plist"
LOG_PATH = Path.home() / "Library" / "Logs" / "mx-mission-control.log"

# --- macOS Frameworks via ctypes ---
iokit = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/IOKit.framework/IOKit")
cf = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
app_services = ctypes.cdll.LoadLibrary(
    "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
)

CFIndex = ctypes.c_long
CFAllocatorRef = ctypes.c_void_p
CFDictionaryRef = ctypes.c_void_p
CFSetRef = ctypes.c_void_p
CFStringRef = ctypes.c_void_p
CFNumberRef = ctypes.c_void_p
CFTypeRef = ctypes.c_void_p
CFRunLoopRef = ctypes.c_void_p
CFRunLoopObserverRef = ctypes.c_void_p
CFRunLoopTimerRef = ctypes.c_void_p
IOHIDManagerRef = ctypes.c_void_p
IOHIDDeviceRef = ctypes.c_void_p
IOReturn = ctypes.c_int

kCFNumberSInt32Type = 3
kCFStringEncodingUTF8 = 0x08000100
kCFRunLoopBeforeWaiting = 1 << 5
kIOHIDReportTypeOutput = 1

cf.CFStringCreateWithCString.restype = CFStringRef
cf.CFStringCreateWithCString.argtypes = [CFAllocatorRef, ctypes.c_char_p, ctypes.c_uint32]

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
cf.CFRunLoopRun.restype = None
cf.CFRunLoopStop.restype = None
cf.CFRunLoopStop.argtypes = [CFRunLoopRef]
cf.CFRunLoopRunInMode.restype = ctypes.c_int32
cf.CFRunLoopRunInMode.argtypes = [CFStringRef, ctypes.c_double, ctypes.c_bool]

OBSERVER_CALLBACK = ctypes.CFUNCTYPE(None, CFRunLoopObserverRef, ctypes.c_ulong, ctypes.c_void_p)
cf.CFRunLoopObserverCreate.restype = CFRunLoopObserverRef
cf.CFRunLoopObserverCreate.argtypes = [
    CFAllocatorRef, ctypes.c_ulong, ctypes.c_bool, CFIndex, OBSERVER_CALLBACK, ctypes.c_void_p
]
cf.CFRunLoopAddObserver.restype = None
cf.CFRunLoopAddObserver.argtypes = [CFRunLoopRef, CFRunLoopObserverRef, CFStringRef]

TIMER_CALLBACK = ctypes.CFUNCTYPE(None, CFRunLoopTimerRef, ctypes.c_void_p)
cf.CFAbsoluteTimeGetCurrent.restype = ctypes.c_double
cf.CFRunLoopTimerCreate.restype = CFRunLoopTimerRef
cf.CFRunLoopTimerCreate.argtypes = [
    CFAllocatorRef, ctypes.c_double, ctypes.c_double, ctypes.c_uint32, CFIndex, TIMER_CALLBACK, ctypes.c_void_p
]
cf.CFRunLoopAddTimer.restype = None
cf.CFRunLoopAddTimer.argtypes = [CFRunLoopRef, CFRunLoopTimerRef, CFStringRef]
cf.CFRunLoopTimerInvalidate.restype = None
cf.CFRunLoopTimerInvalidate.argtypes = [CFRunLoopTimerRef]
cf.CFRelease.restype = None
cf.CFRelease.argtypes = [CFTypeRef]

iokit.IOHIDManagerCreate.restype = IOHIDManagerRef
iokit.IOHIDManagerCreate.argtypes = [CFAllocatorRef, ctypes.c_uint32]
iokit.IOHIDManagerSetDeviceMatching.restype = None
iokit.IOHIDManagerSetDeviceMatching.argtypes = [IOHIDManagerRef, CFDictionaryRef]
iokit.IOHIDManagerScheduleWithRunLoop.restype = None
iokit.IOHIDManagerScheduleWithRunLoop.argtypes = [IOHIDManagerRef, CFRunLoopRef, CFStringRef]
iokit.IOHIDManagerOpen.restype = IOReturn
iokit.IOHIDManagerOpen.argtypes = [IOHIDManagerRef, ctypes.c_uint32]
iokit.IOHIDManagerClose.restype = IOReturn
iokit.IOHIDManagerClose.argtypes = [IOHIDManagerRef, ctypes.c_uint32]
iokit.IOHIDManagerCopyDevices.restype = CFSetRef
iokit.IOHIDManagerCopyDevices.argtypes = [IOHIDManagerRef]

DEVICE_CALLBACK = ctypes.CFUNCTYPE(None, ctypes.c_void_p, IOReturn, ctypes.c_void_p, IOHIDDeviceRef)
iokit.IOHIDManagerRegisterDeviceMatchingCallback.restype = None
iokit.IOHIDManagerRegisterDeviceMatchingCallback.argtypes = [IOHIDManagerRef, DEVICE_CALLBACK, ctypes.c_void_p]
iokit.IOHIDManagerRegisterDeviceRemovalCallback.restype = None
iokit.IOHIDManagerRegisterDeviceRemovalCallback.argtypes = [IOHIDManagerRef, DEVICE_CALLBACK, ctypes.c_void_p]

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
iokit.IOHIDDeviceOpen.restype = IOReturn
iokit.IOHIDDeviceOpen.argtypes = [IOHIDDeviceRef, ctypes.c_uint32]
iokit.IOHIDDeviceClose.restype = IOReturn
iokit.IOHIDDeviceClose.argtypes = [IOHIDDeviceRef, ctypes.c_uint32]
iokit.IOHIDDeviceScheduleWithRunLoop.restype = None
iokit.IOHIDDeviceScheduleWithRunLoop.argtypes = [IOHIDDeviceRef, CFRunLoopRef, CFStringRef]
iokit.IOHIDDeviceSetReport.restype = IOReturn
iokit.IOHIDDeviceSetReport.argtypes = [
    IOHIDDeviceRef, ctypes.c_int, CFIndex, ctypes.POINTER(ctypes.c_uint8), CFIndex
]

app_services.CoreDockSendNotification.restype = ctypes.c_int
app_services.CoreDockSendNotification.argtypes = [CFStringRef, ctypes.c_void_p]


def cfstr(s: str) -> CFStringRef:
    return cf.CFStringCreateWithCString(None, s.encode("utf-8"), kCFStringEncodingUTF8)


def cfnum(n: int) -> CFNumberRef:
    val = ctypes.c_int32(n)
    return cf.CFNumberCreate(None, kCFNumberSInt32Type, ctypes.byref(val))


def make_matching_dict() -> CFDictionaryRef:
    keys = (ctypes.c_void_p * 3)(
        cfstr("VendorID"),
        cfstr("PrimaryUsagePage"),
        cfstr("PrimaryUsage"),
    )
    vals = (ctypes.c_void_p * 3)(
        cfnum(LOGITECH_VID),
        cfnum(VENDOR_USAGE_PAGE),
        cfnum(HIDPP_SHORT_USAGE),
    )
    key_cb = ctypes.addressof(ctypes.c_byte.in_dll(cf, "kCFTypeDictionaryKeyCallBacks"))
    val_cb = ctypes.addressof(ctypes.c_byte.in_dll(cf, "kCFTypeDictionaryValueCallBacks"))
    return cf.CFDictionaryCreate(None, keys, vals, 3, key_cb, val_cb)


def log(msg: str) -> None:
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def make_long_pkt(slot: int, feat_idx: int, func_id: int, sw_id: int, params: list[int]) -> bytes:
    pkt = [REPORT_ID_LONG, slot, feat_idx, ((func_id & 0x0F) << 4) | (sw_id & 0x0F)] + params
    pkt.extend([0] * (LONG_LEN - len(pkt)))
    return bytes(pkt[:LONG_LEN])


class MXThumbDaemon:
    def __init__(self, action_name: str = "mission-control") -> None:
        self.action_name = action_name
        self.dock_notif_str = cfstr(DOCK_ACTIONS[action_name])
        self.run_loop_mode = cfstr("kCFRunLoopDefaultMode")
        self.run_loop = cf.CFRunLoopGetCurrent()

        # Per-device state keyed by IOHIDDeviceRef pointer address
        self.dev_buffers: dict[int, ctypes.Array] = {}
        self.pending_reprog: dict[tuple[int, int], int] = {}
        self.reprog_idx: dict[tuple[int, int], int] = {}
        self.wireless_idx: dict[tuple[int, int], int] = {}
        self.unsupported_slots: set[tuple[int, int]] = set()
        self.slot_wpid: dict[tuple[int, int], int] = {}
        self.thumb_pressed: dict[tuple[int, int], bool] = {}

        # Non-blocking serialized TX queue: deque of (dev_ptr, bytes)
        self.tx_queue: deque[tuple[int, bytes]] = deque()
        self.inflight: tuple[int, int] | None = None
        self.timeout_timer: CFRunLoopTimerRef | None = None

        # Keep ctypes callbacks referenced forever so GC never collects them
        self._cb_attach = DEVICE_CALLBACK(self._on_device_attached)
        self._cb_remove = DEVICE_CALLBACK(self._on_device_removed)
        self._cb_report = REPORT_CALLBACK(self._on_input_report)
        self._cb_observer = OBSERVER_CALLBACK(self._on_before_waiting)
        self._cb_timer = TIMER_CALLBACK(self._on_tx_timeout)

    def _enqueue(self, dev_ptr: int, pkt: bytes) -> None:
        item = (dev_ptr, pkt)
        if item not in self.tx_queue:
            self.tx_queue.append(item)

    def _probe_slot(self, dev_ptr: int, slot: int) -> None:
        if (dev_ptr, slot) in self.unsupported_slots:
            return
        # Query Feature 0x1B04 (ReprogControlsV4); 0x1D4B is queried once 0x00C3 is confirmed
        self._enqueue(dev_ptr, make_long_pkt(slot, 0x00, 0x00, SWID_FIND_1B04, [0x1B, 0x04]))

    def _divert_thumb(self, dev_ptr: int, slot: int, feat_idx: int, enable: bool = True) -> None:
        # bflags: bit 0 = divert, bit 1 = dvalid -> 0x03 enables divert, 0x02 disables divert
        bflags = 0x03 if enable else 0x02
        cid_hi = (CID_THUMB_GESTURE >> 8) & 0xFF
        cid_lo = CID_THUMB_GESTURE & 0xFF
        self._enqueue(
            dev_ptr,
            make_long_pkt(slot, feat_idx, 0x03, SWID_SET_DIVERT, [cid_hi, cid_lo, bflags, 0x00, 0x00]),
        )

    def _trigger_action(self) -> None:
        rc = app_services.CoreDockSendNotification(self.dock_notif_str, None)
        if rc != 0:
            log(f"CoreDockSendNotification returned {rc}; using Mission Control.app fallback")
            subprocess.Popen(
                ["/usr/bin/open", "-a", "Mission Control", *DOCK_FALLBACK_ARGS[self.action_name]],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    def _cancel_timer(self) -> None:
        if self.timeout_timer:
            cf.CFRunLoopTimerInvalidate(self.timeout_timer)
            cf.CFRelease(self.timeout_timer)
            self.timeout_timer = None

    def _flush_next_tx(self) -> None:
        if self.inflight is not None:
            return
        while self.tx_queue:
            dev_ptr, pkt = self.tx_queue.popleft()
            if dev_ptr not in self.dev_buffers:
                continue
            rid = pkt[0]
            target_slot = pkt[1]
            arr = (ctypes.c_uint8 * len(pkt))(*pkt)
            rc = iokit.IOHIDDeviceSetReport(dev_ptr, kIOHIDReportTypeOutput, rid, arr, len(pkt))
            if rc == 0:
                self.inflight = (dev_ptr, target_slot)
                self._cancel_timer()
                fire_at = cf.CFAbsoluteTimeGetCurrent() + TX_TIMEOUT_SEC
                self.timeout_timer = cf.CFRunLoopTimerCreate(
                    None, fire_at, 0.0, 0, 0, self._cb_timer, None
                )
                cf.CFRunLoopAddTimer(self.run_loop, self.timeout_timer, self.run_loop_mode)
                return

    def _on_tx_timeout(self, timer: CFRunLoopTimerRef, ctx: ctypes.c_void_p) -> None:
        self._cancel_timer()
        self.inflight = None
        self._flush_next_tx()

    def _on_before_waiting(
        self, observer: CFRunLoopObserverRef, activity: int, ctx: ctypes.c_void_p
    ) -> None:
        self._flush_next_tx()

    def _on_device_attached(
        self, ctx: ctypes.c_void_p, result: int, sender: ctypes.c_void_p, dev: IOHIDDeviceRef
    ) -> None:
        if not dev or dev in self.dev_buffers:
            return
        buf = (ctypes.c_uint8 * 64)()
        self.dev_buffers[dev] = buf
        iokit.IOHIDDeviceRegisterInputReportCallback(dev, buf, 64, self._cb_report, dev)
        log(f"Attached Logi HID++ interface (0x{dev:x}); probing slots 1..6")

        # Enable HID++ 1.0 receiver wireless connection notifications (reg 0x00, bit 0x01)
        self._enqueue(dev, bytes([REPORT_ID_SHORT, 0xFF, 0x80, 0x00, 0x00, 0x01, 0x00]))
        for slot in range(1, 7):
            self._probe_slot(dev, slot)
        self._flush_next_tx()

    def _on_device_removed(
        self, ctx: ctypes.c_void_p, result: int, sender: ctypes.c_void_p, dev: IOHIDDeviceRef
    ) -> None:
        if dev in self.dev_buffers:
            del self.dev_buffers[dev]
            if self.inflight and self.inflight[0] == dev:
                self._cancel_timer()
                self.inflight = None
            for s in range(1, 7):
                self.pending_reprog.pop((dev, s), None)
                self.reprog_idx.pop((dev, s), None)
                self.wireless_idx.pop((dev, s), None)
                self.unsupported_slots.discard((dev, s))
                self.slot_wpid.pop((dev, s), None)
                self.thumb_pressed.pop((dev, s), None)
            log(f"Detached Logi HID++ interface (0x{dev:x})")

    def _on_input_report(
        self,
        ctx: ctypes.c_void_p,
        result: int,
        sender: ctypes.c_void_p,
        rtype: int,
        rid: int,
        report_ptr: ctypes.POINTER(ctypes.c_uint8),
        length: int,
    ) -> None:
        if length < 4 or not ctx:
            return
        dev_ptr = int(ctx)
        msg = bytes(report_ptr[i] for i in range(length))
        slot = msg[1]
        sub_or_feat = msg[2]
        fn_sw = msg[3]
        sw_id = fn_sw & 0x0F
        func_or_evt = (fn_sw >> 4) & 0x0F

        # 1. Receiver HID++ 1.0 device connection notification (0x41): re-apply on mouse wake
        if msg[0] == REPORT_ID_SHORT and 1 <= slot <= 6 and sub_or_feat == 0x41 and length >= 5:
            if length >= 7:
                wpid = (msg[6] << 8) | msg[5]
                prev_wpid = self.slot_wpid.get((dev_ptr, slot))
                if prev_wpid is not None and wpid != 0 and wpid != prev_wpid:
                    # A different device was paired into this slot; reset cached slot capabilities
                    self.pending_reprog.pop((dev_ptr, slot), None)
                    self.reprog_idx.pop((dev_ptr, slot), None)
                    self.wireless_idx.pop((dev_ptr, slot), None)
                    self.unsupported_slots.discard((dev_ptr, slot))
                if wpid != 0:
                    self.slot_wpid[(dev_ptr, slot)] = wpid

            link_encrypted_or_online = (msg[4] & 0x40) == 0
            if link_encrypted_or_online and (dev_ptr, slot) not in self.unsupported_slots:
                self.thumb_pressed[(dev_ptr, slot)] = False
                fidx = self.reprog_idx.get((dev_ptr, slot))
                if fidx:
                    self._divert_thumb(dev_ptr, slot, fidx, enable=True)
                else:
                    self._probe_slot(dev_ptr, slot)
            return

        # 2. Command replies / errors unblock the matching in-flight TX packet
        if sub_or_feat in (0x80, 0x81, 0x83, 0x8F, 0xFF) or sw_id != 0:
            if self.inflight == (dev_ptr, slot):
                self._cancel_timer()
                self.inflight = None

        # 2b. HID++ 2.0 feature error (0xFF): detect non-mouse / non-0x00c3 slots (e.g. keyboards)
        if sub_or_feat == 0xFF and 1 <= slot <= 6 and length >= 6:
            err_feat = msg[3]
            err_sw = msg[4] & 0x0F
            err_code = msg[5]
            expected_feat = self.pending_reprog.get((dev_ptr, slot)) or self.reprog_idx.get((dev_ptr, slot))
            if err_feat == expected_feat and err_sw == SWID_SET_DIVERT and err_code == 0x02:
                self.pending_reprog.pop((dev_ptr, slot), None)
                self.reprog_idx.pop((dev_ptr, slot), None)
                self.unsupported_slots.add((dev_ptr, slot))
                log(f"Slot {slot}: no CID 0x00c3 thumb control; ignoring slot")
            return

        if msg[0] != REPORT_ID_LONG or length < 12 or not (1 <= slot <= 6):
            return

        # 3. Responses to our HID++ 2.0 queries
        if sub_or_feat == 0x00 and sw_id == SWID_FIND_1B04:
            feat_idx = msg[4]
            if feat_idx != 0:
                self.pending_reprog[(dev_ptr, slot)] = feat_idx
                self._divert_thumb(dev_ptr, slot, feat_idx, enable=True)
            else:
                self.unsupported_slots.add((dev_ptr, slot))
            return

        if sub_or_feat == 0x00 and sw_id == SWID_FIND_1D4B:
            feat_idx = msg[4]
            if feat_idx != 0:
                self.wireless_idx[(dev_ptr, slot)] = feat_idx
            return

        expected_reprog = self.reprog_idx.get((dev_ptr, slot)) or self.pending_reprog.get((dev_ptr, slot))
        if expected_reprog and sub_or_feat == expected_reprog and sw_id == SWID_SET_DIVERT:
            self.pending_reprog.pop((dev_ptr, slot), None)
            self.reprog_idx[(dev_ptr, slot)] = expected_reprog
            cid = (msg[4] << 8) | msg[5]
            log(f"Activated thumb rest button (slot {slot}, CID 0x{cid:04x}, flags 0x{msg[6]:02x})")
            if (dev_ptr, slot) not in self.wireless_idx:
                self._enqueue(dev_ptr, make_long_pkt(slot, 0x00, 0x00, SWID_FIND_1D4B, [0x1D, 0x4B]))
            return

        # 4. Unsolicited HID++ 2.0 events (sw_id == 0)
        if sw_id == 0:
            if (dev_ptr, slot) in self.unsupported_slots:
                return

            # 4a. WirelessDeviceStatus (0x1D4B) event 0: mouse woke up / requested reconfiguration
            if sub_or_feat == self.wireless_idx.get((dev_ptr, slot)) and func_or_evt == 0:
                self.thumb_pressed[(dev_ptr, slot)] = False
                fidx = self.reprog_idx.get((dev_ptr, slot))
                if fidx:
                    self._divert_thumb(dev_ptr, slot, fidx, enable=True)
                else:
                    self._probe_slot(dev_ptr, slot)
                return

            # 4b. ReprogControlsV4 (0x1B04) event 0: divertedButtonsEvent
            if sub_or_feat == self.reprog_idx.get((dev_ptr, slot)) and func_or_evt == 0:
                pressed_cids = {
                    (msg[4] << 8) | msg[5],
                    (msg[6] << 8) | msg[7],
                    (msg[8] << 8) | msg[9],
                    (msg[10] << 8) | msg[11],
                }
                is_down = CID_THUMB_GESTURE in pressed_cids
                was_down = self.thumb_pressed.get((dev_ptr, slot), False)
                self.thumb_pressed[(dev_ptr, slot)] = is_down
                if is_down and not was_down:
                    self._trigger_action()

    def run(self) -> int:
        mgr = iokit.IOHIDManagerCreate(None, 0)
        matching = make_matching_dict()
        iokit.IOHIDManagerSetDeviceMatching(mgr, matching)
        iokit.IOHIDManagerRegisterDeviceMatchingCallback(mgr, self._cb_attach, None)
        iokit.IOHIDManagerRegisterDeviceRemovalCallback(mgr, self._cb_remove, None)
        iokit.IOHIDManagerScheduleWithRunLoop(mgr, self.run_loop, self.run_loop_mode)

        observer = cf.CFRunLoopObserverCreate(
            None, kCFRunLoopBeforeWaiting, True, 0, self._cb_observer, None
        )
        cf.CFRunLoopAddObserver(self.run_loop, observer, self.run_loop_mode)

        rc = iokit.IOHIDManagerOpen(mgr, 0)
        if rc != 0:
            log(f"IOHIDManagerOpen failed: 0x{rc & 0xFFFFFFFF:08x}")
            return 1

        def _stop(signum: int, _frame: object) -> None:
            log(f"Received signal {signum}, stopping...")
            cf.CFRunLoopStop(self.run_loop)

        signal.signal(signal.SIGINT, _stop)
        signal.signal(signal.SIGTERM, _stop)

        log("mx-mission-control running (0 permissions needed, waiting for HID++ events)")
        cf.CFRunLoopRun()
        iokit.IOHIDManagerClose(mgr, 0)
        return 0


def set_diversion_oneshot(enable: bool) -> bool:
    """Synchronously set or clear 0x00C3 diversion and print status."""
    mgr = iokit.IOHIDManagerCreate(None, 0)
    iokit.IOHIDManagerSetDeviceMatching(mgr, make_matching_dict())
    dev_set = iokit.IOHIDManagerCopyDevices(mgr)
    if not dev_set:
        print("No Logi Bolt receiver (0x046d / 0xff00) found.")
        return False

    count = cf.CFSetGetCount(dev_set)
    devs = (ctypes.c_void_p * count)()
    cf.CFSetGetValues(dev_set, devs)
    mode = cfstr("kCFRunLoopDefaultMode")
    rx: list[bytes] = []

    @REPORT_CALLBACK
    def _on_rep(_ctx, _res, _snd, _rt, _rid, ptr, ln):
        rx.append(bytes(ptr[i] for i in range(ln)))

    updated = False
    for i in range(count):
        dev = devs[i]
        if iokit.IOHIDDeviceOpen(dev, 0) != 0:
            continue
        buf = (ctypes.c_uint8 * 64)()
        iokit.IOHIDDeviceRegisterInputReportCallback(dev, buf, 64, _on_rep, None)
        iokit.IOHIDDeviceScheduleWithRunLoop(dev, cf.CFRunLoopGetCurrent(), mode)

        def xfer(slot: int, feat: int, func: int, params: list[int]) -> bytes | None:
            rx.clear()
            pkt = make_long_pkt(slot, feat, func, 0x0D, params)
            arr = (ctypes.c_uint8 * LONG_LEN)(*pkt)
            if iokit.IOHIDDeviceSetReport(dev, kIOHIDReportTypeOutput, REPORT_ID_LONG, arr, LONG_LEN) != 0:
                return None
            deadline = time.time() + 0.3
            while time.time() < deadline:
                cf.CFRunLoopRunInMode(mode, 0.02, True)
                for m in list(rx):
                    rx.remove(m)
                    if len(m) >= 4 and m[1] == slot:
                        if m[2] == feat and (m[3] & 0x0F) == 0x0D:
                            return m
                        if m[2] in (0x8F, 0xFF):
                            return m
            return None

        for slot in range(1, 7):
            r = xfer(slot, 0x00, 0x00, [0x1B, 0x04])
            if r and len(r) >= 6 and r[2] == 0x00 and r[4] != 0:
                fidx = r[4]
                bflags = 0x03 if enable else 0x02
                set_res = xfer(slot, fidx, 0x03, [0x00, 0xC3, bflags, 0x00, 0x00])
                if not set_res or set_res[2] in (0x8F, 0xFF):
                    continue
                rep = xfer(slot, fidx, 0x02, [0x00, 0xC3])
                diverted = bool(rep and len(rep) >= 7 and rep[2] == fidx and (rep[6] & 0x01))
                print(f"Slot {slot}: Feature 0x1B04 idx=0x{fidx:02x}, thumb CID 0x00c3 diverted={diverted}")
                updated = True
        iokit.IOHIDDeviceClose(dev, 0)
    return updated


def check_status() -> int:
    uid = os.getuid()
    res = subprocess.run(
        ["/bin/launchctl", "print", f"gui/{uid}/{LAUNCH_AGENT_LABEL}"],
        capture_output=True,
        text=True,
    )
    if res.returncode == 0:
        print(f"LaunchAgent: LOADED ({LAUNCH_AGENT_PATH})")
        for line in res.stdout.splitlines():
            if any(k in line for k in ("state =", "pid =", "last exit code =")):
                print(" ", line.strip())
    else:
        print("LaunchAgent: NOT LOADED")

    mgr = iokit.IOHIDManagerCreate(None, 0)
    iokit.IOHIDManagerSetDeviceMatching(mgr, make_matching_dict())
    dev_set = iokit.IOHIDManagerCopyDevices(mgr)
    iface_count = cf.CFSetGetCount(dev_set) if dev_set else 0
    if iface_count == 0:
        print("Receiver:    NOT FOUND (or sandboxed)")
        return 0
    unit = "interface" if iface_count == 1 else "interfaces"
    print(f"Receiver:    CONNECTED ({iface_count} HID++ {unit})")
    if LOG_PATH.exists():
        lines = LOG_PATH.read_text(errors="replace").splitlines()[-10:]
        if lines:
            print("Recent logs:")
            for ln in lines:
                print(" ", ln)
    return 0


def install_agent(action: str) -> int:
    script_path = str(Path(__file__).resolve())
    LAUNCH_AGENT_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

    plist = {
        "Label": LAUNCH_AGENT_LABEL,
        "ProgramArguments": ["/usr/bin/python3", script_path, "run", "--action", action],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ProcessType": "Interactive",
        "StandardOutPath": str(LOG_PATH),
        "StandardErrorPath": str(LOG_PATH),
    }
    LAUNCH_AGENT_PATH.write_bytes(plistlib.dumps(plist))

    uid = os.getuid()
    subprocess.run(["/bin/launchctl", "bootout", f"gui/{uid}/{LAUNCH_AGENT_LABEL}"], capture_output=True)
    res = None
    for attempt in range(10):
        res = subprocess.run(
            ["/bin/launchctl", "bootstrap", f"gui/{uid}", str(LAUNCH_AGENT_PATH)],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0:
            break
        time.sleep(0.15)
    assert res is not None
    if res.returncode != 0:
        print(f"launchctl bootstrap failed: {res.stderr.strip()}", file=sys.stderr)
        return res.returncode
    print(f"Installed and started {LAUNCH_AGENT_LABEL}")
    print(f"Plist: {LAUNCH_AGENT_PATH}")
    print(f"Logs:  {LOG_PATH}")
    return 0


def uninstall_agent() -> int:
    uid = os.getuid()
    subprocess.run(["/bin/launchctl", "bootout", f"gui/{uid}/{LAUNCH_AGENT_LABEL}"], capture_output=True)
    if LAUNCH_AGENT_PATH.exists():
        LAUNCH_AGENT_PATH.unlink()
        print(f"Removed {LAUNCH_AGENT_PATH}")
    set_diversion_oneshot(enable=False)
    print(f"Uninstalled {LAUNCH_AGENT_LABEL} and restored default thumb button state.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="mx_mission_control.py",
        description=(
            "Map the Logitech MX Master 3S thumb rest button (CID 0x00c3) to macOS "
            "Mission Control with zero TCC permissions and zero dependencies."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="cmd")

    action_help = "macOS Dock action to trigger on thumb button press (default: %(default)s)"

    p_run = sub.add_parser("run", help="Run the HID++ listener in the foreground")
    p_run.add_argument("--action", choices=list(DOCK_ACTIONS), default="mission-control", help=action_help)

    p_inst = sub.add_parser("install", help="Install and start the user LaunchAgent")
    p_inst.add_argument("--action", choices=list(DOCK_ACTIONS), default="mission-control", help=action_help)

    sub.add_parser("uninstall", help="Stop and remove the user LaunchAgent and reset mouse state")
    sub.add_parser("status", help="Show LaunchAgent, receiver, and recent log status")

    p_test = sub.add_parser("trigger-test", help="Trigger the configured Dock action once")
    p_test.add_argument("--action", choices=list(DOCK_ACTIONS), default="mission-control", help=action_help)

    args = parser.parse_args()
    cmd = args.cmd or "run"

    if cmd == "run":
        return MXThumbDaemon(action_name=getattr(args, "action", "mission-control")).run()
    if cmd == "install":
        return install_agent(args.action)
    if cmd == "uninstall":
        return uninstall_agent()
    if cmd == "status":
        return check_status()
    if cmd == "trigger-test":
        rc = app_services.CoreDockSendNotification(cfstr(DOCK_ACTIONS[args.action]), None)
        if rc != 0:
            print(f"CoreDockSendNotification failed (rc={rc})", file=sys.stderr)
            return 1
        print(f"Triggered {args.action}.")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
