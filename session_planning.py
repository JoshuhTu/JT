"""Planning Center: read your service plans, to make setlists from them.

It only ever reads. There is no code here that could change something in
Planning Center. The key you paste goes in your Mac's Keychain, where the Mac
keeps passwords, and is sent to Planning Center and nobody else.

How it works: Planning Center has an API, which is a web address for programs
instead of people. You ask it something ("which plans does this service have?")
and it answers in JSON, a plain list of names and values. `ask` does the asking,
and the rest picks out what a setlist needs.
"""
import base64
import contextlib
import http.client
import json
import os
import re
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

HOST = os.environ.get("SESSION_PLANNING") or "https://api.planningcenteronline.com"      # the tests have their own
VERSION = "2026-12-01"           # how the answers looked that day, so a change there can't surprise the app
AGENT = "Setlist Import (desktop app, reads plans only)"
KEYCHAIN = "Stage Session, Planning Center"
AT_ONCE = 6                      # questions at the same time. They allow 100 in 20 seconds
MANY = 30                        # with more kinds of services than this, you pick one first
PATIENCE = 20                    # seconds to wait for an answer
KEY = re.compile(r"[A-Za-z0-9_\-]{8,300}")


class Trouble(Exception):
    """Something to show as it is. `key` when the key is what's wrong."""
    def __init__(self, text, key=False):
        super().__init__(text)
        self.key = key


# ------------------------------------------------------------ where the key is kept

class Keychain:
    """The Mac's own store for passwords."""
    def run(self, line):
        # The key goes in as typed text, so it never shows in the list of running programs.
        return subprocess.run(["/usr/bin/security", "-i"], input=line + "\n", capture_output=True, text=True, timeout=30)

    def __init__(self, name=KEYCHAIN):
        self.name = name

    def read(self):
        got = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", self.name, "-w"],
                             capture_output=True, text=True, timeout=30)
        return got.stdout.strip() if got.returncode == 0 else ""

    def write(self, value):
        self.run(f'add-generic-password -U -a planning-center -s "{self.name}" -w "{value}"')
        if self.read() != value:                     # `security -i` says it went well either way
            raise Trouble("Your Mac didn’t let me keep the key in its Keychain. Unlock the Keychain, then try again.")

    def drop(self):
        subprocess.run(["/usr/bin/security", "delete-generic-password", "-s", self.name], capture_output=True, timeout=30)


class KeyFile:
    """A file only you can read, for computers without a Keychain."""
    def __init__(self, path):
        self.path = Path(path)

    def read(self):
        try:
            return self.path.read_text().strip()
        except OSError:
            return ""

    def write(self, value):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.drop()
        with os.fdopen(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.write(value)

    def drop(self):
        with contextlib.suppress(OSError):
            self.path.unlink()


# ------------------------------------------------------------ asking

class Stay(urllib.request.HTTPRedirectHandler):
    """Never follow an answer to another address: the key would go along."""
    def redirect_request(self, *_):
        return None


def secure():
    """How to know it's really Planning Center that answers."""
    context = ssl.create_default_context()
    if not context.cert_store_stats()["x509_ca"]:
        for path in ("/etc/ssl/cert.pem", "/private/etc/ssl/cert.pem"):      # the Mac's own list
            if os.path.exists(path):
                context.load_verify_locations(path)
                break
    return context


class Planning:
    """`keys` is where the key is kept, and `notes` a file for what isn't secret: your church, and which song is which."""
    def __init__(self, keys, notes):
        self.keys, self.notes = keys, Path(notes)
        self.opener = None

    # ---- what it remembers

    def noted(self):
        try:
            got = json.loads(self.notes.read_text(encoding="utf-8"))
            return got if isinstance(got, dict) else {}
        except (OSError, ValueError):
            return {}

    def note(self, **change):
        got = {**self.noted(), **change}
        self.notes.parent.mkdir(parents=True, exist_ok=True)
        fresh = self.notes.with_suffix(".new")
        fresh.write_text(json.dumps(got, ensure_ascii=False), encoding="utf-8")
        os.replace(fresh, self.notes)

    def status(self):
        got = self.noted()
        return {"on": bool(got.get("on")), "church": got.get("church") or "", "kind": got.get("kind") or "",
                "songs": got.get("songs") or {}}

    def connect(self, name, secret):
        name, secret = str(name).strip(), str(secret).strip()
        if not KEY.fullmatch(name) or not KEY.fullmatch(secret):
            raise Trouble("Copy both codes from the Planning Center page, the Client ID and the Secret, and paste them here.")
        church = self.ask("", pair=f"{name}:{secret}")["data"].get("attributes", {}).get("name") or ""
        self.keys.write(f"{name}:{secret}")
        self.note(on=True, church=church)
        return self.status()

    def forget(self):
        self.keys.drop()
        self.note(on=False, church="")
        return self.status()

    def same_song(self, song, folder):
        """Remember which of your songs a Planning Center song is."""
        songs = dict(self.noted().get("songs") or {})
        songs[str(song)] = str(folder)
        self.note(songs=songs)

    # ---- the questions

    def ask(self, path, pair=None, **query):
        """One question. `path` comes after /services/v2, and the answer is what the JSON says."""
        pair = pair or self.keys.read()
        if not pair:
            raise Trouble("Connect Planning Center first.", key=True)
        url = f"{HOST}/services/v2{path}" + ("?" + urllib.parse.urlencode(query) if query else "")
        head = {"Authorization": "Basic " + base64.b64encode(pair.encode()).decode(), "User-Agent": AGENT,
                "X-PCO-API-Version": VERSION, "Accept": "application/json"}
        self.opener = self.opener or urllib.request.build_opener(Stay, urllib.request.HTTPSHandler(context=secure()))
        for turn in range(3):
            try:
                with self.opener.open(urllib.request.Request(url, headers=head), timeout=PATIENCE) as got:
                    return json.loads(got.read(20_000_000))
            except urllib.error.HTTPError as e:
                with e:
                    if e.code == 429 and turn < 2:   # too many questions: it says how long to wait
                        wait = e.headers.get("Retry-After") or ""
                        time.sleep(min(25, int(wait) if wait.isdigit() else 5))
                        continue
                if e.code == 401:
                    raise Trouble("Planning Center didn’t accept that key. Copy both codes again, or make a new token there.", key=True) from e
                if e.code == 403:
                    raise Trouble("Your Planning Center login can’t open that in Services. Ask your Planning Center administrator for access.") from e
                if e.code == 404:
                    raise Trouble("That plan isn’t in Planning Center any more. Press Refresh.") from e
                raise Trouble(f"Planning Center has a problem right now (it said {e.code}). Try again in a minute.") from e
            except (OSError, ValueError, http.client.HTTPException) as e:       # no internet, no answer in time, or not an answer
                if isinstance(getattr(e, "reason", None), ssl.SSLError):
                    raise Trouble("I couldn’t check that it’s really Planning Center that answered, so I didn’t send anything. "
                                  "This can happen on a network that asks you to sign in first.") from e
                raise Trouble("I couldn’t reach Planning Center. Check your internet connection, then try again.") from e
        raise Trouble("Planning Center is busy. Try again in a minute.")

    def every(self, path, **query):
        """All of a list that comes in pages of 100."""
        found, at = [], 0
        while at is not None and at < 2000:
            got = self.ask(path, per_page=100, offset=at, **query)
            found += got.get("data") or []
            at = ((got.get("meta") or {}).get("next") or {}).get("offset")
        return found

    def plans(self, kind=""):
        """Your services, and the plans that are coming up or just were, soonest first."""
        kinds = [{"id": str(x["id"]), "name": (x["attributes"].get("name") or "Service").strip()} for x in self.every("/service_types", order="sequence")
                 if not x["attributes"].get("archived_at") and not x["attributes"].get("deleted_at")]
        ids = [x["id"] for x in kinds]
        kind = kind if kind in ids else ""
        if kind != self.noted().get("kind", ""):
            self.note(kind=kind)
        look = [kind] if kind else ids if len(ids) <= MANY else []
        jobs = [(k, *how) for k in look for how in (("future", "sort_date", 25 if kind else 8), ("past", "-sort_date", 25 if kind else 4))]
        def one(job):
            k, when, order, most = job
            return [plan_row(k, x) for x in self.ask(f"/service_types/{k}/plans", filter=when, order=order, per_page=most).get("data") or []]
        with ThreadPoolExecutor(AT_ONCE) as pool:
            rows = {x["id"]: x for part in pool.map(one, jobs) for x in part}
        today = datetime.now().strftime("%Y-%m-%d")
        dated = sorted((x for x in rows.values() if x["day"]), key=lambda x: x["at"])
        return {"kinds": kinds, "kind": kind, "pick": len(ids) > MANY and not kind,
                "coming": [x for x in dated if x["day"] >= today], "earlier": [x for x in dated if x["day"] < today][::-1]}

    def songs(self, kind, plan):
        """The songs in a plan, in order, with the key, tempo and sections it has for each."""
        for x in (kind, plan):
            if not re.fullmatch(r"\d{1,20}", str(x)):
                raise Trouble("That plan isn’t in Planning Center any more. Press Refresh.")
        got = self.ask(f"/service_types/{kind}/plans/{plan}/items", include="song,arrangement,key", per_page=100)
        there = {(x["type"], x["id"]): x.get("attributes") or {} for x in got.get("included") or []}
        def linked(item, name):
            data = ((item.get("relationships") or {}).get(name) or {}).get("data") or {}
            return data.get("id") or "", there.get((data.get("type"), data.get("id")), {})
        items = sorted(got.get("data") or [], key=lambda x: x["attributes"].get("sequence") or 0)
        songs = []
        for x in items:
            own = x["attributes"]
            if own.get("item_type") != "song":
                continue
            (who, song), (_, how), (_, key) = linked(x, "song"), linked(x, "arrangement"), linked(x, "key")
            order = own.get("custom_arrangement_sequence") or how.get("sequence") or []
            songs.append({"id": who, "title": (song.get("title") or own.get("title") or "Song").strip(), "by": (song.get("author") or "").strip(),
                          "version": (how.get("name") or "").strip(), "key": key_in(key.get("starting_key")) or key_in(own.get("key_name")),
                          "bpm": how.get("bpm") if isinstance(how.get("bpm"), (int, float)) and 20 <= how["bpm"] <= 999 else None,
                          "time": how.get("meter") if re.fullmatch(r"\d{1,2}/\d{1,2}", how.get("meter") or "") else "",
                          "seconds": how.get("length") or 0, "sections": [str(s).strip()[:60] for s in order if str(s).strip()][:80]})
        return {"songs": songs, "items": len(items)}


def plan_row(kind, x):
    own = x["attributes"]
    at = own.get("sort_date") or ""
    try:                                             # it's in UTC, and the day is the one where you are
        day = datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d")
    except ValueError:
        day = ""
    return {"id": str(x["id"]), "kind": kind, "at": at, "day": day, "dates": own.get("dates") or "", "short": own.get("short_dates") or own.get("dates") or "",
            "title": (own.get("title") or "").strip(), "series": (own.get("series_title") or "").strip(),
            "items": own.get("items_count") or 0, "hidden": own.get("can_view_order") is False}


def key_in(text):
    """'Bbm' from what Planning Center calls a key, or nothing."""
    m = re.match(r"\s*([A-Ga-g])\s*([#b♯♭]?)\s*((?:[Mm]in|[Mm]aj)(?:or)?|m|M)?(?![A-Za-z])", str(text or ""))
    return m[1].upper() + {"♯": "#", "♭": "b"}.get(m[2], m[2]) + ("m" if m[3] and (m[3] == "m" or m[3].lower().startswith("min")) else "") if m else ""
