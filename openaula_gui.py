#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 OpenAula contributors
"""OpenAula GUI + tray icon for the AULA F75. Uses the same protocol code as the CLI (openaula.py)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import openaula as core  # noqa: E402

from PySide6.QtCore import QEvent, QObject, QRectF, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal  # noqa: E402
from PySide6.QtNetwork import QLocalServer, QLocalSocket  # noqa: E402
from PySide6.QtGui import QAction, QActionGroup, QColor, QFont, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QButtonGroup, QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QGridLayout, QGroupBox, QHBoxLayout, QScrollArea, QToolButton,
    QLabel, QLineEdit, QListWidget, QMainWindow, QMenu, QMessageBox, QProgressBar, QPushButton, QRadioButton,
    QSlider, QSpinBox, QStackedWidget, QSystemTrayIcon, QTabWidget, QVBoxLayout, QWidget,
)

APP_NAME = "OpenAula"
ABOUT = ("<b>OpenAula</b><br>Open-source Linux configurator for the AULA F75 keyboard "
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
        self.setMinimumSize(560, 230)

    def sizeHint(self):
        return QSize(800, 330)

    def _geom(self):
        pad = 8
        unit = min((self.width() - 2 * pad) / LAYOUT_W, (self.height() - 2 * pad) / LAYOUT_H)
        ox = (self.width() - unit * LAYOUT_W) / 2
        oy = (self.height() - unit * LAYOUT_H) / 2
        return unit, ox, oy

    def key_rect(self, x, y, w):
        unit, ox, oy = self._geom()
        g = unit * 0.06
        return QRectF(ox + x * unit + g, oy + y * unit + g, w * unit - 2 * g, unit - 2 * g)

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
        unit, _, _ = self._geom()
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
                path.addEllipse(r)
            else:
                path.addRoundedRect(r, unit * 0.12, unit * 0.12)
            p.fillPath(path, cap)
            if fill is not None:
                glow = QColor(fill)
                glow.setAlpha(230)
                inner = QPainterPath()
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


# ---------------------------------------------------------------- tabs
class LightingTab(QWidget):
    def __init__(self, dev):
        super().__init__()
        self.dev = dev
        self.loading = False
        self.timer = QTimer(self, singleShot=True, interval=250, timeout=self.apply)

        self.effect = QComboBox()
        for k, v in EFFECT_LABELS.items():
            self.effect.addItem(v, k)
        self.bright = QSlider(Qt.Horizontal, minimum=0, maximum=9, pageStep=1)
        self.speed = QSlider(Qt.Horizontal, minimum=0, maximum=4, pageStep=1)
        self.bright_lbl, self.speed_lbl = QLabel(), QLabel()
        self.colour = ColorButton()
        self.rainbow = QCheckBox("Rainbow")

        form = QFormLayout()
        form.addRow("Effect", self.effect)
        form.addRow("Brightness", self._with_label(self.bright, self.bright_lbl))
        form.addRow("Speed", self._with_label(self.speed, self.speed_lbl))
        crow = QHBoxLayout()
        crow.addWidget(self.colour)
        crow.addWidget(self.rainbow)
        crow.addStretch()
        form.addRow("Colour", crow)
        box = QGroupBox("Lighting")
        box.setLayout(form)
        hint = QLabel("Changes are sent to the keyboard as you make them.")
        hint.setForegroundRole(QPalette.PlaceholderText)
        lay = QVBoxLayout(self)
        lay.addWidget(box)
        lay.addWidget(hint)
        lay.addStretch()

        self.effect.currentIndexChanged.connect(self._changed)
        self.bright.valueChanged.connect(self._changed)
        self.speed.valueChanged.connect(self._changed)
        self.rainbow.toggled.connect(self._changed)
        self.colour.changed.connect(lambda _: (self.rainbow.setChecked(False), self._changed()))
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

    def _sync_enabled(self):
        eff = self.effect.currentData()
        self.bright.setEnabled(eff != 0)
        self.speed.setEnabled(eff in HAS_SPEED)
        self.colour.setEnabled(eff in HAS_COLOUR and not self.rainbow.isChecked())
        self.rainbow.setEnabled(eff in HAS_COLOUR)
        self.bright_lbl.setText(f"{self.bright.value()}/9")
        self.speed_lbl.setText(f"{self.speed.value()}/4")

    def _changed(self, *_):
        self._sync_enabled()
        if not self.loading:
            self.timer.start()

    def load(self, s):
        self.loading = True
        i = self.effect.findData(s["effect"])
        if i >= 0:
            self.effect.setCurrentIndex(i)
        self.bright.setValue(s["brightness"])
        self.speed.setValue(s["speed"])
        self.rainbow.setChecked(s["rainbow"])
        if s["color"]:
            self.colour.set_color("#" + s["color"])
        self.loading = False
        self._sync_enabled()

    def apply(self):
        eff = self.effect.currentData()
        kw = dict(brightness=self.bright.value() if eff else None,
                  speed=self.speed.value() if eff in HAS_SPEED else None)
        if eff in HAS_COLOUR:
            if self.rainbow.isChecked():
                kw["rainbow"] = True
            else:
                kw["color"] = self.colour.color.name()[1:]
        self.dev.run(lambda: core.apply_light(eff, **kw))

    def set_effect(self, eff):
        self.effect.setCurrentIndex(self.effect.findData(eff))

    def set_brightness(self, b):
        self.bright.setValue(b)


class PerKeyTab(QWidget):
    applied = Signal()

    def __init__(self, dev):
        super().__init__()
        self.dev = dev
        self.kb = KeyboardView(paint_mode=True)
        self.brush = ColorButton("#00aaff")
        self.bright = QSpinBox(minimum=0, maximum=9, value=9)
        fill = QPushButton("Fill all")
        clear = QPushButton("Clear")
        apply = QPushButton("Apply to keyboard")
        apply.setDefault(True)

        bar = QHBoxLayout()
        bar.addWidget(QLabel("Brush"))
        bar.addWidget(self.brush)
        bar.addWidget(fill)
        bar.addWidget(clear)
        bar.addSpacing(16)
        bar.addWidget(QLabel("Brightness"))
        bar.addWidget(self.bright)
        bar.addStretch()
        bar.addWidget(apply)
        hint = QLabel("Left-click or drag to paint · right-click to turn a key off · "
                      "Apply switches the keyboard to the Custom effect.")
        hint.setForegroundRole(QPalette.PlaceholderText)
        lay = QVBoxLayout(self)
        lay.addLayout(bar)
        lay.addWidget(self.kb, 1)
        lay.addWidget(hint)

        self.kb.keyClicked.connect(self._paint)
        fill.clicked.connect(self._fill)
        clear.clicked.connect(self._clear)
        apply.clicked.connect(self.apply)
        self.reload()

    def reload(self):
        names = {v: k for k, v in core.KEYS.items()}
        cols = core.load_state()["keycolors"]
        self.kb.colors = {names[int(i)]: QColor("#" + c) for i, c in cols.items()
                          if int(i) in names and c != "000000"}
        self.kb.update()

    def _paint(self, key, button):
        if key == "knob":
            return
        if button == Qt.RightButton:
            self.kb.colors.pop(key, None)
        else:
            self.kb.colors[key] = QColor(self.brush.color)
        self.kb.update()

    def _fill(self):
        self.kb.colors = {n: QColor(self.brush.color) for n, *_ in LAYOUT if n != "knob"}
        self.kb.update()

    def _clear(self):
        self.kb.colors = {}
        self.kb.update()

    def apply(self):
        cols = {core.KEYS[n]: c.name()[1:] for n, c in self.kb.colors.items()}
        b = self.bright.value()
        self.dev.run(lambda: core.apply_keycolors(cols, b), lambda _: self.applied.emit())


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
        self.title = QLabel("Click a key to change what it does.")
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
        g = QFormLayout(editor)
        g.addRow(self.title)
        g.addRow(self.mode_default)
        r = QHBoxLayout()
        r.addWidget(self.mode_remap)
        r.addWidget(self.target, 1)
        g.addRow(r)
        m = QHBoxLayout()
        m.addWidget(self.mode_macro)
        m.addWidget(self.macro_kind)
        m.addWidget(self.macro_text, 1)
        m.addWidget(QLabel("delay"))
        m.addWidget(self.delay)
        g.addRow(m)
        b = QHBoxLayout()
        b.addWidget(self.usage, 1)
        b.addWidget(reset)
        b.addWidget(self.apply_btn)
        g.addRow(b)

        self.summary = QListWidget()
        self.summary.setMaximumHeight(90)
        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(self.kb, 1)
        lay.addWidget(editor)
        lay.addWidget(QLabel("Changed keys (all layers)"))
        lay.addWidget(self.summary)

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


class MainWindow(QMainWindow):
    def __init__(self, dev, tray_available):
        super().__init__()
        self.dev = dev
        self.tray_available = tray_available
        self.quitting = False
        self.setWindowTitle(f"{APP_NAME} — AULA F75")
        self.setWindowIcon(app_icon())
        self.resize(900, 560)

        self.status_lbl = QLabel()
        self.lighting = LightingTab(dev)
        self.perkey = PerKeyTab(dev)
        self.keys = KeysTab(dev)
        tabs = QTabWidget()
        tabs.addTab(self.lighting, "Lighting")
        tabs.addTab(self.perkey, "Per-key colours")
        tabs.addTab(self.keys, "Keys && macros")
        self.perkey.applied.connect(lambda: self.lighting.load({**self._last_status, "effect": 21})
                                    if self._last_status else None)

        head = QHBoxLayout()
        head.addWidget(self.status_lbl, 1)
        refresh = QPushButton("Reconnect")
        refresh.clicked.connect(self.refresh)
        head.addWidget(refresh)
        stack = QStackedWidget()
        stack.addWidget(tabs)
        central = QWidget()
        v = QVBoxLayout(central)
        v.addLayout(head)
        v.addWidget(stack, 1)
        self.setCentralWidget(central)

        self._last_status = None
        dev.error.connect(self.on_error)
        dev.busy.connect(lambda b: self.statusBar().showMessage("Talking to keyboard…" if b else "", 0))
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

    def window_status_changed(self, s):
        pass  # replaced by App to keep the tray in sync

    def on_error(self, msg):
        self.status_lbl.setText(f"● {msg}")
        self.status_lbl.setStyleSheet("color: #da4453;")
        self.statusBar().showMessage(msg, 8000)

    def closeEvent(self, e):
        if self.tray_available and not self.quitting:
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
        self.qt.setDesktopFileName("openaula")
        self.qt.setWindowIcon(app_icon())
        self.dev = Device()
        tray_ok = QSystemTrayIcon.isSystemTrayAvailable()
        self.qt.setQuitOnLastWindowClosed(not tray_ok)
        self.win = MainWindow(self.dev, tray_ok)
        self.win.window_status_changed = self.sync_tray
        self.tray = None
        if tray_ok:
            self.build_tray()
        if not (start_hidden and tray_ok):
            self.win.show()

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
