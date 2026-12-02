"""macOS-Gegenstück zu winapi.py (pyobjc).

Freigaben: Für Fensterlisten und -positionen braucht macOS keine Freigabe (Fenstertitel anderer
Programme gibt es ohne „Bildschirmaufnahme“ nicht – dafür nehmen wir Programmname bzw. Bedienungshilfen).
Für Terminal.app/iTerm2 (Text, macterm.py) und VS Code/Cursor (Terminal-Fläche, Titel) braucht das Pet
einmalig „Bedienungshilfen“.
Bildschirmaufnahme wird bewusst NICHT benutzt (macOS fragt dafür monatlich neu nach).

Koordinaten: globale Punkte, Ursprung links oben am Hauptbildschirm – wie Qt auf dem Mac.
"""
import logging
import os
import time
from dataclasses import dataclass

import Quartz
from AppKit import NSApplication, NSWorkspace
from ApplicationServices import (AXIsProcessTrustedWithOptions, AXUIElementCopyAttributeValue,
                                 AXUIElementCopyParameterizedAttributeValue,
                                 AXUIElementCreateApplication, AXUIElementSetAttributeValue,
                                 AXValueCreate, AXValueGetValue, kAXTrustedCheckOptionPrompt,
                                 kAXValueCFRangeType, kAXValueCGPointType, kAXValueCGRectType,
                                 kAXValueCGSizeType)

from .paths import data_dir

log = logging.getLogger(__name__)

OWN_PID = os.getpid()
_OPTS = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
_SKIP_OWNERS = {"Window Server", "Dock", "Control Center", "Kontrollzentrum", "Notification Center",
                "Mitteilungszentrale", "SystemUIServer", "Spotlight", "Wallpaper", "WindowManager",
                "Screenshot", "TextInputMenuAgent"}


@dataclass
class _Win:
    id: int
    pid: int
    owner: str
    name: str
    rect: tuple
    alpha: float


_cache = (0.0, [])


def _windows(max_age=0.15):
    """Sichtbare normale Fenster (Ebene 0), vorderstes zuerst."""
    global _cache
    now = time.monotonic()
    if now - _cache[0] < max_age:
        return _cache[1]
    out = []
    for w in Quartz.CGWindowListCopyWindowInfo(_OPTS, Quartz.kCGNullWindowID) or ():
        if int(w.get(Quartz.kCGWindowLayer, 0)) != 0:
            continue
        b = w.get(Quartz.kCGWindowBounds) or {}
        x, y = float(b.get("X", 0)), float(b.get("Y", 0))
        rect = (int(x), int(y), int(x + float(b.get("Width", 0))), int(y + float(b.get("Height", 0))))
        out.append(_Win(int(w[Quartz.kCGWindowNumber]), int(w.get(Quartz.kCGWindowOwnerPID, 0)),
                        str(w.get(Quartz.kCGWindowOwnerName) or ""), str(w.get(Quartz.kCGWindowName) or ""),
                        rect, float(w.get(Quartz.kCGWindowAlpha, 1.0))))
    _cache = (now, out)
    return out


def _win(wid):
    return next((w for w in _windows() if w.id == wid), None)


# ===================================================================== wie winapi
def set_dpi_awareness():
    """Auf dem Mac nicht nötig (Punkte statt Pixel)."""


_lock_fd = None


def single_instance(name="instance.lock"):
    import fcntl
    global _lock_fd
    os.makedirs(data_dir(), exist_ok=True)
    fd = os.open(data_dir(name), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False
    _lock_fd = fd
    return True


def cursor_pos():
    p = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
    return int(p.x), int(p.y)


def foreground_window():
    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    if app is None:
        return 0
    pid = int(app.processIdentifier())
    return next((w.id for w in _windows() if w.pid == pid), 0)


def enum_windows():
    return [w.id for w in _windows()]


def is_shown(wid):
    return _win(wid) is not None          # OnScreenOnly: nicht minimiert, auf dem aktuellen Space


def window_rect(wid):
    w = _win(wid)
    return w.rect if w else (0, 0, 0, 0)


def window_pid(wid):
    w = _win(wid)
    return w.pid if w else 0


def class_name(wid):
    """Kein Klassenname auf dem Mac – der Programmname erfüllt denselben Zweck."""
    w = _win(wid)
    return w.owner if w else ""


def window_title(wid):
    """Fenstertitel: ohne Bildschirmaufnahme-Freigabe liefert macOS ihn nicht – dann über die
    Bedienungshilfen (AXTitle des passenden Fensters)."""
    w = _win(wid)
    if w is None:
        return ""
    if w.name:
        return w.name
    ax = ax_window_for(wid)
    return str(ax_get(ax, "AXTitle") or "") if ax is not None else ""


TERMINAL_OWNERS = {"Terminal", "iTerm2", "iTerm"}


def find_terminal_windows():
    """Sichtbare Fenster von Terminal.app und iTerm2, vorderstes zuerst (Text liest macterm.py)."""
    return [w.id for w in _windows() if w.owner in TERMINAL_OWNERS
            and w.rect[2] - w.rect[0] > 200 and w.rect[3] - w.rect[1] > 100]


def _usable(w):
    return w.pid != OWN_PID and w.owner not in _SKIP_OWNERS and w.alpha > 0.05


def window_rects(term_hwnd=None):
    out = []
    for w in _windows():
        if not _usable(w):
            continue
        l, t, r, b = w.rect
        if r - l < 160 or b - t < 80:
            continue
        out.append((w.id, w.rect, w.id == term_hwnd))
    return out


def top_window_at(x, y):
    for w in _windows():
        if not _usable(w):
            continue
        l, t, r, b = w.rect
        if l <= x < r and t <= y < b:
            return w.id
    return None


_NS_SHARING_NONE, _NS_SHARING_READONLY = 0, 1
_BEHAVIOR = (1 << 0) | (1 << 4) | (1 << 6) | (1 << 8)   # alle Spaces, fest, nicht im Cmd-`, über Vollbild


def _ns_window(win_id):
    from PyQt6.QtGui import QGuiApplication
    if QGuiApplication.platformName() != "cocoa":
        return None                     # z.B. Tests (offscreen): winId ist dann keine NSView – Absturz
    import objc
    return objc.objc_object(c_void_p=int(win_id)).window()


def set_shareable(win_id, on):
    """Fenster beim Bildschirmteilen zeigen (on) oder verbergen."""
    try:
        win = _ns_window(win_id)
        if win is not None:
            win.setSharingType_(_NS_SHARING_READONLY if on else _NS_SHARING_NONE)
    except Exception:
        log.debug("Sichtbarkeit in Aufnahmen nicht geändert", exc_info=True)


def prepare_overlay(win_id, click_through=False, shareable=False):
    """Fenster des Pets auf allen Spaces und über Vollbild-Apps, nicht in Aufnahmen (außer shareable),
    ggf. klick-durchlässig."""
    try:
        win = _ns_window(win_id)
        if win is None:
            return
        win.setSharingType_(_NS_SHARING_READONLY if shareable else _NS_SHARING_NONE)
        win.setCollectionBehavior_(_BEHAVIOR)
        win.setHidesOnDeactivate_(False)
        if click_through:
            win.setIgnoresMouseEvents_(True)
    except Exception:
        log.debug("Overlay-Einstellungen nicht gesetzt", exc_info=True)


def idle_seconds():
    try:
        return float(Quartz.CGEventSourceSecondsSinceLastEventType(
            Quartz.kCGEventSourceStateCombinedSessionState, Quartz.kCGAnyInputEventType))
    except Exception:
        return 0.0


def hide_dock_icon():
    """Kein Dock-Symbol und kein Menü – das Pet lebt im Menüleisten-Symbol."""
    try:
        NSApplication.sharedApplication().setActivationPolicy_(1)    # Accessory
    except Exception:
        log.debug("Dock-Symbol nicht versteckt", exc_info=True)


def accessibility_trusted(prompt=False):
    """Hat das Pet die Freigabe „Bedienungshilfen“? prompt=True öffnet den Systemdialog."""
    try:
        return bool(AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: bool(prompt)}))
    except Exception:
        return False


def screen_of_window(wid):
    """Für die Vollbild-Erkennung: (Fensterrechteck, Rechteck des Bildschirms darunter) oder None."""
    w = _win(wid)
    if w is None:
        return None
    from PyQt6.QtCore import QPoint
    from PyQt6.QtGui import QGuiApplication
    l, t, r, b = w.rect
    scr = QGuiApplication.screenAt(QPoint((l + r) // 2, (t + b) // 2))
    if scr is None:
        return None
    g = scr.geometry()
    return w.rect, (g.x(), g.y(), g.x() + g.width(), g.y() + g.height())


# ===================================================================== Bedienungshilfen (AX)
_enabled_pids = set()


def ax_get(el, attr):
    try:
        err, val = AXUIElementCopyAttributeValue(el, attr, None)
    except Exception:
        return None
    return val if err == 0 else None


def ax_app(pid):
    """AX-Element eines Programms; bei Electron (VS Code, Cursor) einmal den Barrierefreiheits-Baum
    einschalten – sonst sieht man darin nichts."""
    app = AXUIElementCreateApplication(pid)
    if pid not in _enabled_pids:
        try:
            AXUIElementSetAttributeValue(app, "AXManualAccessibility", True)
        except Exception:
            pass
        _enabled_pids.add(pid)
    return app


def ax_rect(el):
    pos, size = ax_get(el, "AXPosition"), ax_get(el, "AXSize")
    if pos is None or size is None:
        return None
    try:
        _, p = AXValueGetValue(pos, kAXValueCGPointType, None)
        _, s = AXValueGetValue(size, kAXValueCGSizeType, None)
    except Exception:
        return None
    return (int(round(p.x)), int(round(p.y)), int(round(p.x + s.width)), int(round(p.y + s.height)))


def ax_classes(el):
    v = ax_get(el, "AXDOMClassList")
    try:
        return [str(c) for c in v] if v is not None else []
    except TypeError:
        return []


def ax_children(el):
    v = ax_get(el, "AXChildren")
    return list(v) if v is not None else []


_get_window = None


def ax_window_id(el):
    """CGWindowID eines AX-Fensters (_AXUIElementGetWindow, von macOS nicht dokumentiert, aber seit
    Jahren stabil und von Fenstermanagern genutzt), oder None."""
    global _get_window
    if _get_window is None:
        try:
            import ctypes
            lib = ctypes.cdll.LoadLibrary(
                "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
            fn = lib._AXUIElementGetWindow
            fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
            fn.restype = ctypes.c_int32
            _get_window = (fn, ctypes)
        except Exception:
            _get_window = False
    if not _get_window:
        return None
    fn, ctypes = _get_window
    ptr = getattr(el, "__c_void_p__", None)
    if ptr is None:
        return None
    out = ctypes.c_uint32(0)
    try:
        if fn(ptr(), ctypes.byref(out)) != 0:
            return None
    except Exception:
        return None
    return int(out.value) or None


def ax_window_for(wid):
    """Das AX-Fenster zur CGWindowID: per Fenster-ID, sonst über gleiche Lage/Größe. Bei mehreren
    Fenstern mit gleicher Lage (z.B. zwei maximierte VS-Code-Fenster) entscheidet die ID; ohne
    lesbare IDs gewinnt bei Gleichstand – Reiter von Terminal.app sind eigene, gleich große
    Fenster – das Hauptfenster (AXMain)."""
    w = _win(wid)
    if w is None:
        return None
    windows = ax_get(ax_app(w.pid), "AXWindows") or ()
    ids = [ax_window_id(ax) for ax in windows]
    for ax, i in zip(windows, ids):
        if i == wid:
            return ax
    if any(i is not None for i in ids):
        return None                     # IDs lesbar, aber keine passt: nicht raten
    best, best_key = None, None
    for ax in windows:
        r = ax_rect(ax)
        if r is None:
            continue
        d = sum(abs(a - b) for a, b in zip(r, w.rect))
        key = (d, not bool(ax_get(ax, "AXMain")))
        if best_key is None or key < best_key:
            best, best_key = ax, key
    return best if best_key is not None and best_key[0] < 40 else None


def ax_param(el, attr, param):
    """Parametrisiertes Attribut (AXStringForRange, AXBoundsForRange …) oder None."""
    try:
        err, val = AXUIElementCopyParameterizedAttributeValue(el, attr, param, None)
    except Exception:
        return None
    return val if err == 0 else None


def _pair(v):
    try:
        return int(v.location), int(v.length)
    except AttributeError:
        return int(v[0]), int(v[1])


def ax_range_value(loc, length):
    """AXValue für einen Textbereich (CFRange)."""
    return AXValueCreate(kAXValueCFRangeType, (int(loc), int(length)))


def ax_range(el, attr):
    """Textbereich-Attribut (z. B. AXVisibleCharacterRange) als (Anfang, Länge) oder None."""
    v = ax_get(el, attr)
    if v is None:
        return None
    try:
        ok, r = AXValueGetValue(v, kAXValueCFRangeType, None)
        return _pair(r) if ok else None
    except Exception:
        return None


def ax_string(el, loc, length):
    try:
        v = ax_param(el, "AXStringForRange", ax_range_value(loc, length))
    except Exception:
        return None
    return str(v) if v is not None else None


def ax_bounds(el, loc, length=1):
    """Bildschirm-Rechteck (x, y, w, h) eines Textbereichs oder None."""
    try:
        v = ax_param(el, "AXBoundsForRange", ax_range_value(loc, length))
        if v is None:
            return None
        ok, r = AXValueGetValue(v, kAXValueCGRectType, None)
    except Exception:
        return None
    if not ok:
        return None
    try:
        return float(r.origin.x), float(r.origin.y), float(r.size.width), float(r.size.height)
    except AttributeError:
        (x, y), (w, h) = r
        return float(x), float(y), float(w), float(h)
