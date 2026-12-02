"""Dauerhafter Steckbrief des Pets: welche Figur, welcher Charakter, welcher Name, welche Entwicklung.

Ein Pet entsteht nur durch Adoption (siehe adoption.py). Es kann mehrere geben: eines ist aktiv, die
anderen warten mit ihrem Fortschritt in pets/<id>/ (Tray → „Pet wechseln“).
"""
import json
import os
import random
from datetime import datetime

from . import creatures
from .paths import data_dir

DIR = data_dir()
PATH = os.path.join(DIR, "profile.json")
ARCHIVE = os.path.join(DIR, "archiv")

# Lieblingscharakter je Figur: wird mit FAVORITE_CHANCE gewählt, sonst einer der anderen.
FAVORITES = {
    "katze": "neugierig",
    "schleim": "verspielt",
    "krake": "aengstlich",
    "bit": "faul",
    "spatz": "aengstlich",
    "pilz": "faul",
    "axolotl": "verspielt",
    "klammer": "verspielt",
    "tasse": "verspielt",
    "ente": "neugierig",
    "toast": "faul",
    "kaktus": "faul",
    "geist": "aengstlich",
    "saugi": "neugierig",
}
FAVORITE_CHANCE = 0.5


def roll_personality(cid, rnd=random):
    all_p = creatures.personalities()
    fav = FAVORITES.get(cid)
    if fav in all_p and rnd.random() < FAVORITE_CHANCE:
        return fav
    return rnd.choice([p for p in all_p if p != fav] or all_p)


def load():
    """Der Steckbrief des adoptierten Pets – oder None, wenn noch keines adoptiert wurde."""
    try:
        with open(PATH, encoding="utf-8") as f:
            prof = json.load(f)
    except (OSError, ValueError):
        return None
    return prof if prof.get("creature") in creatures.creature_ids() else None


def adopt(creature_id, personality, name, persona=None):
    """Neues Pet anlegen (einmalig, bei der Adoption)."""
    prof = {
        "creature": creature_id,
        "name": name.strip() or creatures.get(creature_id)["name"],
        "personality": personality,
        "stage": "baby",
        "accessories": [],
        "born": datetime.now().isoformat(timespec="seconds"),
        "id": new_id(),
        "adopted": True,
    }
    if persona:
        prof["persona"] = persona
    save(prof)
    return prof


def save(prof):
    os.makedirs(DIR, exist_ok=True)
    tmp = PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(prof, f, ensure_ascii=False, indent=2)
    os.replace(tmp, PATH)


# ------------------------------------------------------------------ mehrere Pets
# Aktiv ist immer genau ein Pet: profile.json + tagebuch.json im Datenordner. Die anderen warten mit
# ihren eigenen Dateien in pets/<id>/ und behalten ihren Fortschritt. Gewechselt wird nur, während das
# Pet nicht läuft (controller.run), damit nichts mehr in die verschobenen Dateien schreibt.
PETS = os.path.join(DIR, "pets")
PET_FILES = ("profile.json", "tagebuch.json")
SPECIES = {"saugi": "Saugroboter"}


def new_id():
    return datetime.now().strftime("%Y%m%d%H%M%S") + "-" + os.urandom(3).hex()


def species(cid):
    return SPECIES.get(cid, cid.capitalize())


def label(prof):
    return f"{prof.get('name', '?')} – {species(prof.get('creature', '?'))} ({prof.get('stage', 'baby')})"


def parked():
    """Wartende Pets als [(id, Steckbrief)], zuletzt beiseitegelegtes zuerst."""
    out = []
    try:
        names = os.listdir(PETS)
    except OSError:
        return out
    for pid in names:
        try:
            with open(os.path.join(PETS, pid, "profile.json"), encoding="utf-8") as f:
                prof = json.load(f)
        except (OSError, ValueError):
            continue
        if prof.get("creature") in creatures.creature_ids():
            out.append((pid, prof))
    out.sort(key=lambda p: p[1].get("parked_at", ""), reverse=True)
    return out


def park():
    """Aktives Pet beiseitelegen. Danach ist keines aktiv (Adoption oder unpark)."""
    prof = load()
    if prof is None:
        return None
    pid = prof.setdefault("id", new_id())
    if os.path.exists(os.path.join(PETS, pid, "profile.json")):
        pid = prof["id"] = new_id()             # Platz schon belegt: nie ein wartendes Pet überschreiben
    prof["parked_at"] = datetime.now().isoformat(timespec="seconds")
    save(prof)
    target = os.path.join(PETS, pid)
    os.makedirs(target, exist_ok=True)
    for name in PET_FILES:
        src = os.path.join(DIR, name)
        if os.path.exists(src):
            os.replace(src, os.path.join(target, name))
    return pid


def unpark(pid):
    """Wartendes Pet aktivieren. Vorher muss das aktive beiseitegelegt sein."""
    src = os.path.join(PETS, pid)
    if load() is not None or not os.path.exists(os.path.join(src, "profile.json")):
        return False
    for name in PET_FILES:
        p = os.path.join(src, name)
        if os.path.exists(p):
            os.replace(p, os.path.join(DIR, name))
    try:
        os.rmdir(src)
    except OSError:
        pass
    return True


def archive(reason="verabschiedet"):
    """Das aktuelle Pet ins Archiv legen (nicht löschen). Danach ist eine neue Adoption möglich."""
    prof = load()
    if prof is None:
        return None
    os.makedirs(ARCHIVE, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = os.path.join(ARCHIVE, f"{stamp}-{prof.get('name', 'pet')}.json")
    prof["archived"] = {"at": datetime.now().isoformat(timespec="seconds"), "reason": reason}
    with open(target, "w", encoding="utf-8") as f:
        json.dump(prof, f, ensure_ascii=False, indent=2)
    os.remove(PATH)
    return target
