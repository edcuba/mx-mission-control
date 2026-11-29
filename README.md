# mx-mission-control

[![CI](https://github.com/edcuba/mx-mission-control/actions/workflows/ci.yml/badge.svg)](https://github.com/edcuba/mx-mission-control/actions/workflows/ci.yml)
[![macOS](https://img.shields.io/badge/macOS-IOKit%20%2F%20CoreFoundation-000000?logo=apple&logoColor=white)](#requirements--compatibility)
[![Python](https://img.shields.io/badge/python-3.9%2B%20(stock%20macOS)-3776AB?logo=python&logoColor=white)](#requirements--compatibility)
[![Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen)](#how-it-works)
[![Permissions](https://img.shields.io/badge/TCC%20permissions-none-brightgreen)](#how-it-works)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](./LICENSE)

Activate the **Logitech MX Master 3S thumb (gesture) button** on macOS and map it to **Mission Control** — **standalone**, **zero macOS permissions**, **zero dependencies**, and **0.0% idle CPU**.

- **Single standalone script:** Uses stock macOS Python and system frameworks (`IOKit`, `CoreFoundation`, `ApplicationServices`) via `ctypes` — no vendor companion suite or third-party packages required.
- **Zero TCC permissions:** Requires **no Input Monitoring**, **no Accessibility**, and **no root**.
- **0.0% idle CPU & auto-reconnect:** Blocks inside `CFRunLoopRun()` and re-applies button diversion automatically on wake, sleep, and USB hotplug.
- **Multi-device Logi Bolt safe:** Probes slots `1..6` and automatically ignores paired keyboards or other peripherals sharing the same receiver.

## Quick Start

Clone into a permanent directory (the installed LaunchAgent runs the script directly from its cloned path):

```sh
git clone https://github.com/edcuba/mx-mission-control.git ~/.local/share/mx-mission-control
cd ~/.local/share/mx-mission-control

# Install and start as a user LaunchAgent (runs automatically at login)
/usr/bin/python3 mx_mission_control.py install

# Verify the daemon and receiver status
/usr/bin/python3 mx_mission_control.py status
```

Press the MX Master 3S thumb rest button to toggle Mission Control.

## CLI Reference

| Command | Description |
| :--- | :--- |
| `/usr/bin/python3 mx_mission_control.py install [--action ACTION]` | Install (or reload) the `com.local.mx-mission-control` user LaunchAgent. |
| `/usr/bin/python3 mx_mission_control.py status` | Show LaunchAgent state, connected HID++ receiver count, and recent logs. |
| `/usr/bin/python3 mx_mission_control.py run [--action ACTION]` | Run the daemon interactively in the foreground. |
| `/usr/bin/python3 mx_mission_control.py trigger-test [--action ACTION]` | Trigger the Dock action once to verify it works. |
| `/usr/bin/python3 mx_mission_control.py uninstall` | Stop and remove the LaunchAgent and restore factory thumb button state. |

Supported zero-permission `--action` values:

- `mission-control` *(default)* — Mission Control (`com.apple.expose.awake`)
- `app-expose` — App Exposé (`com.apple.expose.front.awake`)
- `show-desktop` — Show Desktop (`com.apple.showdesktop.awake`)

Logs are written to `~/Library/Logs/mx-mission-control.log`.

## Requirements & Compatibility

- **macOS** with stock `/usr/bin/python3` (Python 3.9+).
- **Logitech MX Master 3S** (or any HID++ 2.0+ mouse exposing `Feature 0x1B04` and `CID 0x00c3`) paired over a **Logi Bolt USB Receiver (`0x046d:0xc548`)**.

> [!NOTE]
> **Logi Bolt USB Receiver required (not direct Bluetooth LE).** Over direct macOS Bluetooth, the OS claims the BLE HID service exclusively and does not expose Logitech's `0xFF00` vendor HID++ collection to `IOHIDManager`. Pair the mouse to a Logi Bolt receiver instead.

> [!TIP]
> If another HID++ mouse configuration utility is running, quit it—competing host software on `0xFF00` can override button diversion.

## How It Works

```mermaid
flowchart LR
    Mouse["MX Master 3S\nThumb CID 0x00c3"] -- "Logi Bolt RF" --> Bolt["Logi Bolt USB Receiver\n0x046d:0xc548"]
    Bolt -- "Vendor HID++\nUsagePage 0xFF00" --> Daemon["mx_mission_control.py\nCFRunLoop + IOKit"]
    Daemon -- "CoreDockSendNotification\ncom.apple.expose.awake" --> Dock["macOS Dock /\nMission Control"]
```

1. **Why the thumb button does nothing by default:** Standard buttons (`Left`, `Right`, `Middle`, `Back`, `Forward`) emit standard USB HID mouse reports, whereas the thumb rest button (`CID 0x00c3`) defaults to an internal gesture task (`TID 0x00a9`) that emits no OS events until host software enables diversion via HID++ 2.0 (`Feature 0x1B04`, `ReprogControlsV4`).
2. **Why a background daemon is needed:** On the MX Master 3S, diversion is stored in volatile RAM (`PERSISTENTLY_DIVERTABLE` is disabled in firmware) and resets on deep sleep or power-off. The daemon listens for receiver connection events (`0x41`) and wireless wake broadcasts (`0x1D4B`) to re-enable diversion automatically.
3. **Why zero permissions are needed:** Opening only Logitech's vendor interface (`UsagePage 0xFF00`, `Usage 0x0001`) avoids Input Monitoring prompts and leaves all other buttons untouched. Calling `CoreDockSendNotification` from `ApplicationServices.framework` (with an `/usr/bin/open -a "Mission Control"` fallback) avoids Accessibility and Automation prompts.

For byte-level HID++ 2.0 packet layouts, full MX Master 3S CID tables, and raw XY swipe gesture flags, see [hidpp-protocol.md](.agents/skills/mx-master-hidpp/references/hidpp-protocol.md).

## Troubleshooting & Multi-Device Logi Bolt

- **Inspect connected receiver slots & button states (read-only):**
  ```sh
  /usr/bin/python3 .agents/skills/mx-master-hidpp/scripts/probe_hidpp.py
  ```
- **Share one Logi Bolt receiver for mouse + keyboard:** Each Bolt receiver supports up to **6 devices** in flash. Consolidating onto one dongle avoids duplicate `"USB Receiver"` entries in **System Settings → Keyboard → Modifier Keys** (Bolt dongles report no USB serial number). Pair additional devices directly via Chrome (WebHID) at **[logiwebconnect.com](https://logiwebconnect.com)**, then reload the daemon so it binds a fresh `IOHIDDevice` handle:
  ```sh
  /usr/bin/python3 mx_mission_control.py install
  ```
- **MX Keys / MX Keys Mini Cmd & Option swapped over Bolt:** Multi-OS Logitech keyboards may default to Windows layout on Logi Bolt. Hold **`fn + O` for 3 seconds** to switch firmware natively to macOS layout (`fn + P` for Windows/Linux).

## Repository Layout

| Path | Purpose |
| :--- | :--- |
| [`mx_mission_control.py`](./mx_mission_control.py) | Standalone HID++ 2.0 daemon and LaunchAgent CLI. |
| [`.agents/skills/mx-master-hidpp/scripts/probe_hidpp.py`](./.agents/skills/mx-master-hidpp/scripts/probe_hidpp.py) | Read-only hardware diagnostic probe for Logi Bolt slots and `0x1B04` controls. |
| [`.agents/skills/mx-master-hidpp/references/hidpp-protocol.md`](./.agents/skills/mx-master-hidpp/references/hidpp-protocol.md) | Verified byte-level HID++ 2.0 & Logi Bolt protocol reference. |
| [`AGENTS.md`](./AGENTS.md) & [`.agents/skills/mx-master-hidpp/SKILL.md`](./.agents/skills/mx-master-hidpp/SKILL.md) | Coding-agent constraints and diagnostic/extension workflows. |

## License

Released under the [MIT License](./LICENSE).

*Logitech, Logi Bolt, MX Master, and MX Keys are trademarks of Logitech. This project is independent and not affiliated with or endorsed by Logitech.*
