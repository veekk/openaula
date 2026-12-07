#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 OpenAula contributors
"""OpenAula GUI + tray icon for the AULA F75. Uses the same protocol code as the CLI (openaula.py)."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import openaula as core  # noqa: E402

from PySide6.QtCore import QByteArray, QEvent, QObject, QRectF, QRunnable, QSize, QStandardPaths, Qt, QThread, QThreadPool, QTimer, Signal  # noqa: E402
from PySide6.QtNetwork import QLocalServer, QLocalSocket  # noqa: E402
from PySide6.QtGui import QAction, QActionGroup, QColor, QFont, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QButtonGroup, QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QGridLayout, QGroupBox, QHBoxLayout, QScrollArea, QToolButton,
    QLabel, QLineEdit, QListWidget, QMainWindow, QMenu, QMessageBox, QProgressBar, QPushButton,
    QRadioButton, QSlider, QSpinBox, QSystemTrayIcon, QTabWidget, QVBoxLayout, QWidget,
)

APP_NAME = "OpenAula"
ABOUT = (f"<b>OpenAula {core.VERSION}</b><br>Open-source Linux configurator for the AULA F75 keyboard "
         "(lighting, per-key colours, key remaps, Fn layers and macros).<br><br>"
         "Not affiliated with or endorsed by AULA. Protocol reverse-engineered from the vendor app.")

# ---------------------------------------------------------------- effect capabilities (from the app's LedOpt table)
EFFECT_LABELS = {
    0: "Off", 1: "Fixed on", 2: "Respire", 3: "Rainbow", 4: "Flash away", 5: "Raindrops",
    6: "Rainbow wheel", 7: "Ripples shining", 8: "Stars twinkle", 9: "Shadow disappear",
    10: "Retro snake", 11: "Neon stream", 12: "Reaction", 13: "Sine wave", 14: "Scanning",
    15: "Rotating windmill", 16: "Colorful waterfall", 17: "Blossoming", 18: "Rotating storm",
    21: "Custom (per-key)",
}
HAS_SPEED = set(EFFECT_LABELS) - {0, 1, 21}
HAS_COLOUR = set(EFFECT_LABELS) - {0, 3, 15, 16, 17, 21}

# ---------------------------------------------------------------- 75% layout in key units: (key, x, y, w)
_LAYOUT = [("esc", 0, 0, 1)]
_LAYOUT += [(f"f{i + 1}", 1.25 + i, 0, 1) for i in range(4)]
_LAYOUT += [(f"f{i + 5}", 5.5 + i, 0, 1) for i in range(4)]
_LAYOUT += [(f"f{i + 9}", 9.75 + i, 0, 1) for i in range(4)]
_LAYOUT += [("knob", 15, 0, 1)]


def _row(y, keys, x=0.0):
    out = []
    for k in keys:
        name, w = (k if isinstance(k, tuple) else (k, 1))
        if name:
            out.append((name, x, y, w))
        x += w
    return out


_LAYOUT += _row(1.25, ["grave", "1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "minus", "equal",
                       ("backspace", 2), "delete"])
_LAYOUT += _row(2.25, [("tab", 1.5), "q", "w", "e", "r", "t", "y", "u", "i", "o", "p", "lbracket",
                       "rbracket", ("backslash", 1.5), "pgup"])
_LAYOUT += _row(3.25, [("capslock", 1.75), "a", "s", "d", "f", "g", "h", "j", "k", "l", "semicolon",
                       "quote", ("enter", 2.25), "pgdn"])
_LAYOUT += _row(4.25, [("lshift", 2.25), "z", "x", "c", "v", "b", "n", "m", "comma", "dot", "slash",
                       ("rshift", 1.75), "up", "end"])
_LAYOUT += _row(5.25, [("lctrl", 1.25), ("lwin", 1.25), ("lalt", 1.25), ("space", 6.25), "fn", "rctrl",
                       (None, 1), "left", "down", "right"])
LAYOUT = _LAYOUT
LAYOUT_W, LAYOUT_H = 16.0, 6.25

KEY_LABELS = {
    "esc": "Esc", "grave": "`", "minus": "-", "equal": "=", "backspace": "Bksp", "delete": "Del",
    "tab": "Tab", "lbracket": "[", "rbracket": "]", "backslash": "\\", "pgup": "PgUp", "capslock": "Caps",
    "semicolon": ";", "quote": "'", "enter": "Enter", "pgdn": "PgDn", "lshift": "Shift", "comma": ",",
    "dot": ".", "slash": "/", "rshift": "Shift", "up": "↑", "end": "End", "lctrl": "Ctrl", "lwin": "Win",
    "lalt": "Alt", "space": "", "fn": "Fn", "rctrl": "Ctrl", "left": "←", "down": "↓", "right": "→",
    "knob": "⟳",
}


def key_label(name):
    return KEY_LABELS.get(name, name.upper())


# ---------------------------------------------------------------- background device worker (one job at a time)
class _Signals(QObject):
    done = Signal(object, object)  # (callback, result)
    failed = Signal(str)


class _Job(QRunnable):
    def __init__(self, fn, signals, on_done):
        super().__init__()
        self.fn, self.sig, self.on_done = fn, signals, on_done

    def run(self):
        try:
            r = self.fn()
        except core.AulaError as e:
            self.sig.failed.emit(str(e))
        except OSError as e:
            self.sig.failed.emit(f"device error: {e}")
        else:
            self.sig.done.emit(self.on_done, r)


class BatteryWatcher(QThread):
    """Listens on the 2.4 GHz receiver for the keyboard's battery messages.
    Every other input report (typing, media keys) is read and dropped without being looked at."""
    battery = Signal(dict)

    def __init__(self):
        super().__init__()
        self._stop = False

    def stop(self):
        self._stop = True
        self.wait(2000)

    def run(self):
        import select
        while not self._stop:
            path = core.receiver_path()
            if not path:
                self.msleep(3000)
                continue
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                self.msleep(3000)
                continue
            try:
                while not self._stop:
                    if not select.select([fd], [], [], 0.5)[0]:
                        continue
                    b = core.parse_status(os.read(fd, 64))
                    if b:
                        core.save_battery(b)
                        self.battery.emit(b)
            except OSError:
                pass  # receiver unplugged: wait and reopen
            finally:
                os.close(fd)
            self.msleep(1000)


def battery_text(b, long=False):
    if not b:
        return "Battery: waiting for the keyboard to report" if long else ""
    mins = int((time.time() - b["time"]) / 60)
    ago = "just now" if mins < 1 else (f"{mins} min ago" if mins < 60 else f"{mins // 60} h ago")
    charge = " ⚡ charging" if b["charging"] else ""
    return f"Battery {b['level']}%{charge}" + (f" · reported {ago}" if long else "")


# ---------------------------------------------------------------- GUI settings (~/.config/openaula/settings.json)
SETTINGS_PATH = os.path.join(core._CONFIG, "openaula", "settings.json")
AUTOSTART_PATH = os.path.join(core._CONFIG, "autostart", "openaula.desktop")
DEFAULT_SETTINGS = {
    "tray_icon": "battery",      # "battery": keyboard + battery-level bar; "keyboard": plain icon
    "notify_low": True, "low_level": 20, "critical_level": 10,
    "notify_full": True,         # tell me when charging reaches 100 %
    "close_to_tray": True,       # window close button hides to the tray instead of quitting
    "start_hidden": True,        # autostart starts in the tray, without opening the window
    "geometry": "",              # last window size/position (Qt saveGeometry, base64)
    "kb_indicator": "off",       # battery shown on the keys (Custom effect): "off", "key" or "gauge"
    "kb_indicator_key": "esc",   # the key used by the "key" indicator
    "low_alert": False,          # switch to red breathing at the critical level
    "alert_restore": None,       # lighting to go back to after a low-battery alert
}


def load_settings():
    s = dict(DEFAULT_SETTINGS)
    saved = core._read_json(SETTINGS_PATH)
    if isinstance(saved, dict):
        s.update({k: v for k, v in saved.items() if k in DEFAULT_SETTINGS})
    return s


def save_settings(s):
    core._write_json(SETTINGS_PATH, s, indent=1)


def autostart_enabled():
    return os.path.exists(AUTOSTART_PATH)


def set_autostart(on, hidden):
    if not on:
        if os.path.exists(AUTOSTART_PATH):
            os.remove(AUTOSTART_PATH)
        return
    import shutil
    exe = shutil.which("openaula-gui") or os.path.realpath(__file__)
    os.makedirs(os.path.dirname(AUTOSTART_PATH), exist_ok=True)
    with open(AUTOSTART_PATH, "w") as f:
        f.write("[Desktop Entry]\nType=Application\nName=OpenAula\n"
                "Comment=AULA F75 lighting, keys and battery in the tray\n"
                f"Exec={exe}{' --tray' if hidden else ''}\nIcon=input-keyboard\nTerminal=false\n"
                "X-GNOME-Autostart-enabled=true\n")


STALE_BATTERY_S = 12 * 3600   # older readings are drawn greyed out


def battery_color(level, value=1.0):
    """Green (100 %) → yellow (50 %) → red (0 %), as pure colours that look right on the keyboard's LEDs."""
    level = max(0, min(100, level))
    return QColor.fromHsvF(level / 100 * 120 / 360, 1.0, value)


GAUGE_KEYS = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0"]
ALERT_LIGHT = {"effect": 2, "brightness": 9, "speed": 4, "rainbow": False, "color": "ff0000"}   # red breathing


def battery_overlay(settings, b):
    """{matrix index: RRGGBB} drawn over the Custom painting to show the battery, or {}."""
    mode = settings.get("kb_indicator", "off")
    if mode == "off" or not b:
        return {}
    if mode == "key":
        name = settings.get("kb_indicator_key", "esc")
        return {core.KEYS[name]: battery_color(b["level"]).name()[1:]} if name in core.KEYS else {}
    # gauge: key 1 = 10 % (red) … key 0 = 100 % (green); lit up to the level, rounded up
    lit = max(1, -(-b["level"] // 10))
    return {core.KEYS[k]: (battery_color(100 * i / 9).name()[1:] if i < lit else "000000")
            for i, k in enumerate(GAUGE_KEYS)}


def battery_pixmap(b, size=64, fg=None):
    """A battery glyph: fill = level, colour by level, bolt when charging, '?' when unknown."""
    fg = QColor(fg or "#eff0f1")
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    s = size / 64
    body = QRectF(3 * s, 12 * s, 51 * s, 40 * s)
    p.setPen(QPen(fg, 5 * s))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(body, 7 * s, 7 * s)
    p.setPen(Qt.NoPen)
    p.setBrush(fg)
    p.drawRoundedRect(QRectF(55 * s, 24 * s, 7 * s, 16 * s), 2 * s, 2 * s)          # terminal
    inner = body.adjusted(7 * s, 7 * s, -7 * s, -7 * s)
    if not b:
        f = QFont()
        f.setPixelSize(int(26 * s))
        f.setBold(True)
        p.setFont(f)
        p.setPen(fg)
        p.drawText(body, Qt.AlignCenter, "?")
    else:
        level = max(0, min(100, b["level"]))
        col = battery_color(level)
        if time.time() - b.get("time", 0) > STALE_BATTERY_S:
            col = QColor("#7f8c8d")
        p.setBrush(col)
        p.drawRoundedRect(QRectF(inner.x(), inner.y(), max(3 * s, inner.width() * level / 100), inner.height()),
                          2 * s, 2 * s)
        if b["charging"]:
            bolt = QPainterPath()
            cx, cy = body.center().x(), body.center().y()
            for i, (dx, dy) in enumerate([(4, -19), (-11, 3), (-1, 3), (-5, 19), (11, -4), (1, -4)]):
                (bolt.moveTo if i == 0 else bolt.lineTo)(cx + dx * s, cy + dy * s)
            bolt.closeSubpath()
            p.setPen(QPen(QColor("#232629"), 2 * s))
            p.setBrush(QColor("#fdbc4b"))
            p.drawPath(bolt)
    p.end()
    return pm


def keyboard_battery_pixmap(b, size=64, fg=None):
    """Tray icon: a keyboard (so it's clearly the keyboard) with a battery bar along the bottom.
    Bar colour/length = level, bolt = charging, empty dashed bar = unknown, grey = old reading."""
    fg = QColor(fg or "#eff0f1")
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    s = size / 64
    # keyboard body with three rows of keys and a space bar
    kb = QRectF(2.5 * s, 3 * s, 59 * s, 36 * s)
    p.setPen(QPen(fg, 4.5 * s))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(kb, 7 * s, 7 * s)
    p.setPen(Qt.NoPen)
    p.setBrush(fg)
    for row, y in enumerate((10, 20)):                       # two rows of five big keys
        for i in range(5):
            p.drawRoundedRect(QRectF((10 + row * 2.5 + i * 9.5) * s, y * s, 6.5 * s, 6 * s), 1.5 * s, 1.5 * s)
    p.drawRoundedRect(QRectF(17 * s, 30 * s, 30 * s, 5 * s), 1.5 * s, 1.5 * s)   # space bar
    # battery bar
    bar = QRectF(2.5 * s, 44 * s, 54 * s, 17 * s)
    p.setPen(QPen(fg, 3.5 * s, Qt.DashLine if not b else Qt.SolidLine))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(bar, 4.5 * s, 4.5 * s)
    p.setPen(Qt.NoPen)
    p.setBrush(fg)
    p.drawRoundedRect(QRectF(57.5 * s, 48 * s, 4.5 * s, 9 * s), 1.5 * s, 1.5 * s)   # terminal
    if b:
        level = max(0, min(100, b["level"]))
        col = battery_color(level)
        if time.time() - b.get("time", 0) > STALE_BATTERY_S:
            col = QColor("#7f8c8d")
        inner = bar.adjusted(4 * s, 4 * s, -4 * s, -4 * s)
        p.setBrush(col)
        p.drawRoundedRect(QRectF(inner.x(), inner.y(), max(3 * s, inner.width() * level / 100), inner.height()),
                          1.5 * s, 1.5 * s)
        if b["charging"]:
            bolt = QPainterPath()
            cx, cy = bar.center().x(), bar.center().y()
            for i, (dx, dy) in enumerate([(2.5, -9), (-6, 1.5), (-0.5, 1.5), (-2.5, 9), (6, -1.5), (0.5, -1.5)]):
                (bolt.moveTo if i == 0 else bolt.lineTo)(cx + dx * s, cy + dy * s)
            bolt.closeSubpath()
            p.setPen(QPen(QColor("#232629"), 1.5 * s))
            p.setBrush(QColor("#fdbc4b"))
            p.drawPath(bolt)
    p.end()
    return pm


class Device(QObject):
    """Runs openaula calls off the UI thread, strictly one after another."""
    error = Signal(str)
    busy = Signal(bool)

    def __init__(self):
        super().__init__()
        self.pool = QThreadPool()
        self.pool.setMaxThreadCount(1)
        self.sig = _Signals()
        self.sig.done.connect(self._done)
        self.sig.failed.connect(self._failed)
        self.pending = 0

    def run(self, fn, on_done=None):
        self.pending += 1
        self.busy.emit(True)
        self.pool.start(_Job(fn, self.sig, on_done))

    def _finish(self):
        self.pending -= 1
        if not self.pending:
            self.busy.emit(False)

    def _done(self, cb, result):
        self._finish()
        if cb:
            cb(result)

    def _failed(self, msg):
        self._finish()
        self.error.emit(msg)


# ---------------------------------------------------------------- keyboard drawing
class KeyboardView(QWidget):
    keyClicked = Signal(str, object)  # key name, mouse button

    def __init__(self, paint_mode=False):
        super().__init__()
        self.paint_mode = paint_mode   # True: drag paints; False: click selects
        self.colors = {}               # key -> QColor fill
        self.badges = {}               # key -> small text under label
        self.selected = None
        self._drag_button = None
        self._last = None
        self.setMouseTracking(True)
        self.setMinimumSize(520, 200)
        sp = self.sizePolicy()
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)

    PAD = 8
    MAX_WIDEN = 1.8   # keys may get up to 80 % wider than tall, so the board fills wide / short areas

    def sizeHint(self):
        return QSize(800, self.heightForWidth(800))

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        # square keys at this width; the layout gives any extra height to other widgets
        return int((w - 2 * self.PAD) / LAYOUT_W * LAYOUT_H + 2 * self.PAD)

    def _geom(self):
        pad = self.PAD
        ux = (self.width() - 2 * pad) / LAYOUT_W
        uy = (self.height() - 2 * pad) / LAYOUT_H
        uy = min(uy, ux)                       # never taller than square
        ux = min(ux, uy * self.MAX_WIDEN)      # at most 40 % wider than tall
        ox = (self.width() - ux * LAYOUT_W) / 2
        oy = pad + ((self.height() - 2 * pad) - uy * LAYOUT_H) / 2
        return ux, uy, ox, oy

    def key_rect(self, x, y, w):
        ux, uy, ox, oy = self._geom()
        g = min(ux, uy) * 0.06
        return QRectF(ox + x * ux + g, oy + y * uy + g, w * ux - 2 * g, uy - 2 * g)

    def key_at(self, pos):
        for name, x, y, w in LAYOUT:
            if self.key_rect(x, y, w).contains(pos):
                return name
        return None

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pal = self.palette()
        base = pal.window().color()
        dark = base.lightness() < 128
        ux, uy, _, _ = self._geom()
        unit = uy
        f = QFont(self.font())
        f.setPixelSize(max(9, int(unit * 0.26)))
        small = QFont(f)
        small.setPixelSize(max(8, int(unit * 0.2)))
        for name, x, y, w in LAYOUT:
            r = self.key_rect(x, y, w)
            fill = self.colors.get(name)
            cap = QColor("#2b2d31") if dark else QColor("#e9eaee")
            path = QPainterPath()
            if name == "knob":
                d = min(r.width(), r.height())
                path.addEllipse(QRectF(r.center().x() - d / 2, r.center().y() - d / 2, d, d))
            else:
                path.addRoundedRect(r, unit * 0.12, unit * 0.12)
            p.fillPath(path, cap)
            if fill is not None:
                glow = QColor(fill)
                glow.setAlpha(230)
                inner = QPainterPath()
                if name == "knob":
                    d = min(r.width(), r.height()) - 6
                    inner.addEllipse(QRectF(r.center().x() - d / 2, r.center().y() - d / 2, d, d))
                else:
                    inner.addRoundedRect(r.adjusted(3, 3, -3, -3), unit * 0.09, unit * 0.09)
                p.fillPath(inner, glow)
            sel = name == self.selected
            pen = QPen(pal.highlight().color() if sel else (QColor("#44474d") if dark else QColor("#b9bcc4")),
                       2.5 if sel else 1)
            p.setPen(pen)
            p.drawPath(path)
            # text colour readable on the fill
            txt = pal.text().color()
            if fill is not None:
                txt = QColor("black") if QColor(fill).lightness() > 140 else QColor("white")
            p.setPen(txt)
            p.setFont(f)
            badge = self.badges.get(name)
            strong = True
            if isinstance(badge, tuple):
                badge, strong = badge
            if badge:
                p.drawText(r.adjusted(0, 2, 0, -r.height() * 0.42), Qt.AlignCenter, key_label(name))
                p.setFont(small)
                p.setPen(txt if fill is not None else
                         (pal.highlight().color() if strong else pal.placeholderText().color()))
                br = r.adjusted(2, r.height() * 0.5, -2, -2)
                p.drawText(br, Qt.AlignCenter, p.fontMetrics().elidedText(badge, Qt.ElideRight, int(br.width())))
            else:
                p.drawText(r, Qt.AlignCenter, key_label(name))

    def mousePressEvent(self, e):
        k = self.key_at(e.position())
        self._drag_button, self._last = e.button(), k
        if k:
            self.keyClicked.emit(k, e.button())

    def mouseMoveEvent(self, e):
        if self.paint_mode and self._drag_button is not None:
            k = self.key_at(e.position())
            if k and k != self._last:
                self._last = k
                self.keyClicked.emit(k, self._drag_button)

    def mouseReleaseEvent(self, e):
        self._drag_button = None


class ColorButton(QPushButton):
    changed = Signal(QColor)

    def __init__(self, color="#ff0000"):
        super().__init__()
        self.setFixedSize(64, 28)
        self.color = QColor(color)
        self.clicked.connect(self._pick)
        self._update()

    def set_color(self, c):
        self.color = QColor(c)
        self._update()

    def _update(self):
        self.setStyleSheet(f"background:{self.color.name()}; border:1px solid palette(mid); border-radius:4px;")
        self.setToolTip(self.color.name())

    def _pick(self):
        c = QColorDialog.getColor(self.color, self, "Pick colour")
        if c.isValid():
            self.set_color(c)
            self.changed.emit(c)


PRESET_COLOURS = ["#ff0000", "#ff7f00", "#ffd000", "#00ff00", "#00ffd0", "#00aaff",
                  "#0000ff", "#8000ff", "#ff00c8", "#ffffff"]


class Swatches(QWidget):
    """A row of one-click preset colours."""
    picked = Signal(QColor)

    def __init__(self, colours=PRESET_COLOURS):
        super().__init__()
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(4)
        for c in colours:
            b = QToolButton()
            b.setFixedSize(24, 24)
            b.setToolTip(c)
            b.setStyleSheet(f"QToolButton {{ background:{c}; border:1px solid palette(mid); border-radius:12px; }}"
                            "QToolButton:hover { border:2px solid palette(highlight); }")
            b.clicked.connect(lambda _=False, c=c: self.picked.emit(QColor(c)))
            h.addWidget(b)
        h.addStretch()


def preview_colours(eff, colour, rainbow):
    """Static keyboard preview for an effect: one colour, a rainbow across the board, or dark (Off)."""
    if eff == 0:
        return {}
    if eff in HAS_COLOUR and not rainbow:
        return {n: QColor(colour) for n, *_ in LAYOUT if n != "knob"}
    return {n: QColor.fromHsvF(min(x / LAYOUT_W, 0.999), 0.85, 1.0) for n, x, _, _ in LAYOUT if n != "knob"}


class LightingTab(QWidget):
    """Effect + controls on top, full-width keyboard below: a preview, or the paint canvas for Custom."""

    def __init__(self, dev):
        super().__init__()
        self.dev = dev
        self.loading = False
        self.gen = 0   # newest change wins: older queued writes are skipped
        self.timer = QTimer(self, singleShot=True, interval=250, timeout=self.apply)
        self.overlay = lambda: {}          # set by the app: battery indicator drawn over the painting
        self.user_changed = lambda: None   # set by the app: called when you change lighting yourself

        # --- controls
        self.effect = QComboBox()
        for k, v in EFFECT_LABELS.items():
            self.effect.addItem(v, k)
        self.effect.setMaxVisibleItems(len(EFFECT_LABELS))
        self.effect.setMinimumWidth(220)
        self.bright = QSlider(Qt.Horizontal, minimum=0, maximum=9, pageStep=1)
        self.speed = QSlider(Qt.Horizontal, minimum=0, maximum=4, pageStep=1)
        self.bright_lbl, self.speed_lbl = QLabel(), QLabel()
        self.colour = ColorButton()
        self.rainbow = QCheckBox("Rainbow")
        self.swatches = Swatches()
        # custom-effect brush
        self.brush = ColorButton("#00aaff")
        self.brush_swatches = Swatches()
        fill = QPushButton("Fill all")
        clear = QPushButton("Clear")

        self.form = form = QFormLayout()
        form.addRow("Effect", self.effect)                                        # row 0
        form.addRow("Brightness", self._with_label(self.bright, self.bright_lbl))  # row 1
        form.addRow("Speed", self._with_label(self.speed, self.speed_lbl))         # row 2
        crow = QHBoxLayout()
        crow.addWidget(self.colour)
        crow.addWidget(self.swatches, 1)
        crow.addWidget(self.rainbow)
        form.addRow("Colour", crow)                                               # row 3
        brow = QHBoxLayout()
        brow.addWidget(self.brush)
        brow.addWidget(self.brush_swatches, 1)
        brow.addWidget(fill)
        brow.addWidget(clear)
        form.addRow("Brush", brow)                                                # row 4

        # --- keyboard
        self.kb = KeyboardView(paint_mode=False)
        self.paint = {}            # Custom colours being edited (key name -> QColor)
        self.hint = QLabel()
        self.hint.setForegroundRole(QPalette.PlaceholderText)
        sent = QLabel("Changes are sent to the keyboard as you make them.")
        sent.setForegroundRole(QPalette.PlaceholderText)

        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addSpacing(6)
        lay.addWidget(self.kb)
        lay.addWidget(self.hint)
        lay.addStretch(1)
        lay.addWidget(sent)

        self.effect.currentIndexChanged.connect(self._changed)
        self.bright.valueChanged.connect(self._changed)
        self.speed.valueChanged.connect(self._changed)
        self.rainbow.toggled.connect(self._changed)
        self.colour.changed.connect(lambda _: (self.rainbow.setChecked(False), self._changed()))
        self.swatches.picked.connect(lambda c: (self.colour.set_color(c), self.rainbow.setChecked(False),
                                                self._changed()))
        self.brush_swatches.picked.connect(self.brush.set_color)
        self.kb.keyClicked.connect(self._paint)
        fill.clicked.connect(self._fill)
        clear.clicked.connect(self._clear)
        self.reload_paint()
        self.loading = True                       # selecting the initial effect must not write
        self.effect.setCurrentIndex(self.effect.findData(1))
        self.loading = False
        self._sync_enabled()

    @staticmethod
    def _with_label(slider, label):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(slider)
        label.setMinimumWidth(36)
        h.addWidget(label)
        return w

    # --- custom painting
    def reload_paint(self):
        names = {v: k for k, v in core.KEYS.items()}
        cols = core.load_state()["keycolors"]
        self.paint = {names[int(i)]: QColor("#" + c) for i, c in cols.items() if int(i) in names and c != "000000"}
        self._show_keyboard()

    def paint_colours(self):
        return {core.KEYS[n]: c.name()[1:] for n, c in self.paint.items()}

    def _edited(self):
        self._show_keyboard()
        if not self.loading:
            self.timer.start(600)    # a drag across keys becomes one write

    def _paint(self, key, button):
        if self.effect.currentData() != 21 or key == "knob":
            return
        if button == Qt.RightButton:
            if self.paint.pop(key, None) is None:
                return
        else:
            if self.paint.get(key) == self.brush.color:
                return
            self.paint[key] = QColor(self.brush.color)
        self._edited()

    def _fill(self):
        self.paint = {n: QColor(self.brush.color) for n, *_ in LAYOUT if n != "knob"}
        self._edited()

    def _clear(self):
        self.paint = {}
        self._edited()

    def _show_keyboard(self):
        eff = self.effect.currentData()
        custom = eff == 21
        self.kb.paint_mode = custom
        self.kb.setCursor(Qt.CrossCursor if custom else Qt.ArrowCursor)
        if custom:
            names = {v: k for k, v in core.KEYS.items()}
            over = {names[i]: QColor("#" + c) for i, c in self.overlay().items() if i in names}
            self.kb.colors = {**self.paint, **{n: c for n, c in over.items() if c != QColor("#000000")}}
            for n, c in over.items():
                if c == QColor("#000000"):
                    self.kb.colors.pop(n, None)
            self.kb.badges = ({n: ("batt", False) for n in over}
                              if len(over) == 1 else {})   # label the single indicator key only
        else:
            self.kb.colors = preview_colours(eff, self.colour.color, self.rainbow.isChecked())
            self.kb.badges = {}
        self.kb.update()

    # --- controls
    def _sync_enabled(self):
        eff = self.effect.currentData()
        # rows: effect, brightness, speed, colour, brush
        for row, show in enumerate((True, eff != 0, eff in HAS_SPEED, eff in HAS_COLOUR, eff == 21)):
            self.form.setRowVisible(row, show)
        self.colour.setEnabled(not self.rainbow.isChecked())
        self.swatches.setEnabled(not self.rainbow.isChecked())
        self.bright_lbl.setText(f"{self.bright.value()}/9")
        self.speed_lbl.setText(f"{self.speed.value()}/4")
        self.hint.setText("Left-click or drag to paint · right-click to turn a key off" if eff == 21 else
                          "All lights are off." if eff == 0 else
                          "Preview" if eff in HAS_COLOUR else "Preview — this effect uses its own colours")
        self._show_keyboard()

    def _changed(self, *_):
        self._sync_enabled()
        if not self.loading:
            self.timer.start(250)

    def load(self, s):
        self.loading = True
        i = self.effect.findData(s["effect"])
        if i >= 0:
            self.effect.setCurrentIndex(i)
        self.bright.setValue(min(9, s["brightness"]))
        self.speed.setValue(min(4, s["speed"]))
        self.rainbow.setChecked(s["rainbow"])
        if s["color"]:
            self.colour.set_color("#" + s["color"])
        self.loading = False
        self._sync_enabled()

    def snapshot(self):
        return {"effect": self.effect.currentData(), "brightness": self.bright.value(), "speed": self.speed.value(),
                "rainbow": self.rainbow.isChecked(), "color": self.colour.color.name()[1:]}

    def apply(self, user=True):
        if user:
            self.user_changed()
        eff = self.effect.currentData()
        kw = dict(brightness=self.bright.value() if eff else None,
                  speed=self.speed.value() if eff in HAS_SPEED else None)
        if eff in HAS_COLOUR:
            if self.rainbow.isChecked():
                kw["rainbow"] = True
            else:
                kw["color"] = self.colour.color.name()[1:]
        self.gen += 1
        gen = self.gen
        cols = self.paint_colours() if eff == 21 else None
        over = self.overlay() if eff == 21 else None

        def job():
            if gen != self.gen:      # a newer change is already queued: skip this one
                return
            if eff == 21:
                core.apply_keycolors(cols, kw["brightness"], overlay=over)
            else:
                core.apply_light(eff, **kw)
        self.dev.run(job)

    def set_effect(self, eff):
        self.effect.setCurrentIndex(self.effect.findData(eff))

    def set_brightness(self, b):
        self.bright.setValue(b)


# ---------------------------------------------------------------- key picker
# Linux evdev key codes (nativeScanCode - 8) -> openaula usage / modifier / media names.
EVDEV = {
    1: "esc", 2: "1", 3: "2", 4: "3", 5: "4", 6: "5", 7: "6", 8: "7", 9: "8", 10: "9", 11: "0",
    12: "minus", 13: "equal", 14: "backspace", 15: "tab", 16: "q", 17: "w", 18: "e", 19: "r", 20: "t",
    21: "y", 22: "u", 23: "i", 24: "o", 25: "p", 26: "lbracket", 27: "rbracket", 28: "enter", 29: "lctrl",
    30: "a", 31: "s", 32: "d", 33: "f", 34: "g", 35: "h", 36: "j", 37: "k", 38: "l", 39: "semicolon",
    40: "quote", 41: "grave", 42: "lshift", 43: "backslash", 44: "z", 45: "x", 46: "c", 47: "v", 48: "b",
    49: "n", 50: "m", 51: "comma", 52: "dot", 53: "slash", 54: "rshift", 56: "lalt", 57: "space",
    58: "capslock", 59: "f1", 60: "f2", 61: "f3", 62: "f4", 63: "f5", 64: "f6", 65: "f7", 66: "f8",
    67: "f9", 68: "f10", 70: "scrolllock", 87: "f11", 88: "f12", 96: "enter", 97: "rctrl", 99: "printscreen",
    100: "ralt", 102: "home", 103: "up", 104: "pgup", 105: "left", 106: "right", 107: "end", 108: "down",
    109: "pgdn", 110: "insert", 111: "delete", 113: "mute", 114: "voldown", 115: "volup", 119: "pause",
    125: "lwin", 126: "rwin", 127: "menu", 140: "calc", 150: "browser", 155: "mail", 163: "next",
    164: "play", 165: "prev", 166: "stop", 172: "browser",
    **{183 + i: f"f{13 + i}" for i in range(12)},
}

PICKER_SECTIONS = {
    "Keys": [
        ("Letters", [chr(c) for c in range(ord("a"), ord("z") + 1)]),
        ("Numbers", [str(i) for i in range(1, 10)] + ["0"]),
        ("Function", [f"f{i}" for i in range(1, 25)]),
        ("Editing", ["esc", "tab", "capslock", "enter", "space", "backspace", "delete", "insert", "menu"]),
        ("Navigation", ["up", "down", "left", "right", "home", "end", "pgup", "pgdn"]),
        ("Symbols", ["grave", "minus", "equal", "lbracket", "rbracket", "backslash", "semicolon", "quote",
                     "comma", "dot", "slash"]),
        ("System", ["printscreen", "scrolllock", "pause"]),
    ],
    "Modifiers": [("Left", ["lctrl", "lshift", "lalt", "lwin"]), ("Right", ["rctrl", "rshift", "ralt", "rwin"])],
    "Media": [("Playback", ["play", "prev", "next", "stop"]), ("Volume", ["mute", "voldown", "volup"]),
              ("Apps", ["browser", "mail", "calc"])],
    "Layers / special": [("Layers", ["fn", "fn2"]), ("Special", ["none"])],
}

PICK_LABELS = {
    **KEY_LABELS, "printscreen": "PrtSc", "scrolllock": "ScrLk", "pause": "Pause", "insert": "Ins",
    "home": "Home", "menu": "Menu", "space": "Space", "lctrl": "L Ctrl", "lshift": "L Shift", "lalt": "L Alt",
    "lwin": "L Win", "rctrl": "R Ctrl", "rshift": "R Shift", "ralt": "R Alt", "rwin": "R Win",
    "play": "Play/Pause", "prev": "Previous", "next": "Next", "stop": "Stop", "mute": "Mute",
    "voldown": "Volume −", "volup": "Volume +", "browser": "Browser", "mail": "Mail", "calc": "Calculator",
    "fn": "Fn", "fn2": "Fn2", "none": "Disabled", "knob": "Knob",
}


def pick_label(name):
    return PICK_LABELS.get(name, name.upper() if len(name) <= 3 else name.capitalize())


class CaptureButton(QPushButton):
    """Click, then press a key: emits (evdev-derived name, Qt modifiers)."""
    captured = Signal(str, object)

    def __init__(self):
        super().__init__("⌨  Press a key…")
        self.setCheckable(True)
        self.toggled.connect(lambda on: self.setText("Waiting — press a key or combo (click to cancel)" if on
                                                     else "⌨  Press a key…"))

    def event(self, e):
        if self.isChecked() and e.type() in (QEvent.ShortcutOverride, QEvent.KeyPress):
            if e.type() == QEvent.KeyPress and not e.isAutoRepeat():
                name = EVDEV.get(e.nativeScanCode() - 8)
                if name:
                    self.setChecked(False)
                    self.captured.emit(name, e.modifiers())
                else:
                    self.setText(f"Unknown key (code {e.nativeScanCode()}) — try another")
            e.accept()
            return True
        return super().event(e)


class KeyPicker(QDialog):
    """Grid of everything a key can become, plus press-to-capture and modifier toggles."""

    def __init__(self, parent, current_entry=None, title="Remap to"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(720, 460)
        self.base = None       # selected usage / media / layer name
        self.entry = current_entry

        self.capture = CaptureButton()
        self.capture.captured.connect(self._captured)
        self.mod_boxes = {}
        mods = QHBoxLayout()
        mods.addWidget(QLabel("Hold:"))
        for m, lbl in (("lctrl", "Ctrl"), ("lshift", "Shift"), ("lalt", "Alt"), ("lwin", "Win")):
            cb = QCheckBox(lbl)
            cb.toggled.connect(self._update_preview)
            self.mod_boxes[m] = cb
            mods.addWidget(cb)
        mods.addStretch()

        tabs = QTabWidget()
        self.buttons = {}
        group = QButtonGroup(self)
        group.setExclusive(True)
        for tab, sections in PICKER_SECTIONS.items():
            page = QWidget()
            v = QVBoxLayout(page)
            for sec, names in sections:
                v.addWidget(QLabel(f"<b>{sec}</b>"))
                grid = QGridLayout()
                grid.setSpacing(4)
                cols = 10 if tab == "Keys" else 4
                for n, name in enumerate(names):
                    b = QToolButton()
                    b.setText(pick_label(name))
                    b.setCheckable(True)
                    b.setMinimumSize(56 if tab == "Keys" else 120, 30)
                    b.setToolTip(name)
                    b.clicked.connect(lambda _=False, name=name: self._choose(name))
                    group.addButton(b)
                    grid.addWidget(b, n // cols, n % cols)
                    self.buttons[name] = b
                grid.setColumnStretch(cols, 1)
                v.addLayout(grid)
            v.addStretch()
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            tabs.addTab(scroll, tab)

        self.preview = QLabel()
        f = self.preview.font()
        f.setPointSizeF(f.pointSizeF() * 1.3)
        f.setBold(True)
        self.preview.setFont(f)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        self.ok = bb.button(QDialogButtonBox.Ok)

        lay = QVBoxLayout(self)
        lay.addWidget(self.capture)
        lay.addLayout(mods)
        lay.addWidget(tabs, 1)
        bottom = QHBoxLayout()
        bottom.addWidget(QLabel("Selected:"))
        bottom.addWidget(self.preview, 1)
        bottom.addWidget(bb)
        lay.addLayout(bottom)

        self._load(current_entry)
        self._update_preview()

    def _load(self, e):
        """Pre-select the current entry."""
        if not e:
            return
        b = bytes.fromhex(e)
        if b[0] == 0x00 and b[3]:
            self.base = next((k for k, v in core.USAGES.items() if v == b[3]), None)
            for m, cb in self.mod_boxes.items():
                cb.setChecked(bool(b[1] & core.MODS[m] or b[1] & (core.MODS[m] << 4)))
        elif b[0] == 0x00 and b[1]:
            mods = [m for m, bit in core.MODS.items() if b[1] & bit]
            self.base = mods[0] if len(mods) == 1 else None
        elif e == "00000000":
            self.base = "none"
        else:
            self.base = next((n for n in list(core.CONSUMER) + list(core.LAYER_KEYS)
                              if core.remap_entry(n) == e), None)
        if self.base in self.buttons:
            self.buttons[self.base].setChecked(True)

    def _is_plain_key(self, name):
        return name in core.USAGES

    def _choose(self, name):
        self.base = name
        if name in self.buttons:
            self.buttons[name].setChecked(True)
        self._update_preview()

    def _captured(self, name, qmods):
        for m, flag in (("lctrl", Qt.ControlModifier), ("lshift", Qt.ShiftModifier),
                        ("lalt", Qt.AltModifier), ("lwin", Qt.MetaModifier)):
            # a captured modifier alone selects that modifier, not "held" + itself
            self.mod_boxes[m].setChecked(bool(qmods & flag) and name not in core.MODS)
        self._choose(name)

    def _update_preview(self, *_):
        plain = self.base is not None and self._is_plain_key(self.base)
        for cb in self.mod_boxes.values():
            cb.setEnabled(plain or self.base is None)
        if self.base is None:
            self.entry = None
            self.preview.setText("— nothing selected —")
        elif plain:
            mods = sum(core.MODS[m] for m, cb in self.mod_boxes.items() if cb.isChecked())
            self.entry = f"00{mods:02x}00{core.USAGES[self.base]:02x}"
            held = [cb.text() for cb in self.mod_boxes.values() if cb.isChecked()]
            self.preview.setText(" + ".join(held + [pick_label(self.base)]))
        else:
            self.entry = core.remap_entry(self.base)
            self.preview.setText(pick_label(self.base))
        self.ok.setEnabled(self.entry is not None)


def entry_label(e):
    """Friendly name for an entry, as shown on the remap button."""
    b = bytes.fromhex(e)
    if b[0] == 0x00 and b[3]:
        held = [n for n, bit in (("Ctrl", 0x11), ("Shift", 0x22), ("Alt", 0x44), ("Win", 0x88)) if b[1] & bit]
        base = next((k for k, v in core.USAGES.items() if v == b[3]), f"0x{b[3]:02x}")
        return " + ".join(held + [pick_label(base)])
    if b[0] == 0x00 and b[1]:
        return " + ".join(pick_label(m) for m, bit in core.MODS.items() if b[1] & bit)
    for n in list(core.CONSUMER) + list(core.LAYER_KEYS):
        if core.remap_entry(n) == e:
            return pick_label(n)
    return "Disabled" if e == "00000000" else core.describe_entry(e)


LAYER_TITLES = ["Base layer", "Fn layer (hold Fn)", "Fn2 layer (hold Fn2)"]
LAYER_PREFIX = ["", "Fn+", "Fn2+"]


class KeysTab(QWidget):
    def __init__(self, dev):
        super().__init__()
        self.dev = dev
        self.layer = 0
        self.kb = KeyboardView()
        self.layer_box = QComboBox()
        self.layer_box.addItems(LAYER_TITLES)
        self.layer_hint = QLabel()
        self.layer_hint.setForegroundRole(QPalette.PlaceholderText)
        self.title = QLabel("Click a key above")
        f = self.title.font()
        f.setBold(True)
        self.title.setFont(f)

        self.mode_default = QRadioButton("Default")
        self.mode_remap = QRadioButton("Remap to")
        self.mode_macro = QRadioButton("Macro")
        self.modes = QButtonGroup(self)
        for i, b in enumerate((self.mode_default, self.mode_remap, self.mode_macro)):
            self.modes.addButton(b, i)
        self.target = QPushButton("Choose…")
        self.target_entry = None

        self.macro_kind = QComboBox()
        self.macro_kind.addItems(["Type text", "Key sequence"])
        self.macro_text = QLineEdit()
        self.macro_text.setPlaceholderText(r"hello world   (\n = Enter, \t = Tab)")
        self.delay = QSpinBox(minimum=1, maximum=5000, value=10, suffix=" ms")
        self.macro_kind.currentIndexChanged.connect(self._kind_changed)

        self.apply_btn = QPushButton("Apply")
        self.apply_btn.setDefault(True)
        reset = QPushButton("Reset all keys…")
        self.usage = QProgressBar(maximum=512, textVisible=True)
        self.usage.setFormat("Macro memory: %v / 512 bytes")

        top = QHBoxLayout()
        top.addWidget(QLabel("Layer"))
        top.addWidget(self.layer_box)
        top.addWidget(self.layer_hint, 1)

        editor = QGroupBox()
        g = QVBoxLayout(editor)
        r = QHBoxLayout()                       # key name · Default · Remap to
        self.title.setMinimumWidth(110)
        r.addWidget(self.title)
        r.addWidget(self.mode_default)
        r.addSpacing(12)
        r.addWidget(self.mode_remap)
        r.addWidget(self.target, 1)
        g.addLayout(r)
        m = QHBoxLayout()                       # Macro
        m.addWidget(self.mode_macro)
        m.addWidget(self.macro_kind)
        m.addWidget(self.macro_text, 1)
        m.addWidget(QLabel("delay"))
        m.addWidget(self.delay)
        g.addLayout(m)
        b = QHBoxLayout()
        b.addWidget(self.usage, 1)
        b.addWidget(reset)
        b.addWidget(self.apply_btn)
        g.addLayout(b)

        self.summary = QListWidget()
        changed = QGroupBox("Changed keys (all layers)")
        cl = QVBoxLayout(changed)
        cl.setContentsMargins(6, 6, 6, 6)
        cl.addWidget(self.summary)
        bottom = QHBoxLayout()                  # editor and the list side by side
        bottom.addWidget(editor, 3)
        bottom.addWidget(changed, 2)
        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(self.kb, 1)               # full width; takes the spare height
        lay.addLayout(bottom)

        self.layer_box.currentIndexChanged.connect(self.set_layer)
        self.kb.keyClicked.connect(lambda k, _: self.select(k))
        self.apply_btn.clicked.connect(self.apply)
        reset.clicked.connect(self.reset_all)
        self.target.clicked.connect(self.pick_target)
        self.macro_text.textEdited.connect(lambda _: self.mode_macro.setChecked(True))
        self._set_editor_enabled(False)
        self.set_layer(0)

    def _kind_changed(self, i):
        self.macro_text.setPlaceholderText(r"hello world   (\n = Enter, \t = Tab)" if i == 0
                                           else "ctrl+shift+t   or   ctrl+a ctrl+c")

    def _set_editor_enabled(self, on):
        for w in (self.mode_default, self.mode_remap, self.mode_macro, self.target, self.macro_kind,
                  self.macro_text, self.delay, self.apply_btn):
            w.setEnabled(on)

    def set_layer(self, layer):
        self.layer = layer
        self.layer_hint.setText(["Labels show keys you changed.",
                                 "Labels show what each key does while Fn is held; blue = changed by you.",
                                 "Fn2 is empty from the factory — assign Fn2 to a key on the base layer to use it."][layer])
        self.refresh()
        if self.kb.selected:
            self.select(self.kb.selected)

    def refresh(self):
        st = core.load_state()
        names = {v: k for k, v in core.KEYS.items()}
        # keyboard labels for the current layer
        self.kb.badges = {}
        ents = core.layer_entries(st, self.layer)
        for i, e in ents.items():
            n = names.get(i)
            if n is None:
                continue
            changed = e != core.factory_entry(self.layer, i)
            if self.layer == 0 and not changed:
                continue
            text = "macro" if e.startswith("03") else core.describe_entry(e, short=True)
            self.kb.badges[n] = ((("→" if self.layer == 0 else "") + text), changed)
        # list of every change on every layer
        self.summary.clear()
        for layer in (0, 1, 2):
            over = st["remap"] if layer == 0 else st["layers"].get(str(layer), {})
            for i, e in over.items():
                n = names.get(int(i), i)
                self.summary.addItem(f"{LAYER_PREFIX[layer]}{key_label(n)}  →  {entry_label(e)}")
        for k, mac in st["macros"].items():
            layer, i = core.macro_slot(k)
            desc = mac if isinstance(mac, str) else mac.get("desc", "")
            self.summary.addItem(f"{LAYER_PREFIX[layer]}{key_label(names.get(i, str(i)))}  ▶  {desc}")
        try:
            used = len(core.macro_blob(st))
        except core.AulaError:
            used = 512
        self.usage.setValue(min(used, 512))
        self.kb.update()

    def select(self, key):
        self.kb.selected = key
        self.kb.update()
        self.title.setText(f"Key: {LAYER_PREFIX[self.layer]}{key_label(key)}")
        self._set_editor_enabled(True)
        st = core.load_state()
        i = core.KEYS[key]
        idx = str(i)
        factory = core.factory_entry(self.layer, i)
        self.mode_default.setText(f"Default ({entry_label(factory)})")
        over = st["remap"] if self.layer == 0 else st["layers"].get(str(self.layer), {})
        mkey = core.macro_key(self.layer, i)
        if mkey in st["macros"]:
            mac = st["macros"][mkey]
            self.mode_macro.setChecked(True)
            if isinstance(mac, dict) and mac.get("events"):
                self.delay.setValue(int(mac["events"][0][3]))
            desc = mac if isinstance(mac, str) else mac.get("desc", "")
            if desc.startswith("keys: "):
                self.macro_kind.setCurrentIndex(1)
                self.macro_text.setText(desc[6:])
            else:
                self.macro_kind.setCurrentIndex(0)
                self.macro_text.setText(desc.replace("\n", r"\n").replace("\t", r"\t"))
        elif idx in over:
            self._set_target(over[idx])
            self.mode_remap.setChecked(True)
        else:
            self._set_target(None)
            self.mode_default.setChecked(True)
            self.macro_text.clear()

    def _set_target(self, entry):
        self.target_entry = entry
        self.target.setText(f"{entry_label(entry)}   ▾" if entry else "Choose…")

    def pick_target(self):
        key = self.kb.selected
        dlg = KeyPicker(self, self.target_entry,
                        f"{LAYER_PREFIX[self.layer]}{key_label(key) if key else ''} → remap to")
        if dlg.exec() == QDialog.Accepted and dlg.entry:
            self._set_target(dlg.entry)
            self.mode_remap.setChecked(True)

    def apply(self):
        key = self.kb.selected
        if not key:
            return
        idx, layer = core.KEYS[key], self.layer
        try:
            if self.mode_remap.isChecked():
                if not self.target_entry:
                    raise core.AulaError("choose what the key should do first")
                job = lambda e=self.target_entry: core.set_key(idx, remap=e, layer=layer)  # noqa: E731
            elif self.mode_macro.isChecked():
                txt = self.macro_text.text()
                name = LAYER_PREFIX[layer].lower() + key
                if self.macro_kind.currentIndex() == 0:
                    mac = core.make_macro(name, text=txt.replace(r"\n", "\n").replace(r"\t", "\t"),
                                          delay=self.delay.value())
                else:
                    mac = core.make_macro(name, keys=txt, delay=self.delay.value())
                job = lambda: core.set_key(idx, macro=mac, layer=layer)  # noqa: E731
            else:
                job = lambda: core.set_key(idx, layer=layer)  # noqa: E731
        except core.AulaError as e:
            QMessageBox.warning(self, APP_NAME, str(e))
            return
        if layer == 0 and not self._fn_still_reachable(idx):
            if QMessageBox.question(
                    self, APP_NAME, "After this change no key will be Fn, so the Fn layer (media keys, "
                    "lighting shortcuts) becomes unreachable. You can map another key to Fn, or set the Fn "
                    "key back to Default here later.\n\nApply anyway?") != QMessageBox.Yes:
                return
        self.dev.run(job, lambda _: self.refresh())

    def _fn_still_reachable(self, idx):
        st = core.load_state()
        st["remap"].pop(str(idx), None)
        st["macros"].pop(str(idx), None)
        if self.mode_remap.isChecked():
            st["remap"][str(idx)] = self.target_entry or "00000000"
        elif self.mode_macro.isChecked():
            st["macros"][str(idx)] = "x"
        return core.has_fn_key(st)

    def reset_all(self):
        if QMessageBox.question(self, APP_NAME, "Restore the factory key map on all layers and delete all "
                                "macros?") == QMessageBox.Yes:
            self.dev.run(core.reset_keys, lambda _: (self.refresh(), self.select(self.kb.selected)
                                                     if self.kb.selected else None))


class SettingsTab(QWidget):
    changed = Signal(dict)
    simulate = Signal(object)    # dict(level, charging) while testing, None when stopped
    factory = Signal(bool)       # factory reset requested; True = also clear painting and macros
    keyboard_changed = Signal(dict)   # debounce / tap / sleep edited (stored on the keyboard)

    def __init__(self, settings):
        super().__init__()
        self.s = settings
        st = settings

        self.icon_style = QComboBox()
        self.icon_style.addItem("Keyboard with battery level", "battery")
        self.icon_style.addItem("Keyboard only (red badge when the battery is low)", "keyboard")
        self.icon_style.setCurrentIndex(self.icon_style.findData(st["tray_icon"]))

        self.notify_low = QCheckBox("Warn when the battery is low")
        self.notify_low.setChecked(st["notify_low"])
        self.low = QSpinBox(minimum=5, maximum=50, suffix=" %", value=st["low_level"])
        self.critical = QSpinBox(minimum=1, maximum=30, suffix=" %", value=st["critical_level"])
        self.notify_full = QCheckBox("Tell me when it's fully charged")
        self.notify_full.setChecked(st["notify_full"])

        self.autostart = QCheckBox("Start OpenAula when I log in")
        self.autostart.setChecked(autostart_enabled())
        self.start_hidden = QCheckBox("Start in the tray, without opening the window")
        self.start_hidden.setChecked(st["start_hidden"])
        self.close_to_tray = QCheckBox("Closing the window keeps OpenAula running in the tray")
        self.close_to_tray.setChecked(st["close_to_tray"])

        # --- settings stored on the keyboard itself
        self.kb_loading = False
        self.debounce = QSpinBox(minimum=2, maximum=5, suffix=" stages")
        self.tap_on = QCheckBox("On")
        self.tap = QSlider(Qt.Horizontal, minimum=10, maximum=127, value=127)
        self.tap_lbl = QLabel("127")
        self.tap_lbl.setMinimumWidth(32)
        self.sleep_on = QCheckBox("On")
        self.sleep = QComboBox()
        for m in core.SLEEP_MINUTES:
            self.sleep.addItem(f"{m:g} min", m)
        self.sleep.setCurrentIndex(self.sleep.findData(5))
        trow = QHBoxLayout()
        trow.addWidget(self.tap_on)
        trow.addWidget(self.tap, 1)
        trow.addWidget(self.tap_lbl)
        srow2 = QHBoxLayout()
        srow2.addWidget(self.sleep_on)
        srow2.addWidget(self.sleep)
        srow2.addStretch()
        kbox = QGroupBox("Keyboard (saved on the keyboard)")
        f = QFormLayout(kbox)
        f.addRow("Debounce", self.debounce)
        f.addRow("Tap", trow)
        f.addRow("Sleep (2.4 GHz)", srow2)
        knote = QLabel("Debounce: how long a key must settle before it counts — raise it if you get double letters, "
                       "lower is snappier. Sleep: the keyboard sleeps after this much idle time on 2.4 GHz "
                       "(off drains the battery faster).")
        knote.setWordWrap(True)
        knote.setForegroundRole(QPalette.PlaceholderText)
        f.addRow(knote)
        self.kb_box = kbox
        kbox.setEnabled(False)            # until the keyboard has been read
        self.kb_timer = QTimer(self, singleShot=True, interval=400, timeout=self._emit_keyboard)
        for w in (self.debounce, self.tap, self.tap_on, self.sleep_on, self.sleep):
            sig = (w.valueChanged if hasattr(w, "valueChanged") else
                   w.toggled if isinstance(w, QCheckBox) else w.currentIndexChanged)
            sig.connect(self._kb_edited)

        tray = QGroupBox("Tray")
        f = QFormLayout(tray)
        f.addRow("Tray icon", self.icon_style)
        f.addRow(self.close_to_tray)
        bat = QGroupBox("Battery notifications (2.4 GHz)")
        f = QFormLayout(bat)
        f.addRow(self.notify_low)
        f.addRow("Low warning at", self.low)
        f.addRow("Critical warning at", self.critical)
        f.addRow(self.notify_full)
        note = QLabel("The keyboard reports its battery only when something changes (plugging in, unplugging, "
                      "waking up), so the level shown is the last one it sent.")
        note.setWordWrap(True)
        note.setForegroundRole(QPalette.PlaceholderText)
        f.addRow(note)
        self.indicator = QComboBox()
        self.indicator.addItem("Off", "off")
        self.indicator.addItem("One key", "key")
        self.indicator.addItem("Number row gauge (1–0 = 10–100 %)", "gauge")
        self.indicator.setCurrentIndex(max(0, self.indicator.findData(st["kb_indicator"])))
        self.indicator_key = QComboBox()
        for name in sorted((k for k in core.KEYS if k not in ("knob",)), key=lambda k: (len(k) > 1, k)):
            self.indicator_key.addItem(key_label(name) + ("" if len(name) == 1 else f"  ({name})"), name)
        self.indicator_key.setCurrentIndex(max(0, self.indicator_key.findData(st["kb_indicator_key"])))
        self.low_alert = QCheckBox("At the critical level, make the keyboard breathe red "
                                   "(your lighting comes back when you plug in)")
        self.low_alert.setChecked(st["low_alert"])
        onkb = QGroupBox("Battery on the keyboard")
        self.onkb_form = f = QFormLayout(onkb)
        f.addRow("Show the level", self.indicator)
        f.addRow("Key", self.indicator_key)
        f.addRow(self.low_alert)
        note2 = QLabel("The level is drawn over your painting with the Custom (per-key) effect, from green (full) to red. "
                       "It updates whenever the keyboard reports its battery.")
        note2.setWordWrap(True)
        note2.setForegroundRole(QPalette.PlaceholderText)
        f.addRow(note2)
        # test mode: pretend the keyboard reported a level
        self.sim_on = QCheckBox("Test with a simulated level")
        self.sim_level = QSlider(Qt.Horizontal, minimum=0, maximum=100, value=50)
        self.sim_lbl = QLabel("50 %")
        self.sim_lbl.setMinimumWidth(44)
        self.sim_charging = QCheckBox("Charging")
        self.sim_level.setEnabled(False)
        self.sim_charging.setEnabled(False)
        srow = QHBoxLayout()
        srow.addWidget(self.sim_on)
        srow.addWidget(self.sim_level, 1)
        srow.addWidget(self.sim_lbl)
        srow.addWidget(self.sim_charging)
        f.addRow(srow)
        self.sim_timer = QTimer(self, singleShot=True, interval=300, timeout=self._emit_sim)
        self.sim_on.toggled.connect(self._sim_changed)
        self.sim_level.valueChanged.connect(self._sim_changed)
        self.sim_charging.toggled.connect(self._sim_changed)
        start = QGroupBox("Startup")
        f = QFormLayout(start)
        f.addRow(self.autostart)
        f.addRow(self.start_hidden)

        reset = QGroupBox("Reset")
        rl = QHBoxLayout(reset)
        rnote = QLabel("Restore the keyboard's factory settings, lighting, effect colours and key map "
                       "(like the vendor app's Reset).")
        rnote.setWordWrap(True)
        rnote.setForegroundRole(QPalette.PlaceholderText)
        rbtn = QPushButton("Factory reset…")
        rbtn.clicked.connect(self._ask_factory)
        rl.addWidget(rnote, 1)
        rl.addWidget(rbtn)

        lay = QVBoxLayout(self)
        for w in (kbox, tray, bat, onkb, start, reset):
            lay.addWidget(w)
        lay.addStretch()

        self.icon_style.currentIndexChanged.connect(self._save)
        self.indicator.currentIndexChanged.connect(self._save)
        self.indicator_key.currentIndexChanged.connect(self._save)
        self.low_alert.toggled.connect(self._save)
        for w in (self.notify_low, self.notify_full, self.close_to_tray, self.start_hidden, self.autostart):
            w.toggled.connect(self._save)
        for w in (self.low, self.critical):
            w.valueChanged.connect(self._save)
        self._sync()

    def load_keyboard(self, k):
        """Show the debounce / tap / sleep values read from the keyboard."""
        self.kb_loading = True
        self.debounce.setValue(k["debounce"])
        self.tap_on.setChecked(bool(k["tap"]))
        if k["tap"]:
            self.tap.setValue(k["tap"])
        self.sleep_on.setChecked(bool(k["sleep"]))
        if k["sleep"]:
            i = self.sleep.findData(k["sleep"])
            if i >= 0:
                self.sleep.setCurrentIndex(i)
        self.kb_loading = False
        self.kb_box.setEnabled(True)
        self._kb_sync()

    def _kb_sync(self):
        self.tap.setEnabled(self.tap_on.isChecked())
        self.tap_lbl.setText(str(self.tap.value()) if self.tap_on.isChecked() else "off")
        self.sleep.setEnabled(self.sleep_on.isChecked())

    def _kb_edited(self, *_):
        self._kb_sync()
        if not self.kb_loading:
            self.kb_timer.start()

    def _emit_keyboard(self):
        self.keyboard_changed.emit({"debounce": self.debounce.value(),
                                    "tap": self.tap.value() if self.tap_on.isChecked() else 0,
                                    "sleep": self.sleep.currentData() if self.sleep_on.isChecked() else 0})

    def _ask_factory(self):
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle(APP_NAME)
        box.setText("Reset the keyboard to factory settings?")
        box.setInformativeText("This restores the factory settings, lighting (effect: Neon stream), effect colours "
                               "and key map on all layers. Your remaps and Fn-layer changes are removed.")
        also = QCheckBox("Also clear my per-key painting and macros")
        box.setCheckBox(also)
        box.setStandardButtons(QMessageBox.Reset | QMessageBox.Cancel)
        box.setDefaultButton(QMessageBox.Cancel)
        if box.exec() == QMessageBox.Reset:
            self.factory.emit(also.isChecked())

    def _sim_changed(self, *_):
        on = self.sim_on.isChecked()
        self.sim_level.setEnabled(on)
        self.sim_charging.setEnabled(on)
        self.sim_lbl.setText(f"{self.sim_level.value()} %")
        if on:
            self.sim_timer.start()          # dragging the slider becomes one update
        else:
            self.sim_timer.stop()
            self.simulate.emit(None)

    def _emit_sim(self):
        if self.sim_on.isChecked():
            self.simulate.emit({"level": self.sim_level.value(), "charging": self.sim_charging.isChecked()})

    def _sync(self):
        self.low.setEnabled(self.notify_low.isChecked())
        self.critical.setEnabled(self.notify_low.isChecked())
        self.start_hidden.setEnabled(self.autostart.isChecked())
        self.onkb_form.setRowVisible(1, self.indicator.currentData() == "key")   # "Key" row

    def _save(self, *_):
        self._sync()
        st = self.s
        st["tray_icon"] = self.icon_style.currentData()
        st["notify_low"] = self.notify_low.isChecked()
        st["low_level"] = self.low.value()
        st["critical_level"] = min(self.critical.value(), self.low.value())
        st["notify_full"] = self.notify_full.isChecked()
        st["close_to_tray"] = self.close_to_tray.isChecked()
        st["start_hidden"] = self.start_hidden.isChecked()
        st["kb_indicator"] = self.indicator.currentData()
        st["kb_indicator_key"] = self.indicator_key.currentData()
        st["low_alert"] = self.low_alert.isChecked()
        save_settings(st)
        try:
            set_autostart(self.autostart.isChecked(), st["start_hidden"])
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, f"Couldn't change autostart: {e}")
        self.changed.emit(st)


# ---------------------------------------------------------------- main window + tray
def app_icon():
    icon = QIcon.fromTheme("input-keyboard")
    if not icon.isNull():
        return icon
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor("#3daee9"))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(4, 14, 56, 36, 6, 6)
    p.setBrush(QColor("white"))
    for row in range(3):
        for col in range(6 if row < 2 else 1):
            if row < 2:
                p.drawRect(10 + col * 8, 20 + row * 9, 5, 5)
    p.drawRect(18, 38, 28, 5)
    p.end()
    return QIcon(pm)


def tray_icon(b, style="battery"):
    """Tray icon: a keyboard with a battery-level bar, or the plain keyboard icon (red badge when low)."""
    if style == "battery":
        return QIcon(keyboard_battery_pixmap(b, 64))
    base = app_icon()
    if not b or b["level"] > 20 or b["charging"]:
        return base
    pm = base.pixmap(64, 64)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor("white"), 2))
    p.setBrush(QColor("#2b2d31"))
    p.drawRoundedRect(QRectF(30, 40, 30, 18), 3, 3)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#da4453"))
    p.drawRect(QRectF(33, 43, max(3, 24 * b["level"] / 100), 12))
    p.end()
    return QIcon(pm)


class MainWindow(QMainWindow):
    def __init__(self, dev, tray_available, settings):
        super().__init__()
        self.dev = dev
        self.settings = settings
        self.tray_available = tray_available
        self.quitting = False
        self.setWindowTitle("AULA F75")   # the desktop adds " — OpenAula" (application display name)
        self.setWindowIcon(app_icon())
        self.resize(920, 680)            # first launch; afterwards the last size is restored
        if settings.get("geometry"):
            self.restoreGeometry(QByteArray.fromBase64(settings["geometry"].encode()))

        self.status_lbl = QLabel()
        self.lighting = LightingTab(dev)
        self.keys = KeysTab(dev)
        self.settings_tab = SettingsTab(settings)
        self.settings_tab.factory.connect(self.factory_reset)
        self.settings_tab.keyboard_changed.connect(self.apply_keyboard)
        self.kb_gen = 0
        self.tabs = tabs = QTabWidget()
        tabs.addTab(self.lighting, "Lighting")
        tabs.addTab(self.keys, "Keys && macros")
        self.settings_page = QScrollArea()          # the settings page is taller than small windows
        self.settings_page.setWidgetResizable(True)
        self.settings_page.setFrameShape(QScrollArea.NoFrame)
        self.settings_page.setWidget(self.settings_tab)
        tabs.addTab(self.settings_page, "Settings")

        head = QHBoxLayout()
        head.addWidget(self.status_lbl, 1)
        self.battery_icon = QLabel()
        self.battery_lbl = QLabel()
        head.addWidget(self.battery_icon)
        head.addWidget(self.battery_lbl)
        head.addSpacing(8)
        refresh = QPushButton("Reconnect")
        refresh.clicked.connect(self.refresh)
        head.addWidget(refresh)
        central = QWidget()
        v = QVBoxLayout(central)
        v.addLayout(head)
        v.addWidget(tabs, 1)
        self.setCentralWidget(central)

        self._last_status = None
        # hot-plug: re-read the keyboard when the cable or receiver appears / disappears
        self._present = self._presence()
        self.plug_timer = QTimer(self, interval=3000, timeout=self._check_plug)
        self.plug_timer.start()
        dev.error.connect(self.on_error)
        dev.busy.connect(self._busy)
        self.test_lbl = QLabel()
        self.test_lbl.setStyleSheet("color: #f67400; font-weight: bold;")
        self.statusBar().addPermanentWidget(self.test_lbl)
        self.test_lbl.hide()
        self.refresh()

    def refresh(self):
        def got(r):
            (path, model, conn), s = r
            self._last_status = s
            ok = model == 0xCD
            self.status_lbl.setText(f"● Connected via {conn} — {path}" if ok else
                                    f"● Unknown model {model:#04x} on {path}")
            self.status_lbl.setStyleSheet("color: #27ae60;" if ok else "color: #e67e22;")
            self.lighting.load(s)
            self.window_status_changed(s)
        self.status_lbl.setText("Connecting…")
        self.status_lbl.setStyleSheet("")
        self.dev.run(lambda: (core.device_info(), core.get_status()), got)
        self.dev.run(core.get_keyboard_settings, self.settings_tab.load_keyboard)

    BUSY_TEXT = "Talking to keyboard…"

    def _busy(self, busy):
        bar = self.statusBar()
        if busy:
            if not bar.currentMessage():
                bar.showMessage(self.BUSY_TEXT)
        elif bar.currentMessage() == self.BUSY_TEXT:
            bar.clearMessage()          # leave other messages (e.g. "Factory reset done") alone

    def apply_keyboard(self, k):
        self.kb_gen += 1
        gen = self.kb_gen

        def job():
            if gen == self.kb_gen:        # newest change wins
                core.set_keyboard_settings(**k)
        self.dev.run(job, lambda _: self.statusBar().showMessage("Keyboard settings saved", 3000))

    def factory_reset(self, clear_custom):
        def done(_):
            if self.settings.get("alert_restore"):          # an alert's saved lighting is stale now
                self.settings["alert_restore"] = None
                save_settings(self.settings)
            self.lighting.reload_paint()
            self.keys.refresh()
            if self.keys.kb.selected:
                self.keys.select(self.keys.kb.selected)
            self.refresh()
            self.statusBar().showMessage("Factory reset done — effect: Neon stream", 8000)
        self.dev.run(lambda: core.factory_reset(clear_custom), done)

    @staticmethod
    def _presence():
        return core.Keyboard.find(), core.receiver_path()

    def _check_plug(self):
        now = self._presence()
        if now == self._present:
            return
        self._present = now
        if now == (None, None):
            self.status_lbl.setText("● Keyboard not connected — plug in the cable or the 2.4 GHz receiver")
            self.status_lbl.setStyleSheet("color: #da4453;")
        else:
            self.refresh()

    def window_status_changed(self, s):
        pass  # replaced by App to keep the tray in sync

    def on_error(self, msg):
        self.status_lbl.setText(f"● {msg}")
        self.status_lbl.setStyleSheet("color: #da4453;")
        self.statusBar().showMessage(msg, 8000)

    def save_geometry(self):
        self.settings["geometry"] = bytes(self.saveGeometry().toBase64()).decode()
        try:
            save_settings(self.settings)
        except OSError:
            pass

    def hideEvent(self, e):
        self.save_geometry()             # also covers hiding to the tray
        super().hideEvent(e)

    def closeEvent(self, e):
        self.save_geometry()
        if self.tray_available and self.settings["close_to_tray"] and not self.quitting:
            e.ignore()
            self.hide()
        else:
            e.accept()


SERVER_NAME = f"openaula-gui-{os.getuid()}"


class App:
    def __init__(self, start_hidden, single_instance=True):
        self.qt = QApplication(sys.argv)
        self.already_running = False
        if single_instance and self._hand_off(start_hidden):
            self.already_running = True
            return
        self.qt.setApplicationName("openaula")
        self.qt.setApplicationDisplayName(APP_NAME)
        # Qt registers this id with the xdg-desktop-portal host registry, which fails
        # with "App info not found" unless openaula.desktop is installed (install.sh)
        if QStandardPaths.locate(QStandardPaths.ApplicationsLocation, "openaula.desktop"):
            self.qt.setDesktopFileName("openaula")
        self.qt.setWindowIcon(app_icon())
        self.dev = Device()
        self.settings = load_settings()
        tray_ok = QSystemTrayIcon.isSystemTrayAvailable()
        self.tray_ok = tray_ok
        self.qt.setQuitOnLastWindowClosed(not (tray_ok and self.settings["close_to_tray"]))
        self.win = MainWindow(self.dev, tray_ok, self.settings)
        self.win.settings_tab.changed.connect(self.on_settings)
        lt = self.win.lighting
        lt.overlay = lambda: battery_overlay(self.settings, self.battery)
        lt.user_changed = self.on_user_lighting
        self._last_overlay = battery_overlay(self.settings, core.load_battery())   # what the keyboard shows now
        self.win.window_status_changed = self.sync_tray
        self.tray = None
        if tray_ok:
            self.build_tray()
        self.battery = core.load_battery()
        self.warned_level = 101
        self.full_notified = bool(self.battery and self.battery["charging"] and self.battery["level"] >= 100)
        self.bat_watch = BatteryWatcher()
        self.bat_watch.battery.connect(self.on_real_battery)
        self.simulating = False
        self.win.settings_tab.simulate.connect(self.on_simulate)
        self.bat_watch.start()
        self.bat_timer = QTimer(interval=60_000, timeout=self.show_battery)  # refresh "x min ago"
        self.bat_timer.start()
        self.show_battery()
        if not (start_hidden and tray_ok):
            self.win.show()

    def on_real_battery(self, b):
        if self.simulating:
            return              # saved to battery.json by the watcher; shown again when the test ends
        self.on_battery(b)

    def on_simulate(self, sim):
        """Test mode from Settings: behave as if the keyboard reported this level."""
        if sim is None:
            if not self.simulating:
                return
            self.simulating = False
            real = core.load_battery()
            if real:
                self.on_battery(real)
            else:
                self.battery = None
                self.show_battery()
                if self.settings.get("alert_restore"):
                    self.end_alert()
                self.update_indicator()
            self.win.test_lbl.hide()
            self.win.statusBar().showMessage("Battery test ended — showing the real level again", 5000)
            return
        self.simulating = True
        self.on_battery({**sim, "time": time.time()})
        self.win.test_lbl.setText(f"  🧪 Battery test: pretending {sim['level']}%"
                                  f"{' (charging)' if sim['charging'] else ''}  ")
        self.win.test_lbl.show()

    def on_settings(self, st):
        self.qt.setQuitOnLastWindowClosed(not (self.tray_ok and st["close_to_tray"]))
        self.show_battery()
        if not st["low_alert"] and st.get("alert_restore"):
            self.end_alert()
        self.update_indicator(force=True)

    # ---- battery shown on the keyboard
    def update_indicator(self, force=False):
        """Re-send the Custom painting when the battery overlay changed (Custom effect only)."""
        lt = self.win.lighting
        lt._show_keyboard()
        over = battery_overlay(self.settings, self.battery)
        if over == self._last_overlay and not force:
            return
        self._last_overlay = over
        if lt.effect.currentData() == 21 and not self.settings.get("alert_restore"):
            lt.apply(user=False)

    def on_user_lighting(self):
        # you changed the lighting during an alert: keep your choice, don't restore later
        if self.settings.get("alert_restore"):
            self.settings["alert_restore"] = None
            save_settings(self.settings)

    def start_alert(self):
        lt = self.win.lighting
        self.settings["alert_restore"] = lt.snapshot()
        save_settings(self.settings)
        lt.load(ALERT_LIGHT)
        lt.apply(user=False)

    def end_alert(self):
        snap = self.settings.get("alert_restore")
        self.settings["alert_restore"] = None
        save_settings(self.settings)
        if snap:
            lt = self.win.lighting
            lt.load(snap)
            self._last_overlay = battery_overlay(self.settings, self.battery)   # this apply already includes it
            lt.apply(user=False)

    def check_alert(self, b):
        st = self.settings
        low = not b["charging"] and b["level"] <= st["critical_level"]
        if st["low_alert"] and low and not st.get("alert_restore"):
            self.start_alert()
        elif st.get("alert_restore") and not low:
            self.end_alert()

    def notify(self, text, icon=QSystemTrayIcon.Information):
        if self.tray:
            self.tray.showMessage(APP_NAME, text, icon, 10_000)

    def on_battery(self, b):
        self.battery = b
        self.show_battery()
        st = self.settings
        # one notification each time the level drops to the low / critical level while not charging
        if st["notify_low"] and not b["charging"]:
            for limit, word in ((st["critical_level"], "critically low"), (st["low_level"], "low")):
                if b["level"] <= limit < self.warned_level:
                    self.notify(f"AULA F75 battery is {word}: {b['level']}%. Time to plug it in.",
                                QSystemTrayIcon.Critical if word.startswith("crit") else QSystemTrayIcon.Warning)
                    self.warned_level = limit
                    break
        if b["charging"] or b["level"] > st["low_level"]:
            self.warned_level = 101
        self.check_alert(b)
        self.update_indicator()
        # fully charged, once per charge
        if b["charging"] and b["level"] >= 100:
            if st["notify_full"] and not self.full_notified:
                self.notify("AULA F75 is fully charged.")
            self.full_notified = True
        elif not b["charging"]:
            self.full_notified = False

    def show_battery(self):
        b = self.battery
        self.win.battery_lbl.setText(battery_text(b, long=True))
        self.win.battery_icon.setPixmap(battery_pixmap(b, 22, self.win.palette().windowText().color()))
        if self.tray:
            self.bat_action.setText(battery_text(b, long=True))
            self.bat_action.setIcon(QIcon(battery_pixmap(b, 32)))
            self.tray.setToolTip(f"{APP_NAME} — AULA F75" + (f"\n{battery_text(b)}" if b else ""))
            self.tray.setIcon(tray_icon(b, self.settings["tray_icon"]))

    def _hand_off(self, start_hidden):
        """If another instance runs, ask it to show its window and return True; else become the server."""
        sock = QLocalSocket()
        sock.connectToServer(SERVER_NAME)
        if sock.waitForConnected(500):
            sock.write(b"tray" if start_hidden else b"show")
            sock.waitForBytesWritten(500)
            sock.disconnectFromServer()
            return True
        QLocalServer.removeServer(SERVER_NAME)  # clean up a stale socket after a crash
        self.server = QLocalServer()
        self.server.listen(SERVER_NAME)
        self.server.newConnection.connect(self._on_connection)
        return False

    def _on_connection(self):
        conn = self.server.nextPendingConnection()
        if conn is None:
            return

        def read():
            if bytes(conn.readAll()).strip() != b"tray":  # autostart (--tray) shouldn't pop the window
                self.show_window()
            conn.deleteLater()
        if conn.bytesAvailable():
            read()
        else:
            conn.readyRead.connect(read)

    def build_tray(self):
        self.tray = QSystemTrayIcon(app_icon())
        self.tray.setToolTip(f"{APP_NAME} — AULA F75")
        menu = QMenu()
        self.bat_action = menu.addAction("Battery: waiting for the keyboard to report")
        self.bat_action.setEnabled(False)
        menu.addSeparator()
        menu.addAction("Open OpenAula", self.show_window)
        menu.addSeparator()

        eff_menu = menu.addMenu("Effect")
        self.eff_group = QActionGroup(menu)
        self.eff_actions = {}
        for k, v in EFFECT_LABELS.items():
            a = QAction(v, eff_menu, checkable=True)
            a.triggered.connect(lambda _=False, k=k: self.win.lighting.set_effect(k))
            self.eff_group.addAction(a)
            eff_menu.addAction(a)
            self.eff_actions[k] = a

        br_menu = menu.addMenu("Brightness")
        self.br_group = QActionGroup(menu)
        self.br_actions = {}
        for b in range(9, -1, -1):
            a = QAction(f"{b}/9", br_menu, checkable=True)
            a.triggered.connect(lambda _=False, b=b: self.win.lighting.set_brightness(b))
            self.br_group.addAction(a)
            br_menu.addAction(a)
            self.br_actions[b] = a

        menu.addAction("Lights off", lambda: self.win.lighting.set_effect(0))
        menu.addSeparator()
        menu.addAction("Settings…", lambda: (self.show_window(), self.win.tabs.setCurrentWidget(self.win.settings_page)))
        menu.addAction("About OpenAula", lambda: QMessageBox.about(self.win, APP_NAME, ABOUT))
        menu.addAction("Quit", self.quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._tray_activated)
        self.tray.show()
        # keep tray checkmarks in sync with the lighting tab
        lt = self.win.lighting
        lt.effect.currentIndexChanged.connect(lambda _: self._mark(self.eff_actions, lt.effect.currentData()))
        lt.bright.valueChanged.connect(lambda v: self._mark(self.br_actions, v))
        self.tray_menu = menu

    @staticmethod
    def _mark(actions, key):
        if key in actions:
            actions[key].setChecked(True)

    def sync_tray(self, s):
        if self.tray:
            self._mark(self.eff_actions, s["effect"])
            self._mark(self.br_actions, s["brightness"])

    def _tray_activated(self, reason):
        if reason == QSystemTrayIcon.Trigger:
            if self.win.isVisible():
                self.win.hide()
            else:
                self.show_window()

    def show_window(self):
        if self.win.isMinimized():
            self.win.showNormal()
        self.win.show()
        self.win.raise_()
        self.win.activateWindow()

    def quit(self):
        if self.simulating:
            self.on_simulate(None)       # put the real lighting back before leaving
            self.dev.pool.waitForDone(5000)
        if self.win.isVisible():
            self.win.save_geometry()
        self.bat_watch.stop()
        self.win.quitting = True
        self.dev.pool.waitForDone(3000)
        self.qt.quit()

    def run(self):
        if self.already_running:
            return 0
        return self.qt.exec()


def main():
    hidden = "--tray" in sys.argv or "--hidden" in sys.argv
    sys.exit(App(hidden).run())


if __name__ == "__main__":
    main()
