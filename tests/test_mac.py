"""Mac-Zweig mit nachgebautem macOS (Quartz/AppKit/ApplicationServices) – läuft auch unter Windows.

Der Accessibility-Baum entspricht dem, was Electron/Chromium für ein VS-Code-Terminal liefert:
Fenster → Gruppe → AXWebArea → .xterm → .xterm-screen → .xterm-helpers → .xterm-helper-textarea
"""
import importlib
import os
import sys
import types
from types import SimpleNamespace as NS

import pytest

OWN = os.getpid()
ERR = -25212          # kAXErrorNoValue


class El:
    """Nachgebautes AX-Element."""
    def __init__(self, role="AXGroup", classes=(), rect=None, children=(), **attrs):
        self.attrs = {"AXRole": role, "AXDOMClassList": list(classes), **attrs}
        if rect:
            l, t, r, b = rect
            self.attrs["AXPosition"] = NS(kind="pt", x=l, y=t)
            self.attrs["AXSize"] = NS(kind="sz", width=r - l, height=b - t)
        self.attrs["AXChildren"] = list(children)
        for c in children:
            c.attrs["AXParent"] = self


def _tree(search_supported=True):
    ta = El("AXTextArea", ["xterm-helper-textarea"], (310, 210, 320, 232),
            AXDescription="Terminal 1, ✳ Aufgabe Run the command: Toggle Screen Reader")
    helpers = El(classes=["xterm-helpers"], children=[ta])
    screen = El(classes=["xterm-screen"], rect=(300, 100, 1200, 540), children=[helpers])
    term = El(classes=["terminal", "xterm"], children=[screen])
    web = El("AXWebArea", children=[term])
    win = El("AXWindow", rect=(0, 0, 1200, 800), children=[El(children=[web])],
             AXTitle="main.py - projekt - Visual Studio Code")
    app = El("AXApplication", AXWindows=[win])
    return NS(app=app, win=win, web=web, screen=screen, ta=ta, search=search_supported)


@pytest.fixture
def mac(monkeypatch):
    """Lädt macapi/macax mit nachgebauten pyobjc-Modulen."""
    state = NS(tree=_tree(), windows=[])

    def copy(el, attr, _):
        v = el.attrs.get(attr) if isinstance(el, El) else None
        return (0, v) if v is not None else (ERR, None)

    def param(el, attr, pred, _):
        fn = el.attrs.get("_param", {}).get(attr) if isinstance(el, El) else None
        if fn is not None:
            v = fn(pred)
            return (0, v) if v is not None else (ERR, None)
        if not state.tree.search or attr != "AXUIElementsForSearchPredicate":
            return (-25205, None)                        # nicht unterstützt
        out, stack = [], [el]
        while stack:
            e = stack.pop()
            if e.attrs["AXRole"] in ("AXTextArea", "AXTextField"):
                out.append(e)
            stack.extend(e.attrs["AXChildren"])
        return (0, out)

    quartz = types.ModuleType("Quartz")
    for k in ("kCGWindowLayer", "kCGWindowBounds", "kCGWindowNumber", "kCGWindowOwnerPID",
              "kCGWindowOwnerName", "kCGWindowName", "kCGWindowAlpha"):
        setattr(quartz, k, k)
    quartz.kCGWindowListOptionOnScreenOnly, quartz.kCGWindowListExcludeDesktopElements = 1, 16
    quartz.kCGNullWindowID = 0
    quartz.CGWindowListCopyWindowInfo = lambda opts, wid: state.windows
    quartz.CGEventCreate = lambda _: None
    quartz.CGEventGetLocation = lambda _: NS(x=5.0, y=6.0)
    quartz.kCGEventSourceStateCombinedSessionState, quartz.kCGAnyInputEventType = 0, 0xFFFFFFFF
    quartz.CGEventSourceSecondsSinceLastEventType = lambda a, b: 12.5
    appkit = types.ModuleType("AppKit")
    appkit.NSWorkspace = NS(sharedWorkspace=lambda: NS(frontmostApplication=lambda: NS(processIdentifier=lambda: 500)))
    appkit.NSApplication = NS(sharedApplication=lambda: NS(setActivationPolicy_=lambda p: None))
    aps = types.ModuleType("ApplicationServices")
    aps.AXIsProcessTrustedWithOptions = lambda opts: True
    aps.AXUIElementCopyAttributeValue = copy
    aps.AXUIElementCopyParameterizedAttributeValue = param
    aps.AXUIElementCreateApplication = lambda pid: state.tree.app
    aps.AXUIElementSetAttributeValue = lambda el, attr, v: 0
    aps.AXValueGetValue = lambda v, kind, _: (True, v)
    aps.AXValueCreate = lambda kind, v: v
    aps.kAXTrustedCheckOptionPrompt, aps.kAXValueCGPointType, aps.kAXValueCGSizeType = "prompt", 1, 2
    aps.kAXValueCGRectType, aps.kAXValueCFRangeType = 3, 4
    for name, mod in (("Quartz", quartz), ("AppKit", appkit), ("ApplicationServices", aps)):
        monkeypatch.setitem(sys.modules, name, mod)
    for m in ("claude_pet.macapi", "claude_pet.macax", "claude_pet.macterm"):
        sys.modules.pop(m, None)
    macapi = importlib.import_module("claude_pet.macapi")
    macax = importlib.import_module("claude_pet.macax")
    macterm = importlib.import_module("claude_pet.macterm")
    state.windows = [
        {"kCGWindowNumber": 9, "kCGWindowOwnerPID": 1, "kCGWindowOwnerName": "Window Server",
         "kCGWindowLayer": 25, "kCGWindowBounds": {"X": 0, "Y": 0, "Width": 1920, "Height": 25}},
        {"kCGWindowNumber": 77, "kCGWindowOwnerPID": 500, "kCGWindowOwnerName": "Code", "kCGWindowLayer": 0,
         "kCGWindowBounds": {"X": 0, "Y": 0, "Width": 1200, "Height": 800}, "kCGWindowName": ""},
        {"kCGWindowNumber": 88, "kCGWindowOwnerPID": OWN, "kCGWindowOwnerName": "Python", "kCGWindowLayer": 0,
         "kCGWindowBounds": {"X": 10, "Y": 10, "Width": 300, "Height": 300}},
        {"kCGWindowNumber": 99, "kCGWindowOwnerPID": 600, "kCGWindowOwnerName": "Safari", "kCGWindowLayer": 0,
         "kCGWindowBounds": {"X": 1300, "Y": 100, "Width": 600, "Height": 500}},
    ]
    yield NS(api=macapi, ax=macax, term=macterm, state=state)
    for m in ("claude_pet.macapi", "claude_pet.macax", "claude_pet.macterm"):
        sys.modules.pop(m, None)


def _fresh(mac):
    mac.api._cache = (0.0, [])


def test_fensterliste(mac):
    api = mac.api
    _fresh(mac)
    assert api.enum_windows() == [77, 88, 99]                 # Ebene 0, vorderstes zuerst
    assert api.foreground_window() == 77
    assert [w[0] for w in api.window_rects(term_hwnd=77)] == [77, 99]    # ohne eigene Fenster
    assert api.window_rects(term_hwnd=77)[0][2] is True
    assert api.top_window_at(1400, 200) == 99 and api.top_window_at(1250, 50) is None
    assert api.window_title(77) == "main.py - projekt - Visual Studio Code"   # über die Bedienungshilfen
    assert api.class_name(77) == "Code" and api.is_shown(77) and not api.is_shown(5)
    assert api.cursor_pos() == (5, 6) and api.idle_seconds() == 12.5


def test_gleich_grosse_fenster(mac, monkeypatch):
    """Zwei maximierte VS-Code-Fenster mit gleicher Lage: die Fenster-ID entscheidet, nicht die Lage."""
    vorne = El("AXWindow", rect=(0, 0, 1200, 800), AXTitle="vorne")
    hinten = El("AXWindow", rect=(0, 0, 1200, 800), AXTitle="hinten")
    mac.state.tree.app.attrs["AXWindows"] = [vorne, hinten]
    _fresh(mac)
    assert mac.api.ax_window_for(77) is vorne                 # ohne lesbare IDs: Lage (erstes passendes)
    ids = {id(vorne): 76, id(hinten): 77}
    monkeypatch.setattr(mac.api, "ax_window_id", lambda el: ids.get(id(el)))
    assert mac.api.ax_window_for(77) is hinten
    ids[id(hinten)] = 75                                      # IDs lesbar, keine passt: nicht raten
    assert mac.api.ax_window_for(77) is None


@pytest.mark.parametrize("search", [True, False])
def test_terminal_finden(mac, search):
    """Mit Chromium-Suche und – falls die fehlt – per Baumsuche."""
    mac.state.tree = _tree(search_supported=search)
    _fresh(mac)
    sc = mac.ax.AXScanner()
    assert sc.windows() == [77]
    screens, tas, tab = sc.read(77)
    assert screens == [(300, 100, 1200, 540)]
    assert tas == [((310, 210, 320, 232), "Terminal 1, ✳ Aufgabe Run the command: Toggle Screen Reader")]
    assert sc.has_terminal(77)


def test_ende_zu_ende_mac(mac, monkeypatch):
    """Erweiterung schickt Ausgabe, AX liefert Fläche + Cursor -> Pane mit Text an der richtigen Stelle."""
    from claude_pet import vscode
    from claude_pet.streams import StreamHub
    _fresh(mac)
    monkeypatch.setattr(vscode, "osapi", mac.api)
    hub = StreamHub()
    hub.handle(1, {"type": "hello", "app": "Visual Studio Code", "workspace": "projekt"})
    hub.handle(1, {"type": "start", "term": "t1", "cmd": "claude", "dims": {"columns": 100, "rows": 20}})
    hub.handle(1, {"type": "data", "term": "t1", "d": "\x1b]0;✳ Aufgabe\x07Hallo vom Mac"})
    next(iter(hub.sessions.values())).emu.last_feed = 0.0
    src = vscode.VSCodeSource(mac.ax.AXScanner(), hub)
    snap = src.poll(77, single_window=True)
    assert snap.ok and snap.host == "vscode" and snap.win_rect == (0, 0, 1200, 800)
    (pane,) = snap.panes
    assert (pane.cell_w, pane.line_h) == (9.0, 22.0)
    assert pane.lines[5][1].startswith("Hallo vom Mac")       # Cursor in Zeile 5 (210 = 100 + 5 * 22)
    assert snap.tabs[0].name == "✳ Aufgabe" and snap.tabs[0].state == "idle"


def test_launch_agent(monkeypatch):
    from claude_pet import settings
    monkeypatch.setenv("PATH", "/usr/bin:/bin")              # so sieht der PATH auf dem Mac aus
    a = settings.launch_agent(run_at_load=False)
    assert a["Label"] == "com.claude-pet" and a["RunAtLoad"] is False
    assert a["ProgramArguments"][-1].endswith("run.pyw")
    path = a["EnvironmentVariables"]["PATH"].split(":")
    assert path[:2] == ["/usr/bin", "/bin"] and "/opt/homebrew/bin" in path    # + übliche claude-Orte
    assert a["KeepAlive"] == {"Crashed": True}               # nur nach Absturz, nicht beim Anmelden


# ===================================================================== Terminal.app / iTerm2
SCROLLBACK = ["Last login: Mon Nov 30 09:12:01", "$ cd projekt", "$ claude"]
SCREEN = ["╭──────────────────────╮", "│ ✻ Willkommen         │", "╰──────────────────────╯", "",
          "> Hallo Pet", "", "  ⏺ Antwort vom Modell", ""]
ORIGIN, CELL = (105.0, 82.0), (7.0, 16.0)


def _term_tree(visible=True, bounds=True, tabs=None):
    """Terminal.app: Fenster → Split-Gruppe → Scrollfläche → Textfeld (ganzer Verlauf, mitscrollend)."""
    text = "\n".join(SCROLLBACK + SCREEN) + "\n"
    first = len("\n".join(SCROLLBACK)) + 1                 # Index der ersten sichtbaren Zeile

    def string_for(rng):
        loc, n = rng
        return text[loc:loc + n]

    def bounds_for(rng):
        k = rng[0]
        row = text.count("\n", first, k)
        col = k - (text.rfind("\n", 0, k) + 1)
        return NS(origin=NS(x=ORIGIN[0] + col * CELL[0], y=ORIGIN[1] + row * CELL[1]),
                  size=NS(width=CELL[0], height=CELL[1]))

    params = {"AXStringForRange": string_for}
    if bounds:
        params["AXBoundsForRange"] = bounds_for
    attrs = {"AXValue": text, "_param": params}
    if visible:
        attrs["AXVisibleCharacterRange"] = NS(location=first, length=len(text) - first)
        attrs["AXNumberOfCharacters"] = len(text)
    ta = El("AXTextArea", rect=(100, -400, 900, 650), **attrs)
    scroll = El("AXScrollArea", rect=(100, 78, 900, 650), children=[ta])
    kids = [El("AXSplitGroup", children=[scroll])]
    if tabs:
        kids.insert(0, El("AXTabGroup", children=[
            El("AXRadioButton", rect=(100 + i * 200, 50, 300 + i * 200, 76), AXTitle=t, AXValue=int(sel))
            for i, (t, sel) in enumerate(tabs)]))
    win = El("AXWindow", rect=(100, 50, 900, 650), children=kids, AXMain=True,
             AXTitle="✳ Aufgabe — claude — 113×35")
    other = El("AXWindow", rect=(100, 50, 900, 650), AXMain=False, AXTitle="⠋ Anderer Reiter — claude")
    app = El("AXApplication", AXWindows=[other, win])
    return NS(app=app, win=win, web=None, screen=scroll, ta=ta, search=False)


def _terminal_fenster(mac, **kw):
    mac.state.tree = _term_tree(**kw)
    mac.state.windows = [
        {"kCGWindowNumber": 55, "kCGWindowOwnerPID": 700, "kCGWindowOwnerName": "Terminal", "kCGWindowLayer": 0,
         "kCGWindowBounds": {"X": 100, "Y": 50, "Width": 800, "Height": 600}, "kCGWindowName": ""},
        {"kCGWindowNumber": 77, "kCGWindowOwnerPID": 500, "kCGWindowOwnerName": "Code", "kCGWindowLayer": 0,
         "kCGWindowBounds": {"X": 0, "Y": 0, "Width": 1200, "Height": 800}, "kCGWindowName": ""},
    ]
    _fresh(mac)


def test_titel_aus_terminal_programmen(mac):
    ct = mac.term.clean_title
    assert ct("✳ Aufgabe — claude — 80×24") == "✳ Aufgabe"
    assert ct("projekt — ⠋ Bauen — claude — 80×24") == "⠋ Bauen"
    assert ct("1. ✳ Aufgabe (claude)") == "✳ Aufgabe (claude)"
    assert ct("zsh — 80×24") == "zsh" and ct("") == ""


def test_zeilen_umbrechen_und_vermessen(mac):
    t = mac.term
    assert t.split_rows("ab\ncdefg\n", cols=3) == [(0, "ab"), (3, "cde"), (6, "fg")]
    assert t.split_rows("") == [] and t.split_rows("x\r\ny") == [(0, "x"), (3, "y")]
    # langer Verlauf am Stück: Zeichen 12 liegt nach dem Umbruch bei 10 Spalten in Zeile 1, Spalte 2
    text = "Kopf\n" + "y" * 25
    probes = [(0, (50.0, 100.0, 8.0, 18.0)), (5 + 12, (50.0 + 2 * 8, 100.0 + 2 * 18, 8.0, 18.0))]
    x0, y0, cw, lh, cols = t.geometry(text, probes, (46, 96, 50 + 10 * 8, 400))
    assert (x0, y0, cw, lh, cols) == (50.0, 100.0, 8.0, 18.0, 10)


def test_terminal_app_finden(mac):
    _terminal_fenster(mac)
    assert mac.api.find_terminal_windows() == [55]               # VS Code zählt hier nicht
    assert mac.api.ax_window_for(55) is mac.state.tree.win       # gleich große Reiter-Fenster: das Hauptfenster


def test_terminal_app_lesen(mac):
    _terminal_fenster(mac)
    snap = mac.term.MacTerminalReader().poll(55)
    assert snap.ok and snap.host == "wt" and snap.hwnd == 55 and snap.win_rect == (100, 50, 900, 650)
    (pane,) = snap.panes
    assert pane.rect == (100, 78, 900, 650)                      # Scrollfläche, nicht das ganze Textfeld
    assert (pane.cell_w, pane.line_h, pane.x0) == (7.0, 16.0, 105.0)
    assert pane.lines[0][0] == 82.0 and pane.lines[0][1].startswith("╭───")
    assert pane.lines[6] == (82.0 + 6 * 16, "  ⏺ Antwort vom Modell".ljust(113))
    assert not any("Last login" in s for _, s in pane.lines)    # Verlauf oberhalb bleibt draußen
    (tab,) = snap.tabs                                           # keine Reiterleiste: Titelleiste als Reiter
    assert tab.name == "✳ Aufgabe" and tab.state == "idle" and tab.selected
    assert tab.rect[1] >= 50 and tab.rect[3] <= 78


def test_terminal_app_reiter(mac):
    _terminal_fenster(mac, tabs=[("✳ Aufgabe — claude", True), ("⠋ Bauen — claude", False)])
    snap = mac.term.MacTerminalReader().poll(55)
    assert [(t.name, t.state, t.selected) for t in snap.tabs] == [
        ("✳ Aufgabe", "idle", True), ("⠋ Bauen", "working", False)]
    assert snap.tabs[1].rect == (300, 50, 500, 76)


def test_terminal_app_notweg_ohne_lage(mac):
    """Weder sichtbarer Bereich noch Zeichenlage: Textende unten in die Fläche, Zelle geschätzt."""
    _terminal_fenster(mac, visible=False, bounds=False)
    snap = mac.term.MacTerminalReader().poll(55)
    (pane,) = snap.panes
    assert snap.ok and pane.line_h > 0 and pane.cell_w > 0
    texts = [s.strip() for _, s in pane.lines]
    assert "⏺ Antwort vom Modell" in texts and "> Hallo Pet" in texts
    assert pane.lines[-1][0] + pane.line_h <= 650                # sitzt unten in der Fläche


def test_watcher_wohnt_im_mac_terminal(mac, monkeypatch, qapp):
    from claude_pet import terminal
    _terminal_fenster(mac)
    monkeypatch.setattr(terminal, "osapi", mac.api)
    w = terminal.TerminalWatcher()
    w.native = mac.term.MacTerminalReader()
    snap = w.poll()
    assert snap.ok and snap.host == "wt" and snap.panes and snap.tabs[0].state == "idle"


def test_neustart_frischer_prozess(monkeypatch):
    """Pet-Wechsel startet einen neuen Prozess (kein exec: danach fehlte das Menüleisten-Symbol)."""
    from claude_pet import controller, settings
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("XPC_SERVICE_NAME", settings.AGENT_LABEL)
    args, env = controller._restart_cmd()
    assert args[:3] == ["launchctl", "kickstart", "-k"] and args[3].endswith("/com.claude-pet")
    monkeypatch.setenv("XPC_SERVICE_NAME", "0")              # von Hand gestartet
    args, env = controller._restart_cmd()
    assert args[-1].endswith("run.pyw") and env["CLAUDE_PET_RESTART"] == "1"
