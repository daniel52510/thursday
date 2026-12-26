"""His saved recipes (2026-12-25): "cook that chili again".

A recipe saves itself once he starts its first step in cook mode (cook.py), and counts as cooked when he gets to the
last one; "save that recipe" does it without cooking. The whole recipe is kept here (brain/cookbook.json, the dish's
photo beside it), so cooking it again searches nothing and works when its site is gone. The amounts are kept as the site
wrote them, with how many he made last time.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import logging
import os
import re
import threading
import time

import recipes

logger = logging.getLogger("thursday.voice.cookbook")

_BRAIN = os.getenv("THURSDAY_BRAIN_DIR", "./brain")
PATH = os.path.join(_BRAIN, "cookbook.json")
PHOTOS = os.path.join(_BRAIN, "cookbook")
MAX_SAVED = 200
PHOTO_KEEP_BYTES = 2_000_000  # a bigger photo is read from the site each time instead of kept
_KEPT = ("title", "url", "source", "servings", "total_minutes", "ingredients", "photo", "steps", "cut_short")
_lock = threading.RLock()


def _load() -> list[dict]:
    try:
        with open(PATH) as f:
            saved = json.load(f)
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        # Never write over a file that couldn't be read: it's put aside first.
        logger.error("cookbook unreadable (%s): kept as %s.bad", exc, PATH)
        try:
            os.replace(PATH, PATH + ".bad")
        except OSError:
            pass
        return []
    return [e for e in saved if isinstance(e, dict) and e.get("id") and e.get("title") and e.get("steps")] if isinstance(saved, list) else []


def _write(entries: list[dict]) -> None:
    tmp = PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(entries, f)
    os.replace(tmp, PATH)


def _id(r: dict) -> str:
    """The same page, or his own dish of the same name, is the same recipe. One she wrote never replaces his."""
    return hashlib.sha256((r.get("url") or ("thursday:" if r.get("source") == recipes.OWN else "own:") + " ".join(r["title"].lower().split())).encode()).hexdigest()[:12]


def _used(e: dict) -> float:
    return max(e.get("cooked_at") or 0, e.get("saved_at") or 0)


def entries() -> list[dict]:
    """All of them, the one he used last first."""
    with _lock:
        return sorted(_load(), key=_used, reverse=True)


def get(rid: str) -> dict | None:
    return next((e for e in entries() if e["id"] == rid), None)


def by_url(url: str) -> dict | None:
    url = url.strip().rstrip(".,;:!?")
    return next((e for e in entries() if url and e.get("url") == url), None)


def save(r: dict, making: int = 0, picture: bytes = b"") -> dict | None:
    """Keep a recipe (again: how often he cooked it stays). None if it couldn't be written."""
    with _lock:
        rid, all_ = _id(r), _load()
        old = next((e for e in all_ if e["id"] == rid), {})
        entry = {**{k: r.get(k) for k in _KEPT}, "id": rid, "saved_at": old.get("saved_at") or time.time(),
                 "cooked": old.get("cooked", 0), "cooked_at": old.get("cooked_at", 0), "making": making or old.get("making", 0)}
        rest = sorted((e for e in all_ if e["id"] != rid), key=_used, reverse=True)
        for gone in rest[MAX_SAVED - 1:]:
            _drop_photo(gone["id"])
        try:
            _write([entry, *rest[:MAX_SAVED - 1]])
        except OSError as exc:
            logger.warning("recipe not saved: %s", exc)
            return None
        if picture:
            _keep_photo(rid, picture)
        return entry


def update(rid: str, cooked: bool = False, making: int = 0) -> None:
    """He got to the end of it, or changed how many it's for. Nothing happens for one he removed meanwhile."""
    with _lock:
        all_ = _load()
        e = next((e for e in all_ if e["id"] == rid), None)
        if not e:
            return
        if cooked:
            e["cooked"], e["cooked_at"] = e.get("cooked", 0) + 1, time.time()
        e["making"] = making or e.get("making", 0)
        try:
            _write(all_)
        except OSError as exc:
            logger.warning("recipe not updated: %s", exc)


def remove(rid: str) -> bool:
    with _lock:
        all_ = _load()
        left = [e for e in all_ if e["id"] != rid]
        if len(left) == len(all_):
            return False
        _write(left)
        _drop_photo(rid)
        return True


# ---- which one he means ----
_SAID = set("""a an the that this those my our your his i we he you it its of for with from in on to and or me us let lets s
again last same old usual one ones recipe recipes dish cook cooked cooking make made making had did do was time before
saved save favorite favourite some please other good great best nice""".split())


def _words(text: str) -> set[str]:
    return {recipes._stem(w) for w in re.findall(r"[a-z]+", text.lower()) if len(w) > 1}


def _has(word: str, among: set[str]) -> bool:
    """Spelled a little differently ("chilli", "bolognaise") is still the same dish."""
    return word in among or len(word) > 4 and bool(difflib.get_close_matches(word, [w for w in among if len(w) > 4], 1, .84))


def find(said: str, loose: bool = False) -> list[dict]:
    """The saved recipes he could mean, the last used first: every word he used is in the title or the site's name.
    `loose` (he said it's one of his): or in the ingredients ("the one with chickpeas"), and no dish at all is any of them."""
    wanted = {recipes._stem(w) for w in re.findall(r"[a-z]+", said.lower()) if len(w) > 1 and w not in _SAID}
    all_ = entries()
    if not wanted:
        return all_ if loose else []
    named = [(e, _words(e["title"])) for e in all_]
    sites = {e["id"]: re.sub(r"[^a-z]", "", (e.get("source") or "").rsplit(".", 1)[0]) for e in all_}
    got = [e for e, words in named if any(_has(w, words) for w in wanted)
           and all(_has(w, words) or len(w) > 2 and w in sites[e["id"]] for w in wanted)]
    if got or not loose:
        return got
    return [e for e, words in named if all(_has(w, words | _words(" ".join(e.get("ingredients") or [])))
                                           or len(w) > 2 and w in sites[e["id"]] for w in wanted)]


# ---- photos ----
def _photo_path(rid: str) -> str:
    return os.path.join(PHOTOS, rid + ".img")


def _keep_photo(rid: str, raw: bytes) -> None:
    if len(raw) > PHOTO_KEEP_BYTES:
        return
    try:
        os.makedirs(PHOTOS, exist_ok=True)
        tmp = _photo_path(rid) + ".tmp"
        with open(tmp, "wb") as f:
            f.write(raw)
        os.replace(tmp, _photo_path(rid))
    except OSError as exc:
        logger.warning("recipe photo not kept: %s", exc)


def _drop_photo(rid: str) -> None:
    try:
        os.remove(_photo_path(rid))
    except OSError:
        pass


def photo(rid: str) -> tuple[bytes, str] | None:
    """The kept photo and its type; read from the site (and kept) the first time."""
    from attachments import _image_kind
    e = get(rid)  # only an id that's in the list ever becomes a file name
    if not e or not e.get("photo"):
        return None
    try:
        with open(_photo_path(rid), "rb") as f:
            raw = f.read()
        if kind := _image_kind(raw):
            return raw, kind[1]
    except OSError:
        pass
    got = recipes.fetch_photo(e["photo"])
    if got:
        _keep_photo(rid, got[0])
    return got


def listing() -> list[dict]:
    """For the page."""
    return [{"id": e["id"], "title": e["title"], "source": e.get("source") or "", "url": e.get("url") or "",
             "total_minutes": e.get("total_minutes") or 0, "cooked": e.get("cooked", 0), "cooked_at": e.get("cooked_at") or 0,
             "saved_at": e.get("saved_at") or 0, "photo": f"/api/cookbook/{e['id']}/photo" if e.get("photo") else ""} for e in entries()]
