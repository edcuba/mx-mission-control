# Agent Instructions (`mx-mission-control`)

This repository contains `mx_mission_control.py`, a zero-dependency, zero-permission macOS HID++ 2.0 daemon that activates the Logitech MX Master 3S thumb rest button (`CID 0x00c3`) over a Logi Bolt USB Receiver (`0x046d:0xc548`) and maps it to Mission Control.

For multi-step hardware diagnostics, custom button remapping, or protocol changes, load the workspace skill at `.agents/skills/mx-master-hidpp/SKILL.md`.

## Non-Negotiable Constraints

1. **Preserve Zero-Dependency System Python Compatibility**
   - Always target `/usr/bin/python3` (standard macOS system Python, minimum Python **3.9**). Keep `from __future__ import annotations` at the top of Python files if using modern type union syntax.
   - Do **not** add third-party PyPI dependencies (`hidapi`, `pyobjc`, etc.) or require external build toolchains; keep everything runnable out of the box on stock macOS.
2. **Preserve Zero macOS TCC Permissions**
   - In `IOHIDManager`, match **only** vendor-defined HID++ collections (`VendorID = 0x046D`, `PrimaryUsagePage = 0xFF00`, `PrimaryUsage = 0x0001`). Never open `UsagePage = 0x01` (Generic Desktop Mouse/Keyboard), which triggers macOS Input Monitoring prompts or device seizure errors.
   - Prefer `CoreDockSendNotification` (via `ApplicationServices.framework`) for Mission Control / App Exposé / Show Desktop so Accessibility (`CGEventPost`) and Automation (`System Events`) permissions remain unnecessary unless the user explicitly asks for arbitrary keyboard shortcuts.
3. **Preserve `ctypes` + `CFRunLoop` Safety & 0% Idle CPU**
   - Never poll in a `sleep` loop; keep the daemon blocked inside `CFRunLoopRun()`.
   - Every `ctypes.CFUNCTYPE` callback and per-device report buffer (`(ctypes.c_uint8 * 64)()`) registered with `IOKit` or `CoreFoundation` **must** remain referenced on a long-lived Python object until device removal or process exit to prevent garbage-collection crashes.
   - Serialize outbound `IOHIDDeviceSetReport` writes (one in-flight HID++ command at a time on the receiver, correlated per `(device, slot)` with `TX_TIMEOUT_SEC = 0.45`); never blast multiple back-to-back reports without waiting for a response or timeout. Cache slots that return `ERR_INVALID_ARGUMENT` (`0x02`) for `CID 0x00c3` so paired keyboards on the same receiver are ignored on wake.
4. **Sandbox Awareness for Agents**
   - Agent terminal sandboxes typically restrict `iokit-open` (`IOHIDManagerCopyDevices` returns empty/null) and `launchctl` / `~/Library/LaunchAgents`. Run syntax checks (`py_compile`, `--help`) inside the sandbox, and request unsandboxed execution only for live hardware probes (`status`, `probe_hidpp.py`) or `LaunchAgent` lifecycle commands (`install`, `uninstall`).

## Common Commands

```sh
# Syntax & CLI validation (sandbox-safe)
/usr/bin/python3 -m py_compile mx_mission_control.py .agents/skills/mx-master-hidpp/scripts/probe_hidpp.py
/usr/bin/python3 mx_mission_control.py --help
/usr/bin/python3 .agents/skills/mx-master-hidpp/scripts/probe_hidpp.py --help

# Live service & hardware status (requires IOKit + launchctl access)
/usr/bin/python3 mx_mission_control.py status

# Install / reload LaunchAgent after code changes
/usr/bin/python3 mx_mission_control.py install

# Inspect connected Logi Bolt slots & HID++ 0x1B04 controls (read-only)
/usr/bin/python3 .agents/skills/mx-master-hidpp/scripts/probe_hidpp.py
```
