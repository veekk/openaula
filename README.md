# OpenAula

**Open-source Linux configurator for the AULA F75 keyboard.**
Lighting effects, per-key RGB, key remapping, Fn/Fn2 layers and macros. No Wine and no vendor app needed.

> OpenAula is a community project. It is not affiliated with or endorsed by AULA.
> The protocol was reverse-engineered by watching the vendor's Windows app talk to the keyboard.

![Custom effect: paint any key on a drawn F75 layout (the number row shows the battery gauge)](docs/screenshots/per-key-colours.png)

---

## Features

- **Lighting:** all 18 hardware effects, plus Off and Custom. Brightness 0–9, speed 0–4, colour or rainbow.
- **Per-key colours:** paint keys on a drawn F75 layout. The keyboard stores the colours, so they survive replugging.
- **Cable or 2.4 GHz:** every feature works over both the cable and the 2.4 GHz receiver.
- **Key remapping:** remap to any key, a shortcut such as Ctrl+Shift+T, a modifier, a media key, Fn or Fn2, or *Disabled*.
- **Fn and Fn2 layers:** see what every key does while Fn is held and change it. The Fn key itself can be remapped too.
- **Macros:** text (`git status⏎`) or key sequences (`ctrl+a ctrl+c`), with a delay per event, on any layer.
- **Battery level:** the tray icon is a keyboard with a battery bar that shows the level, from green to red (⚡ while charging). The level also appears in the window and in `openaula status`. Low, critical and fully-charged notifications are configurable.
- **Battery on the keyboard:** optionally show the level on the keys while using the Custom effect, as one key coloured from green (full) through yellow to red (empty), or a gauge on the number row that fills from red (1) to green (0). An optional alert makes the keyboard breathe red at the critical level and brings your lighting back when you plug in. A test slider in Settings lets you simulate any level (and charging) to see how the tray, notifications and keyboard react.
- **GUI and tray:** a Qt app with colour presets, a key picker (grid or "press a key"), a Settings tab, and a tray menu for quick effect and brightness changes. It runs as a single instance and notices when you plug or unplug the keyboard.
- **CLI:** every feature is also scriptable from the terminal (`openaula …`). The CLI is pure Python with no dependencies.

## Supported hardware

| Keyboard | Connection | USB ID | Status |
|---|---|---|---|
| AULA F75 | USB cable | `258a:010c` (shows up as "BY Tech Gaming Keyboard") | ✅ working |
| AULA F75 | 2.4 GHz receiver | `3554:fa09` ("CX 2.4G Wireless Receiver") | ✅ working |
| AULA F75 | Bluetooth | — | ❌ not supported |

OpenAula uses the cable when it's connected, and the 2.4 GHz receiver otherwise. `openaula info` shows which one it's using.

Other Sinowealth-based AULA boards (F87, F99, …) probably use the same protocol, but their key layouts differ, and they're untested.
`openaula info` reports the keyboard's model byte (`0xCD` = F75).

## Install

Requirements: Linux, Python 3.9+, and **PySide6** for the GUI (Arch: `pacman -S pyside6`; Debian/Ubuntu: `apt install python3-pyside6.qtwidgets`; or `pip install PySide6`).
The CLI needs nothing beyond Python.

```bash
git clone <this repo> ~/Projects/openaula
cd ~/Projects/openaula
sudo ./install.sh --udev      # once: let your user access the keyboard (cable + 2.4 GHz) without root
./install.sh --autostart      # openaula + openaula-gui in ~/.local/bin, app-menu entry, tray on login
```

`./install.sh` without `--autostart` installs everything except the login autostart.
The launchers are symlinks into this folder, so keep the folder where it is, or rerun `./install.sh` after moving it.

### Permissions (udev rule)

By default only root can open the keyboard's `/dev/hidraw*` device. [`60-openaula.rules`](60-openaula.rules) covers both the cable and the 2.4 GHz receiver. It grants access with
`TAG+="uaccess"`, which gives it only to the user logged in at the machine. That's safer than the `MODE="0666"`
rules found in many guides, which let every account on the machine write to the keyboard.

```bash
sudo ./install.sh --udev
# or by hand:
sudo install -m 644 60-openaula.rules /etc/udev/rules.d/
sudo udevadm control --reload && sudo udevadm trigger --subsystem-match=hidraw
```

Replug the keyboard if access doesn't change right away. If you have an older `0666` rule for `258a:010c`, delete it.

### Uninstall

```bash
rm ~/.local/bin/openaula ~/.local/bin/openaula-gui \
   ~/.local/share/applications/openaula.desktop ~/.config/autostart/openaula.desktop
sudo rm /etc/udev/rules.d/60-openaula.rules
rm -r ~/.config/openaula        # saved key map / colours / macros
```

## GUI

Start it from the app menu (**OpenAula**) or run `openaula-gui`. With `--tray`, it starts hidden in the tray.

| Tab | What it does |
|---|---|
| **Lighting** | Pick an effect. Only the controls that effect uses are shown: brightness, speed, colour with one-click presets, or rainbow. A full-width keyboard below previews the effect. With **Custom (per-key)** it becomes the paint canvas: left-click or drag to paint, right-click to turn a key off. Changes are sent as you make them. |
| **Keys & macros** | Pick a layer (Base / Fn / Fn2), click a key, then choose *Default*, *Remap to…* (key picker) or *Macro*. |
| **Settings** | Keyboard settings stored on the keyboard (debounce, tap, sleep), tray icon (keyboard with battery level, or keyboard only), what closing the window does, battery notifications (low / critical levels, fully charged), the battery shown on the keyboard (one key or number-row gauge, red breathing alert), starting at login, and **Factory reset**. |

<table>
<tr>
<td width="50%"><img src="docs/screenshots/lighting.png" alt="Lighting tab"><br><sub><b>Lighting:</b> effect, brightness, speed, colour</sub></td>
<td width="50%"><img src="docs/screenshots/key-picker.png" alt="Key picker"><br><sub><b>Key picker:</b> grid or press a key, with modifier toggles</sub></td>
</tr>
<tr>
<td><img src="docs/screenshots/keys.png" alt="Keys and macros tab"><br><sub><b>Keys &amp; macros:</b> remaps and macros, changed keys labelled</sub></td>
<td><img src="docs/screenshots/fn-layer.png" alt="Fn layer view"><br><sub><b>Fn layer:</b> what every key does while Fn is held</sub></td>
</tr>
<tr>
<td><img src="docs/screenshots/settings.png" alt="Settings tab"><br><sub><b>Settings:</b> debounce, tap and sleep, tray icon, notifications, battery on the keyboard, factory reset</sub></td>
<td><img src="docs/screenshots/battery-icons.png" alt="Battery tray icon states"><br><sub><b>Tray icon:</b> charging, high, half, low, old reading, unknown</sub></td>
</tr>
</table>

- Closing the window hides it to the tray (you can change this in Settings). Use **Quit** in the tray menu to exit.
- Launching the app again brings up the running window.
- The tray menu shows the battery level and has quick Effect and Brightness submenus, *Lights off* and *Settings…*.
- GUI preferences are saved in `~/.config/openaula/settings.json`.

## CLI

```bash
openaula info                                   # detect the keyboard
openaula status                                 # current effect / brightness / speed / colour
openaula effects                                # list effects (name or number)

openaula light ripples -b 9 -s 2 -c ff8800      # effect, brightness 0-9, speed 0-4, colour
openaula light neon-stream --rainbow
openaula light off

openaula keycolor --all 202020 esc=ff0000 w=00ff00 a=00ff00 s=00ff00 d=00ff00
openaula keycolor --clear

openaula remap capslock lctrl                   # base layer
openaula remap f12 mute                         # media: mute volup voldown play next prev stop …
openaula remap rctrl fn                         # layer keys: fn, fn2
openaula remap capslock default                 # undo one
openaula remap -l fn j down                     # Fn layer (-l fn2 for Fn2)
openaula layer fn                               # what every key does on a layer (* = changed)

openaula macro f12 "hello world"                # types text (US layout; \n = Enter, \t = Tab)
openaula macro f11 --keys "ctrl+shift+t"        # key sequence
openaula macro f10 "git status\n" -d 20         # 20 ms per event
openaula macro -l fn h "hello"                  # macro on the Fn layer
openaula macros                                 # list
openaula macro f12 --clear

openaula reset-keys                             # factory key map on all layers, removes macros
openaula keyboard                               # show debounce, tap and sleep
openaula keyboard --debounce 3 --sleep 10       # debounce 2-5 stages; sleep off or 1-20 min (2.4 GHz idle)
openaula keyboard --tap off                     # tap off, or a sensitivity of 10-127
openaula repair-config                          # restore known-good settings if keys stop working (cable)
openaula factory-reset                          # factory settings, lighting, colours, key map (asks first)
openaula factory-reset --all -y                 # …and clear painting + macros, without asking
openaula -n light fixed                         # dry run: print the packets instead of sending
openaula keys                                   # key names
openaula targets                                # remap targets
```

## How settings are stored

The keyboard can report its lighting settings, but not its key map, palette colours, per-key colours or macros.
OpenAula keeps those in `~/.config/openaula/state.json` and sends the full set each time, the same way the vendor app does.
If you change things with the vendor app on Windows, OpenAula won't see those changes. Its next write replaces them with its own saved settings.

> **Don't use the vendor app over 2.4 GHz under Wine.** The radio sometimes delivers a chunk twice. The vendor app then writes a
> corrupted settings block back, and the keyboard stops sending key presses. OpenAula drops duplicate chunks, and it refuses to write a
> block that shows this damage. If it already happened, fix it with `openaula repair-config` over the cable.

## Troubleshooting

| Problem | Fix |
|---|---|
| `AULA F75 not found` | Plug in the cable, or switch the keyboard to 2.4 GHz with the receiver plugged in. Bluetooth isn't supported. Check `lsusb \| grep -E '258a\|3554'`. |
| `no complete reply … over 2.4 GHz` | The keyboard is asleep or out of range. Press a key to wake it and try again. |
| `no permission for /dev/hidrawN` | `sudo ./install.sh --udev`, then replug the keyboard. |
| A macro key does nothing | Macros can only type US-layout ASCII. All macros together must fit in 512 bytes, and the GUI shows how much is used. |
| Fn layer unreachable | Something replaced Fn. Run `openaula remap fn default`, or map another key to `fn`. |
| "Press a key…" doesn't capture a combo | The desktop (e.g. KWin) took the shortcut first. Pick the key in the grid and tick the modifiers instead. |
| **Keyboard stopped typing entirely**, but lighting still works | Its settings block is corrupted. Connect the cable and run `openaula repair-config`. It restores the known-good settings and keeps your lighting. |
| Want factory settings back | `openaula factory-reset` (or **Settings → Factory reset…**). It restores the factory settings, lighting, effect colours and key map on all layers, like the vendor app's Reset. Add `--all` to also clear the per-key painting and macros. |

## Project layout

```
openaula             CLI entry point
openaula.py          protocol + device I/O + high-level API (shared by CLI and GUI)
openaula_gui.py      PySide6 GUI, tray icon, key picker
openaula.desktop     app-menu entry
60-openaula.rules    udev rule
install.sh           per-user install, --autostart, --udev
capture/             tools used to reverse-engineer the protocol (see below)
```

## How the protocol was worked out

The vendor app (`OemDrv.exe`) runs under Wine, and Wine reaches the keyboard through `/dev/hidraw`. That made it
possible to log every HID feature report the app sends without root or USB sniffing:

```bash
cd capture
gcc -shared -fPIC -O2 -o hidlog.so hidlog.c -ldl   # LD_PRELOAD logger for hidraw ioctls
./run-logged.sh                                    # starts the vendor app under Wine with the logger
./mark.sh "changed brightness"                     # optional: label points in the log
python3 decode.py                                  # summarise and diff the packets in hidlog.txt
```

`run-logged.sh` expects the vendor app at `~/.wine/drive_c/Program Files (x86)/AULA/F75/OemDrv.exe` and restarts
`wineserver`. `replay.py` resends logged packets as they are. `watch.py` prints raw input reports while you test macros. It records
whatever you type while it runs, so only use it briefly.

Some details couldn't be logged, because the macro recorder doesn't work under Wine. Those were read from the app's own code
(the routine that converts macros to the keyboard's format) and then checked on the hardware.

## Protocol reference

Every command is HID **feature report `0x06`**, 520 bytes, on interface 1 (vendor usage page `0xFF00`):

```
[0]=06  [1]=cmd  [2]=page  [3]=00  [4]=01  [5]=00  [6..7]=payload length (LE)  [8..]=payload
```

| cmd | Meaning | Payload |
|---|---|---|
| `0x82` | device info (page 1, read) | reply byte 13 = model (`0xCD` = F75) |
| `0x84` / `0x04` | read / write config | 128 bytes ending `5A A5`. `[9]` custom flag, `[10]` effect, `[56+2e]` brightness, `[57+2e]` `speed<<4 \| colour slot` (7 = rainbow) |
| `0x0a` | palette | 512 bytes. Effect *e* has 7 RGB slots at `21·e` |
| `0x06` | per-key RGB (Custom effect) | 384 bytes, **planar**: R at `i`, G at `126+i`, B at `252+i` (*i* = matrix index) |
| `0x03` | key map, pages 0–3 (base, Fn, Fn2, unused) | 128 × `[type, mods, usage_hi, usage_lo]`, ends `00 00 5A A5` |
| `0x05` | macros | table of `(offset, len)` LE16, then per macro `name_len, UTF-16 name, events…` |

Other settings in the config block (confirmed by capturing the vendor app): byte `3` = debounce − 1 (2–5 stages),
byte `22` = tap sensitivity (`00` = off, 10–127), byte `24` = 2.4 GHz sleep time in half-minutes (`00` = off, `0a` = 5 min).

Key-map entry types: `00` key (`mods` bitmask + HID usage), `02` consumer/media (16-bit usage), `03` macro
(`03 01 01 NN`), `07` built-in system function, `08` built-in lighting function, `0d` layer key (`0d 00` = Fn,
`0d 01` = Fn2; the vendor app also writes these to pages 1–2).

### Over the 2.4 GHz receiver

The same payloads travel in **20-byte output/input reports** (report `0x13`) on the receiver's interface 1:

```
13  cmd  total_chunks  chunk_index  (layer<<4 | chunk_len)  data[14]  checksum (sum of bytes 0–18)
```

Payloads are split into 14-byte chunks, and the keyboard echoes each chunk back as an acknowledgement.
For a read, the host sends a single request packet and the keyboard streams back all the chunks.
Chunks can be dropped over the radio, so the host repeats the request until it has them all.
The command numbers differ from the cable:

| Function | Cable | 2.4 GHz |
|---|---|---|
| status / device info | `0x82` | `0x07` / `0x05` (model at data byte 5) |
| read / write config | `0x84` / `0x04` | `0x44` / `0x04` |
| palette | `0x0a` | `0x09` |
| per-key RGB | `0x06` | `0x02` |
| key map | `0x03` (page byte) | `0x01` (layer in the high nibble of the length byte) |
| macros | `0x05` | `0x03` |

The keyboard also sends status messages on its own (`13 0a …`). `05 LL FF` is the battery: `LL` = percent, `FF & 0x10` = charging.
It sends these when something changes (plugging in, waking up). There's no battery query: the vendor app's `GetPower` is a stub for the F75.

Macro event (4 bytes): `[0x80 if key down | type<<4 | delay bits 19–16] [delay 15–8] [delay 7–0] [code]`,
type 0 = key, 1 = modifier (`E0`–`E7`), 2 = mouse button; delay in ms.

Matrix index = column × 6 + row (Esc = 0, `` ` `` = 1, Tab = 2, Caps = 3, LShift = 4, LCtrl = 5, F1 = 12, …).
The same index is used for the key map and for per-key colours.

## Factory reset

The vendor app's *Reset* doesn't use a special firmware command: it simply rewrites the key map, palette and settings
with factory values. OpenAula's `factory-reset` sends the same data, checked byte for byte against a capture of the
vendor Reset. It also resets two lighting values the vendor Reset leaves untouched (effect 20 and Custom brightness).
It writes a complete settings block instead of editing the current one, so it also repairs a keyboard whose settings were corrupted.

## Not done yet

- Bluetooth mode.
- Writing the Fn2 layer over 2.4 GHz (its layer marker is unverified). Use the cable for Fn2 changes.
- Effect direction setting; macro repeat modes; mouse moves and clicks inside macros; non-US macro layouts.
- Names for some built-in Fn functions (shown as `SysNN` / `LtNN`).
- Live per-key streaming (command `0x08`), for things like audio visualisers.
- Other AULA models.

## License

OpenAula is free software, licensed under the **GNU General Public License v3.0 or later** ([LICENSE](LICENSE)).
You may use, study, change and share it. If you distribute a modified version, it must stay under the GPL, with its source available.

## Credits

- The OpenRGB community's work on Sinowealth keyboards ([OpenRGB MR !3062](https://gitlab.com/CalcProgrammer1/OpenRGB/-/merge_requests/3062)) confirmed the device-info query and the 126-LED layout.
