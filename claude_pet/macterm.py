"""macOS: Terminal.app und iTerm2 als Terminal-Quelle – über die Bedienungshilfen, ohne Erweiterung.

Beide Programme geben ihren Text als Textfeld (Rolle AXTextArea, in einer AXScrollArea) heraus. Pro
Abfrage: sichtbarer Bereich (AXVisibleCharacterRange) → Text (AXStringForRange) → Lage zweier Zeichen
(AXBoundsForRange) → linke obere Ecke, Zellbreite, Zeilenhöhe. Fehlt davon etwas (je nach Programm und
Version), gibt es Notwege: Ende des ganzen Texts (AXValue) und eine aus der Fläche geschätzte Zellgröße.

Weil der sichtbare Bereich mitscrollt, sieht das Pet hier – anders als in VS Code – auch Hochscrollen.

Nie auf echter Hardware gelaufen: Was das Pet sieht, zeigt `python -m claude_pet.diagnose` und das Log
(„Terminal (Fenster …)“).
"""
import logging
import time
from collections import deque

from . import macapi as M
from .terminal import Pane, Snapshot, Tab

log = logging.getLogger(__name__)

STATE_CHARS = "✳◐◓◑◒⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏✢✶✻✽"   # ohne „·“ – der steht auch in gewöhnlichen Titeln
REFIND_EVERY = 2.0           # s: Textfelder und Reiter neu suchen
MAX_WALK = 600               # Knoten bei der Suche im Fenster
TAIL_CHARS = 8000            # Notweg ohne sichtbaren Bereich: so viel vom Textende lesen
TITLE_BAR_H = 28


# ===================================================================== reine Logik (getestet)
def clean_title(title):
    """Sitzungstitel aus dem Fenster-/Reitertitel. Terminal.app hängt Prozess und Größe an
    („✳ Aufgabe — claude — 80×24“), iTerm2 ggf. eine Nummer („1. ✳ Aufgabe“) – das Pet braucht den Teil
    mit ✳ bzw. Spinner vorne (Tab.state)."""
    title = (title or "").strip()
    segs = [s.strip() for s in title.split(" — ") if s.strip()]
    for s in segs:
        s2 = s.split(". ", 1)[1] if s[:1].isdigit() and ". " in s[:5] else s
        if s2[:1] in STATE_CHARS:
            return s2
    for i, ch in enumerate(title):
        if ch in STATE_CHARS:
            return title[i:].split(" — ")[0].strip()
    return segs[0] if segs else ""


def split_rows(text, cols=None):
    """Text → Bildschirmzeilen [(Index des ersten Zeichens, Zeile)]; Zeilen länger als `cols` werden
    wie im Terminal umbrochen (falls das Programm umbrochene Zeilen am Stück liefert)."""
    if not text:
        return []
    out, i, n = [], 0, len(text)
    while True:
        j = text.find("\n", i)
        end = n if j < 0 else j
        line = text[i:end].rstrip("\r")
        if cols and len(line) > cols:
            out += [(i + c, line[c:c + cols]) for c in range(0, len(line), cols)]
        else:
            out.append((i, line))
        if j < 0 or j + 1 >= n:
            break
        i = j + 1
    return out


def locate(rows, k):
    """(Zeile, Spalte) des Zeichens mit Index k."""
    if not rows:
        return 0, 0
    r = 0
    for idx, (start, _) in enumerate(rows):
        if start > k:
            break
        r = idx
    return r, k - rows[r][0]


def probe_indices(text):
    """Zwei Zeichen zum Vermessen: erstes und letztes sichtbares (kein Leerraum)."""
    first = next((i for i, ch in enumerate(text) if not ch.isspace()), None)
    if first is None:
        return []
    last = next(i for i in range(len(text) - 1, -1, -1) if not text[i].isspace())
    return [first] if last == first else [first, last]


def geometry(text, probes, area):
    """Aus der Lage gemessener Zeichen [(Index, (x, y, b, h))] → (x0, y0, Zellbreite, Zeilenhöhe, Spalten)
    oder None, wenn die Werte unplausibel sind."""
    if not probes:
        return None
    k1, (x1, y1, w1, h1) = probes[0]
    rows = split_rows(text)
    _, c1 = locate(rows, k1)
    cw, lh = w1, h1
    if not 3 <= cw <= 60 and len(probes) > 1:
        # Breite eines Zeichens nicht geliefert: aus dem Abstand zweier Zeichen (gilt nur ohne Umbruch dazwischen)
        k2, (x2, _, _, _) = probes[1]
        _, c2 = locate(rows, k2)
        if abs(c2 - c1) >= 4 and x2 != x1:
            cw = (x2 - x1) / (c2 - c1)
    if not 3 <= cw <= 60:
        return None
    x0 = x1 - c1 * cw
    cols = max(2, int((area[2] - x0) / cw + 0.2))
    rows = split_rows(text, cols)
    r1, _ = locate(rows, k1)
    if len(probes) > 1:
        r2, _ = locate(rows, probes[1][0])
        y2 = probes[1][1][1]
        if r2 > r1 and y2 > y1:
            lh = (y2 - y1) / (r2 - r1)
    if not 6 <= lh <= 90:
        return None
    return x0, y1 - r1 * lh, cw, lh, cols


def build_pane(area, text, geo, bottom=False):
    """Pane aus Fläche, Text und Geometrie. Ohne Geometrie: aus der Fläche geschätzt (bottom=True:
    Text sitzt unten – Notweg „Textende“)."""
    l, t, r, b = area
    if geo is None:
        rows = split_rows(text)
        n = max(1, len(rows))
        lh = min(30.0, max(10.0, (b - t) / n)) if not bottom else 17.0
        cw = lh * 0.5
        x0 = l + 5
        cols = max(2, int((r - x0) / cw))
        rows = split_rows(text, cols)
        y0 = (b - 2 - len(rows) * lh) if bottom else t + 2
    else:
        x0, y0, cw, lh, cols = geo
        rows = split_rows(text, cols)
    lines = []
    for i, (_, row) in enumerate(rows):
        y = y0 + i * lh
        if t - lh <= y < b:
            lines.append((y, row.ljust(cols)))
    return Pane(rect=area, line_h=lh, cell_w=cw, lines=lines, x0=x0)


def clip(rect, win):
    if rect is None:
        return None
    if win is None or win[2] <= win[0]:
        return rect
    l, t, r, b = max(rect[0], win[0]), max(rect[1], win[1]), min(rect[2], win[2]), min(rect[3], win[3])
    return (l, t, r, b) if r - l > 40 and b - t > 20 else None


# ===================================================================== Bedienungshilfen
class MacTerminalReader:
    """Liest Terminal.app/iTerm2-Fenster; läuft im Watcher-Thread."""

    def __init__(self):
        self._cache = {}          # wid -> (Zeit, AX-Fenster, [(Textfeld, Scrollfläche)], [Reiter])
        self._geo = {}            # (wid, Nr.) -> letzte gemessene Geometrie, relativ zur Fläche
        self._reported = {}

    def clear(self):
        self._cache.clear()

    # ------------------------------------------------------------ Suche
    def _entry(self, wid, now, force=False):
        e = self._cache.get(wid)
        if force or e is None or now - e[0] > REFIND_EVERY:
            e = self._find(wid, now)
            self._cache[wid] = e
        return e

    def _find(self, wid, now):
        win = M.ax_window_for(wid)
        if win is None:
            self._report(wid, "kein AX-Fenster (Freigabe „Bedienungshilfen“ fehlt?)")
            return (now, None, [], [])
        areas, tabs = [], []
        queue, n = deque([(win, 0)]), 0
        while queue and n < MAX_WALK:
            el, depth = queue.popleft()
            n += 1
            role = M.ax_get(el, "AXRole")
            if role == "AXTextArea":
                parent = M.ax_get(el, "AXParent")
                scroll = parent if parent is not None and M.ax_get(parent, "AXRole") == "AXScrollArea" else None
                areas.append((el, scroll))
                continue
            if role == "AXRadioButton" and depth and self._in_tabgroup(el):
                tabs.append(el)
                continue
            if depth < 14:
                queue.extend((c, depth + 1) for c in M.ax_children(el))
        return (now, win, areas, tabs)

    @staticmethod
    def _in_tabgroup(el):
        p = M.ax_get(el, "AXParent")
        return p is not None and M.ax_get(p, "AXRole") == "AXTabGroup"

    # ------------------------------------------------------------ Lesen
    def poll(self, wid):
        now = time.time()
        win_rect = M.window_rect(wid)
        snap = None
        for force in (False, True):
            _, win, areas, tab_els = self._entry(wid, now, force)
            if win is None:
                break
            panes, modes = [], []
            for i, (ta, scroll) in enumerate(areas):
                try:
                    p, mode = self._pane(wid, i, ta, scroll, win_rect)
                except Exception:
                    log.debug("Textfeld nicht lesbar", exc_info=True)
                    p, mode = None, None
                if p is not None:
                    panes.append(p)
                    modes.append(mode)
            tabs = self._tabs(win, tab_els, win_rect)
            snap = Snapshot(ok=bool(panes), hwnd=wid, win_rect=win_rect, panes=panes, tabs=tabs, t=now, host="wt")
            self._report(wid, f"{len(areas)} Textfeld(er), {len(tab_els)} Reiter, gelesen: {', '.join(modes) or 'nichts'}")
            if panes:
                break                     # sonst: Elemente veraltet (Reiter gewechselt o.ä.) – neu suchen
        return snap or Snapshot(ok=False, hwnd=wid, win_rect=win_rect, t=now, host="wt")

    def tabs(self, wid):
        """Nur die Reiter (für den Boten, wenn das Pet woanders wohnt)."""
        _, win, _, tab_els = self._entry(wid, time.time())
        return self._tabs(win, tab_els, M.window_rect(wid)) if win is not None else []

    def _text(self, ta):
        """-> (Text, Index des ersten Zeichens, ist_sichtbarer_Bereich) oder None."""
        vr = M.ax_range(ta, "AXVisibleCharacterRange")
        if vr and vr[1] > 0:
            s = M.ax_string(ta, *vr)
            if s is None:
                full = M.ax_get(ta, "AXValue")
                s = str(full)[vr[0]:vr[0] + vr[1]] if full is not None else None
            if s is not None:
                return s, vr[0], True
        n = M.ax_get(ta, "AXNumberOfCharacters")
        s, start = None, 0
        if n:
            start = max(0, int(n) - TAIL_CHARS)
            s = M.ax_string(ta, start, int(n) - start)
        if s is None:
            full = M.ax_get(ta, "AXValue")
            if full is None:
                return None
            full = str(full)
            start = max(0, len(full) - TAIL_CHARS)
            s = full[start:]
        if start > 0:                      # angeschnittene erste Zeile weglassen (Umbruch stimmt sonst nicht)
            cut = s.find("\n") + 1
            s, start = s[cut:], start + cut
        return s, start, False

    def _pane(self, wid, i, ta, scroll, win_rect):
        area = clip(M.ax_rect(scroll) if scroll is not None else M.ax_rect(ta), win_rect)
        if area is None:
            return None, None
        got = self._text(ta)
        if got is None:
            return None, None
        text, start, visible = got
        probes = []
        for k in probe_indices(text):
            b = M.ax_bounds(ta, start + k, 1)
            if b is not None:
                probes.append((k, b))
        geo = geometry(text, probes, area)
        key = (wid, i)
        if geo is not None:
            self._geo[key] = (geo[0] - area[0], geo[1] - area[1], *geo[2:])
            mode = "sichtbar" if visible else "Textende"
            return build_pane(area, text, geo), mode + "+Lage"
        old = self._geo.get(key)
        if old is not None and visible:
            geo = (area[0] + old[0], area[1] + old[1], *old[2:])
            return build_pane(area, text, geo), "sichtbar+gemerkte Lage"
        return build_pane(area, text, None, bottom=not visible), ("sichtbar" if visible else "Textende") + "+geschätzt"

    def _tabs(self, win, tab_els, win_rect):
        out = []
        for e in tab_els:
            r = M.ax_rect(e)
            if r is None or r[2] <= r[0]:
                continue
            name = M.ax_get(e, "AXTitle") or M.ax_get(e, "AXDescription") or ""
            sel = M.ax_get(e, "AXValue") in (1, True)
            out.append(Tab(clean_title(str(name)), r, sel))
        win_title = str(M.ax_get(win, "AXTitle") or "") if win is not None else ""
        if out and not any(t.selected for t in out):
            wt = clean_title(win_title)
            for t in out:
                t.selected = t.name == wt
        if not out:
            # nur ein Reiter: Terminal.app zeigt dann keine Reiterleiste – die Titelleiste dient als Reiter
            l, t, r, _ = win_rect
            cx = (l + r) / 2
            out = [Tab(clean_title(win_title) or "Terminal", (cx - 120, t + 2, cx + 120, t + TITLE_BAR_H), True)]
        return out

    def _report(self, wid, text):
        if self._reported.get(wid) != text:
            self._reported[wid] = text
            log.info("Terminal (Fenster %s): %s", wid, text)
