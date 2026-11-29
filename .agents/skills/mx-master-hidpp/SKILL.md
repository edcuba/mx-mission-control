---
name: mx-master-hidpp
description: >-
  Configure, diagnose, extend, or troubleshoot Logitech MX Master 3S (and HID++ 2.0+)
  mouse buttons and multi-device Logi Bolt receivers on macOS via stock Python and IOKit.
  Use when asked to install, restart, debug, or customize `mx_mission_control.py`,
  merge/pair multiple devices (mouse + keyboard) onto one Logi Bolt receiver,
  change the thumb button action, remap additional mouse buttons (CIDs), add hold-to-swipe
  raw XY gestures, or inspect live HID++ controls.
---

# MX Master 3S HID++ Skill (`mx-master-hidpp`)

Use this skill to operate, debug, or extend `mx_mission_control.py` on macOS.

## 1. Operating the Service

Always invoke `/usr/bin/python3` explicitly so CLI invocations match the `LaunchAgent` runtime environment:

1. **Check live status & recent logs** (requires unsandboxed execution for `launchctl` and `IOKit`):
   ```sh
   /usr/bin/python3 mx_mission_control.py status
   ```
2. **Install or apply changes** (idempotently boots out any existing job and bootstraps `com.local.mx-mission-control`):
   ```sh
   /usr/bin/python3 mx_mission_control.py install --action mission-control
   ```
   Supported zero-permission `--action` values:
   - `mission-control` (`com.apple.expose.awake`)
   - `app-expose` (`com.apple.expose.front.awake`)
   - `show-desktop` (`com.apple.showdesktop.awake`)
3. **Test Dock trigger in isolation**:
   ```sh
   /usr/bin/python3 mx_mission_control.py trigger-test --action mission-control
   ```
4. **Uninstall & reset mouse RAM to factory behavior**:
   ```sh
   /usr/bin/python3 mx_mission_control.py uninstall
   ```

## 2. Diagnosing Hardware Issues

If the thumb button stops responding or a new mouse/receiver is paired:

1. Run the read-only HID++ diagnostic script (requires unsandboxed `IOKit` access):
   [probe_hidpp.py](./scripts/probe_hidpp.py)
   ```sh
   /usr/bin/python3 .agents/skills/mx-master-hidpp/scripts/probe_hidpp.py
   ```
2. Check what `probe_hidpp.py` reports:
   - **`No Logi HID++ vendor interface (0x046d / 0xff00) found`**:
     - Confirm the **Logi Bolt USB Receiver (`0x046d:0xc548`)** is plugged in (`hidutil list`).
     - If the mouse is paired over **Direct Bluetooth** (`0xb034`) instead of Logi Bolt, macOS suppresses the `0xFF00` vendor collection from `IOHIDManager`—the mouse must be paired to the Logi Bolt receiver.
   - **Slot ping returns `10 0x 8f 00 1a 04 00` or `09 00`**:
     - `0x04` (`ERR_RESOURCE_ERROR`): Mouse is asleep; move or click the mouse and re-run.
     - `0x09` (`ERR_NOT_CONNECTED`): Empty receiver slot.
   - **Verify `CID 0x00c3` reporting bytes**:
     - `00 c3 00 00 00 00` = factory default (undiverted, emits nothing).
     - `00 c3 01 00 00 00` = actively diverted (`divertedButtonsEvent` enabled).

### Multi-Device Receivers & WebHID Pairing (`logiwebconnect.com`)

- **Consolidating two Logi Bolt dongles (`0x046d:0xc548`):** Every Bolt receiver exposes a USB HID Keyboard (`UsagePage 0x01, Usage 0x06`) named `"USB Receiver"` with `SerialNumber = None`, causing duplicate keyboard entries (`1133-50504-0`) in macOS **System Settings → Keyboard → Modifier Keys**. Pair up to 6 Logi Bolt devices onto a single receiver using **`https://logiwebconnect.com`** in **Google Chrome** (WebHID) with the extra dongle unplugged.
- **Thumb button stops responding right after `logiwebconnect.com` pairing:** Chrome's WebHID session on `0xFF00` can leave an already-running daemon's `IOHIDDevice` handle stale even while `CID 0x00c3` stays diverted in mouse RAM. Reload with `/usr/bin/python3 mx_mission_control.py install` to bind a fresh `IOHIDDevice` handle.
- **Keyboards on the same receiver:** Keyboards with `Feature 0x1B04` (e.g., MX Keys Mini) return `ERR_INVALID_ARGUMENT` (`0x02`) for `CID 0x00c3`; `mx_mission_control.py` logs `Slot <N>: no CID 0x00c3 thumb control; ignoring slot` and skips future wake probes unless a different `WPID` is paired into that slot.
- **MX Keys / MX Keys Mini modifier layout over Bolt:** Hold **`fn + O` for 3 seconds** to set native macOS key layout in keyboard firmware (`fn + P` for Windows/Linux).

## 3. Extending Button Mappings or Gestures

Read [hidpp-protocol.md](./references/hidpp-protocol.md) before modifying packet handling in `mx_mission_control.py`.

- **Remapping another physical button**: See the MX Master 3S CID table in [hidpp-protocol.md](./references/hidpp-protocol.md) (e.g., `0x00c4` Wheel Mode Shift, `0x0052` Middle, `0x0053` Back, `0x0056` Forward).
- **Adding directional hold + swipe gestures**: `CID 0x00c3` supports `RAW_XY` (`f2 = 0x05`). Setting `bflags = 0x33` (`divert | dvalid | rawXY | rvalid`) in `setCidReporting` streams signed 16-bit `(dx, dy)` deltas on `0x1B04` Event `1` (`func_or_evt == 1`) while the thumb button is held.
- **Adding custom keyboard shortcuts**: Synthesizing arbitrary key chords via `CGEventCreateKeyboardEvent` / `CGEventPost` **does** require granting Accessibility permission to `/usr/bin/python3` (or Terminal/LaunchAgent). Only introduce `CGEventPost` if the user explicitly wants an action that `CoreDockSendNotification` or shell/URL commands cannot perform.

## 4. Verification Checklist After Edits

1. Run `/usr/bin/python3 -m py_compile mx_mission_control.py` and `/usr/bin/python3 mx_mission_control.py --help`.
2. Reinstall via `/usr/bin/python3 mx_mission_control.py install`.
3. Run `/usr/bin/python3 mx_mission_control.py status` and confirm `state = running` plus `Activated thumb rest button (slot <N>, CID 0x00c3, flags 0x03)` in recent logs.
