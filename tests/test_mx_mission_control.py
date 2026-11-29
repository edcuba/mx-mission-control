from __future__ import annotations

import contextlib
import ctypes
import importlib.util
import io
import os
import plistlib
import select
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import mx_mission_control as mx

PROBE_SCRIPT = REPO_ROOT / ".agents" / "skills" / "mx-master-hidpp" / "scripts" / "probe_hidpp.py"


def _load_probe_module():
    spec = importlib.util.spec_from_file_location("probe_hidpp", PROBE_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


probe = _load_probe_module()


def _pad_report(prefix: list[int], total_len: int = mx.LONG_LEN) -> bytes:
    if len(prefix) > total_len:
        raise ValueError(f"prefix length {len(prefix)} exceeds total_len {total_len}")
    return bytes(prefix + [0] * (total_len - len(prefix)))


def _deliver_report(
    daemon: mx.MXThumbDaemon,
    ctx: int | None,
    payload: bytes,
    *,
    result: int = 0,
    length: int | None = None,
) -> None:
    buf = (ctypes.c_uint8 * len(payload))(*payload)
    ptr = ctypes.cast(buf, ctypes.POINTER(ctypes.c_uint8))
    rid = payload[0] if payload else 0
    daemon._on_input_report(
        ctx,
        result,
        None,
        0,
        rid,
        ptr,
        len(payload) if length is None else length,
    )


class TestABISafety(unittest.TestCase):
    def test_cfrunlooptimercreate_flags_argtype_is_c_ulong(self) -> None:
        argtypes = mx.cf.CFRunLoopTimerCreate.argtypes
        self.assertEqual(len(argtypes), 7)
        self.assertIs(argtypes[3], ctypes.c_ulong)
        self.assertIs(mx.cf.CFRunLoopTimerCreate.restype, mx.CFRunLoopTimerRef)

    def test_make_matching_dict_valid_and_releasable(self) -> None:
        cf_local = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cf_local.CFDictionaryGetCount.restype = ctypes.c_long
        cf_local.CFDictionaryGetCount.argtypes = [ctypes.c_void_p]
        cf_local.CFDictionaryGetValue.restype = ctypes.c_void_p
        cf_local.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

        matching = mx.make_matching_dict()
        self.assertTrue(matching)
        try:
            self.assertEqual(cf_local.CFDictionaryGetCount(matching), 3)
            expected = {
                "VendorID": mx.LOGITECH_VID,
                "PrimaryUsagePage": mx.VENDOR_USAGE_PAGE,
                "PrimaryUsage": mx.HIDPP_SHORT_USAGE,
            }
            for key_name, expected_val in expected.items():
                key_ref = mx.cfstr(key_name)
                try:
                    val_ref = cf_local.CFDictionaryGetValue(matching, key_ref)
                    self.assertTrue(val_ref, f"Missing key {key_name}")
                    out = ctypes.c_int32(0)
                    ok = mx.cf.CFNumberGetValue(val_ref, mx.kCFNumberSInt32Type, ctypes.byref(out))
                    self.assertTrue(ok)
                    self.assertEqual(out.value, expected_val)
                finally:
                    mx._cf_release(key_ref)
        finally:
            mx._cf_release(matching)

    def test_probe_make_vendor_matching_dict_valid_and_releasable(self) -> None:
        cf_local = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cf_local.CFDictionaryGetCount.restype = ctypes.c_long
        cf_local.CFDictionaryGetCount.argtypes = [ctypes.c_void_p]
        cf_local.CFDictionaryGetValue.restype = ctypes.c_void_p
        cf_local.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

        matching = probe.make_vendor_matching_dict(probe.LOGITECH_VID)
        self.assertTrue(matching)
        try:
            self.assertEqual(cf_local.CFDictionaryGetCount(matching), 1)
            key_ref = probe.cfstr("VendorID")
            try:
                val_ref = cf_local.CFDictionaryGetValue(matching, key_ref)
                self.assertTrue(val_ref)
                out = ctypes.c_int32(0)
                ok = probe.cf.CFNumberGetValue(val_ref, probe.kCFNumberSInt32Type, ctypes.byref(out))
                self.assertTrue(ok)
                self.assertEqual(out.value, probe.LOGITECH_VID)
            finally:
                probe.cf.CFRelease(key_ref)
        finally:
            probe.cf.CFRelease(matching)


class _DaemonTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.daemon = mx.MXThumbDaemon(action_name="mission-control")
        self.dev_ptr = 0x1000
        self.daemon.dev_buffers[self.dev_ptr] = (ctypes.c_uint8 * 64)()

    def tearDown(self) -> None:
        self.daemon.timeout_timer = None
        mx._cf_release(self.daemon.dock_notif_str)
        self.daemon.dock_notif_str = None


class TestHIDPPStateMachine(_DaemonTestCase):
    def test_on_input_report_guards(self) -> None:
        valid_pkt = _pad_report([mx.REPORT_ID_LONG, 1, 0x00, mx.SWID_FIND_1B04, 0x08])
        buf = (ctypes.c_uint8 * len(valid_pkt))(*valid_pkt)
        valid_ptr = ctypes.cast(buf, ctypes.POINTER(ctypes.c_uint8))
        null_ptr = ctypes.POINTER(ctypes.c_uint8)()

        with mock.patch.object(self.daemon, "_trigger_action") as mock_trigger:
            # Non-zero result
            self.daemon._on_input_report(self.dev_ptr, -1, None, 0, mx.REPORT_ID_LONG, valid_ptr, len(valid_pkt))
            # NULL report_ptr (None and typed NULL pointer)
            self.daemon._on_input_report(self.dev_ptr, 0, None, 0, mx.REPORT_ID_LONG, None, len(valid_pkt))
            self.daemon._on_input_report(self.dev_ptr, 0, None, 0, mx.REPORT_ID_LONG, null_ptr, len(valid_pkt))
            # length < 4
            self.daemon._on_input_report(self.dev_ptr, 0, None, 0, mx.REPORT_ID_LONG, valid_ptr, 0)
            self.daemon._on_input_report(self.dev_ptr, 0, None, 0, mx.REPORT_ID_LONG, valid_ptr, 3)
            # length > 64
            self.daemon._on_input_report(self.dev_ptr, 0, None, 0, mx.REPORT_ID_LONG, valid_ptr, 65)
            # missing ctx (None and 0)
            self.daemon._on_input_report(None, 0, None, 0, mx.REPORT_ID_LONG, valid_ptr, len(valid_pkt))
            self.daemon._on_input_report(0, 0, None, 0, mx.REPORT_ID_LONG, valid_ptr, len(valid_pkt))
            # detached dev_ptr not in dev_buffers
            self.daemon._on_input_report(0xDEAD, 0, None, 0, mx.REPORT_ID_LONG, valid_ptr, len(valid_pkt))

            mock_trigger.assert_not_called()

        self.assertEqual(len(self.daemon.tx_queue), 0)
        self.assertEqual(self.daemon.pending_reprog, {})
        self.assertEqual(self.daemon.reprog_idx, {})
        self.assertEqual(self.daemon.unsupported_slots, set())
        self.assertEqual(self.daemon.thumb_pressed, {})

    def test_1b04_discovery_diversion_and_1d4b_query(self) -> None:
        slot = 2
        feat_1b04 = 0x08
        feat_1d4b = 0x05

        # 1. Reply to SWID_FIND_1B04
        reply_1b04 = _pad_report([mx.REPORT_ID_LONG, slot, 0x00, (0x00 << 4) | mx.SWID_FIND_1B04, feat_1b04])
        _deliver_report(self.daemon, self.dev_ptr, reply_1b04)

        self.assertEqual(self.daemon.pending_reprog[(self.dev_ptr, slot)], feat_1b04)
        self.assertNotIn((self.dev_ptr, slot), self.daemon.reprog_idx)
        expected_divert = mx.make_long_pkt(
            slot, feat_1b04, 0x03, mx.SWID_SET_DIVERT, [0x00, 0xC3, 0x03, 0x00, 0x00]
        )
        self.assertEqual(list(self.daemon.tx_queue), [(self.dev_ptr, expected_divert)])
        self.daemon.tx_queue.clear()

        # 2. Reply to SWID_SET_DIVERT with func_or_evt == 0x03
        reply_divert = _pad_report(
            [mx.REPORT_ID_LONG, slot, feat_1b04, (0x03 << 4) | mx.SWID_SET_DIVERT, 0x00, 0xC3, 0x03]
        )
        with mock.patch.object(mx, "log"):
            _deliver_report(self.daemon, self.dev_ptr, reply_divert)

        self.assertNotIn((self.dev_ptr, slot), self.daemon.pending_reprog)
        self.assertEqual(self.daemon.reprog_idx[(self.dev_ptr, slot)], feat_1b04)
        expected_1d4b = mx.make_long_pkt(slot, 0x00, 0x00, mx.SWID_FIND_1D4B, [0x1D, 0x4B])
        self.assertEqual(list(self.daemon.tx_queue), [(self.dev_ptr, expected_1d4b)])

        # 3. Reply to SWID_FIND_1D4B
        reply_1d4b = _pad_report([mx.REPORT_ID_LONG, slot, 0x00, (0x00 << 4) | mx.SWID_FIND_1D4B, feat_1d4b])
        _deliver_report(self.daemon, self.dev_ptr, reply_1d4b)
        self.assertEqual(self.daemon.wireless_idx[(self.dev_ptr, slot)], feat_1d4b)

    def test_set_divert_reply_with_wrong_func_ignored(self) -> None:
        slot = 1
        feat_1b04 = 0x08
        self.daemon.pending_reprog[(self.dev_ptr, slot)] = feat_1b04

        wrong_func_reply = _pad_report(
            [mx.REPORT_ID_LONG, slot, feat_1b04, (0x02 << 4) | mx.SWID_SET_DIVERT, 0x00, 0xC3, 0x03]
        )
        with mock.patch.object(mx, "log") as mock_log:
            _deliver_report(self.daemon, self.dev_ptr, wrong_func_reply)

        mock_log.assert_not_called()
        self.assertEqual(self.daemon.pending_reprog[(self.dev_ptr, slot)], feat_1b04)
        self.assertNotIn((self.dev_ptr, slot), self.daemon.reprog_idx)
        self.assertEqual(len(self.daemon.tx_queue), 0)

    def test_keyboard_slot_err_invalid_argument_cached_and_skipped(self) -> None:
        slot = 3
        feat_1b04 = 0x09
        self.daemon.pending_reprog[(self.dev_ptr, slot)] = feat_1b04
        self.daemon.inflight = (self.dev_ptr, slot)

        err_pkt = _pad_report(
            [mx.REPORT_ID_LONG, slot, 0xFF, feat_1b04, (0x03 << 4) | mx.SWID_SET_DIVERT, 0x02]
        )
        with mock.patch.object(mx, "log"):
            _deliver_report(self.daemon, self.dev_ptr, err_pkt)

        self.assertIsNone(self.daemon.inflight)
        self.assertNotIn((self.dev_ptr, slot), self.daemon.pending_reprog)
        self.assertNotIn((self.dev_ptr, slot), self.daemon.reprog_idx)
        self.assertIn((self.dev_ptr, slot), self.daemon.unsupported_slots)

        # Subsequent _probe_slot is skipped
        self.daemon._probe_slot(self.dev_ptr, slot)
        self.assertEqual(len(self.daemon.tx_queue), 0)

        # Subsequent 0x41 wake notification with same/zero WPID is skipped
        wake_pkt = bytes([mx.REPORT_ID_SHORT, slot, 0x41, 0x00, 0x00, 0x69, 0xB3])
        _deliver_report(self.daemon, self.dev_ptr, wake_pkt)
        self.assertEqual(len(self.daemon.tx_queue), 0)

    def test_connection_0x41_different_wpid_invalidates_cache_and_reprobes(self) -> None:
        slot = 2
        self.daemon.slot_wpid[(self.dev_ptr, slot)] = 0xB369
        self.daemon.unsupported_slots.add((self.dev_ptr, slot))
        self.daemon.reprog_idx[(self.dev_ptr, slot)] = 0x09
        self.daemon.wireless_idx[(self.dev_ptr, slot)] = 0x05
        self.daemon.pending_reprog[(self.dev_ptr, slot)] = 0x09
        self.daemon.thumb_pressed[(self.dev_ptr, slot)] = True

        # New device paired in slot with WPID 0xB034 (little-endian: 0x34, 0xB0), link online
        conn_pkt = bytes([mx.REPORT_ID_SHORT, slot, 0x41, 0x00, 0x00, 0x34, 0xB0])
        _deliver_report(self.daemon, self.dev_ptr, conn_pkt)

        self.assertEqual(self.daemon.slot_wpid[(self.dev_ptr, slot)], 0xB034)
        self.assertNotIn((self.dev_ptr, slot), self.daemon.unsupported_slots)
        self.assertNotIn((self.dev_ptr, slot), self.daemon.reprog_idx)
        self.assertNotIn((self.dev_ptr, slot), self.daemon.wireless_idx)
        self.assertNotIn((self.dev_ptr, slot), self.daemon.pending_reprog)
        self.assertFalse(self.daemon.thumb_pressed[(self.dev_ptr, slot)])

        expected_probe = mx.make_long_pkt(slot, 0x00, 0x00, mx.SWID_FIND_1B04, [0x1B, 0x04])
        self.assertEqual(list(self.daemon.tx_queue), [(self.dev_ptr, expected_probe)])

    def test_wireless_status_1d4b_event0_resets_thumb_and_rediverts(self) -> None:
        slot = 1
        feat_1b04 = 0x08
        feat_1d4b = 0x05
        self.daemon.reprog_idx[(self.dev_ptr, slot)] = feat_1b04
        self.daemon.wireless_idx[(self.dev_ptr, slot)] = feat_1d4b
        self.daemon.thumb_pressed[(self.dev_ptr, slot)] = True

        # Unsolicited WirelessDeviceStatus event 0 (func_or_evt=0, sw_id=0)
        wake_evt = _pad_report([mx.REPORT_ID_LONG, slot, feat_1d4b, 0x00, 0x01, 0x01, 0x01])
        _deliver_report(self.daemon, self.dev_ptr, wake_evt)

        self.assertFalse(self.daemon.thumb_pressed[(self.dev_ptr, slot)])
        expected_divert = mx.make_long_pkt(
            slot, feat_1b04, 0x03, mx.SWID_SET_DIVERT, [0x00, 0xC3, 0x03, 0x00, 0x00]
        )
        self.assertEqual(list(self.daemon.tx_queue), [(self.dev_ptr, expected_divert)])

    def test_diverted_buttons_event_edge_detection(self) -> None:
        slot = 1
        feat_1b04 = 0x08
        self.daemon.reprog_idx[(self.dev_ptr, slot)] = feat_1b04

        with mock.patch.object(self.daemon, "_trigger_action") as mock_trigger:
            # Press 0x00C3 -> triggers once
            press1 = _pad_report([mx.REPORT_ID_LONG, slot, feat_1b04, 0x00, 0x00, 0xC3])
            _deliver_report(self.daemon, self.dev_ptr, press1)
            self.assertEqual(mock_trigger.call_count, 1)
            self.assertTrue(self.daemon.thumb_pressed[(self.dev_ptr, slot)])

            # Repeat while held (with another button also pressed) -> ignored
            held = _pad_report([mx.REPORT_ID_LONG, slot, feat_1b04, 0x00, 0x00, 0x52, 0x00, 0xC3])
            _deliver_report(self.daemon, self.dev_ptr, held)
            self.assertEqual(mock_trigger.call_count, 1)
            self.assertTrue(self.daemon.thumb_pressed[(self.dev_ptr, slot)])

            # Release -> re-arms without triggering
            release = _pad_report([mx.REPORT_ID_LONG, slot, feat_1b04, 0x00, 0x00, 0x00])
            _deliver_report(self.daemon, self.dev_ptr, release)
            self.assertEqual(mock_trigger.call_count, 1)
            self.assertFalse(self.daemon.thumb_pressed[(self.dev_ptr, slot)])

            # Press again in 4th CID slot (bytes 10..11) -> triggers again
            press2 = _pad_report(
                [mx.REPORT_ID_LONG, slot, feat_1b04, 0x00, 0, 0, 0, 0, 0, 0, 0x00, 0xC3]
            )
            _deliver_report(self.daemon, self.dev_ptr, press2)
            self.assertEqual(mock_trigger.call_count, 2)
            self.assertTrue(self.daemon.thumb_pressed[(self.dev_ptr, slot)])


class TestTXQueueAndDeviceLifecycle(_DaemonTestCase):
    def test_enqueue_deduplicates_identical_entries(self) -> None:
        pkt1 = mx.make_long_pkt(1, 0x00, 0x00, mx.SWID_FIND_1B04, [0x1B, 0x04])
        pkt2 = mx.make_long_pkt(2, 0x00, 0x00, mx.SWID_FIND_1B04, [0x1B, 0x04])

        self.daemon._enqueue(self.dev_ptr, pkt1)
        self.daemon._enqueue(self.dev_ptr, pkt1)
        self.daemon._enqueue(self.dev_ptr, pkt2)
        self.daemon._enqueue(0x2000, pkt1)

        self.assertEqual(
            list(self.daemon.tx_queue),
            [(self.dev_ptr, pkt1), (self.dev_ptr, pkt2), (0x2000, pkt1)],
        )

    def test_flush_next_tx_serializes_and_advances_on_timeout(self) -> None:
        pkt1 = mx.make_long_pkt(1, 0x00, 0x00, mx.SWID_FIND_1B04, [0x1B, 0x04])
        pkt2 = mx.make_long_pkt(2, 0x00, 0x00, mx.SWID_FIND_1B04, [0x1B, 0x04])
        self.daemon._enqueue(self.dev_ptr, pkt1)
        self.daemon._enqueue(self.dev_ptr, pkt2)

        with mock.patch.object(mx.iokit, "IOHIDDeviceSetReport", return_value=0) as mock_set_report, \
             mock.patch.object(mx.cf, "CFAbsoluteTimeGetCurrent", return_value=1000.0), \
             mock.patch.object(mx.cf, "CFRunLoopTimerCreate", side_effect=[0xAAA1, 0xAAA2]) as mock_timer_create, \
             mock.patch.object(mx.cf, "CFRunLoopAddTimer") as mock_add_timer, \
             mock.patch.object(mx.cf, "CFRunLoopTimerInvalidate") as mock_invalidate, \
             mock.patch.object(mx.cf, "CFRelease") as mock_release:
            self.daemon._flush_next_tx()
            self.assertEqual(mock_set_report.call_count, 1)
            self.assertEqual(self.daemon.inflight, (self.dev_ptr, 1))
            self.assertEqual(self.daemon.timeout_timer, 0xAAA1)
            self.assertEqual(len(self.daemon.tx_queue), 1)
            mock_add_timer.assert_called_once_with(self.daemon.run_loop, 0xAAA1, self.daemon.run_loop_mode)

            # Calling flush while inflight must not send second packet
            self.daemon._flush_next_tx()
            self.assertEqual(mock_set_report.call_count, 1)

            # Timeout clears first timer and flushes second packet
            self.daemon._on_tx_timeout(0xAAA1, None)
            mock_invalidate.assert_called_once_with(0xAAA1)
            mock_release.assert_called_once_with(0xAAA1)
            self.assertEqual(mock_set_report.call_count, 2)
            self.assertEqual(self.daemon.inflight, (self.dev_ptr, 2))
            self.assertEqual(self.daemon.timeout_timer, 0xAAA2)
            self.assertEqual(mock_timer_create.call_count, 2)

    def test_flush_next_tx_logs_rate_limited_errors_and_never_sticks_inflight(self) -> None:
        pkts = [mx.make_long_pkt(s, 0x00, 0x00, mx.SWID_FIND_1B04, [0x1B, 0x04]) for s in (1, 2, 3)]
        for p in pkts:
            self.daemon._enqueue(self.dev_ptr, p)

        with mock.patch.object(mx.iokit, "IOHIDDeviceSetReport", return_value=-536870212), \
             mock.patch.object(mx.time, "monotonic", side_effect=[100.0, 100.5, 101.0, 105.0]), \
             mock.patch.object(mx, "log") as mock_log:
            self.daemon._flush_next_tx()
            self.assertIsNone(self.daemon.inflight)
            self.assertEqual(len(self.daemon.tx_queue), 0)
            self.assertEqual(mock_log.call_count, 1)
            self.assertIn("0xe00002bc", mock_log.call_args_list[0].args[0])
            self.assertEqual(self.daemon._suppressed_tx_errs, 2)

            # After 5.0s, next error logs again with suppressed count
            self.daemon._enqueue(
                self.dev_ptr, mx.make_long_pkt(4, 0x00, 0x00, mx.SWID_FIND_1B04, [0x1B, 0x04])
            )
            self.daemon._flush_next_tx()
            self.assertIsNone(self.daemon.inflight)
            self.assertEqual(mock_log.call_count, 2)
            self.assertIn("(2 suppressed)", mock_log.call_args_list[1].args[0])
            self.assertEqual(self.daemon._suppressed_tx_errs, 0)

    def test_on_device_removed_unregisters_before_freeing_and_clears_state(self) -> None:
        other_dev = 0x2000
        self.daemon.dev_buffers[other_dev] = (ctypes.c_uint8 * 64)()

        pkt_dev = mx.make_long_pkt(1, 0x00, 0x00, mx.SWID_FIND_1B04, [0x1B, 0x04])
        pkt_other = mx.make_long_pkt(2, 0x00, 0x00, mx.SWID_FIND_1B04, [0x1B, 0x04])
        self.daemon._enqueue(self.dev_ptr, pkt_dev)
        self.daemon._enqueue(other_dev, pkt_other)

        self.daemon.inflight = (self.dev_ptr, 1)
        self.daemon.timeout_timer = 0x8888

        for dev in (self.dev_ptr, other_dev):
            self.daemon.pending_reprog[(dev, 1)] = 0x08
            self.daemon.reprog_idx[(dev, 2)] = 0x08
            self.daemon.wireless_idx[(dev, 2)] = 0x05
            self.daemon.unsupported_slots.add((dev, 3))
            self.daemon.slot_wpid[(dev, 2)] = 0xB034
            self.daemon.thumb_pressed[(dev, 2)] = True

        buffer_alive_during_unregister = False

        def _check_unregister(dev, buf, length, cb, ctx):
            nonlocal buffer_alive_during_unregister
            buffer_alive_during_unregister = dev in self.daemon.dev_buffers
            self.assertEqual(dev, self.dev_ptr)
            self.assertIsNone(buf)
            self.assertEqual(length, 0)
            self.assertIs(cb, mx.NULL_REPORT_CALLBACK)
            self.assertIsNone(ctx)

        with mock.patch.object(
                mx.iokit, "IOHIDDeviceRegisterInputReportCallback", side_effect=_check_unregister
             ) as mock_unreg, \
             mock.patch.object(mx.cf, "CFRunLoopTimerInvalidate") as mock_invalidate, \
             mock.patch.object(mx.cf, "CFRelease") as mock_release, \
             mock.patch.object(mx, "log"):
            self.daemon._on_device_removed(None, 0, None, self.dev_ptr)

        mock_unreg.assert_called_once()
        self.assertTrue(buffer_alive_during_unregister)
        self.assertNotIn(self.dev_ptr, self.daemon.dev_buffers)
        self.assertIn(other_dev, self.daemon.dev_buffers)

        mock_invalidate.assert_called_once_with(0x8888)
        mock_release.assert_called_once_with(0x8888)
        self.assertIsNone(self.daemon.timeout_timer)
        self.assertIsNone(self.daemon.inflight)

        self.assertEqual(list(self.daemon.tx_queue), [(other_dev, pkt_other)])

        for s in range(1, 7):
            self.assertNotIn((self.dev_ptr, s), self.daemon.pending_reprog)
            self.assertNotIn((self.dev_ptr, s), self.daemon.reprog_idx)
            self.assertNotIn((self.dev_ptr, s), self.daemon.wireless_idx)
            self.assertNotIn((self.dev_ptr, s), self.daemon.unsupported_slots)
            self.assertNotIn((self.dev_ptr, s), self.daemon.slot_wpid)
            self.assertNotIn((self.dev_ptr, s), self.daemon.thumb_pressed)

        # Other device state must remain intact
        self.assertEqual(self.daemon.pending_reprog[(other_dev, 1)], 0x08)
        self.assertEqual(self.daemon.reprog_idx[(other_dev, 2)], 0x08)
        self.assertEqual(self.daemon.wireless_idx[(other_dev, 2)], 0x05)
        self.assertIn((other_dev, 3), self.daemon.unsupported_slots)
        self.assertEqual(self.daemon.slot_wpid[(other_dev, 2)], 0xB034)
        self.assertTrue(self.daemon.thumb_pressed[(other_dev, 2)])


class TestTriggerActionAndFallback(unittest.TestCase):
    def test_trigger_action_uses_coredock_spi_when_available(self) -> None:
        daemon = mx.MXThumbDaemon(action_name="mission-control")
        self.addCleanup(lambda: mx._cf_release(daemon.dock_notif_str))

        mock_spi = mock.Mock(return_value=0)
        with mock.patch.object(mx, "_get_core_dock_send_notification", return_value=mock_spi), \
             mock.patch.object(mx.subprocess, "Popen") as mock_popen:
            daemon._trigger_action()

        mock_spi.assert_called_once_with(daemon.dock_notif_str, None)
        mock_popen.assert_not_called()

    def test_trigger_action_fallback_and_zombie_reaping(self) -> None:
        cases = [
            ("mission-control", [], mock.Mock(return_value=-1)),
            ("app-expose", ["--args", "2"], None),
            ("show-desktop", ["--args", "1"], mock.Mock(return_value=1)),
        ]
        for action_name, expected_extra_args, spi_return in cases:
            with self.subTest(action=action_name):
                daemon = mx.MXThumbDaemon(action_name=action_name)
                self.addCleanup(lambda d=daemon: mx._cf_release(d.dock_notif_str))

                proc1 = mock.Mock()
                proc1.poll.return_value = 0  # already exited when reaped
                proc2 = mock.Mock()
                proc2.poll.return_value = None  # still running when reaped

                with mock.patch.object(mx, "_get_core_dock_send_notification", return_value=spi_return), \
                     mock.patch.object(mx.subprocess, "Popen", side_effect=[proc1, proc2]) as mock_popen, \
                     mock.patch.object(mx, "log"):
                    daemon._trigger_action()
                    self.assertEqual(daemon._fallback_procs, [proc1])

                    daemon._trigger_action()
                    # proc1 polled and reaped; proc2 retained
                    proc1.poll.assert_called_once_with()
                    self.assertEqual(daemon._fallback_procs, [proc2])

                    # Reap again once proc2 finishes
                    proc2.poll.return_value = 0
                    daemon._reap_fallback_procs()
                    self.assertEqual(daemon._fallback_procs, [])

                expected_cmd = [
                    "/usr/bin/open",
                    "-a",
                    "/System/Applications/Mission Control.app",
                    *expected_extra_args,
                ]
                for call in mock_popen.call_args_list:
                    self.assertEqual(call.args[0], expected_cmd)
                    self.assertEqual(call.kwargs["stdout"], subprocess.DEVNULL)
                    self.assertEqual(call.kwargs["stderr"], subprocess.DEVNULL)


class TestInstallAgentAndLogTail(unittest.TestCase):
    def test_install_agent_writes_0600_plist_and_does_not_follow_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plist_path = root / "LaunchAgents" / f"{mx.LAUNCH_AGENT_LABEL}.plist"
            log_path = root / "Logs" / "mx-mission-control.log"
            plist_path.parent.mkdir(parents=True, exist_ok=True)

            # Pre-plant a symlink at LAUNCH_AGENT_PATH pointing to a victim file
            victim = root / "victim.txt"
            victim.write_text("DO NOT OVERWRITE", encoding="utf-8")
            os.symlink(victim, plist_path)

            completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            with mock.patch.object(mx, "LAUNCH_AGENT_PATH", plist_path), \
                 mock.patch.object(mx, "LOG_PATH", log_path), \
                 mock.patch.object(mx.subprocess, "run", return_value=completed) as mock_run, \
                 contextlib.redirect_stdout(stdout_buf), \
                 contextlib.redirect_stderr(stderr_buf):
                rc = mx.install_agent("app-expose")

            self.assertEqual(rc, 0)
            # Symlink target must be untouched; plist_path must now be a regular 0600 file
            self.assertEqual(victim.read_text(encoding="utf-8"), "DO NOT OVERWRITE")
            self.assertFalse(plist_path.is_symlink())
            self.assertTrue(plist_path.is_file())
            self.assertEqual(stat.S_IMODE(plist_path.stat().st_mode), 0o600)

            plist_data = plistlib.loads(plist_path.read_bytes())
            self.assertEqual(plist_data["Label"], mx.LAUNCH_AGENT_LABEL)
            self.assertEqual(
                plist_data["ProgramArguments"],
                [
                    "/usr/bin/python3",
                    "-I",
                    str(Path(mx.__file__).resolve()),
                    "run",
                    "--action",
                    "app-expose",
                ],
            )
            self.assertTrue(plist_data["RunAtLoad"])
            self.assertTrue(plist_data["KeepAlive"])
            self.assertEqual(plist_data["ProcessType"], "Interactive")
            self.assertEqual(plist_data["StandardOutPath"], str(log_path))
            self.assertEqual(plist_data["StandardErrorPath"], str(log_path))

            uid = os.getuid()
            self.assertEqual(mock_run.call_count, 2)
            self.assertEqual(
                mock_run.call_args_list[0].args[0],
                ["/bin/launchctl", "bootout", f"gui/{uid}/{mx.LAUNCH_AGENT_LABEL}"],
            )
            self.assertEqual(
                mock_run.call_args_list[1].args[0],
                ["/bin/launchctl", "bootstrap", f"gui/{uid}", str(plist_path)],
            )

    def test_read_tail_lines_missing_small_and_large_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # Missing file
            self.assertEqual(mx._read_tail_lines(root / "does-not-exist.log"), [])

            # Small file
            small = root / "small.log"
            small.write_text("line1\nline2\nline3\n", encoding="utf-8")
            self.assertEqual(mx._read_tail_lines(small, max_lines=10), ["line1", "line2", "line3"])
            self.assertEqual(mx._read_tail_lines(small, max_lines=2), ["line2", "line3"])

            # Large file exceeding max_bytes: drops partial first line in tail window
            large = root / "large.log"
            all_lines = [f"entry-{i:04d}-payload-0123456789" for i in range(200)]
            large.write_text("\n".join(all_lines) + "\n", encoding="utf-8")
            tail = mx._read_tail_lines(large, max_lines=5, max_bytes=200)
            self.assertEqual(tail, all_lines[-5:])

            # Large file where max_bytes splits mid-line on a single long line
            single_long = root / "single.log"
            single_long.write_text("A" * 500, encoding="utf-8")
            self.assertEqual(mx._read_tail_lines(single_long, max_lines=5, max_bytes=64), ["A" * 64])


class TestSignalResponsiveness(unittest.TestCase):
    def test_sigterm_stops_cfrunloop_cleanly_within_2_seconds(self) -> None:
        proc = subprocess.Popen(
            ["/usr/bin/python3", "-I", str(REPO_ROOT / "mx_mission_control.py"), "run"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert proc.stdout is not None
            ready, _, _ = select.select([proc.stdout], [], [], 5.0)
            self.assertTrue(ready, "Daemon did not print ready message within 5 seconds")
            ready_line = proc.stdout.readline()
            self.assertIn("mx-mission-control running", ready_line)

            t0 = time.monotonic()
            proc.send_signal(signal.SIGTERM)
            rc = proc.wait(timeout=2.0)
            elapsed = time.monotonic() - t0

            remaining_out, remaining_err = proc.communicate(timeout=2.0)
            self.assertEqual(rc, 0, f"Expected exit code 0, got {rc}; stderr={remaining_err!r}")
            self.assertLess(elapsed, 2.0)
            self.assertIn(f"Received signal {signal.SIGTERM.value}, stopping...", remaining_out)
            self.assertEqual(remaining_err, "")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2.0)


class TestProbeHidppHelpers(unittest.TestCase):
    def test_is_hidpp_error(self) -> None:
        self.assertTrue(probe.is_hidpp_error(None))
        self.assertTrue(probe.is_hidpp_error(b""))
        self.assertTrue(probe.is_hidpp_error(b"\x11\x01\x00"))
        # HID++ 1.0 error (0x8F)
        self.assertTrue(probe.is_hidpp_error(bytes([0x10, 0x01, 0x8F, 0x00, 0x00, 0x00, 0x00])))
        # HID++ 2.0 error (0xFF)
        self.assertTrue(probe.is_hidpp_error(_pad_report([0x11, 0x01, 0xFF, 0x08, 0x3E, 0x02])))
        # Valid responses
        self.assertFalse(probe.is_hidpp_error(b"\x11\x01\x08\x3e"))
        self.assertFalse(probe.is_hidpp_error(_pad_report([0x11, 0x01, 0x00, 0x0E, 0x08])))

    def test_sanitize_text_strips_c0_ansi_del_c1_and_preserves_utf8(self) -> None:
        # C0 controls (\x00-\x1f)
        c0 = "".join(chr(i) for i in range(0x00, 0x20))
        self.assertEqual(probe.sanitize_text(f"A{c0}B"), "AB")

        # ANSI escape sequence (\x1b[31m)
        ansi = "\x1b[31mDanger\x1b[0m"
        sanitized_ansi = probe.sanitize_text(ansi)
        self.assertNotIn("\x1b", sanitized_ansi)
        self.assertEqual(sanitized_ansi, "[31mDanger[0m")

        # DEL (\x7f) and C1 controls (\x80-\x9f, including 8-bit CSI \x9b)
        c1 = "".join(chr(i) for i in range(0x7F, 0xA0))
        self.assertEqual(probe.sanitize_text(f"MX{c1}3S"), "MX3S")

        # Normal UTF-8 text preserved
        utf8_text = "MX Master 3S — Café 日本語"
        self.assertEqual(probe.sanitize_text(utf8_text), utf8_text)


if __name__ == "__main__":
    unittest.main()
