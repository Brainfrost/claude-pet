"""Steuerung: verbindet Terminal, Welt, Pet, Gehirn, Sprache und Fenster und treibt die Spielschleife."""
import logging
import os
import random
import signal
import sys
import time

from PyQt6.QtCore import QPoint, QRect, Qt, QTimer
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import QApplication

from datetime import date, datetime, timedelta

from . import creatures, daily, growth, motifs, osapi, personas, profile, quiet, settings, vision
from .adoption import AdoptionDialog
from .ball import Ball
from .brain import Brain
from .pet import AIR, TRANSITION, Pet
from .reactions import Reactions
from .speech import Speech
from .stats import StatsWatcher
from .streams import StreamHub
from .terminal import TerminalWatcher
from .tray import Tray
from . import diary as diary_mod
from . import treasure
from .book import BookWindow
from .bughunt import BugHunt
from .dreams import LABEL as DREAM_LABEL, Dreamer
from .mind import Mind
from .seasons import Weather
from .windows import (BallWindow, BiteFx, Bubble, DebugOverlay, DreamCloud, HuntOverlay, PetWindow,
                      SeasonOverlay, TabFx, ThoughtBubble, set_shareable)
from .world import World

SEASON_OVERLAY = sys.platform != "darwin"     # Jahreszeiten-Fenster über dem Terminal (siehe _tick_weather)

log = logging.getLogger(__name__)

LINES_CHECK = 1         # Version des Motiv-Wächters für den festen Spruch-Satz
MESSENGER_GAP = 30      # s Mindestabstand zwischen zwei Botengängen
MESSENGER_KEEP = 180    # s so lange wartet eine Meldung höchstens

MILESTONE_TEXT = {
    ("stage", "jung"): "Ich bin gewachsen! Schau, wie groß ich schon bin!",
    ("stage", "erwachsen"): "Ich bin jetzt ausgewachsen! Danke, dass du dich um mich kümmerst.",
    ("accessory", "helm"): "Ein Bauhelm! So viel Kommandozeile – ich bin jetzt Baustellen-Profi.",
    ("accessory", "brille"): "Ich hab eine Brille! Vom vielen Recherchieren, schätze ich.",
    ("accessory", "lupe"): "Eine Lupe! Jetzt finde ich jeden Bug.",
    ("trick", "doppelsprung"): "Neuer Trick: Doppelsprung! Ich komme jetzt viel höher.",
    ("trick", "purzelbaum"): "Neuer Trick: Purzelbaum! Weil du so lieb zu mir bist.",
    ("trick", "weitsprung"): "Neuer Trick: Weitsprung! Jetzt gehe ich öfter auf Ausflüge.",
}


class Controller:
    def __init__(self, app, prof, fresh=False):
        self.app = app
        self.world = World()
        self.settings = settings.load()
        self.quiet_reason = None
        self.prof = growth.ensure_defaults(prof)
        growth.absence(self.prof)
        self.renderer = creatures.Renderer()
        self.mind = Mind(self)                       # Haiku plant, was das Pet als Nächstes vorhat
        self._new_pet()

        self.win = PetWindow(self)
        self.bubble = Bubble()
        self.thought = ThoughtBubble()              # Gedankenwolke des Hirns
        self.tabfx = TabFx()
        self.bitefx = BiteFx()
        self.ball = None
        self.ball_win = BallWindow(self)
        self.weather = Weather()
        self.diary = diary_mod.Diary()
        recent = (date.today() - timedelta(days=2)).isoformat()
        for day, mins in prof.get("stats", {}).get("days", {}).items() if prof else ():
            if day >= recent:
                self.diary.set_minutes(day, mins)
        self.diary_win = None
        self.dreamer = Dreamer()
        self.treasure_win = None
        self.hunt = None
        self.hunt_win = HuntOverlay(self)
        self.dream_win = DreamCloud(self.dreamer)
        self._diary_busy = False
        self.season_win = SeasonOverlay(self.weather)
        self.work = daily.WorkTracker()
        self._day_t = self._work_t = 0.0
        self.debug = DebugOverlay(self)
        self.debug_on = False
        self.debug_scan = {}            # Bildschirm-Index -> Kanten der Ganz-Bildschirm-Analyse
        self._scan_i = 0
        self._scan_t = 0.0

        self.speech = Speech(self.prof)
        self.speech.said.connect(self._say)
        self.speech.acted.connect(self.on_action)
        self.speech.persona_ready.connect(self.on_persona)
        if not self.prof.get("persona"):
            self.speech.generate_persona(self.prof)
        self.reactions = Reactions(self)
        self._shared = False            # Pet-Fenster beim Bildschirmteilen sichtbar (Einstellung show_in_shares)
        self._apply_settings()
        self._ensure_autostart()

        self._prev_state = None
        self._last_win_rect = None
        self._visible_ok = True
        now = time.perf_counter()
        self._last = self._last_save = now
        self._vis_check = self._win_check = self._vision_check = self._quiet_check = 0.0
        self._debug_t = self._log_t = self._hover_t = 0.0
        self._hover_word = None
        self._pending_action = None
        self._interval = 16

        self._messenger_queue = {}                  # Session -> (Zeit, Programm): noch zu melden
        self._messenger_t = 0.0
        self._messenger_text = None
        self.streams = StreamHub()                  # Text aus VS Code/Cursor (Begleit-Erweiterung)
        self.streams.start()
        self.watcher = TerminalWatcher(self.streams)
        self.watcher.snapshot.connect(self.on_snapshot)
        self.watcher.start()
        self.stats = StatsWatcher(self.prof.get("born"))
        self.stats.delta.connect(self.on_stats)
        self.stats.start()
        self.vision = vision.VisionWorker()        # Bildanalyse im Hintergrund (Animation ruckelt nie)
        self.vision.done.connect(self.on_vision)
        self.vision.start()

        self.timer = QTimer()
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.tick)
        self.timer.start(self._interval)
        self.tray = Tray(self)
        if not self.prof.get("lines"):
            self.speech.invent_lines(self.prof, self.on_lines)
        else:
            QTimer.singleShot(8000, self._check_lines)   # Motiv-Wächter für den festen Spruch-Satz
        if fresh:
            QTimer.singleShot(2500, lambda: self._say(f"Hallo! Ich bin {self.prof['name']}. Schön, dass du mich adoptiert hast!"))

    # ================================================================ Pet & Profil
    def _new_pet(self):
        self.pet = Pet(creatures.get(self.prof["creature"]), self.prof.get("stage", "baby"),
                       self.prof["personality"])
        self.brain = Brain(self.pet, self.prof["personality"])
        self.brain.on_ate = self.on_ate
        self.brain.on_catch = self.on_catch
        self.brain.on_fetched = self.on_fetched
        self.brain.mind = self.mind
        self.brain.on_nap = lambda kind: self.speech.canned(kind, force=True)
        self.brain.ball = getattr(self, "ball", None)
        self.pet.daypart = daily.daypart()
        # Energie: zuletzt gespeicherter Stand, plus Erholung für die Zeit, in der das Pet aus war
        away_h = max(0.0, (time.time() - self.prof.get("last_seen", time.time())) / 3600.0)
        self.pet.energy = min(100.0, self.prof.get("energy", 100.0) + away_h * 60.0)
        self._sync_progress()
        log.info("Pet: %s (%s), Charakter %s, Stufe %s, XP %d, Bindung %.0f", self.prof["name"],
                 self.prof["creature"], self.prof["personality"], self.pet.stage, self.prof["xp"],
                 self.prof["bond"])

    def _sync_progress(self):
        pet, pr = self.pet, self.prof
        pet.mood, pet.bond = pr["mood"], pr["bond"]
        pet.tricks = set(pr.get("tricks", []))
        if pet.stage != pr.get("stage", "baby") and pet.hatch is None:
            if pet.stage == "baby":
                pet.start_hatch(pr["stage"])            # Ei wackelt, bekommt Risse, bricht auf
            else:
                pet.stage = pr["stage"]
                pet.set_scale(pet.line_h)

    def switch_pet(self, pid):
        """Zu einem wartenden Pet wechseln (pid) oder ein neues adoptieren (None). Das aktuelle wartet
        danach mit seinem Fortschritt; getauscht wird nach dem Beenden, dann startet das Pet neu."""
        log.info("Pet-Wechsel: %s -> %s", self.prof.get("name"), pid or "neue Adoption")
        self.app._next_pet = pid or ""
        self.quit()

    def dev_reset(self):
        """Nur für die Entwicklung (CLAUDE_PET_DEV=1): Pet archivieren und neu adoptieren."""
        path = profile.archive("Entwicklung: zurückgesetzt")
        log.info("Pet archiviert: %s", path)
        self.quit()

    def on_lines(self, lines):
        """Persönlicher Spruch-Satz von Haiku – einmalig, danach gratis und offline."""
        self.prof["lines"] = lines
        self.prof.pop("lines_check", None)
        profile.save(self.prof)
        log.info("Persönliche Sprüche für %s: %d Anlässe", self.prof["name"], len(lines))
        self._check_lines()

    def _check_lines(self):
        """Einmal pro Spruch-Satz: wiederholt er immer dasselbe Bild (z.B. „Wetten …“), die betroffenen
        Sprüche von Haiku neu schreiben lassen (motifs.py). Schlägt das fehl, beim nächsten Start nochmal."""
        if self.prof.get("lines_check", 0) >= LINES_CHECK or not self.prof.get("lines") or not self.speech.exe:
            return
        items, avoid = motifs.offenders(self.prof["lines"], self.prof.get("personality", ""))
        if not items:
            self.prof["lines_check"] = LINES_CHECK
            profile.save(self.prof)
            return
        log.info("Spruch-Satz: %d Sprüche wiederholen sich (%s) – werden neu geschrieben",
                 len(items), ", ".join(avoid))
        self.speech.rewrite_lines(self.prof, items, avoid, self._on_rewritten)

    def _on_rewritten(self, new):
        lines = self.prof.get("lines") or {}
        for (kind, i), text in new.items():
            if kind in lines and i < len(lines[kind]):
                log.info("  %s: „%s“ -> „%s“", kind, lines[kind][i], text)
                lines[kind][i] = text
        if new:
            self.prof["lines_check"] = LINES_CHECK
            profile.save(self.prof)

    def _hover(self, now, cursor):
        """Mauszeiger ruht auf einem Wort im Terminal -> das Pet reagiert (selten auch mit Haiku)."""
        if now - self._hover_t < 0.25:
            return
        self._hover_t = now
        if self.brain.cursor_still_t < 1.0:
            if self.brain.cursor_still_t < 0.2:
                self._hover_word = None
            return
        hit = self.world.word_at(*cursor)
        if hit is None or hit[0] == self._hover_word:
            return
        word, x, plat = hit
        self._hover_word = word
        if self.brain.hovered(word, x, plat, self.world):
            log.info("Maus auf Wort: %s", word)
            if random.random() < 0.12:
                self.speech.on_event("hover", self.world, plat.pane, detail=word)

    def on_persona(self, text):
        if not text:
            return
        self.prof["persona"] = text
        profile.save(self.prof)
        log.info("Persönlichkeit für %s: %s", self.prof["name"], " ".join(text.split()))
        self.tray.update_identity()

    def on_stats(self, d):
        log.info("Arbeit verbucht: %s", d)
        self.on_milestones(growth.apply_stats(self.prof, d))
        profile.save(self.prof)
        for day in d.get("minutes", {}):
            self.diary.set_minutes(day, self.prof["stats"]["days"].get(day, 0))

    def interact(self, kind):
        self.on_milestones(growth.interact(self.prof, kind))

    def on_milestones(self, ms):
        if not ms:
            return
        self._sync_progress()
        for kind, key in ms:
            log.info("Meilenstein: %s %s", kind, key)
            text = MILESTONE_TEXT.get((kind, key))
            if text:
                self._say(text)
        self.pet.react("success")
        profile.save(self.prof)
        self.tray.update_identity()

    # ================================================================ Spielen
    def throw_ball(self):
        """Ball ab Mauszeiger in die Welt werfen."""
        x, y = osapi.cursor_pos()
        self.ball = Ball(x, y - 30, random.uniform(-700, 700), random.uniform(-900, -400), self.pet.line_h)
        self.ball.screens = self.pet.screens
        self.brain.ball = self.ball
        self.diary.count("balls")
        self.ball_win.place(self.ball)
        self.ball_win.show()
        log.info("Ball geworfen")

    def remove_ball(self):
        self.ball = None
        self.brain.ball = None
        self.pet.carrying = False
        if self.brain.goal and self.brain.goal[0] == "ball":
            self.brain.goal, self.pet.busy = None, False
        self.ball_win.hide()

    def grab_ball(self):
        if self.ball is None:
            return
        if self.ball.carried_by == "pet":
            self.pet.carrying = False
        self.ball.carried_by = "user"

    def terminal_focused(self):
        """Ist das Terminal-Fenster des Pets (Windows Terminal, VS Code, Cursor) gerade aktiv?"""
        return bool(self.world.ok and osapi.foreground_window() == self.world.snap.hwnd)

    def messenger(self, tab, host=None):
        """Bote: eine Session ist fertig und du schaust woanders hin -> das Pet holt dich.
        Geht das gerade nicht (Abstand zum letzten Botengang, Pet hängt noch an der Maus, Ruhemodus),
        wird die Meldung nachgeholt – mehrere fertige Sessions in einem Gang."""
        if not self.settings.get("messenger", True):
            return
        self._messenger_queue[tab] = (time.time(), host)
        if not self._deliver_messenger():
            log.info("Bote zurückgestellt: %s", tab)

    def _deliver_messenger(self):
        q = self._messenger_queue
        now = time.time()
        for k in [k for k, (t, _) in q.items() if now - t > MESSENGER_KEEP]:
            del q[k]
        if self.world.ok and self.terminal_focused():
            # du bist inzwischen in diesem Terminal-Programm: die Sessions dort siehst du selbst
            for k in [k for k, (_, h) in q.items() if h == self.world.snap.host]:
                del q[k]
        if not q or self.quiet_reason or now - self._messenger_t < MESSENGER_GAP:
            return False
        if not self.pet.come_to_user():
            return False
        names = list(q)
        q.clear()
        self.diary.count("messenger")
        self._messenger_t = now
        self._messenger_text = "“ und „".join(n[:40] for n in names)
        log.info("Bote: %s fertig", ", ".join(names))
        return True

    def accessories(self):
        """Getragene Accessoires – im Winter zusätzlich die Mütze."""
        acc = list(growth.worn(self.prof))
        if self.settings.get("seasons", True) and self.weather.kind == "winter":
            acc.append("muetze")
        return acc

    def _tick_weather(self, dt):
        # Mac: kein Laub/Schnee. Das Overlay läge als unsichtbares Fenster über dem ganzen Terminal –
        # beim Screenshot „Fenster wählen“ (⌘⇧4 + Leertaste) trifft macOS dann dieses statt das Terminal.
        on = (SEASON_OVERLAY and self.settings.get("seasons", True) and self.world.ok and not self.quiet_reason
              and self.world.snap.panes and not self._terminal_hidden())
        if not on:
            if self.season_win.isVisible():
                self.season_win.hide()
                self.weather.clear()
            return
        self.weather.step(dt, self.world, self.pet)
        self.season_win.sync(self.world.snap.win_rect)
        if not self.season_win.isVisible():
            self.season_win.show()

    def _terminal_hidden(self):
        """Terminal von einem anderen Fenster verdeckt? (dann kein Wetter darüber malen)"""
        l, t, r, b = self.world.snap.panes[0].rect
        top = osapi.top_window_at(int((l + r) / 2), int((t + b) / 2))
        return top is not None and top != self.world.snap.hwnd

    def on_fetched(self):
        self.prof["fetched"] = self.prof.get("fetched", 0) + 1
        self.speech.canned("fetch", force=random.random() < 0.5)
        self.interact("stroke")

    def on_ate(self, word, platform, start):
        """Pet hat ein Wort angeknabbert: Biss anzeigen, zählen, kommentieren."""
        n = growth.count_eaten(self.prof, date.today().isoformat())
        profile.save(self.prof)
        self.diary.count("eaten")
        self.diary.add_word(word)
        k, tier, new = treasure.add(self.prof, word)
        profile.save(self.prof)
        if self.treasure_win is not None and self.treasure_win.isVisible():
            self.treasure_win.set_html(treasure.html(self.prof))
        if self.world.ok and platform.pane < len(self.world.snap.panes):
            pane = self.world.snap.panes[platform.pane]
            x = platform.x0 + start * pane.cell_w
            y = platform.y - 0.18 * pane.line_h
            rect = (x, y, len(word) * pane.cell_w, pane.line_h)
            self.bitefx.bite(rect, self._background_at(x - 3, y + pane.line_h / 2))
        if new and tier > 0:
            # neuer seltener Schatz: Freudentanz
            self.pet.celebrate()
            self.speech.canned("treasure", force=True, word=k.upper(), rarity=treasure.TIERS[tier][0])
        else:
            self.speech.canned("eat", force=True, word=word, today=n)
        log.info("Wort gefressen: %s (%d heute, Stufe %d%s)", word, n, tier, ", neu" if new else "")

    @staticmethod
    def _background_at(x, y):
        """Hintergrundfarbe direkt neben dem Wort (damit der Biss wie ein Loch im Text aussieht)."""
        res = vision.grab(int(x) - 2, int(y) - 2, 4, 4)
        if res is None:
            return "#0c0c0c"
        v = int(res[0].mean())
        return f"#{v:02x}{v:02x}{v:02x}"

    def _tick_daily(self, now):
        """Tageszeit, Morgengruß, Pausen-Erinnerung (zwei- bzw. einmal pro Minute)."""
        if now - self._day_t > 60:
            self._day_t = now
            self.pet.daypart = part = daily.daypart()
            today = date.today().isoformat()
            self._tick_diary()
            if part == "morgen" and self.prof.get("last_greet") != today and daily.idle_seconds() < 60:
                self.prof["last_greet"] = today
                profile.save(self.prof)
                self.pet.react("done")
                self.speech.canned("morning", force=True)
            # Mittag, Feierabend, Freitagnachmittag – je einmal am Tag, wenn du gerade da bist
            moments = self.prof.setdefault("moments", {"date": "", "done": []})
            if moments.get("date") != today:
                moments["date"], moments["done"] = today, []
            if daily.idle_seconds() < 60 and self.pet.state not in ("hidden", "sleep"):
                for key in daily.due_moments(datetime.now(), moments["done"])[:1]:
                    moments["done"].append(key)
                    profile.save(self.prof)
                    self.pet.perform({"lunch": "freuen", "evening": "hinsetzen", "weekend": "tanzen"}[key])
                    if key == "evening":
                        self.pet._effect("gähn", life=1.8)
                    self.speech.canned(key, force=True)
                    log.info("Tagesmoment: %s", key)
        if now - self._work_t > 30:
            self._work_t = now
            s = self.settings
            if s.get("break_reminder") and self.work.reminder_due(s.get("break_minutes", 120)):
                mins = self.work.update()
                hours = f"{mins / 60:.1f}".replace(".", ",").replace(",0", "") + " Stunden"
                if self.pet.state == "hidden" and self.brain.home is not None and self.world.ok:
                    i = self.brain._find(self.world, self.brain.home)
                    if i is not None:
                        self.brain._emerge(self.world, i)
                self.pet.perform("huepfen")
                self.speech.canned("break", force=True, hours=hours)
                log.info("Pausen-Erinnerung nach %.0f Minuten", mins)
            back = self.work.take_return()
            if back is not None and back >= 5:
                self.mind.note("pause_ende")
            if back is not None and back >= 10 and random.random() < 0.7:
                self.speech.canned("welcome", force=True)

    # ================================================================ Bug-Jagd
    def start_hunt(self):
        if self.hunt is not None or not self.world.ok or self.quiet_reason or not self.world.snap.panes:
            return
        pane = self.pet.pane if self.pet.pane is not None else 0
        pane = min(pane, len(self.world.snap.panes) - 1)
        if self.pet.state == "hidden" and self.brain.home is not None:
            i = self.brain._find(self.world, self.brain.home)
            if i is not None:
                self.brain._emerge(self.world, i)
        if self.pet.state in ("sleep", "sit"):
            self.pet.state, self.pet.timer = "idle", 0.5
        self.hunt = BugHunt(pane)
        self.pet.effort = 0.25
        self.pet.energy = max(self.pet.energy, 60.0)        # Jagdfieber: auch ein müdes Pet macht mit
        self.hunt_win.sync(self.world.snap.panes[pane].rect)
        self.hunt_win.show()
        self.speech.canned("hunt_start", force=True)
        log.info("Bug-Jagd gestartet")

    def _tick_hunt(self, dt):
        h = self.hunt
        if h is None:
            return
        if not self.world.ok or h.pane >= len(self.world.snap.panes):
            self._end_hunt(silent=True)
            return
        h.step(dt, self.world)
        g = self.brain.goal
        if (not g or g[0] != "hunt") and self.pet.grounded and self.pet.state not in ("eat", "held", "hidden"):
            target = h.nearest(self.pet.x, self.pet.y)
            if target is not None:
                if g:
                    self.brain.goal, self.pet.busy = None, False
                self.brain.set_goal(("hunt", target))
        self.hunt_win.sync(self.world.snap.panes[h.pane].rect)
        if h.finished and not any(b.splat > 0 for b in h.bugs):
            self._end_hunt()

    def hunt_click(self, x, y):
        if self.hunt is None:
            return
        b = self.hunt.hit(x, y, radius=7 * max(2, self.pet.px - 1) * 1.2)
        if b is not None:
            self.diary.count("bugs")

    def on_catch(self, bug):
        if self.hunt is None or not self.hunt.catch(bug):
            return False
        self.diary.count("bugs")
        return True

    def _end_hunt(self, silent=False):
        h, self.hunt = self.hunt, None
        self.pet.effort = 1.0
        self.hunt_win.hide()
        if self.brain.goal and self.brain.goal[0] == "hunt":
            self.brain.goal, self.pet.busy = None, False
        if silent or h is None:
            return
        du, pet = h.score["du"], h.score["pet"]
        res = h.result()
        best = self.prof.get("bughunt_best", 0)
        if du + pet > best:
            self.prof["bughunt_best"] = du + pet
            profile.save(self.prof)
        if res == "won":
            self.pet.celebrate()
        elif res == "lost":
            self.pet.perform("hinsetzen")
        else:
            self.pet.perform("freuen")
        self.speech.canned("hunt_" + res, force=True, du=du, pet=pet)
        log.info("Bug-Jagd vorbei: du %d, Pet %d (Rekord %d)", du, pet, max(best, du + pet))

    # ================================================================ Schatzkiste
    def open_treasure(self):
        found, total = treasure.progress(self.prof)
        if self.treasure_win is None:
            self.treasure_win = BookWindow(f"Schatzkiste von {self.prof['name']}",
                                           "Jedes gefressene Wort landet hier. Manche sind sehr selten …",
                                           treasure.html(self.prof), size=(460, 620))
        else:
            self.treasure_win.set_html(treasure.html(self.prof))
        self.treasure_win.show_front()

    # ================================================================ Träume
    def _tick_dream(self, dt, pet, visible):
        sleeping = pet.state == "sleep" and visible and not self.bubble.isVisible()
        new = self.dreamer.step(dt, sleeping, self.prof["creature"], self.prof["personality"], self.diary._day())
        if new:
            self.diary.add_dream(DREAM_LABEL[new])
            log.info("Traum: %s", new)
        if self.dreamer.current is None:
            if self.dream_win.isVisible():
                self.dream_win.hide()
            return
        self.dream_win.follow(pet)
        if not self.dream_win.isVisible():
            self.dream_win.show()

    # ================================================================ Tagebuch
    def _tick_diary(self):
        self.diary.save()
        if self._diary_busy or self.quiet_reason:
            return
        day = self.diary.due_entry()
        if day:
            prev = [d for d in sorted(self.diary.data["entries"]) if d < day]
            system, user = personas.diary_prompt(self.prof, diary_mod.day_label(day), self.diary.facts(day),
                                                 self.diary.data["entries"][prev[-1]] if prev else None)
            self._write_diary(day, system, user, self.diary.set_entry)
            return
        key = self.diary.due_week()
        if key:
            self.write_week(key)

    def write_week(self, key):
        if self._diary_busy:
            return
        entries = [(diary_mod.day_label(d), t) for d, t in self.diary.week_entries(key)]
        totals = self.diary.summary(self.diary.week_totals(key))
        system, user = personas.week_prompt(self.prof, diary_mod.week_label(key), entries, totals)
        self._write_diary(key, system, user, self.diary.set_week, fail_key="w" + key)

    def _write_diary(self, key, system, user, store, fail_key=None):
        def done(out):
            self._diary_busy = False
            text = diary_mod.clean(out)
            if not text:
                return failed()
            store(key, text)
            log.info("Tagebuch %s: %s", key, " ".join(text.split())[:120])
            if self.diary_win is not None and self.diary_win.isVisible():
                self.diary_win.set_html(self.diary.html(self.prof["name"]))
            self._update_week_button()

        def failed():
            self._diary_busy = False
            self.diary.failed.add(fail_key or key)
            self._update_week_button()

        self._diary_busy = self.speech.write(system, user, done, on_fail=failed)

    def open_diary(self):
        self.diary.save()
        html = self.diary.html(self.prof["name"])
        if self.diary_win is None:
            self.diary_win = BookWindow(f"Tagebuch von {self.prof['name']}",
                                        "Jeden Abend ein Eintrag, freitags ein Wochenrückblick.", html,
                                        button="Wochenrückblick jetzt schreiben", on_button=self._week_now)
        else:
            self.diary_win.set_html(html)
        self._update_week_button()
        self.diary_win.show_front()

    def _week_now(self):
        key = diary_mod.week_key(date.today())
        if not self.diary.week_entries(key):                # noch kein Eintrag diese Woche: letzte Woche
            key = diary_mod.week_key(date.today() - timedelta(days=7))
        self.diary.failed.discard("w" + key)
        self.write_week(key)
        self._update_week_button()

    def _update_week_button(self):
        w = self.diary_win
        if w is None or w.button is None:
            return
        if self._diary_busy:
            w.button.setText("schreibt gerade …")
            w.button.setEnabled(False)
            return
        key = diary_mod.week_key(date.today())
        has = bool(self.diary.week_entries(key)) or bool(
            self.diary.week_entries(diary_mod.week_key(date.today() - timedelta(days=7))))
        w.button.setText("Wochenrückblick jetzt schreiben")
        w.button.setEnabled(has and self.speech.exe is not None)

    def toggle_accessory(self, acc, on):
        off = self.prof.setdefault("accessories_off", [])
        if on and acc in off:
            off.remove(acc)
        elif not on and acc not in off:
            off.append(acc)
        profile.save(self.prof)

    # ================================================================ Maus (aus dem Pet-Fenster)
    def on_stroke(self):
        self.pet.stroke()
        self.diary.count("strokes")
        self.speech.canned("stroke")
        self.interact("stroke")

    def on_poke(self):
        self.interact("poke_sleep" if self.pet.state == "sleep" else "poke")
        self.pet.poke()
        self.diary.count("pokes")
        self.speech.canned("poke")

    def on_release(self, x, y, vx, vy):
        ti = self.world.tab_at(x, y)
        if ti is not None and self.brain.dropped_on_tab(self.world, ti):
            return
        self.pet.drop(vx, vy)
        if (vx * vx + vy * vy) ** 0.5 > 1500:
            self.speech.canned("thrown")
            self.interact("thrown")

    def on_action(self, action, target):
        """Von Haiku gewählte Aktion – erst nach dem Satz (das Pet redet gerade)."""
        self._pending_action = (action, target)

    def _do_action(self, action, target):
        if action == "verstecken":
            self.brain.hide_somewhere(self.world)
        elif action == "hinlaufen":
            if not self.pet.go_to_word(target, self.world):
                self.pet.perform("umschauen")
        else:
            self.pet.perform(action)

    def summon(self):
        x, y = osapi.cursor_pos()
        self.pet.placed = True
        self.pet.x, self.pet.y = x, y + self.pet.H * 0.75
        self.pet.drop(0, 0)

    # ================================================================ Einstellungen
    def set_setting(self, key, val):
        self.settings[key] = val
        settings.save(self.settings)
        if key == "autostart":
            try:
                settings.set_autostart(bool(val))
            except OSError:
                log.exception("Autostart ändern fehlgeschlagen")
        if key in ("dnd", "quiet_calls", "quiet_fullscreen"):
            self._quiet_check = 0.0
        self._apply_settings()
        log.info("Einstellung %s = %s", key, val)

    def _apply_settings(self):
        f = settings.SIZE_FACTOR.get(self.settings.get("size"), 1.0)
        if self.pet.size_factor != f:
            self.pet.size_factor = f
            self.pet.set_scale(self.pet.line_h)
        self.speech.factor = settings.TALK_FACTOR.get(self.settings.get("talk"), 1.0)
        self.mind.set_level(self.settings.get("brain", "normal"))
        share = bool(self.settings.get("show_in_shares"))
        if share != self._shared:
            self._shared = share
            set_shareable(share, self._pet_windows())

    def _pet_windows(self):
        return (self.win, self.bubble, self.thought, self.tabfx, self.bitefx, self.ball_win, self.hunt_win,
                self.dream_win, self.season_win, self.debug)

    def _ensure_autostart(self):
        try:
            if self.settings.get("autostart") and not settings.autostart_enabled():
                settings.set_autostart(True)
                log.info("Autostart eingerichtet: %s", settings.autostart_command())
        except OSError:
            log.exception("Autostart konnte nicht eingerichtet werden")

    def show_thought(self, text):
        """Gedanke des Hirns kurz als Wolke zeigen (nicht, während es redet oder träumt)."""
        if (self.settings.get("bubbles", True) and not self.quiet_reason and not self.bubble.text
                and self.dreamer.current is None):
            self.thought.say(text)

    def _say(self, text):
        if self.settings.get("bubbles", True) and not self.quiet_reason:
            self.bubble.say(text)

    def _update_quiet(self):
        try:
            r = quiet.reason(self.settings)
        except OSError:
            r = None
        if r != self.quiet_reason:
            log.info("Ruhemodus: %s", r or "aus")
            self.quiet_reason = r
            self.speech.muted = bool(r)
            self.tray.update_identity()

    def toggle_debug(self, on):
        self.debug_on = on
        logging.getLogger().setLevel(logging.DEBUG if on else logging.INFO)
        if on:
            self._scan_i = 0
            self.debug.sync()
            self.debug.show()
        else:
            self.debug.hide()
            self.debug_scan.clear()

    def _debug_scan_next(self):
        """Entwickler-Ansicht: reihum einen ganzen Bildschirm analysieren (nur zur Anzeige)."""
        screens = QGuiApplication.screens()
        if not screens:
            return
        i = self._scan_i % len(screens)
        self._scan_i += 1
        g = screens[i].geometry()
        if not self.vision.busy("scan"):
            self.vision.request("scan", [(g.x(), g.y(), g.width(), g.height())], info=i)

    def quit(self):
        if getattr(self, "_quitting", False):
            return                      # z.B. Beenden-Signal während des Pet-Wechsels: nicht nochmal speichern
        self._quitting = True
        log.info("Pet wird beendet")
        self.prof["last_seen"] = time.time()
        self.prof["energy"] = round(self.pet.energy, 1)
        profile.save(self.prof)
        self.diary.save()
        self.stats.stop()
        self.vision.stop()
        self.vision.wait(1500)
        self.watcher.stop()
        self.watcher.wait(1500)
        self.streams.stop()
        self.tray.hide()
        self.app.quit()

    # ================================================================ Terminal-Daten
    def on_snapshot(self, snap):
        if snap.ok and self._last_win_rect and snap.win_rect != self._last_win_rect:
            (l0, t0, r0, b0), (l1, t1, r1, b1) = self._last_win_rect, snap.win_rect
            if (r0 - l0, b0 - t0) == (r1 - l1, b1 - t1):
                self.pet.translate(l1 - l0, t1 - t0)
            self.weather.clear()                      # Fenster bewegt: Laub/Schnee liegt sonst daneben
        if snap.ok:
            self._last_win_rect = snap.win_rect
        self.world.update(snap)
        if self.quiet_reason:
            return
        # erst das Gehirn (merkt sich den Platz, bevor der Text eines anderen Tabs gilt), dann das Pet
        self.brain.on_world(self.world)
        self.pet.on_world(self.world)
        self.reactions.on_world(self.world)
        self.weather.on_world(self.world)
        if self.hunt is not None:
            self.hunt.on_world(self.world)

    def screen_floor(self, x):
        g = self._screen_near(x, self.pet.y - 1).availableGeometry()
        return g.y() + g.height()

    def screen_top_at(self, x, y):
        return self._screen_near(x, y + 5).geometry().y()

    @staticmethod
    def _screen_near(x, y):
        scr = QGuiApplication.screenAt(QPoint(int(x), int(y)))
        return scr or min(QGuiApplication.screens(), key=lambda s: abs(s.geometry().center().x() - x))

    @staticmethod
    def screen_rects():
        """Jeder Bildschirm einzeln (l, t, r, b) – das Rechteck um alle hätte Lücken."""
        out = []
        for s in QGuiApplication.screens():
            g = s.geometry()
            out.append((g.x(), g.y(), g.x() + g.width(), g.y() + g.height()))
        return out

    def _track_stroke(self, cursor, now):
        """Streicheln = mit der Maus über dem Pet hin und her fahren (4 Richtungswechsel in 1,5 s).
        Über die echte Mausposition statt über Mausereignisse des kleinen Pet-Fensters: die gingen
        verloren, sobald die Maus beim Hin-und-her über den Rand des Pets hinausfuhr."""
        pet = self.pet
        x, y = cursor
        near = (pet.placed and pet.state not in ("held", "hidden") and self.win.isVisible()
                and abs(x - pet.x) <= pet.W * 1.1 and pet.y - pet.H * 1.4 <= y <= pet.y + pet.H * 0.3)
        last = getattr(self, "_stroke_last", None)
        if not near:
            self._stroke_last, self._stroke_dir = None, 0
            return
        if last is not None:
            d = 1 if x > last + 1 else -1 if x < last - 1 else 0
            if d and d != getattr(self, "_stroke_dir", 0):
                if getattr(self, "_stroke_dir", 0):
                    flips = [t for t in getattr(self, "_stroke_flips", []) if now - t < 1.5] + [now]
                    if len(flips) >= 4:
                        flips = []
                        self.on_stroke()
                    self._stroke_flips = flips
                self._stroke_dir = d
        self._stroke_last = x

    @staticmethod
    def vbounds():
        g = QGuiApplication.primaryScreen().virtualGeometry()
        return g.x(), g.y(), g.x() + g.width(), g.y() + g.height()

    # ================================================================ Spielschleife
    def tick(self):
        now = time.perf_counter()
        gap = now - self._last
        dt = min(0.05, gap)
        self._last = now
        self._frames = getattr(self, "_frames", 0) + 1
        self._worst_gap = max(getattr(self, "_worst_gap", 0.0), gap)
        self._slow_frames = getattr(self, "_slow_frames", 0) + (gap > 0.05)
        pet = self.pet
        cursor = osapi.cursor_pos()
        if now - self._quiet_check > 2.0:
            self._quiet_check = now
            self._update_quiet()
        if self.quiet_reason:
            self.win.hide()
            self.bubble.hide()
            self.thought.hide()
            self.ball_win.hide()
            self.season_win.hide()
            self.dream_win.hide()
            if self.hunt is not None:
                self._end_hunt(silent=True)
            self._adapt_rate(pet)
            return
        if pet.state in ("idle", "sit", "happy", "talk") and abs(cursor[0] - pet.x) > pet.W * 1.5:
            pet.facing = 1 if cursor[0] > pet.x else -1          # schaut zu dir
        if now - getattr(self, "_screens_t", -9.0) > 2.0:        # Monitore an-/abgesteckt?
            self._screens_t = now
            pet.screens = self.screen_rects()
            if self.ball is not None:
                self.ball.screens = pet.screens
        self._track_stroke(cursor, now)
        self._update_surroundings(now)
        growth.drift(self.prof, dt)
        pet.mood, pet.bond = self.prof["mood"], self.prof["bond"]
        if now - self._last_save > 30:
            self._last_save = now
            self.prof["last_seen"] = time.time()
            self.prof["energy"] = round(pet.energy, 1)
            profile.save(self.prof)

        self._tick_daily(now)
        if self.world.ok:
            self._hover(now, cursor)
        self.brain.tick(dt, self.world, cursor)
        pet.step(dt, self.world, self.screen_floor, self.vbounds(), cursor)
        self._tick_ball(dt)
        if self._messenger_queue and now - getattr(self, "_messenger_try", 0.0) > 1.0:
            self._messenger_try = now
            self._deliver_messenger()
        self._tick_weather(dt)
        self._tick_hunt(dt)
        self._play_tab_effects()
        self._update_visibility(now)
        self.place()
        if pet.state != self._prev_state:
            if pet.state == "sleep":
                self.diary.count("naps")
            if pet.state == "cling" and self._messenger_text:
                self.speech.canned("messenger", force=True, tab=self._messenger_text)
                self._messenger_text = None
                self.brain.cling_t = 7.0
                self.pet._effect("!", life=1.2)
            elif pet.state == "cling":
                self.speech.canned("cling")
                self.interact("cling")
            self._prev_state = pet.state
        visible = self.win.isVisible() and pet.state != "hidden"
        self.speech.tick(self.world, pet.pane or 0, visible and pet.grounded)
        self.bubble.follow(pet, visible)
        self.thought.follow(pet, visible and not self.bubble.isVisible() and not self.dream_win.isVisible())
        if now - getattr(self, "_mind_t", 0.0) > 1.0:
            self._mind_t = now
            self.mind.tick()
        self._tick_dream(dt, pet, visible)
        self._talk(pet)
        self._adapt_rate(pet)
        if self.debug_on:
            if now - self._scan_t > 0.7:
                self._scan_t = now
                self._debug_scan_next()
            if now - self._debug_t > 0.1:
                self._debug_t = now
                self.debug.sync()
        if now - self._log_t > 2:
            self._log_t = now
            sp = pet.support
            log.debug("pet state=%s pos=(%.0f,%.0f) visible=%s world=%s support=%s goal=%s home=%s "
                      "energy=%.0f | %d Frames, %d über 50 ms, längster %.0f ms | Terminal-Abfrage %s",
                      pet.state, pet.x, pet.y, self.win.isVisible(), self.world.ok,
                      sp and (sp.pane, sp.row, sp.text[:20]), self.brain.goal and self.brain.goal[0],
                      self.brain.home and self.brain.home[0][:25], pet.energy,
                      self._frames, self._slow_frames, self._worst_gap * 1000, self.watcher.timing())
            self._frames, self._slow_frames, self._worst_gap = 0, 0, 0.0

    def _update_surroundings(self, now):
        """Fensterkanten, Bildanalyse, Ausflüge und Abfragerate des Terminals."""
        pet = self.pet
        outside = pet.pane is None and pet.placed and pet.state != "hidden"
        if now - self._win_check > (0.4 if outside else 1.0):
            self._win_check = now
            old = dict(self.world.win_rects)
            term = self.world.snap.hwnd if self.world.ok else None
            self.world.set_windows(osapi.window_rects(term), pet.H + 6, self.screen_top_at)
            pet.on_windows(self.world, old)
        if outside and now - self._vision_check > 0.33 and not self.vision.busy("near"):
            self._vision_check = now
            self.vision.request("near", [(pet.x - 550, pet.y - 540, 1100, 900)], self._exclusions())
        if pet.want_adventure:
            self._adventure()
        self.watcher.poll_hz = 8 if (pet.pane is not None and pet.state != "hidden") else 4

    def _tick_ball(self, dt):
        ball = self.ball
        if ball is None:
            return
        if ball.carried_by == "pet":
            pet = self.pet
            ball.x = pet.x + pet.facing * pet.W * 0.35
            ball.y = pet.y - pet.H * 0.45
        ball.step(dt, self.world, self.screen_floor, self.vbounds())
        if ball.idle_t > 180:                       # drei Minuten unbeachtet: aufräumen
            self.remove_ball()
            return
        visible = not (ball.carried_by == "pet" and not self.win.isVisible())
        if visible != self.ball_win.isVisible():
            self.ball_win.setVisible(visible)
        if ball.carried_by != "user":
            self.ball_win.place(ball)

    def _talk(self, pet):
        """Während die Sprechblase zu sehen ist, bleibt das Pet stehen und redet; danach macht es,
        was Haiku als Aktion vorgeschlagen hat."""
        # bei der Bug-Jagd redet es im Laufen weiter
        speaking = bool(self.bubble.text) and self.bubble.isVisible() and self.hunt is None
        if speaking:
            if pet.state != "talk":
                pet.start_talking()           # in der Luft: klappt nach der Landung
        elif pet.state == "talk":
            pet.stop_talking()
        if not speaking and self._pending_action and pet.state != "talk":
            action, target = self._pending_action
            self._pending_action = None
            self._do_action(action, target)

    def _play_tab_effects(self):
        pet = self.pet
        for kind, fx, fy in pet.fx_requests:
            ti = self.world.tab_at(fx, fy - 4)
            rect = self.world.snap.tabs[ti].rect if ti is not None else None
            self.tabfx.play(kind, fx, fy, rect)
        pet.fx_requests.clear()

    def _adapt_rate(self, pet):
        """Bildrate nach Zustand: flüssig in Bewegung, sparsam im Ruhezustand."""
        st = pet.state
        if self.quiet_reason:
            iv = 250
        elif (st in AIR or st in TRANSITION or st in ("held", "cling", "walk", "fly") or pet.effects
              or pet.squash > 0 or self.bubble.isVisible() or self.debug_on or self.hunt is not None
              or (self.ball is not None and not (self.ball.resting and self.ball.vx == 0))):
            iv = 16
        elif st in ("idle", "happy") or self.weather.active or self.dreamer.current is not None:
            iv = 33
        elif st == "sit":
            iv = 66
        elif st == "hidden":
            iv = 200
        else:
            iv = 100
        if iv != self._interval:
            self._interval = iv
            self.timer.setInterval(iv)

    def _exclusions(self):
        """Eigene Fenster, die die Bildanalyse ignoriert. Sind sie beim Bildschirmteilen sichtbar, landen
        sie auch in unserer Aufnahme – dann großzügiger, weil sich das Pet bis zur Aufnahme noch bewegt."""
        out = []
        pad = 24 if self._shared else 0
        for w in (self.win, self.bubble, self.thought, self.ball_win, self.dream_win):
            if w.isVisible():
                g = w.geometry()
                out.append((g.x() - pad, g.y() - pad, g.x() + g.width() + pad, g.y() + g.height() + pad))
        return out

    def _adventure(self):
        """Ziel für einen Ausflug: ein Ausschnitt auf einem anderen Bildschirm bzw. neben dem
        Terminal, darin per Bildanalyse eine Kante."""
        pet = self.pet
        pet.want_adventure = False
        in_term = self.world.in_terminal            # in VS Code nur die Terminal-Flächen, nicht der Editor
        spots = []
        for scr in QGuiApplication.screens():
            g = scr.availableGeometry()
            cx = g.x() + random.uniform(0.2, 0.8) * g.width()
            cy = g.y() + random.uniform(0.3, 0.8) * g.height()
            if not in_term(cx, cy):
                spots.append((cx, cy))
        random.shuffle(spots)
        rects = [(cx - 450, cy - 420, 900, 700) for cx, cy in spots[:2]]
        if rects:
            self.vision.request("trip", rects, self._exclusions())

    def on_vision(self, tag, info, rect, runs):
        """Ergebnis einer Bildanalyse aus dem Hintergrund-Thread."""
        runs = [r for r in runs if not self.world.in_terminal((r[1] + r[2]) / 2, r[0])]
        pet = self.pet
        if tag == "near":
            if pet.pane is None:                    # inzwischen wieder im Terminal: verwerfen
                self.world.set_vision(runs)
                pet.on_vision(self.world)
        elif tag == "scan":
            if self.debug_on:
                self.debug_scan[info] = runs
        elif tag == "trip":
            runs = [r for r in runs if r[2] - r[1] >= pet.W * 1.2]
            if runs:
                self.world.set_vision(runs)         # Ziel muss beim Landen bekannt sein
                y, a, b = random.choice(runs)
                if pet.adventure_to(a, b, y):
                    log.info("Ausflug nach (%d, %d)", (a + b) // 2, y)

    def place(self):
        x, y, w, h = self.win.geometry_for(self.pet)
        if self.win.geometry() != QRect(x, y, w, h):
            self.win.setGeometry(x, y, w, h)
        self.win.update()

    def _update_visibility(self, now):
        pet = self.pet
        show = pet.placed and pet.state != "hidden"
        in_terminal = (self.world.ok and pet.pane is not None and pet.state not in ("held", "cling")
                       and pet.state not in AIR)
        if show and in_terminal:
            # im Terminal: nur zeigen, wenn das Terminal an dieser Stelle nicht verdeckt ist
            if now - self._vis_check > 0.25:
                self._vis_check = now
                top = osapi.top_window_at(int(pet.x), int(pet.y - pet.H / 2))
                self._visible_ok = top == self.world.snap.hwnd
            show = self._visible_ok
        if show != self.win.isVisible():
            self.win.setVisible(show)


def run():
    app = QApplication([])

    def _term(*_):
        log.info("Beenden-Signal vom System erhalten (Abmelden, launchctl, kill)")
        ctl = getattr(app, "_ctl", None)
        ctl.quit() if ctl is not None else app.quit()
    signal.signal(signal.SIGTERM, _term)
    osapi.hide_dock_icon()                       # Mac: kein Dock-Symbol, das Pet lebt in der Menüleiste
    if not osapi.accessibility_trusted():
        # Mac: ohne „Bedienungshilfen“ findet das Pet das Terminal in VS Code/Cursor nicht
        log.warning("Freigabe „Bedienungshilfen“ fehlt – Systemdialog wird geöffnet")
        osapi.accessibility_trusted(prompt=True)
    prof = profile.load()
    if prof is not None:
        app.setQuitOnLastWindowClosed(False)
        app._ctl = Controller(app, prof)
        return _after_exit(app, app.exec())
    # noch kein Pet: erst adoptieren (Fenster zu ohne Adoption -> zurück zum letzten Pet bzw. beenden)
    dlg = AdoptionDialog()

    def adopted(cid, pers, name, persona):
        app.setQuitOnLastWindowClosed(False)
        new = profile.adopt(cid, pers, name, persona or None)
        log.info("Adoptiert: %s (%s, %s)", name, cid, pers)
        app._ctl = Controller(app, new, fresh=True)

    dlg.adopted.connect(adopted)
    dlg.show()
    app._dlg = dlg
    rc = app.exec()
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    if getattr(app, "_ctl", None) is None and getattr(app, "_next_pet", None) is None:
        waiting = profile.parked()
        if waiting and profile.unpark(waiting[0][0]):
            log.info("Adoption abgebrochen – zurück zu %s", waiting[0][1].get("name"))
            _restart()
    return _after_exit(app, rc)


def _after_exit(app, rc):
    """Nach dem Beenden: ggf. Pet wechseln (Dateien tauschen) und neu starten."""
    # Ab hier läuft kein Pet mehr: ein Beenden-Signal (launchctl kickstart -k beim Neustart) darf nichts
    # mehr speichern – sonst landet das beiseitegelegte Pet wieder als aktives in profile.json.
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    nxt = getattr(app, "_next_pet", None)
    if nxt is None:
        return rc
    old = profile.park()
    if nxt and not profile.unpark(nxt):
        log.error("Pet %s nicht gefunden – bleibe bei %s", nxt, old)
        profile.unpark(old)
    _restart()
    return rc


def _restart_cmd():
    """Wie neu starten: (Befehl, Umgebung). Immer ein frischer Prozess – nach exec im selben Prozess
    zeigt macOS das Menüleisten-Symbol nicht mehr an. Läuft das Pet als LaunchAgent, startet launchd es
    neu (wartet, bis dieser Prozess weg ist), sonst startet es sich selbst und der neue wartet auf die Sperre."""
    if sys.platform == "darwin" and os.environ.get("XPC_SERVICE_NAME") == settings.AGENT_LABEL:
        return ["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{settings.AGENT_LABEL}"], None
    return ([sys.executable, os.path.join(settings.PROJECT, "run.pyw")],
            dict(os.environ, CLAUDE_PET_RESTART="1"))


def _restart():
    import subprocess
    args, env = _restart_cmd()
    log.info("Neustart: %s", " ".join(args))
    logging.shutdown()
    if sys.platform == "win32":
        subprocess.Popen(args, env=env, close_fds=True)
    else:                               # eigene Sitzung: überlebt das Ende dieses Prozesses (auch unter launchd)
        subprocess.Popen(args, env=env, close_fds=True, start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

