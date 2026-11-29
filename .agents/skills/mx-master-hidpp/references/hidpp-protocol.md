# Logitech HID++ 2.0 (`0x1B04`) & Logi Bolt Protocol Reference

Byte-level reference verified against live **MX Master 3S** hardware (HID++ 4.5) paired via **Logi Bolt USB Receiver (`0x046d:0xc548`)** on macOS.

---

## 1. USB HID Interfaces on Logi Bolt (`0x046d:0xc548`)

| USB Interface | `PrimaryUsagePage` | `PrimaryUsage` | Report Sizes (In / Out) | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| `Interface@0` | `0x0001` | `0x0006` | `16 / 1` | Standard Boot/HID Keyboard (claimed by macOS) |
| `Interface@1` | `0x0001` | `0x0002` | `9 / 1` | Standard HID Mouse (claimed by macOS) |
| `Interface@2` | `0xFF00` | `0x0001` | `20 / 20` | **Vendor HID++ Tunnel** (`IOHIDDeviceOpen` works unprivileged with 0 TCC prompts) |

---

## 2. HID++ Packet Framing

- **Short report (`0x10`, 7 bytes):** `[0x10, dev_idx, sub_id_or_feat, fn_sw, p0, p1, p2]`
- **Long report (`0x11`, 20 bytes):** `[0x11, dev_idx, feat_idx, fn_sw, p0 .. p15]`
  - `dev_idx`: `0xFF` for the Bolt receiver itself; `0x01..0x06` for paired wireless slots.
  - `fn_sw`: `(function_id << 4) | software_id`.
    - Host requests **must** set `software_id` in `0x01..0x0F`.
    - Asynchronous device events always carry `software_id == 0x00`.

### Receiver Wake / Connection Notifications & Pairing Info
- Enable wireless notifications on the Bolt receiver (`0xFF`) via HID++ 1.0 `SET_REG` (`0x80`) on register `0x00`:
  `[0x10, 0xFF, 0x80, 0x00, 0x00, 0x01, 0x00]`
- Device connection event (`0x41`):
  `[0x10, slot, 0x41, proto, info, wp_lsb, wp_msb]` — bit 6 (`0x40`) of `info` (`byte[4]`) is `0` when the device link is online/awake, `1` when disconnected/asleep; `info & 0x0F` gives device kind (`0x01` = Keyboard, `0x02` = Mouse); `(wp_msb << 8) | wp_lsb` is the Wireless Product ID (`WPID`).
- Receiver non-volatile pairing info (`GET_LONG_REG` `0x83` on register `0xB5` — readable even while devices are asleep):
  - Slot pairing metadata (`sub_reg = 0x50 + slot`): `[0x10, 0xFF, 0x83, 0xB5, 0x50 + slot, 0x00, 0x00]` → `20`-byte reply `0x11 0xFF 0x83 0xB5 (0x50+slot) info wp_lsb wp_msb ...` (`info & 0x0F` = device kind, `(wp_msb << 8) | wp_lsb` = `WPID`).
  - Slot UTF-8 device name (`sub_reg = 0x60 + slot`): `[0x10, 0xFF, 0x83, 0xB5, 0x60 + slot, part, 0x00]` (`part = 0x01`, `0x02`, ...) → `byte[6]` is total name length, `byte[7..19]` are UTF-8 name bytes.
- HID++ 2.0 `WirelessDeviceStatus` (`0x1D4B`), Event `0`:
  `[0x11, slot, feat_1d4b, 0x00, status, request, reason, ...]` — `request == 0x01` signals that the mouse reset its volatile state and needs host reconfiguration (`setCidReporting`).
- HID++ 2.0 feature error (`0xFF`):
  `[0x10|0x11, slot, 0xFF, feat_idx, fn_sw, err_code, ...]` — `err_code == 0x02` (`ERR_INVALID_ARGUMENT`) on `setCidReporting(0x00c3)` indicates a `0x1B04` device without a thumb gesture button (e.g., MX Keys keyboards).

---

## 3. MX Master 3S Control Table (`Feature 0x1B04` — `ReprogControlsV4`)

Queried via `IRoot.getFeature(0x1B04)` (typically runtime index `0x09` on MX Master 3S):

| Index | `CID` | `TID` | Physical Control | `flags1` | `flags2` | `group` | `gmask` | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `0` | `0x0050` | `0x0038` | Left Click | `0x01` | `0x04` | `1` | `0x01` | Mouse button 1 |
| `1` | `0x0051` | `0x0039` | Right Click | `0x01` | `0x04` | `1` | `0x01` | Mouse button 2 |
| `2` | `0x0052` | `0x003a` | Middle Click (Wheel press) | `0x31` | `0x05` | `2` | `0x03` | Divertable + RawXY + Remappable to grp 1/2 |
| `3` | `0x0053` | `0x003c` | Back Side Button | `0x31` | `0x05` | `2` | `0x03` | Mouse button 4 |
| `4` | `0x0056` | `0x003e` | Forward Side Button | `0x31` | `0x05` | `2` | `0x03` | Mouse button 5 |
| `5` | `0x00c3` | `0x00a9` | **Thumb Rest (Gesture) Button** | `0x31` | `0x05` | `2` | `0x03` | Emits **nothing** unless diverted or remapped |
| `6` | `0x00c4` | `0x009d` | Wheel Mode Shift Button | `0x31` | `0x05` | `2` | `0x03` | Top button behind scroll wheel (toggles ratchet/free-spin unless diverted) |
| `7` | `0x00d7` | `0x00b4` | Virtual Gesture Control | `0xa0` | `0x03` | `3` | `0x00` | Virtual raw XY target |

### Capability Flag Bits (`(flags2 << 8) | flags1`)
- `0x0001`: `MSE` (Mouse button)
- `0x0010`: `REPROGRAMMABLE` (Supports on-device CID remap within `gmask`)
- `0x0020`: `DIVERTABLE` (Supports `divertedButtonsEvent` in volatile RAM)
- `0x0040`: `PERSISTENTLY_DIVERTABLE` (**Not set** on MX Master 3S)
- `0x0080`: `VIRTUAL`
- `0x0100`: `RAW_XY` (Supports `rawXYEvent` while held)

---

## 4. `0x1B04` Functions & Events

### `getCount()` — Function `0x0`
- Request: `[0x11, slot, feat_1b04, 0x00 | sw_id, 0...]`
- Response: `byte[4] = control_count`

### `getCidInfo(index)` — Function `0x1`
- Request: `[0x11, slot, feat_1b04, 0x10 | sw_id, index, 0...]`
- Response:
  - `byte[4..5]`: `cid` (big-endian uint16)
  - `byte[6..7]`: `tid` (big-endian uint16)
  - `byte[8]`: `flags1`
  - `byte[9]`: `pos`
  - `byte[10]`: `group`
  - `byte[11]`: `gmask`
  - `byte[12]`: `flags2`

### `getCidReporting(cid)` — Function `0x2`
- Request: `[0x11, slot, feat_1b04, 0x20 | sw_id, cid_hi, cid_lo, 0...]`
- Response:
  - `byte[4..5]`: `cid`
  - `byte[6]`: active `bflags` (`0x01` = diverted, `0x10` = rawXY)
  - `byte[7..8]`: `remap_cid` (`0x0000` = default)

### `setCidReporting(cid, bflags, remap)` — Function `0x3`
- Request: `[0x11, slot, feat_1b04, 0x30 | sw_id, cid_hi, cid_lo, bflags, remap_hi, remap_lo, 0...]`
- `bflags` bit pairs (each state bit is gated by its `*valid` update bit immediately above it):
  - `0x01` `divert` + `0x02` `dvalid` (`0x03` = enable divert, `0x02` = disable divert)
  - `0x04` `persist` + `0x08` `pvalid`
  - `0x10` `rawXY` + `0x20` `rvalid` (`0x30` = enable rawXY, `0x20` = disable rawXY)
  - `0x40` `forceRawXY` + `0x80` `fvalid`
- `remap_hi, remap_lo`: `0x0000` leaves hardware CID mapping unchanged; setting another CID within `gmask` (e.g. `0x0052` Middle Click) remaps in mouse RAM without host event listeners.

### Event `0x0`: `divertedButtonsEvent` (`byte[3] == 0x00`)
- Payload `byte[4..11]`: Up to four big-endian uint16 CIDs currently held down (`cid1`, `cid2`, `cid3`, `cid4`), padded with `0x0000`. All zeros (`00 00 00 00 00 00 00 00`) indicates all diverted buttons were released.

### Event `0x1`: `rawXYEvent` (`byte[3] == 0x10`)
- Emitted while a diverted control with `rawXY` enabled is held and the mouse moves:
  - `byte[4..5]`: signed big-endian int16 `dx`
  - `byte[6..7]`: signed big-endian int16 `dy`
