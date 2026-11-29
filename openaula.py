#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 OpenAula contributors
"""
OpenAula — open-source Linux configurator for the AULA F75 (cable 258a:010c or 2.4 GHz receiver 3554:fa09).

Protocol reverse-engineered from the vendor app (OemDrv.exe) running under Wine.
All traffic is HID feature report 0x06, 520 bytes:

    [0]=0x06 [1]=cmd [2]=page [3]=0 [4]=1 [5]=0 [6..7]=payload length (LE) [8..]=payload

    cmd 0x82  device info       (read; reply byte 13 = model, 0xCD = F75)
    cmd 0x84  read config       (128 bytes, ends in 5A A5)
    cmd 0x04  write config      (same 128 bytes)
    cmd 0x0a  colour palette    (7 RGB slots per effect, 21 bytes per effect)
    cmd 0x06  per-key RGB       (planar R[126] G[126] B[126], padded to 384; effect 21 "Self-define")
    cmd 0x03  key map           (4 pages x 128 entries x 4 bytes; page 0 = base, 1 = Fn)
    cmd 0x05  macros            (table of (offset,len) LE16; per macro: name len, UTF-16 name, 4-byte events)

Config block: byte 10 = effect, byte 9 = 1 for Self-define, and
byte 56+2*effect = brightness (0-9), byte 57+2*effect = speed<<4 | colour slot (7 = rainbow).
"""
import argparse, fcntl, glob, json, os, select, sys, tempfile, time

VERSION = "0.4.0"

VID, PID = 0x258A, 0x010C
RX_VID, RX_PID = 0x3554, 0xFA09   # 2.4 GHz receiver ("CX 2.4G Wireless Receiver")

# Over 2.4 GHz the same payloads travel in 20-byte output/input reports (report 0x13):
#   13 cmd total_chunks chunk_index (page<<4 | chunk_len) data[14] checksum(sum of bytes 0..18)
# Each written chunk is echoed back as an acknowledgement. Command numbers differ from the cable.
RX_REPORT, RX_CHUNK = 0x13, 14
# wired cmd -> wireless cmd: config, palette, per-key RGB, key map, macros
RX_WRITE_CMD = {0x04: 0x04, 0x0A: 0x09, 0x06: 0x02, 0x03: 0x01, 0x05: 0x03}
RX_READ_CONFIG, RX_INFO, RX_STATUS = 0x44, 0x05, 0x07
REPORT_LEN = 520
_CONFIG = os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
STATE_PATH = os.path.join(_CONFIG, "openaula", "state.json")
_OLD_STATE_PATH = os.path.join(_CONFIG, "aula-f75", "state.json")  # name used before the OpenAula rename

# ---------------------------------------------------------------- effects
EFFECTS = {  # hw id: name   (order/ids from the app's Dev/kb/wired/KB.ini + Text/en)
    0: "off", 1: "fixed", 2: "respire", 3: "rainbow", 4: "flash-away", 5: "raindrops",
    6: "rainbow-wheel", 7: "ripples", 8: "stars", 9: "shadow", 10: "snake", 11: "neon-stream",
    12: "reaction", 13: "sine-wave", 14: "scanning", 15: "windmill", 16: "waterfall",
    17: "blossoming", 18: "storm", 21: "custom",
}
NO_COLOUR = {0, 3, 15, 16, 17, 21}  # effects the app shows no colour picker for
DEFAULT_PALETTE = ["ff0000", "00ff00", "0000ff", "ffff00", "ff00ff", "00ffff", "ffffff"]

# ---------------------------------------------------------------- keys (matrix index)
KEYS = {
    "esc": 0, "f1": 12, "f2": 18, "f3": 24, "f4": 30, "f5": 36, "f6": 42, "f7": 48, "f8": 54,
    "f9": 60, "f10": 66, "f11": 72, "f12": 78, "end": 88, "grave": 1, "1": 7, "2": 13, "3": 19,
    "4": 25, "5": 31, "6": 37, "7": 43, "8": 49, "9": 55, "0": 61, "minus": 67, "equal": 73,
    "backspace": 79, "delete": 85, "tab": 2, "q": 8, "w": 14, "e": 20, "r": 26, "t": 32, "y": 38,
    "u": 44, "i": 50, "o": 56, "p": 62, "lbracket": 68, "rbracket": 74, "backslash": 80,
    "pgup": 86, "capslock": 3, "a": 9, "s": 15, "d": 21, "f": 27, "g": 33, "h": 39, "j": 45,
    "k": 51, "l": 57, "semicolon": 63, "quote": 69, "enter": 81, "lshift": 4, "z": 10, "x": 16,
    "c": 22, "v": 28, "b": 34, "n": 40, "m": 46, "comma": 52, "dot": 58, "slash": 64,
    "rshift": 70, "up": 82, "lctrl": 5, "lwin": 11, "lalt": 17, "space": 35, "rctrl": 59,
    "fn": 53, "left": 77, "down": 83, "right": 89, "pgdn": 87, "knob": 84,
}
ALIASES = {"`": "grave", "-": "minus", "=": "equal", "[": "lbracket", "]": "rbracket",
           "\\": "backslash", ";": "semicolon", "'": "quote", ",": "comma", ".": "dot",
           "/": "slash", "caps": "capslock", "del": "delete", "bksp": "backspace", "ctrl": "lctrl",
           "shift": "lshift", "alt": "lalt", "win": "lwin", "super": "lwin", "pageup": "pgup",
           "pagedown": "pgdn", "return": "enter", "escape": "esc"}

# Remap targets: name -> 4-byte entry [type, modifier mask, usage hi, usage lo]
MODS = {"lctrl": 0x01, "lshift": 0x02, "lalt": 0x04, "lwin": 0x08,
        "rctrl": 0x10, "rshift": 0x20, "ralt": 0x40, "rwin": 0x80}
USAGES = {**{chr(ord('a') + i): 0x04 + i for i in range(26)},
          **{str((i + 1) % 10): 0x1E + i for i in range(10)},
          **{f"f{i}": 0x3A + i - 1 for i in range(1, 13)},
          **{f"f{i}": 0x68 + i - 13 for i in range(13, 25)},
          "enter": 0x28, "esc": 0x29, "backspace": 0x2A, "tab": 0x2B, "space": 0x2C, "minus": 0x2D,
          "equal": 0x2E, "lbracket": 0x2F, "rbracket": 0x30, "backslash": 0x31, "semicolon": 0x33,
          "quote": 0x34, "grave": 0x35, "comma": 0x36, "dot": 0x37, "slash": 0x38, "capslock": 0x39,
          "printscreen": 0x46, "scrolllock": 0x47, "pause": 0x48, "insert": 0x49, "home": 0x4A,
          "pgup": 0x4B, "delete": 0x4C, "end": 0x4D, "pgdn": 0x4E, "right": 0x4F, "left": 0x50,
          "down": 0x51, "up": 0x52, "menu": 0x65}
CONSUMER = {"mute": 0xE2, "volup": 0xE9, "voldown": 0xEA, "play": 0xCD, "next": 0xB5,
            "prev": 0xB6, "stop": 0xB7, "calc": 0x192, "mail": 0x18A, "browser": 0x223}

# Factory key map captured from the device (page 0 = base layer, page 1 = Fn layer)
DEFAULT_L0 = {0: '00000029', 1: '00000035', 2: '0000002b', 3: '00000039', 4: '00020000', 5: '00010000', 7: '0000001e', 8: '00000014', 9: '00000004', 10: '0000001d', 11: '00080000', 12: '0000003a', 13: '0000001f', 14: '0000001a', 15: '00000016', 16: '0000001b', 17: '00040000', 18: '0000003b', 19: '00000020', 20: '00000008', 21: '00000007', 22: '00000006', 24: '0000003c', 25: '00000021', 26: '00000015', 27: '00000009', 28: '00000019', 30: '0000003d', 31: '00000022', 32: '00000017', 33: '0000000a', 34: '00000005', 35: '0000002c', 36: '0000003e', 37: '00000023', 38: '0000001c', 39: '0000000b', 40: '00000011', 42: '0000003f', 43: '00000024', 44: '00000018', 45: '0000000d', 46: '00000010', 48: '00000040', 49: '00000025', 50: '0000000c', 51: '0000000e', 52: '00000036', 53: '0d000000', 54: '00000041', 55: '00000026', 56: '00000012', 57: '0000000f', 58: '00000037', 59: '00100000', 60: '00000042', 61: '00000027', 62: '00000013', 63: '00000033', 64: '00000038', 66: '00000043', 67: '0000002d', 68: '0000002f', 69: '00000034', 70: '00200000', 72: '00000044', 73: '0000002e', 74: '00000030', 77: '00000050', 78: '00000045', 79: '0000002a', 80: '00000031', 81: '00000028', 82: '00000052', 83: '00000051', 84: '0700001d', 85: '0000004c', 86: '0000004b', 87: '0000004e', 88: '0000004d', 89: '0000004f'}
DEFAULT_L1 = {0: '07000004', 1: '07000008', 2: '08020000', 4: '08000001', 7: '07000005', 8: '07000019', 11: '07000001', 12: '02000223', 13: '07000006', 14: '07000018', 18: '0200018a', 19: '07000007', 20: '0700001a', 24: '0004002b', 30: '00080008', 33: '0700000a', 34: '07000011', 36: '08030200', 42: '08030100', 44: '00000046', 48: '020000b6', 50: '00000047', 54: '020000cd', 56: '00000048', 60: '020000b5', 66: '020000e2', 72: '020000ea', 77: '08040200', 78: '020000e9', 80: '08000000', 82: '08030100', 83: '08030200', 85: '00000049', 88: '0000004a', 89: '08040100'}


class AulaError(Exception):
    pass


def _write_json(path, data, indent=None):
    """Write atomically (temp file + rename) so a crash or a concurrent reader never sees half a file."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=indent)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _read_json(path):
    """Parsed JSON, None if missing. A damaged file is kept aside as *.broken and treated as missing."""
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        try:
            os.replace(path, path + ".broken")
        except OSError:
            pass
        print(f"warning: {path} was damaged; moved it to {path}.broken and started fresh", file=sys.stderr)
        return None


def die(msg):
    raise AulaError(msg)


def key_index(name):
    n = name.lower()
    n = ALIASES.get(n, n)
    if n not in KEYS:
        die(f"unknown key '{name}' (see: openaula keys)")
    return KEYS[n]


def parse_rgb(s):
    s = s.lstrip("#").lower()
    if len(s) != 6 or any(c not in "0123456789abcdef" for c in s):
        die(f"bad colour '{s}', use RRGGBB")
    return s


LAYER_KEYS = {"fn": "0d000000", "fn2": "0d010000"}  # layer-switch entries (type 0x0d)


def has_fn_key(st):
    """True if some key still reaches the Fn layer after the saved remaps."""
    eff = {str(KEYS["fn"]): LAYER_KEYS["fn"], **st["remap"]}
    for k in st["macros"]:
        if ":" not in k:
            eff.pop(k, None)
    return LAYER_KEYS["fn"] in eff.values()


def remap_entry(target):
    """'b', 'lctrl', 'ctrl+c', 'mute', 'default' -> 4 byte entry hex, or None for default."""
    t = target.lower()
    if t in ("default", "reset"):
        return None
    if t in LAYER_KEYS:
        return LAYER_KEYS[t]
    if t in ("none", "disable", "off"):
        return "00000000"
    if t in CONSUMER:
        u = CONSUMER[t]
        return f"0200{u >> 8:02x}{u & 0xff:02x}"
    mods, code = 0, 0
    for part in t.split("+"):
        part = ALIASES.get(part, part)
        if part in MODS:
            mods |= MODS[part]
        elif part in USAGES:
            if code:
                die("only one non-modifier key per remap")
            code = USAGES[part]
        else:
            die(f"unknown remap target '{part}'")
    return f"00{mods:02x}00{code:02x}"


# ---------------------------------------------------------------- device I/O
def _ioc(direction, nr, size):
    return (direction << 30) | (size << 16) | (ord('H') << 8) | nr


def HIDIOCSFEATURE(n): return _ioc(3, 0x06, n)
def HIDIOCGFEATURE(n): return _ioc(3, 0x07, n)


class Keyboard:
    def __init__(self, dry_run=False):
        self.dry = dry_run
        self.fd = None
        self.wireless = False
        self.path = self.find()
        if not self.path:
            self.path = self.find(RX_VID, RX_PID)
            self.wireless = bool(self.path)
        if not self.path:
            die("AULA F75 not found — plug in the cable or the 2.4 GHz receiver")
        try:
            self.fd = os.open(self.path, os.O_RDWR)
        except PermissionError:
            die(f"no permission for {self.path}. Install the udev rule once: "
                "sudo ./install.sh --udev (in the OpenAula folder), then replug the keyboard")

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    @staticmethod
    def find(vid=VID, pid=PID):
        for dev in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
            try:
                ue = open(os.path.join(dev, "device/uevent")).read()
            except OSError:
                continue
            if f"HID_ID=0003:0000{vid:04X}:0000{pid:04X}" in ue and "input1" in ue:
                return "/dev/" + os.path.basename(dev)
        return None

    # ---- 2.4 GHz transport
    @staticmethod
    def _rx_packet(cmd, total, idx, data=b"", page=0):
        b = bytearray(20)
        b[0:5] = bytes([RX_REPORT, cmd, total, idx, (page << 4) | len(data)])
        b[5:5 + len(data)] = data
        b[19] = sum(b[:19]) & 0xFF
        return bytes(b)

    def _rx_read(self, timeout):
        """Next config-channel reply (report 0x13), or None. Other input reports
        (typing, media keys) also arrive here and are dropped unread."""
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0 or not select.select([self.fd], [], [], left)[0]:
                return None
            r = os.read(self.fd, 64)
            if len(r) >= 20 and r[0] == RX_REPORT and (sum(r[:19]) & 0xFF) == r[19]:
                return r

    def _rx_drain(self):
        while self._rx_read(0):
            pass

    def _rx_send(self, pkt):
        if self.dry:
            print(f"  OUT {pkt.hex(' ')}")
            return
        os.write(self.fd, pkt)

    def _rx_request(self, cmd, tries=6):
        """Read-type wireless command: returns the reassembled payload."""
        for _ in range(tries):
            self._rx_drain()
            os.write(self.fd, self._rx_packet(cmd, 1, 0))
            chunks, total = {}, None
            while True:
                r = self._rx_read(0.4)
                if r is None:
                    break
                if r[1] != cmd:
                    continue
                total = r[2]
                chunks[r[3]] = r[5:5 + (r[4] & 0x0F)]
                if len(chunks) == total:
                    return b"".join(chunks[i] for i in range(total))
        die("no complete reply from the keyboard over 2.4 GHz — is it switched on and in 2.4 GHz mode?")

    def _rx_write(self, cmd, payload, page=0):
        parts = [payload[i:i + RX_CHUNK] for i in range(0, len(payload), RX_CHUNK)] or [b""]
        for idx, part in enumerate(parts):
            pkt = self._rx_packet(cmd, len(parts), idx, part, page)
            if self.dry:
                self._rx_send(pkt)
                continue
            for _ in range(4):
                self._rx_drain()
                os.write(self.fd, pkt)
                r = self._rx_read(0.3)
                while r is not None and r[1] != cmd:
                    r = self._rx_read(0.3)
                if r == pkt:          # the keyboard echoes each chunk it received
                    break
            else:
                die(f"keyboard did not acknowledge chunk {idx + 1}/{len(parts)} over 2.4 GHz")

    def set_feature(self, buf):
        buf = bytearray(buf) + bytearray(REPORT_LEN - len(buf))
        if self.dry:
            print(f"  SET {bytes(buf[:8]).hex(' ')} | {bytes(buf[8:40]).hex()}...")
            return
        fcntl.ioctl(self.fd, HIDIOCSFEATURE(REPORT_LEN), bytes(buf))
        time.sleep(0.05)

    def get_feature(self):
        buf = bytearray(REPORT_LEN)
        buf[0] = 0x06
        fcntl.ioctl(self.fd, HIDIOCGFEATURE(REPORT_LEN), buf, True)
        return bytes(buf)

    def query(self, cmd, length, page=0):
        """Read-type command: send header, then fetch the reply."""
        hdr = bytes([0x06, cmd, page, 0, 1, 0, length & 0xff, length >> 8])
        fcntl.ioctl(self.fd, HIDIOCSFEATURE(REPORT_LEN), hdr + bytes(REPORT_LEN - 8))
        time.sleep(0.03)
        r = self.get_feature()
        if r[1] != cmd:
            die(f"unexpected reply to command {cmd:#x}: {r[:8].hex(' ')}")
        return r

    def write(self, cmd, payload, page=0):
        if self.wireless:
            if cmd not in RX_WRITE_CMD:
                die(f"command {cmd:#x} isn't supported over 2.4 GHz — connect the cable for this")
            if cmd == 0x03 and page >= 2:
                # Only layers 0-1 were seen over 2.4 GHz; the layer-2/3 encoding is unverified and
                # sending it may corrupt the key map. Never send it wirelessly.
                if payload == EMPTY_LAYER:
                    return
                die("the Fn2 layer can only be written over the cable — connect it and try again")
            return self._rx_write(RX_WRITE_CMD[cmd], payload, page)
        n = len(payload)
        self.set_feature(bytes([0x06, cmd, page, 0, 1, 0, n & 0xff, n >> 8]) + payload)

    def model(self):
        if self.wireless:
            return self._rx_request(RX_INFO)[5]
        return self.query(0x82, 6, page=1)[13]

    def read_config(self):
        if self.wireless:
            cfg = bytearray(self._rx_request(RX_READ_CONFIG))
        else:
            cfg = bytearray(self.query(0x84, 0x80)[8:136])
        if cfg[126:128] != b"\x5a\xa5":
            die("config block looks invalid (no 5A A5 trailer) — refusing to write anything")
        if cfg[13:21] == cfg[0:8]:
            # seen after the vendor app glued a duplicated 2.4 GHz chunk into the block: every
            # setting after byte 13 is shifted. Writing it back would keep the keyboard broken.
            die("config block read from the keyboard is corrupted (shifted settings) — "
                "refusing to write. Connect the cable and run: openaula repair-config")
        return cfg


# ---------------------------------------------------------------- battery (2.4 GHz status messages)
# The keyboard sends status messages on its own over the receiver: report 0x13, cmd 0x0a.
# Payload "05 LL FF ..": LL = battery percent, FF bit 0x10 = charging (cable plugged in).
# It sends them when something changes (plugging in, waking up), so a reader has to listen.
BATTERY_PATH = os.path.join(_CONFIG, "openaula", "battery.json")


def parse_status(report):
    """Battery dict from a raw receiver input report, or None if it isn't a battery message."""
    r = bytes(report)
    if len(r) < 20 or r[0] != RX_REPORT or r[1] != 0x0A or (sum(r[:19]) & 0xFF) != r[19]:
        return None
    data = r[5:5 + (r[4] & 0x0F)]
    if len(data) >= 3 and data[0] == 0x05 and data[1] <= 100:
        return {"level": data[1], "charging": bool(data[2] & 0x10), "time": time.time()}
    return None


def load_battery():
    b = _read_json(BATTERY_PATH)
    return b if isinstance(b, dict) and {"level", "charging", "time"} <= b.keys() else None


def save_battery(b):
    _write_json(BATTERY_PATH, b)


def receiver_path():
    return Keyboard.find(RX_VID, RX_PID)


# ---------------------------------------------------------------- state (things the device can't read back)
def load_state():
    if not os.path.exists(STATE_PATH) and os.path.exists(_OLD_STATE_PATH):
        os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
        os.replace(_OLD_STATE_PATH, STATE_PATH)
        try:
            os.rmdir(os.path.dirname(_OLD_STATE_PATH))
        except OSError:
            pass
    st = _read_json(STATE_PATH)
    if not isinstance(st, dict):
        st = {}
    st.setdefault("remap", {})          # {matrix index (str): entry hex}
    st.setdefault("keycolors", {})      # {matrix index (str): RRGGBB}
    st.setdefault("palette", {})        # {effect id (str): [7 x RRGGBB]}
    st.setdefault("macros", {})         # {"idx" (base layer) or "layer:idx": macro}
    st.setdefault("layers", {})         # {"1"/"2": {matrix index (str): entry hex}}  Fn / Fn2 layer edits
    return st


def save_state(st):
    _write_json(STATE_PATH, st, indent=1)


def palette_payload(st):
    p = bytearray(512)
    for m in range(1, 24):
        cols = st["palette"].get(str(m), DEFAULT_PALETTE if 1 <= m <= 13 else ["000000"] * 7)
        p[21 * m:21 * m + 21] = bytes.fromhex("".join(cols))
    p[506:508] = b"\x5a\xa5"
    return bytes(p)


LAYERS = {"base": 0, "fn": 1, "fn2": 2}


def macro_slot(key):
    """state macro key -> (layer, matrix index)"""
    if ":" in key:
        layer, idx = key.split(":")
        return int(layer), int(idx)
    return 0, int(key)


def macro_key(layer, idx):
    return str(idx) if layer == 0 else f"{layer}:{idx}"


def keymap_pages(st):
    pages = []
    for page, base in enumerate([DEFAULT_L0, DEFAULT_L1, {}, {}]):
        ents = dict(base)
        if page == 0:
            for k, v in st["remap"].items():
                ents[int(k)] = v
        elif page in (1, 2):
            # like the vendor app: a key turned into Fn/Fn2 keeps that role on the Fn and Fn2 layers too
            for k, v in st["remap"].items():
                if v.startswith("0d"):
                    ents[int(k)] = v
        for k, v in st["layers"].get(str(page), {}).items():  # explicit Fn/Fn2-layer edits win
            ents[int(k)] = v
        for n, k in enumerate(st["macros"]):
            layer, idx = macro_slot(k)
            if layer == page:
                ents[idx] = f"030101{n:02x}"  # play macro n
        p = bytearray(512)
        for i, e in ents.items():
            p[4 * i:4 * i + 4] = bytes.fromhex(e)
        p[508:512] = b"\x00\x00\x5a\xa5"
        pages.append(bytes(p))
    return pages


def layer_entries(st, layer):
    """Effective {matrix index: entry hex} for a layer, as it will be sent."""
    page = keymap_pages(st)[layer]
    return {i: page[4 * i:4 * i + 4].hex() for i in range(127) if page[4 * i:4 * i + 4] != b"\0" * 4}


def factory_entry(layer, idx):
    return [DEFAULT_L0, DEFAULT_L1, {}][layer].get(idx, "00000000")


# names for entries found on the factory Fn layer
_SYSTEM = {0x01: "Win lock"}
_LIGHT = {"0301": "Brightness +", "0302": "Brightness −", "0401": "Effect speed +", "0402": "Effect speed −"}
_LIGHT_SHORT = {"0301": "Br +", "0302": "Br −", "0401": "Spd +", "0402": "Spd −"}
_MEDIA_SHORT = {"mute": "Mute", "volup": "Vol +", "voldown": "Vol −", "play": "Play", "next": "Next",
                "prev": "Prev", "stop": "Stop", "calc": "Calc", "mail": "Mail", "browser": "Web"}
_MOD_SHORT = {"lctrl": "Ctrl", "lshift": "Shift", "lalt": "Alt", "lwin": "Win",
              "rctrl": "RCtrl", "rshift": "RShift", "ralt": "RAlt", "rwin": "RWin"}
_SHORT = {"printscreen": "PrtSc", "scrolllock": "ScrLk", "pause": "Pause", "insert": "Ins", "home": "Home",
          "pgup": "PgUp", "pgdn": "PgDn", "delete": "Del", "backspace": "Bksp", "capslock": "Caps",
          "escape": "Esc", "esc": "Esc", "enter": "Enter", "space": "Space", "tab": "Tab", "menu": "Menu"}


def describe_entry(e, short=False):
    """Human-readable name for a 4-byte key-map entry."""
    b = bytes.fromhex(e)
    typ = b[0]
    if e == "00000000":
        return "None" if short else "Disabled"
    if typ == 0x00:
        mods = [_MOD_SHORT[m] if short else m for m, bit in MODS.items() if b[1] & bit]
        code = next((k for k, v in USAGES.items() if v == b[3]), f"0x{b[3]:02x}") if b[3] else ""
        if short:
            code = _SHORT.get(code, code.upper() if len(code) <= 3 else code.capitalize())
        return "+".join(mods + ([code] if code else []))
    if typ == 0x02:
        u = (b[2] << 8) | b[3]
        name = next((k for k, v in CONSUMER.items() if v == u), None)
        if short:
            return _MEDIA_SHORT.get(name, f"Media {u:#x}")
        return f"Media: {name}" if name else f"Media 0x{u:04x}"
    if typ == 0x03:
        return "Macro"
    if typ == 0x07:
        n = _SYSTEM.get(b[3])
        return n or (f"Sys{b[3]:02X}" if short else f"Built-in system function 0x{b[3]:02x}")
    if typ == 0x08:
        n = (_LIGHT_SHORT if short else _LIGHT).get(b[1:3].hex())
        if n:
            return n
        return f"Lt{b[1]:X}{b[2]:X}" if short else f"Built-in lighting function {b[1:4].hex()}"
    if typ == 0x0D:
        return "Fn2" if b[1] else "Fn"
    return e


EMPTY_LAYER = bytes(508) + b"\x00\x00\x5a\xa5"  # a key-map page with no entries

LED_COUNT = 126  # per-key data is planar: R[126], G[126], B[126], padded to 384 bytes


def keycolor_payload(st):
    p = bytearray(384)
    for k, v in st["keycolors"].items():
        i = int(k)
        r, g, b = bytes.fromhex(v)
        p[i], p[LED_COUNT + i], p[2 * LED_COUNT + i] = r, g, b
    return bytes(p)


# ---------------------------------------------------------------- high-level API (shared by CLI and GUI)
def effect_id(name):
    if name.isdigit() and int(name) in EFFECTS:
        return int(name)
    for k, v in EFFECTS.items():
        if v == name.lower():
            return k
    die(f"unknown effect '{name}' (see: openaula effects)")


def device_info():
    """-> (hidraw path, model byte, connection: "cable" or "2.4 GHz")"""
    with Keyboard() as kb:
        return kb.path, kb.model(), "2.4 GHz" if kb.wireless else "cable"


def get_status():
    """-> dict(effect, brightness, speed, rainbow, color)"""
    with Keyboard() as kb:
        cfg = kb.read_config()
    eff = cfg[10]
    br, sp = cfg[56 + 2 * eff], cfg[57 + 2 * eff]
    slot = sp & 0x0f
    pal = load_state()["palette"].get(str(eff), DEFAULT_PALETTE)
    return {"effect": eff, "brightness": br, "speed": sp >> 4,
            "rainbow": slot == 7, "color": pal[slot] if slot < 7 else None}


def apply_light(eff, brightness=None, speed=None, color=None, rainbow=False, dry_run=False):
    if eff not in EFFECTS:
        die(f"unknown effect {eff}")
    st = load_state()
    with Keyboard(dry_run) as kb:
        cfg = kb.read_config()
        cfg[10] = eff
        cfg[9] = 1 if eff == 21 else 0
        if eff:
            bi, si = 56 + 2 * eff, 57 + 2 * eff
            if brightness is not None:
                if not 0 <= brightness <= 9: die("brightness is 0-9")
                cfg[bi] = brightness
            if speed is not None:
                if not 0 <= speed <= 4: die("speed is 0-4")
                cfg[si] = (speed << 4) | (cfg[si] & 0x0f)
            palette_changed = False
            if rainbow:
                cfg[si] = (cfg[si] & 0xf0) | 7
            elif color:
                pal = list(st["palette"].get(str(eff), DEFAULT_PALETTE))
                new = parse_rgb(color)
                # send the 512-byte palette only when needed: it is the slow part over 2.4 GHz
                palette_changed = pal[0] != new or str(eff) not in st["palette"] or (cfg[si] & 0x0f) != 0
                pal[0] = new
                st["palette"][str(eff)] = pal
                cfg[si] = (cfg[si] & 0xf0) | 0
        kb.write(0x04, bytes(cfg))
        if eff and eff != 21 and palette_changed:
            kb.write(0x0a, palette_payload(st))
        if eff == 21:
            kb.write(0x06, keycolor_payload(st))
    if not dry_run:
        save_state(st)


def apply_keycolors(colors, brightness=None, dry_run=False, overlay=None):
    """colors: {matrix index: RRGGBB} for the whole board; switches to the custom effect.
    overlay: extra {matrix index: RRGGBB} drawn on top (e.g. a battery indicator) but not saved."""
    st = load_state()
    st["keycolors"] = {str(int(k)): parse_rgb(v) for k, v in colors.items()}
    sent = dict(st)
    if overlay:
        sent["keycolors"] = {**st["keycolors"], **{str(int(k)): parse_rgb(v) for k, v in overlay.items()}}
    if brightness is not None and not 0 <= brightness <= 9:
        die("brightness is 0-9")
    with Keyboard(dry_run) as kb:
        cfg = kb.read_config()
        cfg[10], cfg[9] = 21, 1
        if brightness is not None:
            cfg[56 + 42] = brightness
        kb.write(0x04, bytes(cfg))
        kb.write(0x06, keycolor_payload(sent))
    if not dry_run:
        save_state(st)


# Settings part (bytes 0-55) of a config block read from a working F75. Bytes 9-10 (effect) are set per use.
GOOD_SETTINGS = bytes.fromhex("0003030100000404070001200100000000000100020100ff0a00000001000301"
                              "000000000000000000000000000000000000000000000000")


# Lighting part (bytes 56-127) of the factory config: brightness/speed per effect + 5A A5 trailer.
# Taken from the first config the vendor app wrote, before any changes; matches its Reset for effects 1-18.
FACTORY_LIGHTING = bytes.fromhex(
    "ffff0947094709470947094709470947094709470947094709470947094709470947094709470947"
    "0937074707470744074407440744074407440744040904040404040404045aa5")
FACTORY_EFFECT = 11   # the vendor app's Reset selects "Neon stream"


def factory_config():
    cfg = bytearray(GOOD_SETTINGS + FACTORY_LIGHTING)
    cfg[9], cfg[10] = 0, FACTORY_EFFECT
    assert len(cfg) == 128 and cfg[126:] == b"\x5a\xa5"
    return bytes(cfg)


def factory_reset(clear_custom=False, dry_run=False):
    """Factory settings, lighting, palette and key map (all layers), like the vendor app's Reset.
    clear_custom also wipes the per-key painting and macros (the vendor Reset leaves those).
    Writes a complete block instead of editing the current one, so it also fixes a corrupted keyboard."""
    st = load_state()
    st["remap"], st["layers"], st["palette"] = {}, {}, {}
    if clear_custom:
        st["keycolors"], st["macros"] = {}, {}
    with Keyboard(dry_run) as kb:
        kb.write(0x04, factory_config())
        for i, page in enumerate(keymap_pages({**st, "macros": st["macros"]})):
            kb.write(0x03, page, page=i)
        if st["macros"]:
            kb.write(0x05, macro_blob(st))
        kb.write(0x0a, palette_payload(st))
        if clear_custom:
            kb.write(0x06, keycolor_payload(st))
    if not dry_run:
        save_state(st)


# ---------------------------------------------------------------- keyboard settings (in the 128-byte config block)
# Confirmed by capturing the vendor app over the cable: one byte each.
CFG_DEBOUNCE, CFG_TAP, CFG_SLEEP = 3, 22, 24
SLEEP_MINUTES = [1, 1.5, 2, 3, 4, 5, 10, 15, 20]     # the vendor app's choices; stored as minutes x 2


def get_keyboard_settings():
    """-> dict(debounce=2..5, tap=0 (off) or 10..127, sleep=0 (off) or minutes)"""
    with Keyboard() as kb:
        cfg = kb.read_config()
    return {"debounce": cfg[CFG_DEBOUNCE] + 1, "tap": cfg[CFG_TAP],
            "sleep": cfg[CFG_SLEEP] / 2 if cfg[CFG_SLEEP] else 0}


def set_keyboard_settings(debounce=None, tap=None, sleep=None, dry_run=False):
    """debounce: 2-5 stages; tap: 0 = off or 10-127 sensitivity; sleep: 0 = off or minutes (SLEEP_MINUTES)."""
    if debounce is not None and not 2 <= debounce <= 5:
        die("debounce is 2-5 stages")
    if tap is not None and not (tap == 0 or 10 <= tap <= 127):
        die("tap is off (0) or a sensitivity of 10-127")
    if sleep is not None and sleep != 0 and sleep not in SLEEP_MINUTES:
        die("sleep is off or one of: " + ", ".join(f"{m:g}" for m in SLEEP_MINUTES) + " minutes")
    with Keyboard(dry_run) as kb:
        cfg = kb.read_config()
        if debounce is not None:
            cfg[CFG_DEBOUNCE] = debounce - 1
        if tap is not None:
            cfg[CFG_TAP] = tap
        if sleep is not None:
            cfg[CFG_SLEEP] = int(sleep * 2)
        kb.write(0x04, bytes(cfg))


def repair_config(dry_run=False):
    """Rewrite the settings part of the config with known-good values; keeps lighting (bytes 56+)."""
    with Keyboard(dry_run) as kb:
        if kb.wireless:
            die("repair needs the cable — connect it and try again")
        raw = bytearray(kb.query(0x84, 0x80)[8:136])
        if raw[126:128] != b"\x5a\xa5":
            die("config block has no 5A A5 trailer — not touching it")
        eff = raw[10] if raw[10] in EFFECTS else 1
        new = bytearray(GOOD_SETTINGS) + raw[56:]
        new[9], new[10] = (1 if eff == 21 else 0), eff
        kb.write(0x04, bytes(new))


def cmd_factory_reset(a):
    what = "settings, lighting, effect colours and key map (all layers)"
    what += ", plus your per-key painting and macros" if a.all else " (your per-key painting and macros are kept)"
    if not (a.yes or a.dry_run):
        if not sys.stdin.isatty():
            die("factory-reset needs confirmation: add --yes")
        if input(f"Reset the keyboard to factory {what}? [y/N] ").strip().lower() not in ("y", "yes"):
            print("cancelled")
            return
    factory_reset(clear_custom=a.all, dry_run=a.dry_run)
    print("factory reset done — effect: Neon stream")


def cmd_keyboard(a):
    if a.debounce is None and a.tap is None and a.sleep is None:
        k = get_keyboard_settings()
        print(f"debounce: {k['debounce']} stages")
        print(f"tap:      {'off' if not k['tap'] else k['tap']}")
        sleep = "off" if not k["sleep"] else f"{k['sleep']:g} min"
        print(f"sleep:    {sleep} (2.4 GHz idle)")
        return
    tap = None if a.tap is None else (0 if a.tap.lower() == "off" else int(a.tap))
    sleep = None if a.sleep is None else (0 if a.sleep.lower() == "off" else float(a.sleep))
    set_keyboard_settings(a.debounce, tap, sleep, a.dry_run)
    print("keyboard settings updated")


def cmd_repair(a):
    repair_config(a.dry_run)
    print("config settings restored (lighting kept)")


def cmd_info(a):
    path, m, conn = device_info()
    print(f"device: {path} via {conn}  model byte: {m:#04x}" + ("  (AULA F75)" if m == 0xCD else "  (unknown model!)"))


def cmd_status(a):
    bat = load_battery()
    if bat:
        mins = int((time.time() - bat["time"]) / 60)
        print(f"battery:    {bat['level']}%{' (charging)' if bat['charging'] else ''}, "
              f"reported {mins} min ago")
    s = get_status()
    print(f"effect:     {s['effect']} ({EFFECTS.get(s['effect'], '?')})")
    if s["effect"]:
        colour = "rainbow" if s["rainbow"] else f"#{s['color']}"
        print(f"brightness: {s['brightness']}/9\nspeed:      {s['speed']}/4\ncolour:     {colour}")


def cmd_light(a):
    eff = effect_id(a.effect)
    apply_light(eff, a.brightness, a.speed, a.color, a.rainbow, a.dry_run)
    print(f"effect set to {EFFECTS[eff]}")


def cmd_keycolor(a):
    colors = {} if a.clear else dict(load_state()["keycolors"])
    if a.all:
        c = parse_rgb(a.all)
        colors = {str(i): c for i in set(KEYS.values())}
    for spec in a.keys:
        if "=" not in spec:
            die(f"expected KEY=RRGGBB, got '{spec}'")
        k, c = spec.rsplit("=", 1)
        colors[str(key_index(k))] = parse_rgb(c)
    apply_keycolors(colors, a.brightness, a.dry_run)
    print(f"custom colours applied ({len(colors)} keys set)")


# US-layout characters -> (HID usage, needs shift)
_SHIFTED = dict(zip('!@#$%^&*()_+{}|:"~<>?', '1234567890-=[]\\;\'`,./'))
_PLAIN = {' ': 'space', '-': 'minus', '=': 'equal', '[': 'lbracket', ']': 'rbracket', '\\': 'backslash',
          ';': 'semicolon', "'": 'quote', '`': 'grave', ',': 'comma', '.': 'dot', '/': 'slash',
          '\n': 'enter', '\t': 'tab'}
MOD_USAGE = {"lctrl": 0xE0, "lshift": 0xE1, "lalt": 0xE2, "lwin": 0xE3,
             "rctrl": 0xE4, "rshift": 0xE5, "ralt": 0xE6, "rwin": 0xE7}


def char_usage(ch):
    if ch.isascii() and ch.isalpha():
        return USAGES[ch.lower()], ch.isupper()
    if ch.isdigit():
        return USAGES[ch], False
    if ch in _PLAIN:
        return USAGES[_PLAIN[ch]], False
    if ch in _SHIFTED:
        base = _SHIFTED[ch]
        return USAGES[_PLAIN.get(base, base)], True
    die(f"can't type {ch!r} (US layout ASCII only)")


def text_events(text, delay):
    """-> list of (down, type, code, delay_ms); type 0 = key, 1 = modifier"""
    ev = []
    for ch in text:
        code, shift = char_usage(ch)
        if shift: ev.append((1, 1, 0xE1, delay))
        ev += [(1, 0, code, delay), (0, 0, code, delay)]
        if shift: ev.append((0, 1, 0xE1, delay))
    return ev


def combo_events(spec, delay):
    """'ctrl+c enter' -> press each combo in order, release in reverse"""
    ev = []
    for combo in spec.split():
        parts = []
        for k in combo.lower().split("+"):
            k = ALIASES.get(k, k)
            if k in MOD_USAGE: parts.append((1, MOD_USAGE[k]))
            elif k in USAGES: parts.append((0, USAGES[k]))
            else: die(f"unknown key '{k}' in --keys")
        ev += [(1, t, c, delay) for t, c in parts]
        ev += [(0, t, c, delay) for t, c in reversed(parts)]
    return ev


def encode_event(down, typ, code, delay):
    # from OemDrv.exe: [press(0x80) | type<<4 | delay[19:16]] [delay[15:8]] [delay[7:0]] [code]
    delay = min(int(delay), 0xFFFFF)
    b0 = (typ << 4) | ((delay >> 16) & 0x0F) | (0x80 if down else 0)
    return bytes([b0, (delay >> 8) & 0xFF, delay & 0xFF, code])


def macro_entry(m):
    if isinstance(m, str):  # old state format
        m = {"name": "m", "events": text_events(m, 10)}
    name = m["name"][:30].encode("utf-16-le")
    return bytes([len(name)]) + name + b"".join(encode_event(*e) for e in m["events"])


def macro_blob(st):
    entries = [macro_entry(m) for m in st["macros"].values()]
    table, data = bytearray(), bytearray()
    base = 4 * len(entries)
    for e in entries:
        table += (base + len(data)).to_bytes(2, "little") + len(e).to_bytes(2, "little")
        data += e
    blob = bytes(table + data)
    if len(blob) > 512:
        die(f"macros too long ({len(blob)} bytes, all macros together must fit in 512; "
            f"each typed character costs 8-16 bytes)")
    return blob


def push_keymap(st, dry):
    with Keyboard(dry) as kb:
        for i, page in enumerate(keymap_pages(st)):
            kb.write(0x03, page, page=i)
        if st["macros"]:
            kb.write(0x05, macro_blob(st))


def set_key(idx, remap=None, macro=None, layer=0, dry_run=False):
    """remap=entry hex | None (factory default); or macro=dict(name, events, desc).
    layer 0 = base, 1 = Fn, 2 = Fn2."""
    if layer not in (0, 1, 2):
        die("layer must be base, fn or fn2")
    st = load_state()
    over = st["remap"] if layer == 0 else st["layers"].setdefault(str(layer), {})
    over.pop(str(idx), None)
    st["macros"].pop(macro_key(layer, idx), None)
    if macro is not None:
        st["macros"][macro_key(layer, idx)] = macro
    elif remap is not None:
        over[str(idx)] = remap
    macro_blob(st)  # size check before touching the device
    push_keymap(st, dry_run)
    if not dry_run:
        save_state(st)


def reset_keys(dry_run=False):
    st = load_state()
    st["remap"], st["macros"], st["layers"] = {}, {}, {}
    push_keymap(st, dry_run)
    if not dry_run:
        save_state(st)


def make_macro(name, text=None, keys=None, delay=10):
    if bool(text) == bool(keys):
        die("give either text to type or a key sequence")
    ev = text_events(text, delay) if text else combo_events(keys, delay)
    return {"name": name[:8], "events": ev, "desc": text if text else f"keys: {keys}"}


def _warn_fn():
    if not has_fn_key(load_state()):
        print("warning: no key is mapped to Fn any more, so the Fn layer (media keys, lighting "
              "shortcuts) is unreachable. Map another key to fn, or run: openaula remap fn default",
              file=sys.stderr)


def cmd_remap(a):
    set_key(key_index(a.key), remap=remap_entry(a.target), layer=LAYERS[a.layer], dry_run=a.dry_run)
    print(f"{'' if a.layer == 'base' else a.layer + '+'}{a.key} -> {a.target}")
    _warn_fn()


def cmd_reset_keys(a):
    reset_keys(a.dry_run)
    print("key map restored to factory default")


def cmd_macro(a):
    idx = key_index(a.key)
    if a.clear:
        set_key(idx, layer=LAYERS[a.layer], dry_run=a.dry_run)
        print(f"{a.key}: macro removed")
        return
    text = a.text.replace("\\n", "\n").replace("\\t", "\t") if a.text else None
    m = make_macro(a.key, text, a.keys, a.delay)
    set_key(idx, macro=m, layer=LAYERS[a.layer], dry_run=a.dry_run)
    print(f"{a.key}: plays {m['desc']!r} ({len(m['events'])} events)")
    _warn_fn()


def cmd_macros(a):
    names = {v: k for k, v in KEYS.items()}
    st = load_state()
    if not st["macros"]:
        print("no macros")
    lname = {0: "", 1: "fn+", 2: "fn2+"}
    for k, m in st["macros"].items():
        layer, idx = macro_slot(k)
        print(f"{lname[layer] + names.get(idx, str(idx)):14} {m if isinstance(m, str) else m.get('desc')!r}")


def cmd_layer(a):
    names = {v: k for k, v in KEYS.items()}
    layer = LAYERS[a.layer]
    for i, e in sorted(layer_entries(load_state(), layer).items()):
        changed = " *" if e != factory_entry(layer, i) else ""
        print(f"{names.get(i, str(i)):10} {describe_entry(e)}{changed}")


def cmd_list(a):
    if a.what == "effects":
        for k, v in EFFECTS.items():
            print(f"{k:3}  {v}{'' if k in NO_COLOUR else '   (colour)'}")
    elif a.what == "keys":
        print(" ".join(sorted(KEYS)))
    else:
        print("keys:     ", " ".join(sorted(USAGES)))
        print("modifiers:", " ".join(MODS), "  (combine: ctrl+c)")
        print("media:    ", " ".join(CONSUMER))
        print("layers:   ", " ".join(LAYER_KEYS))
        print("special:   default none")


def main():
    ap = argparse.ArgumentParser(prog="openaula", description=__doc__.split("\n")[1])
    ap.add_argument("-n", "--dry-run", action="store_true", help="print packets instead of writing")
    ap.add_argument("--version", action="version", version=f"OpenAula {VERSION}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("info", help="check the keyboard is detected").set_defaults(f=cmd_info)
    sub.add_parser("status", help="show current lighting").set_defaults(f=cmd_status)
    sub.add_parser("repair-config", help="restore known-good keyboard settings if keys stop working "
                   "(cable only)").set_defaults(f=cmd_repair)
    p = sub.add_parser("keyboard", help="show or change debounce, tap and sleep")
    p.add_argument("--debounce", type=int, help="2-5 stages (higher = fewer double letters, lower = snappier)")
    p.add_argument("--tap", help="off or 10-127")
    p.add_argument("--sleep", help="off or minutes: " + ", ".join(f"{m:g}" for m in SLEEP_MINUTES) + " (2.4 GHz idle)")
    p.set_defaults(f=cmd_keyboard)
    p = sub.add_parser("factory-reset", help="factory settings, lighting, colours and key map (like the vendor Reset)")
    p.add_argument("--all", action="store_true", help="also clear the per-key painting and macros")
    p.add_argument("-y", "--yes", action="store_true", help="don't ask for confirmation")
    p.set_defaults(f=cmd_factory_reset)
    p = sub.add_parser("light", help="set lighting effect")
    p.add_argument("effect", help="name or number (see: openaula effects)")
    p.add_argument("-b", "--brightness", type=int, help="0-9")
    p.add_argument("-s", "--speed", type=int, help="0-4")
    g = p.add_mutually_exclusive_group()
    g.add_argument("-c", "--color", help="RRGGBB")
    g.add_argument("-r", "--rainbow", action="store_true")
    p.set_defaults(f=cmd_light)
    p = sub.add_parser("keycolor", help="per-key colours (Self-define effect)")
    p.add_argument("keys", nargs="*", help="KEY=RRGGBB ...")
    p.add_argument("--all", help="set every key to RRGGBB first")
    p.add_argument("--clear", action="store_true", help="turn all keys off first")
    p.add_argument("-b", "--brightness", type=int, help="0-9")
    p.set_defaults(f=cmd_keycolor)
    p = sub.add_parser("remap", help="remap a key (base layer, or --layer fn/fn2)")
    p.add_argument("key"); p.add_argument("target", help="key, modifier, ctrl+x, media key, fn, fn2, 'none' or 'default'")
    p.add_argument("-l", "--layer", choices=LAYERS, default="base")
    p.set_defaults(f=cmd_remap)
    sub.add_parser("reset-keys", help="restore factory key map (also clears macros)").set_defaults(f=cmd_reset_keys)
    p = sub.add_parser("macro", help="make a key type text or a key sequence")
    p.add_argument("key")
    p.add_argument("text", nargs="?", help="text to type (US layout; \\n = Enter, \\t = Tab)")
    p.add_argument("--keys", help="key sequence instead of text, e.g. 'ctrl+shift+t' or 'ctrl+a ctrl+c'")
    p.add_argument("-d", "--delay", type=int, default=10, help="delay per event in ms (default 10)")
    p.add_argument("--clear", action="store_true", help="remove the macro from this key")
    p.add_argument("-l", "--layer", choices=LAYERS, default="base")
    p.set_defaults(f=cmd_macro)
    sub.add_parser("macros", help="list macros").set_defaults(f=cmd_macros)
    p = sub.add_parser("layer", help="show what each key does on a layer")
    p.add_argument("layer", choices=LAYERS)
    p.set_defaults(f=cmd_layer)
    for w in ("effects", "keys", "targets"):
        sub.add_parser(w, help=f"list {w}").set_defaults(f=cmd_list, what=w)
    a = ap.parse_args()
    try:
        a.f(a)
    except AulaError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
    except OSError as e:
        print(f"error: lost contact with the keyboard ({e.strerror or e}) — was it unplugged or switched off?",
              file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
