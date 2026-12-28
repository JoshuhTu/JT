"""Keep a setlist and the Ableton set built from it in step. Used by session_app.py.

Each built set has a record of exactly what the app put in it, in the project's
'Session Builder' folder. Comparing the set with that record shows what was
changed in Live. A sync then replaces only what the app has to change, and moves
everything else along with its song.
"""
import copy
import dataclasses
import difflib
import hashlib
import json
import math
import os
import re
import tempfile
from collections import Counter
from pathlib import Path

import session_builder as sb

EPS = 1e-3                       # beats that count as the same place
FOREVER = float("inf")
KEYS = ["C", "Db", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
MADE = ("Click", "Cues", "Tempo", sb.TIMECODE, sb.MY_CUES)
HOLD = "hold"
FLOW = -1                        # the section number of the click that loops after a song


# ------------------------------------------------------------ setlist text

def parse(text):
    """[(song folder, {setting: value})]"""
    out = []
    for _, line in sb.clean_lines(None, text):
        name, *changes = [part.strip() for part in line.split("|")]
        pairs = [change.partition(":") for change in changes]
        out.append((name, {k.strip().lower(): v.strip() for k, _, v in pairs}))
    return out


def same(a, b):
    """Whether two setlists say the same thing."""
    tidy = lambda text: [(name, {k: re.sub(r"\s+", " ", v).lower() for k, v in c.items()}) for name, c in parse(text)]
    return tidy(a) == tidy(b)


def line(name, changes):
    return " | ".join([name] + [f"{k}: {v}" for k, v in changes.items()])


def apart(changes):
    """What a song sounds like, whatever comes after it."""
    return {k: re.sub(r"\s+", " ", v).lower() for k, v in changes.items() if k != "after"}


def ours(clip):
    """Whether the app made this clip up, and it isn't one of the song's stems."""
    return clip.label in MADE or bool(clip.loop)


def stamp(folder):
    """Changes when the song's own text or stems do."""
    text = (folder / "song.txt").read_text(encoding="utf-8-sig")
    stems = sb.from_session().look(folder)[2] if sb.audio_view(folder / "song.txt") == "session" else \
        [(label, path.name, path.stat().st_size) for label, path in sb.find_stems(folder)]
    turn = [sb.sounds["turn"]] if sb.sounds["turn"] else []    # another click or voice, picked in Settings
    return hashlib.sha256(json.dumps([text, stems, *turn]).encode()).hexdigest()[:16]


def lent_to(song):
    """{its name: what matters of it} for the other songs that a song has sections from."""
    used = {song.known[t.i].song.lower(): song.known[t.i].song for t in song.order}
    return {name: {"name": used[name], "stamp": stamp(guest.folder), "routes": {k: list(v) for k, v in guest.routes.items()}}
            for name, guest in song.guests.items() if name in used}


# ------------------------------------------------------------ the record

def record_path(als):
    return als.parent / "Session Builder" / f"{als.stem}.json"


def load(als):
    """What the app last put in this set, or None. A copy saved beside it in Live has the same record."""
    path = record_path(als)
    if not path.is_file():
        others = sorted(path.parent.glob("*.json"))
        if len(others) != 1:
            return None
        path = others[0]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if data.get("version") != 1:
        return None
    for song in data["songs"]:
        song["clips"] = [sb.Clip(**c) for c in song["clips"]]
        if "counts" not in song and song["count"] and any(c.label == "Cues" and not c.stem for c in song["clips"]):
            song["stamp"] = ""                       # built before the cues counted in, so it isn't up to date
    return data


def store(als, data):
    fields = [f for f in sb.Clip.__dataclass_fields__ if f not in ("track", "audio", "like")]
    songs = [{**s, "clips": [{f: getattr(c, f) for f in fields} for c in s["clips"]]} for s in data["songs"]]
    path = record_path(als)
    path.parent.mkdir(exist_ok=True)
    spare = path.with_name(f".{path.name}.part")
    spare.write_text(json.dumps({**data, "songs": songs}), encoding="utf-8")
    os.replace(spare, path)


def digest(als):
    return hashlib.sha256(als.read_bytes()).hexdigest()


def describe(name, changes, song, laid):
    """The record of one song. `laid` is what add_song did with it; places count from the song's start."""
    begin, plays = laid["begin"], sb.plays_of(song)
    source, recorded = 0.0, []
    for s in song.sections:
        recorded.append([s.name, source, s.beats])
        source += s.beats
    for s in song.empty:                             # nobody recorded these here, but another song may have them
        recorded.append([s.name, None, s.beats, "" if s.sig == song.sections[0].sig else f" {s.sig[0]}/{s.sig[1]}", sb.bar_beats(s.sig)])
        if s.song:
            guest = song.guests[s.song.lower()]
            recorded[-1].append({"called": s.called, "song": s.song.lower(), "lead": sb.lead_in(guest, guest.original_bpm / guest.bpm)[1],
                                 "source": sb.begins_of(guest)[sb.find_section(s.spot, guest.sections, guest.title)]})
    ends = [(t, n) for t, n in laid["locators"] if is_flow(n) or is_end(n)]
    flow = ends if len(ends) == 2 else None
    count = song.count_in * sb.bar_beats(plays[0].section.sig)
    at, sections = count, []

    def swaps(s, t):                                 # [[the stem, the section it plays, where that starts in its recording]]
        whose = song.guests[s.song.lower()] if s.song else song
        lead, begins = sb.lead_in(whose, whose.original_bpm / whose.bpm)[1], sb.begins_of(whose)
        return [[name, sb.label_of(i, whose.sections), begins[i] + lead] for name, i in t.swaps]

    for p in plays:
        s, t = p.section, p.turn
        sections.append({"name": s.name, "at": at, "beats": s.beats, "i": t.i, "in": t.fade_in, "out": t.fade_out,
                         "sig": list(s.sig), "bars": t.bars, "fill": t.fill, "again": t.again, "without": [list(x) for x in t.out], "levels": [list(x) for x in t.levels],
                         "swaps": swaps(s, t)})
        at += s.beats
    song_end = at
    if flow:                                         # the looping click counts as its last section
        sections.append({"name": flow[0][1][2:], "at": at, "beats": flow[1][0] - flow[0][0], "i": FLOW, "in": None,
                         "out": None, "sig": list(plays[-1].section.sig)})
        at += sections[-1]["beats"]
    clips = [sb.Clip(**{**vars(c), "at": c.at - begin, "markers": [list(m) for m in c.markers], "track": None, "audio": None, "like": None}) for c in laid["clips"]]
    return {"name": name, "changes": changes, "title": song.title, "bpm": song.bpm, "tempo": sb.rearrange(song)[0].tempos[0][1],
            "key": song.recorded_key, "transpose": song.transpose, "left out": song.left_out, "routes": {k: list(v) for k, v in song.routes.items()}, "stamp": stamp(song.folder), "file": (song.folder / "song.txt").read_text(encoding="utf-8-sig"),
            "count": count, "sections": sections, "end": at, "song end": song_end, "loop": song.loop, "recorded": recorded,
            "lead": sb.lead_in(song, song.original_bpm / song.bpm)[1],
            "next": laid["next"] - begin, "overlap": laid["overlap"], "joined": laid["joined"],
            "counts": song.counts, "timecode": song.timecode, "starts": laid["starts"], "more": [list(m) for m in song.more], "lent": lent_to(song),
            "locators": [[t - begin, n] for t, n in laid["locators"]], "clips": clips,
            "section clips": [[n, t - begin, beats, list(sig)] for n, t, beats, sig in laid["section clips"]],
            "frozen": ""}


def remember(als, name, text, songs, log, kind=""):
    """Write the record of a set that sb.build() just made. Its `kind` is 'song' for a song by itself."""
    data = {"version": 1, "setlist": name, "text": text, "seen": text, "before": "", "digest": digest(als),
            "folders": log["folders"], "sources": log["sources"], "timecode output": log.get("timecode output", ""),
            "layout": log.get("layout", ""), "busses": log.get("busses", ""), "template": log.get("template", ""), **({"kind": kind} if kind else {}), "songs": [describe(*entry, song, laid) for entry, song, laid in zip([(text, {})] if kind == "song" else parse(text), songs, log["songs"])]}
    store(als, data)


# ------------------------------------------------------------ reading a set back

def value(el, path, default=""):
    found = el.find(path)
    return default if found is None else found.get("Value", default)


def is_flow(name):
    return re.match(r"\s*>.*\+LOOP(FULL)?(:\d+)?\s*$", name, re.I) is not None


def is_end(name):
    return re.match(r"\s*(STOP|SONG END)\b", name, re.I) is not None


def slope(markers, beat):
    """The tempo a warped clip gives at this beat of its file."""
    (s0, b0), (s1, b1) = next((p for p in zip(markers, markers[1:]) if beat < p[1][1] - EPS), tuple(markers[-2:]))
    return (b1 - b0) / (s1 - s0) * 60


class Piece:
    """A clip in the set as it is now."""

    def __init__(self, track, box, el, lane=False):
        self.track, self.box, self.el, self.lane = track, box, el, lane
        self.at = float(value(el, "CurrentStart", el.get("Time", "0")))
        self.until = float(value(el, "CurrentEnd", "0"))
        self.name = value(el, "Name")
        self.rel = value(el, "SampleRef/FileRef/RelativePath")
        self.start = float(value(el, "Loop/LoopStart", "0")) + float(value(el, "Loop/StartRelative", "0"))
        self.looped = value(el, "Loop/LoopOn") == "true"
        self.pitch = int(float(value(el, "PitchCoarse", "0")))
        self.leader = value(el, "IsSongTempoLeader") == "true"
        self.fades = [0.0 if value(el, f"Fades/IsDefaultFade{side}") == "true"
                      else float(value(el, f"Fades/Fade{side}Length", "0")) for side in ("In", "Out")]

    @property
    def markers(self):
        return sorted((float(m.get("SecTime")), float(m.get("BeatTime"))) for m in self.el.iterfind("WarpMarkers/WarpMarker"))

    def tweaked(self, clip):
        """Changed in Live in a way that has nothing to do with where it is. `clip` is how the app made it."""
        el, was = self.el, clip.loop if clip.turns else {"volume": clip.gain, "fine": 0, "view": "", "drawn": False}
        number = lambda path, usual: float(value(el, path, usual))
        return (abs(number("SampleVolume", "1") - was["volume"]) > 1e-4 or abs(number("PitchFine", "0") - was["fine"]) > 1e-4
                or (value(el, "Disabled") == "true") != (was["view"] == "session") or value(el, "IsWarped", "true") != "true"
                or self.looped != clip.turns or value(el, "WarpMode", str(clip.warp)) != str(clip.warp)
                or clip.turns and abs(number("Loop/LoopStart", "0") - was["from"]) + abs(number("Loop/LoopEnd", "0") - was["to"]) > EPS
                or (el.find("Envelopes/Envelopes/*") is not None) != was["drawn"])

    def place(self, at, until):
        """Move the clip, or show less or more of it."""
        el = self.el
        el.set("Time", f"{at:.10g}")
        sb.val(el, "CurrentStart", float(at))
        sb.val(el, "CurrentEnd", float(until))

    def crop(self, at, until, moved):
        """Play from `at` to `until`, where the whole clip would start at its own place plus `moved`."""
        el, first = self.el, at - moved - self.at
        length, before = until - at, self.until - self.at
        self.place(at, until)
        if abs(first) < 1e-9 and abs(length - before) < 1e-9:
            return
        if self.looped:
            around = {"from": float(value(el, "Loop/LoopStart", "0")), "to": float(value(el, "Loop/LoopEnd", "0"))}
            sb.val(el, "Loop/StartRelative", sb.round_to(self.start + first, around) - around["from"])
            return
        scale = 1.0
        if value(el, "IsWarped", "true") != "true" and before > 0:   # counted in seconds
            scale = (float(value(el, "Loop/LoopEnd")) - self.start) / before
        start = self.start + first * scale
        for path, new in (("LoopStart", start), ("StartRelative", 0.0), ("LoopEnd", start + length * scale),
                          ("OutMarker", start + length * scale), ("HiddenLoopStart", start),
                          ("HiddenLoopEnd", start + length * scale)):
            sb.val(el, f"Loop/{path}", new)


def pieces_in(live):
    main = ("DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events",
            "DeviceChain/MainSequencer/ClipTimeable/ArrangerAutomation/Events")
    for track in live.tracks:
        for path in main:
            for box in track.findall(path):
                for el in box:
                    yield Piece(track, box, el)
        for box in track.findall("TakeLanes/TakeLanes/TakeLane/ClipAutomation/Events"):
            for el in box:
                yield Piece(track, box, el, lane=True)


class Now:
    """A song where it is in the Ableton set now. A guest is one that only exists there."""

    def __init__(self, base, begin, mark):
        self.base, self.begin, self.mark = base, begin, mark
        self.stop, self.frozen, self.pieces = FOREVER, "", []
        self.name = base["name"] if base else mark[1]
        self.changes = dict(base["changes"]) if base else {}
        self.sections, self.count, self.end = [], 0.0, 0.0
        self.old_cues = []                           # spoken cues for the section that was there before

    @property
    def guest(self):
        return self.base is None

    @property
    def flows(self):
        """One of the template's looping clicks, not a song."""
        return self.guest and sb.is_bpm_flow(self.name)

    def ends_with(self, piece):
        """Whether it's a clip of this song that comes in once the next song counts in over its end."""
        return not self.guest and any((c.name, c.rel) == (piece.name, piece.rel) and abs(self.begin + c.at - piece.at) < EPS
                                      and c.at >= self.base["next"] - EPS for c in self.base["clips"])

    def still_empty(self, piece):
        """Whether it's the empty clip the app put on your own MIDI track, with nothing on it yet."""
        return not self.guest and piece.el.tag == "MidiClip" and piece.el.find(".//MidiNoteEvent") is None \
            and any(len(m) > 3 and piece.name.endswith(f" - {m[0]}") for m in self.base.get("more", []))

    @property
    def edited(self):
        return apart(self.changes) != apart(self.base["changes"])


class Ableton:
    """A built set as it is on disk, compared with its record."""

    def __init__(self, als, data, template):
        self.als, self.data = als, data
        self.live = sb.LiveSet(als, template)
        if data.get("layout"):
            import session_folders
            self.live.folders = session_folders.Folders(self.live, self.live.lender)
        self.pieces = list(pieces_in(self.live))
        self.marks = sorted(((float(value(el, "Time", "0")), value(el, "Name"), el)
                             for el in self.live.live.iterfind("Locators/Locators/Locator")), key=lambda m: m[0])
        self.songs = self.find_songs()
        for now, after in zip(self.songs, self.songs[1:] + [None]):
            now.stop = after.begin if after else FOREVER
        for piece in self.pieces:
            home = [now for now in self.songs if now.begin <= piece.at + EPS]
            if home:
                home[-2 if len(home) > 1 and home[-2].ends_with(piece) else -1].pieces.append(piece)
        for now, after in zip(self.songs, self.songs[1:] + [None]):
            if now.guest:
                self.look_at_guest(now)
            else:
                self.look_at(now, after)

    def marks_in(self, now):
        return [(t - now.begin, n, el) for t, n, el in self.marks if now.begin - EPS <= t < now.stop - EPS]

    def find_songs(self):
        left, found = list(self.data["songs"]), []
        strangers = [m for m in self.marks if not m[1].lstrip().startswith(">") and not is_end(m[1])]
        title = lambda name: re.sub(r"\s*\{[^{}]*\}\s*$", "", name).strip()
        spots = {}
        for p in self.pieces:
            spots.setdefault((p.name, p.rel), []).append(p)

        def likeness(mark, b):
            """How much of the song is where it would be if it started at this marker."""
            t, name, _ = mark
            marks = {(round(x - t, 2), n) for x, n, _ in self.marks}
            here = sum((round(x, 2), n) in marks for x, n in b["locators"])
            return here + sum(any(abs(p.at - t - c.at) < EPS and abs(p.until - t - c.until) < EPS and p.pitch == c.pitch
                                  for p in spots.get((c.name, c.rel), [])) for c in b["clips"])
        pairs = [(-likeness(m, b), x, y, m, b) for x, m in enumerate(strangers) for y, b in enumerate(left)
                 if title(m[1]) == b["title"]]
        for _, _, _, mark, b in sorted(pairs, key=lambda x: x[:3]):
            if any(b is x for x in left) and any(mark is x for x in strangers):
                found.append(Now(b, mark[0], mark))
                left = [x for x in left if x is not b]
                strangers = [x for x in strangers if x is not mark]
        for b in left:                               # renamed, or its marker was deleted: find it by its clips
            begins = Counter(round(p.at - c.at, 3) for c in b["clips"] for p in spots.get((c.name, c.rel), [])
                             if abs(p.start - c.start) < EPS)
            for begin, votes in begins.most_common():
                if votes * 2 >= len(b["clips"]) and all(abs(now.begin - begin) > EPS for now in found):
                    mark = next((m for m in strangers if abs(m[0] - begin) < EPS), None)
                    strangers = [m for m in strangers if m is not mark]
                    found.append(Now(b, begin, mark))
                    break
        for t, name, el in strangers:                # inside a song it's only a marker
            before = [now for now in found if now.begin <= t + EPS]
            host = max(before, key=lambda now: now.begin, default=None)
            if host is None or host.guest or t >= host.begin + host.base["end"] - EPS or any(
                    is_end(n) and host.begin < x <= t + EPS for x, n, _ in self.marks):
                found.append(Now(None, t, (t, name, el)))
        return sorted(found, key=lambda now: now.begin)

    def look_at_guest(self, now):
        marks = self.marks_in(now)
        now.name = re.sub(r"\s*\{[^{}]*\}\s*$", "", now.mark[1]).strip()
        spots = [(t, n.lstrip("> ").strip()) for t, n, _ in marks if n.lstrip().startswith(">")]
        last = next((t for t, n, _ in marks if is_end(n)), None)
        reach = max([p.until - now.begin for p in now.pieces if not p.lane] + [t for t, _ in spots] + [4.0])
        now.end = last if last is not None else min(reach, now.stop - now.begin)
        for (t, n), until in zip(spots, [t for t, _ in spots[1:]] + [now.end]):
            now.sections.append({"name": n, "at": t, "beats": max(0.0, until - t)})
        now.count = spots[0][0] if spots else 0.0

    def look_at(self, now, after):
        b, marks = now.base, self.marks_in(now)
        spots = [(t, n.lstrip("> ").strip()) for t, n, _ in marks if n.lstrip().startswith(">")]
        ends = [(t, n) for t, n, _ in marks if is_end(n)]
        length = now.stop - now.begin
        was = [t for t, n in b["locators"] if n.startswith(">")]
        named = [n.lstrip("> ").strip() for _, n in b["locators"] if n.startswith(">")]
        was_end = next(((t, n) for t, n in b["locators"] if is_end(n)), None)
        now.sections, now.count, now.end, now.frozen = [dict(s) for s in b["sections"]], b["count"], b["end"], b["frozen"]

        # What comes after it.
        ending = lambda n: "stop" if n.strip().upper().startswith("STOP") else "continue"
        if ends and (not was_end or ending(ends[0][1]) != ending(was_end[1])):
            now.changes["after"] = ending(ends[0][1])
        elif not ends and was_end and after:
            now.changes["after"] = "continue"
        crossing = not ends and not was_end and after is not None
        if crossing and (after.guest or length >= b["end"] - EPS):
            now.changes["after"], crossing = "continue", False

        same_spots = len(spots) == len(was) and all(abs(t - w) < EPS for (t, _), w in zip(spots, was))
        if [n for _, n in spots] != named and sorted(n for _, n in spots) == sorted(named):
            same_spots = False                       # sections of the same length changed places
        if same_spots and not now.frozen:            # and so did ones that have the same name too
            heard = self.recording_at(now)
            same_spots = all(s["i"] in votes for s in b["sections"] if s["i"] != FLOW for votes in [heard(s["at"])] if votes)
        same_end = not ends or not was_end or abs(ends[0][0] - was_end[0]) < EPS
        if crossing and same_spots and abs(length - b["next"]) > EPS:
            same_end = False
        if not (same_spots and same_end) or (ends and not was_end and abs(ends[0][0] - b["end"]) > EPS):
            if now.frozen:
                now.sections = self.as_marked(now, spots, ends)
            else:
                self.rearranged(now, spots, ends, crossing)
        elif not now.frozen:
            for s, (t, n) in zip([s for s in now.sections if any(abs(s["at"] - w) < EPS for w in was)], spots):
                s["name"] = n
        now.old_cues = self.cues_left_behind(now)
        self.sound(now)

    @staticmethod
    def cues_left_behind(now):
        """A cue is a bar ahead of its section, so it stays where it was when you move the section in Live.

        Returns [(where its bar starts, where that ends)], each with an old cue in it.
        """
        b = now.base
        if now.frozen or now.changes.get("arrangement") == b["changes"].get("arrangement"):
            return []
        says = {c.rel: c.name for c in b["clips"] if c.label == "Cues" and not c.stem}
        sigs = {x["i"]: x["sig"] for x in b["sections"]}
        found = []
        for before, s in zip([None] + now.sections, now.sections):
            sig = sigs.get((before or s).get("i"), b["sections"][0]["sig"])
            at = now.begin + s["at"] - sb.bar_beats(sig)
            if any(not p.lane and abs(p.at - at) < EPS and says.get(p.rel, s["name"]) != s["name"] for p in now.pieces):
                found.append((at, at + sb.bar_beats(sig)))
        return found

    def as_marked(self, now, spots, ends):
        """Sections straight from the markers."""
        spots = spots or [(0.0, now.name)]
        reach = ends[0][0] if ends else min(now.stop - now.begin, max(now.base["end"], spots[-1][0] + 4))
        now.end, now.count = reach, spots[0][0]
        return [{"name": n, "at": t, "beats": max(0.0, until - t)}
                for (t, n), until in zip(spots, [t for t, _ in spots[1:]] + [reach])]

    @staticmethod
    def recording_at(now):
        """A function that says which of its sections begin at a beat, going by the stems that play there: a Counter."""
        b, recorded = now.base, now.base["recorded"]
        whose = {c.rel: c.lent.lower() for c in b["clips"] if not ours(c)}      # which song each file is from
        lent = {k: x[5] for k, x in enumerate(recorded) if len(x) > 5}
        begins = [(i, lent[i]["song"], lent[i]["source"] + lent[i]["lead"]) if i in lent else (i, "", source + b["lead"])
                  for i, (_, source, *_) in enumerate(recorded) if source is not None or i in lent]
        called = {c.rel: {x.lower() for x in (c.stem, c.label, Path(c.rel).name, Path(c.rel).stem) if x} for c in b["clips"] if not ours(c)}
        stems = [(p, p.at - now.begin, p.until - now.begin, whose[p.rel]) for p in now.pieces if p.rel in whose and not p.lane]
        # A stem that plays another section's part in it says as much about where that is.
        swaps = {(s["i"], lent[s["i"]]["song"] if s["i"] in lent else "", name.lower(), begin) for s in b["sections"] for name, _, begin in s.get("swaps", [])}

        def heard(t):
            votes = Counter()
            for p, at, until, song in stems:
                if at <= t + EPS < until:
                    begin = p.start + t - at
                    votes.update({i for i, theirs, x in begins if song == theirs and abs(begin - x) < 0.02}
                                 | {i for i, theirs, name, x in swaps if song == theirs and name in called[p.rel] and abs(begin - x) < 0.02})
            return votes
        return heard

    def rearranged(self, now, spots, ends, crossing):
        """Sections were moved, repeated or removed in Live: say so as an Arrangement, or leave the song alone."""
        b, recorded = now.base, now.base["recorded"]
        spots, ends = self.looping(now, spots, ends)
        heard = self.recording_at(now)
        if b["count"] == 0 and (not spots or spots[0][0] > EPS):
            spots = [(0.0, b["sections"][0]["name"])] + spots
        base_sections = [s for s in b["sections"] if s["i"] != FLOW]
        order, longs, trouble = [], [], not spots
        for k, (t, name) in enumerate(spots):
            until = spots[k + 1][0] if k + 1 < len(spots) else ends[0][0] if ends else None
            votes = heard(t)
            names = [i for i, (n, *_) in enumerate(recorded) if n.lower() == name.lower()]
            follows = order[-1] + 1 if order else 0
            i = max(votes, key=lambda x: (votes[x], x in names)) if votes else follows if follows in names else names[0] if names else None
            known = [] if i is None else [s["beats"] for s in base_sections[k:k + 1] + base_sections if s["i"] == i] + [recorded[i][2]]
            long = next((x for x in known if until is None or abs(until - t - x) < EPS), None)
            if long is None:
                trouble = True
                break
            order.append(i)
            longs.append(long)
        if not trouble and crossing:                 # its last sections play under the next song
            hidden = [s for s in base_sections if s["at"] >= b["end"] - b["overlap"] - EPS]
            order, longs = order + [s["i"] for s in hidden], longs + [s["beats"] for s in hidden]
            length = now.stop - now.begin
            trouble = abs(spots[0][0] + sum(longs) - b["overlap"] - length) > EPS
        bar = sb.bar_beats(b["sections"][0]["sig"])
        count = spots[0][0] / bar if spots else 0
        if trouble or abs(count - round(count)) > EPS or not 0 <= count <= 16:
            now.sections = self.as_marked(now, spots, ends)
            now.frozen = "its sections were changed in Ableton in a way I can't write down"
            return
        old, new = [(s["i"], round(s["beats"], 3)) for s in base_sections], [(i, round(x, 3)) for i, x in zip(order, longs)]
        was = {}                                     # keep the fades you chose, where the section is still there
        for x, y, n in difflib.SequenceMatcher(None, old, new, autojunk=False).get_matching_blocks():
            was.update({y + k: base_sections[x + k] for k in range(n)})
        for k, x in enumerate(new):                  # a copy of one that's longer or shorter than it was recorded
            if k not in was and x in old:
                was[k] = {**base_sections[old.index(x)], "in": None, "out": None}
        if old != new:
            now.changes.pop("start at", None)
            now.changes["arrangement"] = "; ".join(self.section_text(b, i, x, was.get(k)) for k, (i, x) in enumerate(new))
        if abs(spots[0][0] - b["count"]) > EPS:
            now.changes["count-in"] = str(round(count))
        at, now.sections = spots[0][0], []
        for i, long in zip(order, longs):
            now.sections.append({"name": recorded[i][0], "at": at, "beats": long, "i": i})
            at += long
        if now.flow:
            now.sections.append({**now.flow, "at": at})
            at += now.flow["beats"]
        now.count, now.end = spots[0][0], at

    def looping(self, now, spots, ends):
        """Take the click that loops after the song off the end, and say if it was changed."""
        b = now.base
        was = next((s for s in b["sections"] if s["i"] == FLOW), None)
        here = spots and is_flow("> " + spots[-1][1]) and (
            was if was and abs(spots[-1][0] - was["at"]) < EPS else spots[-1][1].lower().startswith(b["title"].lower() + " +"))
        now.flow = None
        if not here:
            if was and ends and abs(ends[0][0] - b["end"]) < EPS and (not spots or spots[-1][0] < was["at"] - EPS):
                ends = [(was["at"], ends[0][1])]     # only its marker went
            if was and ends:
                now.changes["loop"] = "none"
            return spots, ends
        at, name = spots[-1]
        until = ends[0][0] if ends else at + (was["beats"] if was else 16.0)
        bars = (until - at) / sb.bar_beats(b["sections"][-1]["sig"])
        if was and abs(until - at - was["beats"]) < EPS:
            now.flow = {**was, "at": at, "name": name}
        elif abs(bars - round(bars)) < EPS and 1 <= round(bars) <= 64:
            if round(bars) != b["loop"]:             # it may be back after a crossover was undone
                now.changes["loop"] = f"{round(bars)} bars"
            now.flow = {"name": name, "at": at, "beats": until - at, "i": FLOW}
        return spots[:-1], [(at, ends[0][1] if ends else "STOP")]

    @staticmethod
    def section_text(b, i, beats, was):
        name, source, _, *own = b["recorded"][i]
        lent = own[2] if len(own) > 2 else None
        alike = [k for k, (n, *_) in enumerate(b["recorded"]) if n.lower() == name.lower()]
        text = name if alike[0] == i or source is None else f"{name} #{alike.index(i) + 1}"
        if lent:
            text = lent["called"]
        if source is None and not lent:
            text += f" empty {round(beats / own[1])} bars{own[0]}"
        elif was and was.get("bars"):
            text += f" play {was['bars']} bars" + (f" {was['fill']}" if was["fill"] else f" repeat {was['again']}" if was["again"] else "")
        for side in ("in", "out"):
            if was and was[side] is not None:
                text += f" fade {side} {was[side] * was['sig'][1] / 4:g} beats"
        mine = was if was and (source is not None or lent or was.get("swaps")) else {}
        return text + sb.levels_said(mine.get("levels"), mine.get("swaps")) + sb.outs_said(mine.get("without"))

    def sound(self, now):
        """Tempo, key and missing tracks."""
        b = now.base
        mine = [p for p in now.pieces if not p.lane]
        lead = next((c for c in b["clips"] if c.leader), None)
        ratio = 1.0
        if lead:
            p = next((p for p in mine if p.leader and p.at - now.begin <= lead.at + EPS < p.until - now.begin), None)
            if p and len(p.markers) > 1:
                was = slope([tuple(m) for m in lead.markers], lead.start)
                ratio = slope(p.markers, p.start + lead.at + now.begin - p.at) / was
            elif not any(p.leader for p in mine):
                lead = None
        if not lead:
            env = envelope(self.live, "Tempo")
            tempo = value_at(points_of(env), now.begin, True) if env is not None else self.manual("Tempo")
            ratio = tempo / b["tempo"] if tempo else 1.0
        if abs(ratio - 1) > 1e-4:
            now.changes["bpm"] = f"{round(b['bpm'] * ratio, 2):g}"

        first = {}
        for c in b["clips"]:
            if not ours(c) and not c.lent:
                first.setdefault((c.name, c.rel), c)
        moved, gone = [], []
        for (name, rel), c in first.items():
            hits = [p for p in mine if p.rel == rel]
            if not hits:
                gone.append(c.stem or c.label)
            elif not sb.fixed_pitch(c.stem or c.label, c.label, b.get("routes", {}).get(c.stem, ("", ""))[1]):
                moved.append({p.pitch - c.pitch for p in hits})
        if len(moved) > 1 and moved[0] != {0} and len(moved[0]) == 1 and all(m == moved[0] for m in moved):
            total = b["transpose"] + moved[0].copy().pop()
            for name in ("play in", "transpose"):
                now.changes.pop(name, None)
            if b["key"] and -5 <= total <= 6:
                number, minor = sb.key_number(b["key"])
                now.changes["play in"] = KEYS[(number + total) % 12] + ("m" if minor else "")
            else:
                now.changes["transpose"] = str(total)
        if gone:
            named = [x.strip() for x in (b["left out"]).split(";") if x.strip()]
            now.changes["leave out"] = "; ".join(named + gone)

    def manual(self, param):
        el = next((e for e in self.live.main.iter(param) if e.find("AutomationTarget") is not None), None)
        return float(value(el, "Manual", "0")) if el is not None else 0.0

    def text(self):
        """The setlist as Ableton has it."""
        now = [(s.name, s.changes) for s in self.songs if not s.guest]
        if now == parse(self.data["text"]):
            return self.data["text"]
        notes = [x for x in self.data["text"].splitlines() if x.lstrip().startswith("#")]
        return "\n".join(notes + [line(*x) for x in now]) + "\n"

    def summary(self):
        """For the window: every song in the set, with what is special about it."""
        return [{"name": s.name, "guest": s.guest, "frozen": s.frozen, "count": s.count,
                 "sections": [[x["name"], x["beats"]] for x in s.sections if x.get("i") != FLOW]}
                for s in self.songs if not s.flows]


def read(als, template):
    data = load(als)
    if data is None:
        raise sb.BuildError(f"'{als.stem}' was built before syncing existed, so I can't match it up. Build it once more.")
    return Ableton(als, data, template)


def compare(set_now, text, songs_dir):
    """(who changed it: same, mine, theirs or both; the setlist as Ableton has it; songs edited since)."""
    data, theirs = set_now.data, set_now.text()
    stale = []
    for name, song in {b["name"]: b for b in data["songs"]}.items():
        try:
            if stamp(songs_dir / name) != song["stamp"] or any(
                    stamp(sb.song_called(x["name"], songs_dir / name, songs_dir)) != x["stamp"] for x in song.get("lent", {}).values()):
                stale.append(name)
        except (OSError, TypeError, sb.BuildError):  # one that isn't there any more
            pass
    if sb.sounds["timecode"]:                        # songs you moved in Ableton start at another hour now
        here = [s.base for s in set_now.songs if not s.guest]
        times = sb.timecode_tools().starts([b.get("timecode", "") for b in here])
        stale += [b["name"] for b, x in zip(here, times) if b.get("starts", "") != x and b["name"] not in stale]
    stale += [s.name for s in set_now.songs if s.old_cues and s.name not in stale]
    if same(text, theirs) or same(text, data["seen"]) and same(theirs, data.get("live", data["seen"])) \
            and not same(theirs, data["text"]):
        return ("mine" if stale else "same"), theirs, stale, False
    # Live saved the version from before the last sync over it.
    undone = bool(data["before"]) and same(theirs, data["before"]) and not same(theirs, data["text"])
    mine, live = not same(text, data["seen"]), not same(theirs, data.get("live", data["seen"]))
    return ("both" if undone or (mine and live) else "theirs" if live else "mine"), theirs, stale, undone


# A song by itself has no line of its own in a setlist. What the window has of it is its song.txt, so its line is only its name.

def edited(data, folder):
    """Whether a song's own text or stems changed since the app last put them in its set."""
    try:
        return stamp(folder) != data["songs"][0]["stamp"]
    except (OSError, sb.BuildError):                 # its song.txt is gone
        return True


def line_of(data, folder):
    """The line of a song by itself. What you took over from Ableton is in its song.txt already, and saying it again changes nothing."""
    return data["songs"][0]["name"] if edited(data, folder) else data["seen"]


def compare_song(set_now, folder, songs_dir):
    """What compare() says, for a song by itself."""
    who, theirs, stale, undone = compare(set_now, line_of(set_now.data, folder), songs_dir)
    return "both" if who == "theirs" and edited(set_now.data, folder) else who, theirs, stale, undone


def adopt_song(als, folder, theirs, fresh):
    """Its song.txt has what you changed in Ableton now. `fresh` means that's all that changed in there."""
    data = load(als)
    if data:
        data.update(seen=theirs, live=theirs, before="")
        if fresh:
            data["songs"][0]["stamp"] = stamp(folder)
        store(als, data)


def adopt(als, text, theirs):
    """The window now shows this version of the set. It may write the same thing with other words."""
    data = load(als)
    if data:
        data.update(seen=text, live=theirs, before="")
        store(als, data)


# ------------------------------------------------------------ automation

def envelope(live, param):
    target = next((e for e in live.main.iter(param) if e.find("AutomationTarget") is not None), None)
    if target is None:
        return None
    number = target.find("AutomationTarget").get("Id")
    return next((env.find("Automation/Events") for env in live.main.iterfind("AutomationEnvelopes/Envelopes/AutomationEnvelope")
                 if value(env, "EnvelopeTarget/PointeeId") == number and env.find("Automation/Events") is not None), None)


def points_of(events):
    """[(time, value, element)], values as numbers."""
    number = lambda v: {"true": 1.0, "false": 0.0}.get(v) if v in ("true", "false") else float(v)
    return [(float(e.get("Time")), number(e.get("Value")), e) for e in events]


def value_at(points, beat, after, step=False):
    """The value just before or just after a beat."""
    left = [p for p in points if (p[0] <= beat + 1e-6 if after else p[0] < beat - 1e-6)]
    right = [p for p in points if (p[0] > beat + 1e-6 if after else p[0] >= beat - 1e-6)]
    if not left:
        return right[0][1]
    (t0, v0, _), (t1, v1, _) = left[-1], right[0] if right else left[-1]
    if step or t0 < -1e6 or t1 <= t0 or v0 == v1:
        return v0
    return v0 + (v1 - v0) * (beat - t0) / (t1 - t0)


def retime(events, parts):
    """Move automation. parts: [(new start, new end, old start or None, own points)] covering the timeline.

    With neither, the control rests where the track starts; with HOLD, it stays where it was."""
    old = points_of(events)
    if not old:
        return
    tag, rest = events[0].tag, old[0][1]
    step = tag != "FloatEvent"
    out = []                                         # [(time, value, element or None)]
    for new, until, source, own in parts:            # each part says where it starts and ends
        size = until - new
        if source is None:
            if own == HOLD:
                own = [(0.0, out[-1][1] if out else old[0][1])]
            points = [(new + t, float(v), None) for t, v in own or [(0.0, rest)]]
            for k, (t, v, _) in enumerate(points):
                if k and not step:
                    out.append((t, points[k - 1][1], None))
                out.append((t, v, None))
            end = points[-1][1]
        else:
            out.append((new, value_at(old, source, True, step), None))
            out += [(new + t - source, v, e) for t, v, e in old if source + 1e-6 < t < source + size - 1e-6]
            end = value_at(old, source + size, False) if size < FOREVER else None
        if not step and size < FOREVER:
            out.append((until, end, None))
    held = []
    for k, (t, v, e) in enumerate(out):              # leave out points that change nothing
        flat = held and held[-1][1] == v and (step or k + 1 == len(out) or out[k + 1][1] == v)
        if e is not None or not flat:
            held.append((t, v, e))
    for e in list(events):
        events.remove(e)
    first = copy.copy(old[0][2])
    first.attrib = {"Id": "0", "Time": sb.BEFORE_START, "Value": written(tag, held[0][1])}
    events.append(first)
    for k, (t, v, e) in enumerate(held, 1):
        if e is None:
            e = first.makeelement(tag, {"Value": written(tag, v)})
        e.set("Id", str(k))
        e.set("Time", f"{t:.10g}")
        events.append(e)


def written(tag, v):
    return ("true" if v else "false") if tag == "BoolEvent" else f"{v:.10g}" if tag == "FloatEvent" else str(int(round(v)))


# ------------------------------------------------------------ syncing

class Plan:
    """One song of the new version."""

    def __init__(self, name, changes, song, now):
        self.name, self.changes, self.song, self.now = name, changes, song, now
        self.laid = self.record = None
        self.whole = False                           # move it as it is
        self.recued = set()                          # which of its cues to put back in place
        self.segments, self.begin, self.length = [], 0.0, 0.0


class Sync:
    """Makes the set at `als` play this setlist, and saves it to `to`."""

    def __init__(self, als, text, songs_dir, template, cues_dir, trial=False):
        sb.use_sounds(Path(cues_dir).parent)
        self.als, self.text, self.trial = als, text, trial
        self.songs_dir, self.cues_dir = songs_dir, cues_dir
        self.now = read(als, template)
        self.live, self.data = self.now.live, self.now.data
        self.left = []                               # tracks that clips moved away from
        self.losses, self.notes = [], []             # what won't survive; what is good to know
        self.live.sketch = True
        self.tmp = tempfile.TemporaryDirectory()
        base = songs_dir
        self.shelf = sb.Shelf(als.parent, base, self.data, trial=self.tmp.name if trial else None)
        self.spare = sb.Shelf(als.parent, base, self.data, trial=self.tmp.name, past=True)
        try:
            self.work()
        except BaseException:
            self.clean_up(set())
            raise

    def clean_up(self, used):
        """Remove files this sync added and nothing uses."""
        for path in self.shelf.made:
            if path not in used and path.exists():
                path.unlink()
        self.tmp.cleanup()

    def work(self):
        for track in self.live.tracks:
            if value(track, "Freeze") == "true" and any(p.track is track for p in self.now.pieces):
                raise sb.BuildError(f"The track '{self.live.name(track)}' is frozen. Unfreeze it in Ableton, save, "
                                    "then sync again.")
        self.make_plans()
        self.out = {}                                # {events element: [(at, until, clip, yours)]}
        for p in self.now.pieces:
            self.out.setdefault(id(p.box), (p.box, []))
        self.marks = []                              # [(time, name, element or None)]
        for plan in self.plans:
            self.lay(plan)
        self.keep_opening()
        self.tidy()
        if not self.trial:
            self.write_clips()
        self.write_marks()
        self.write_automation()
        self.aimed = self.data.get("timecode output", "")
        if sb.sounds["timecode"]:
            self.aimed, told = self.live.aim_timecode(self.aimed)
            self.notes += filter(None, [told])

    # ---- what goes where

    def make_plans(self):
        songs = sb.read_setlist(Path("your setlist"), self.songs_dir, self.text)
        if songs[-1].after == "continue" and any(s.flows for s in self.now.songs):
            songs[-1] = dataclasses.replace(songs[-1], after="stop")
        entries = parse(self.text)
        left = [s for s in self.now.songs if not s.guest]
        origin = [None] * len(songs)
        for exact in (True, False):
            for j, (name, changes) in enumerate(entries):
                if origin[j] is None:
                    origin[j] = next((s for s in left if s.name == name
                                      and (not exact or apart(s.changes) == apart(changes))), None)
                    left = [s for s in left if s is not origin[j]]
        self.gone = left
        if self.live.folders:
            for now in self.now.songs:
                self.live.folders.recognise(now.base["title"] if now.base else now.name, [p.track for p in now.pieces if not p.lane])
        notes = []
        songs = sb.give_timecodes(songs, notes)
        plans = [Plan(*entry, song, now) for entry, song, now in zip(entries, songs, origin)]
        links = sb.joins(songs, notes)
        self.notes += notes
        for j, (plan, (overlap, joined)) in enumerate(zip(plans, links)):
            plan.overlap, plan.joined = overlap, joined
            now = plan.now
            if not now:
                continue
            nearby = lambda s, d: next(iter(self.now.songs[self.now.songs.index(s) + d:][:1]), None) \
                if self.now.songs.index(s) + d >= 0 else None
            after, before = (plans[j + 1].now if j + 1 < len(plans) else None), (plans[j - 1].now if j else None)
            plan.fits = (apart(now.changes) == apart(plan.changes) and overlap == now.base["overlap"]
                         and joined == now.base["joined"]
                         and (not overlap or (after is not None and nearby(now, 1) is after))
                         and (not joined or (before is not None and nearby(now, -1) is before)))
            plan.whole = bool(now.frozen) and plan.fits and not (self.data.get("kind") == "song" and stamp(plan.song.folder) != now.base["stamp"])
            if now.frozen and not plan.whole:
                self.losses.append(f"{plan.song.title}: {now.frozen}. This sync puts its normal sections back.")
        # Songs that only exist in Ableton stay behind the song they follow now.
        self.plans = list(plans)
        for guest in [s for s in self.now.songs if s.guest and not s.flows]:
            before = self.now.songs[:self.now.songs.index(guest)]
            spot = 0
            for s in reversed(before):
                spot = next((k + 1 for k, p in enumerate(self.plans) if p.now is s), 0)
                if spot:
                    break
            plan = Plan(guest.name, {}, None, guest)
            plan.whole, plan.overlap, plan.joined = True, 0.0, False
            self.plans.insert(spot, plan)
        for flows in [s for s in self.now.songs if s.flows]:      # the looping clicks stay at the end
            plan = Plan(flows.name, {}, None, flows)
            plan.whole, plan.overlap, plan.joined = True, 0.0, False
            self.plans.append(plan)
        begin = self.now.songs[0].begin if self.now.songs else 0.0
        for k, plan in enumerate(self.plans):
            self.prepare(plan)
            self.measure(plan, k + 1 == len(self.plans))
            plan.begin = begin
            begin += plan.length

    def sketch(self, song, overlap, joined, shelf, notes, homes=None):
        live = self.live
        live.clips, live.section_clips, live.empties, live.homes = [], [], [], homes or {}
        end, locators, tempos, sigs = sb.add_song(live, song, 0.0, shelf, self.cues_dir, notes, overlap, joined)
        return {"begin": 0.0, "next": end, "overlap": overlap, "joined": joined, "locators": locators,
                "starts": song.starts, "clips": live.clips, "section clips": live.section_clips, "empties": live.empties,
                "tempos": tempos, "sigs": sigs}

    def prepare(self, plan):
        """Work out the app's version of the song, now and before, and which clips in the set are the app's."""
        now, plan.base, plan.got, plan.extras, plan.recued = plan.now, [], {}, [], set()
        if plan.whole:
            plan.extras = list(now.pieces)
            return
        homes = {}
        if now:
            plan.base, plan.base_sections, plan.base_marks = now.base["clips"], now.base["section clips"], now.base["locators"]
            if now.edited and not now.frozen:        # compare with what the app would have made of that
                was = {now.name: now.base["file"]} if now.base.get("file") else {}         # you may have changed the song too
                song = sb.read_setlist(Path("your setlist"), self.songs_dir, line(now.name, now.changes), was)[0]
                overlap = now.base["overlap"] if now.changes.get("after") == now.base["changes"].get("after") else 0.0
                song = dataclasses.replace(song, starts=now.base.get("starts", ""), more=[], counts=now.base.get("counts", ""))
                was = self.sketch(song, overlap, now.base["joined"], self.spare, [])
                plan.base, plan.base_sections, plan.base_marks = was["clips"], was["section clips"], was["locators"]
            if now.frozen:                           # its record no longer lines up
                rels = {c.rel for c in plan.base}
                plan.extras = [p for p in now.pieces if p.lane or (p.rel not in rels and p.track is not self.live.sections)]
                plan.base, plan.base_sections = [], []
                homes = self.homes(now, now.base["clips"], plan.song.routes, lent_to(plan.song))
            else:
                self.sort_pieces(plan)
                homes = self.homes(now, plan.base, plan.song.routes, lent_to(plan.song))
        notes = []
        # An empty track of yours goes in once. After that it's Ableton's, also if you rename or delete it there.
        had = now.base.get("more", []) if now else []
        song = dataclasses.replace(plan.song, more=[m for m in plan.song.more if list(m) not in had])
        plan.laid = self.sketch(song, plan.overlap, plan.joined, self.shelf, notes, homes)
        plan.record = describe(plan.name, plan.changes, plan.song, plan.laid)
        if not now or not plan.fits:
            self.notes += notes

    @staticmethod
    def route(record, clip):
        """The name and the group you gave a clip's track, in a song's record."""
        routes = record.get("lent", {}).get(clip.lent.lower(), {}).get("routes", {}) if clip.lent else record.get("routes", {})
        return list(routes.get(clip.stem or clip.label, ()))

    def homes(self, now, base, routes, lent):
        """{label: the track its clips are on now}, so a renamed track still gets them."""
        votes = {}
        for c in base:
            if self.route(now.base, c) != self.route({"routes": routes, "lent": lent}, c):
                continue                             # you gave it another name or group since
            for p in now.pieces:
                if not p.lane and (p.name, p.rel) == (c.name, c.rel):
                    votes.setdefault(c.label, []).append(p.track)
        return {label: max(tracks, key=lambda t: sum(t is x for x in tracks)) for label, tracks in votes.items()}

    @staticmethod
    def remade(clip):
        """Whether every sync makes it again, because it depends on everything around it."""
        return clip.label == sb.TIMECODE or clip.label.startswith(sb.RING_OUT)

    def sort_pieces(self, plan):
        now = plan.now
        timed = {c.rel for c in now.base["clips"] if self.remade(c)}
        says = {c.rel for c in now.base["clips"] if c.label == "Cues" and not c.stem}
        ticks = lambda c: c.label in ("Click", "Tempo") and not c.stem           # its file is another one at every tempo
        ticked = {(c.rel, c.name) for c in now.base["clips"] if ticks(c)}
        old = lambda at: any(a - EPS <= at < b - EPS for a, b in now.old_cues)
        plan.recued.update(k for k, c in enumerate(plan.base) if c.label == "Cues" and not c.stem and old(c.at + now.begin))
        for p in now.pieces:
            if not p.lane and p.rel in says and old(p.at):
                continue
            if p.rel in timed:                       # always made again, so it never jumps back where you moved a section
                continue
            at, until = p.at - now.begin, p.until - now.begin
            best = None
            if not p.lane and p.track is self.live.sections:
                best = next((("section", k) for k, (_, t, _, _) in enumerate(plan.base_sections) if abs(t - at) < EPS), None)
            elif not p.lane and (p.rel or p.looped):   # a loop of the template's has no copy of its file here
                scores = [((c.name == p.name, min(until, c.until) - max(at, c.at)), k)
                          for k, c in enumerate(plan.base) if (c.rel == p.rel or ticks(c) and c.name == p.name and (p.rel, p.name) in ticked)
                          and min(until, c.until) - max(at, c.at) > EPS
                          and (c.rel or c.name == p.name)]
                best = max(scores, key=lambda x: x[0])[1] if scores else None
            if best is None:
                plan.extras.append(p)
            else:
                plan.got.setdefault(best, []).append(p)

    def measure(self, plan, last):
        """Match the song's old beats to its new ones, and see how long it is until the next one."""
        now = plan.now
        if plan.whole or not now:
            plan.segments = [(0.0, FOREVER, 0.0)] if now else []
            plan.length = plan.laid["next"] if not now else now.stop - now.begin
            if plan.length == FOREVER:
                plan.length = self.reach(plan, now.end + 8.0)
            return
        old, new = now.sections, plan.record["sections"]
        def shape(xs, record):                       # the ones nobody recorded get other numbers when you add one before them
            made = lambda x: record["recorded"][x["i"]] if x.get("i", FLOW) >= 0 and record["recorded"][x["i"]][1] is None else None
            named = lambda y: y[5]["called"].lower() if len(y) > 5 else y[0].lower()
            return [(named(made(x)) if made(x) else x.get("i", x["name"]), round(x["beats"], 3)) for x in xs]

        name_shape = lambda xs: [(x["name"].lower(), round(x["beats"], 3)) for x in xs]
        was, wants = (name_shape(old), name_shape(new)) if now.frozen else (shape(old, now.base), shape(new, plan.record))
        unmoved = was == wants and abs(now.count - plan.record["count"]) < EPS
        if unmoved:
            plan.segments = [(0.0, FOREVER, 0.0)]
        else:
            shift = plan.record["count"] - now.count
            found = [(max(0.0, -shift), now.count, shift)]
            blocks = difflib.SequenceMatcher(None, was, wants, autojunk=False).get_opcodes()
            for tag, x, x2, y, y2 in blocks:
                left = list(range(y, y2))
                for s, (name, _) in zip(old[x:x2], was[x:x2]):      # one that's longer or shorter now keeps what it still has
                    hit = next((k for k in left if tag == "equal" or name == wants[k][0]), None)
                    if hit is not None:
                        left = [k for k in left if k > hit]
                        found.append((s["at"], s["at"] + min(s["beats"], new[hit]["beats"]), new[hit]["at"] - s["at"]))
            found.append((now.end, FOREVER, plan.record["end"] - now.end))
            plan.segments = []
            for a, b, d in found:
                if plan.segments and abs(plan.segments[-1][1] - a) < EPS and abs(plan.segments[-1][2] - d) < EPS:
                    plan.segments[-1] = (plan.segments[-1][0], b, d)
                elif b - a > EPS:
                    plan.segments.append((a, b, d))
        plan.length = plan.laid["next"]
        if now.stop < FOREVER:
            if unmoved and plan.overlap == now.base["overlap"]:
                plan.length = max(plan.length if plan.overlap else plan.record["end"], now.stop - now.begin)
        elif not last:
            plan.length = self.reach(plan, plan.length)

    def reach(self, plan, length):
        """Room for whatever you put after the end of the last song."""
        ends = [p.until - plan.now.begin for p in plan.extras]
        return max([length] + [math.ceil(e / 4) * 4.0 for e in ends])

    @staticmethod
    def moved(plan, beat):
        """Where one of the song's old beats is now, or None."""
        return next((beat + d for a, b, d in plan.segments if a - EPS <= beat < b - EPS), None)

    @staticmethod
    def back(plan, beat):
        return next((beat - d for a, b, d in plan.segments if a - EPS <= beat - d < b - EPS), None)

    # ---- the clips

    def put(self, box, at, until, piece, yours, make=None, moved=0.0):
        """`moved` is how far the clip's own beats went, so cropping it shows the right part."""
        self.out.setdefault(id(box), (box, []))[1].append([at, until, piece, yours, make, moved])

    def fresh(self, plan, clip, at=None, until=None):
        """A new clip from the app, or a part of it."""
        at, until = clip.at if at is None else at, clip.until if until is None else until
        new = sb.Clip(**{**vars(clip), "at": plan.begin + at, "start": clip.start + at - clip.at,
                         "end": clip.start + until - clip.at, "fade_in": clip.fade_in if abs(at - clip.at) < EPS else 0.0,
                         "fade_out": clip.fade_out if abs(until - clip.until) < EPS else 0.0})
        self.put(self.live.box(new.track), new.at, new.until, None, False, lambda: self.live.element(new))

    def lay(self, plan):
        now = plan.now
        lost = []
        for p in plan.extras:
            at = self.moved(plan, p.at - now.begin)
            if at is None or (at >= plan.length - EPS and plan is not self.plans[-1]):
                if not now.still_empty(p):
                    lost.append(p.name or "a clip without a name")
                continue
            new = plan.begin + at
            self.put(p.box, new, new + p.until - p.at, p, True, moved=new - p.at)
        if lost:
            self.losses.append(f"{plan.song.title}: your own clips in a part that's gone: {', '.join(sorted(set(lost)))}.")
        self.lay_marks(plan)
        if plan.whole:
            return
        used = set()
        for clip in plan.laid["clips"]:
            if self.remade(clip):
                self.fresh(plan, clip)
            else:
                self.merge(plan, clip, used)
        for track, name, at, beats, sig in plan.laid["empties"]:
            box, at = self.live.box(track), plan.begin + at      # it never goes over something you recorded
            if not any(a < at + beats - EPS and b > at + EPS for a, b, *_ in self.out.get(id(box), (box, []))[1]):
                self.put(box, at, at + beats, None, False,
                         lambda args=(name, at, beats, sig, track): self.live.section_element(*args))
        changed = {plan.base[k].label for k, ps in plan.got.items() if k not in used and not isinstance(k, tuple)
                   and self.touched(plan, k)}
        if changed:
            self.losses.append(f"{plan.song.title}: your edits to {', '.join(sorted(changed))}, in a part that's changing.")
        self.lay_sections(plan)

    def touched(self, plan, k):
        """Whether the app's clip k was edited in Live."""
        c, ps = plan.base[k], plan.got.get(k, [])
        if len(ps) != 1:
            return True
        p, near = ps[0], lambda a, b: abs(a - b) < EPS
        return p.tweaked(c) or p.pitch != c.pitch or not (
            near(p.at - plan.now.begin, c.at) and near(p.until - plan.now.begin, c.until)
            and near(p.start, sb.round_to(c.start, c.loop) if c.turns else c.start)
            and near(p.fades[0], c.fade_in) and near(p.fades[1], c.fade_out))

    def merge(self, plan, new, used):
        """Put in the app's clip, as your version of it wherever the recording is the same as before."""
        covers = []
        rerouted = new.stem and self.route(plan.now.base, new) != self.route(plan.record, new) if plan.now else False
        for k, c in enumerate(plan.base):
            if (c.label, c.name, c.rel) != (new.label, new.name, new.rel) and not (
                    rerouted and (c.stem or c.label, c.rel) == (new.stem, new.rel)):
                continue
            if new.turns and (c.loop, c.pitch, [list(m) for m in c.markers]) != (new.loop, new.pitch, [list(m) for m in new.markers]):
                continue                             # another key, tempo or view, so it's another clip
            for a, b, d in plan.segments:
                if abs((c.start - c.at) - (new.start - new.at + d)) > EPS:
                    continue
                lo, hi = max(c.at, a) + d, min(c.until, b) + d
                lo, hi = max(lo, new.at), min(hi, new.until)
                if hi - lo > EPS:
                    covers.append((lo, hi, d, k))
        if not covers:
            return self.fresh(plan, new)
        covers.sort()
        used.update(k for *_, k in covers)
        if any(k in plan.recued for *_, k in covers) or len(covers) > 1 and not any(self.touched(plan, k) for *_, k in covers):
            return self.fresh(plan, new)

        near = lambda a, b: abs(a - b) < EPS
        items, edge = [], new.at                     # [piece, from, to, fade in, fade out, shift, app's clip]
        starts = [s["at"] for s in plan.record["sections"]]
        for lo, hi, d, k in covers:
            c, mine = plan.base[k], []
            for p in sorted(plan.got.get(k, []), key=lambda p: p.at):
                a, z = p.at - plan.now.begin, p.until - plan.now.begin
                first, last = near(a, c.at), near(z, c.until)
                frm = a + d if near(lo, new.at) and near(c.at + d, lo) else max(a + d, lo)
                to = z + d if near(hi, new.until) and near(c.until + d, hi) else min(z + d, hi)
                if to - frm < EPS:
                    continue
                left = near(frm, a + d) and not (first and near(p.fades[0], c.fade_in))
                right = near(to, z + d) and not (last and near(p.fades[1], c.fade_out))
                mine.append([p, frm, to, p.fades[0] if left else None, p.fades[1] if right else None, d, c, first, last])
            if lo - edge > EPS:                      # the app's clip has more here than before
                if items and items[-1][8] and near(items[-1][2], edge):
                    items[-1][2] = lo
                elif mine and mine[0][7] and near(mine[0][1], lo):
                    mine[0][1] = edge
                elif any(edge - EPS <= s < lo - EPS for s in starts):
                    self.fresh(plan, new, edge, lo)
            items += mine
            edge = hi
        if new.until - edge > EPS:
            if items and items[-1][8] and near(items[-1][2], edge):
                items[-1][2] = new.until
            elif any(edge - EPS <= s < new.until - EPS for s in starts):
                self.fresh(plan, new, edge, new.until)
        for p, frm, to, fade_in, fade_out, d, c, _, _ in items:
            if p.rel != c.rel:                       # a click at the tempo from before you changed it in Ableton
                self.fresh(plan, new, frm, to)
                continue
            fade_in = fade_in if fade_in is not None else new.fade_in if near(frm, new.at) else 0.0
            fade_out = fade_out if fade_out is not None else new.fade_out if near(to, new.until) else 0.0
            if rerouted and p.track is not new.track:
                self.left.append(p.track)
            self.put(self.live.box(new.track) if rerouted else p.box, plan.begin + frm, plan.begin + to, p, False,
                     lambda p, c=c, fades=(fade_in, fade_out): self.update(p, c, new, fades),
                     moved=plan.begin + d - plan.now.begin)

    def update(self, p, was, new, fades):
        """Bring your version of a clip up to date with the app's."""
        el = p.el
        if was.name != new.name and p.name == was.name:
            sb.val(el, "Name", new.name)
        if new.track is not None and p.track is not new.track:
            sb.val(el, "Color", new.track.find("Color").get("Value"))
        for side, beats, before in zip(("In", "Out"), fades, p.fades):
            if abs(beats - before) > EPS:
                sb.val(el, f"Fades/Fade{side}Length", float(beats))
                sb.val(el, f"Fades/IsDefaultFade{side}", not beats)
        if p.pitch == was.pitch != new.pitch:
            sb.val(el, "PitchCoarse", new.pitch)
        if p.leader == was.leader != new.leader:     # at its recorded tempo again, or not any more
            sb.val(el, "IsSongTempoLeader", new.leader)
        if was.gain != new.gain and abs(float(value(el, "SampleVolume", "1")) - was.gain) < 1e-4:
            sb.val(el, "SampleVolume", float(new.gain))
        if [tuple(m) for m in was.markers] != [tuple(m) for m in new.markers]:
            box = el.find("WarpMarkers")
            for m in list(box):
                box.remove(m)
            for i, (sec, beat) in enumerate(new.markers):
                box.append(box.makeelement("WarpMarker", {"Id": str(i), "SecTime": f"{sec:.12g}", "BeatTime": f"{beat:.12g}"}))

    def lay_sections(self, plan):
        if self.live.sections is None or self.live.midi_pattern is None:
            return
        box = self.live.section_events()
        for name, at, beats, sig in plan.laid["section clips"]:
            before = self.back(plan, at) if plan.now else None
            k = next((k for k, s in enumerate(plan.base_sections) if before is not None and abs(s[1] - before) < EPS), None) \
                if plan.now else None
            mine = plan.got.get(("section", k), [])
            if k is not None and not mine:
                continue                             # you deleted it
            if mine and plan.base_sections[k][0] == name and abs(plan.base_sections[k][2] - beats) < EPS:
                p = mine[0]
                self.put(p.box, plan.begin + at, plan.begin + at + p.until - p.at, p, False, moved=plan.begin + at - p.at)
                continue
            args = (mine[0].name if mine and plan.base_sections[k][0] == name else name, plan.begin + at, beats, sig)
            self.put(box, plan.begin + at, plan.begin + at + beats, None, False,
                     lambda args=args: self.live.section_element(*args))

    def keep_opening(self):
        """Anything before the first song stays there."""
        first = self.now.songs[0].begin if self.now.songs else 0.0
        for p in self.now.pieces:
            if p.at < first - EPS:
                self.put(p.box, p.at, p.until, p, True)
        self.marks += [m for m in self.now.marks if m[0] < first - EPS]
        for now in self.gone:
            placed = {(c.name, c.rel) for c in now.base["clips"]}
            tracks = {}                              # a copy on another track is yours too
            for p in now.pieces:
                tracks.setdefault((p.name, p.rel), []).append(id(p.track))
            mine = {p.name or "a clip without a name" for p in now.pieces if p.track is not self.live.sections and not now.still_empty(p) and (
                p.lane or (p.name, p.rel) not in placed
                or id(p.track) != max(tracks[p.name, p.rel], key=tracks[p.name, p.rel].count))}
            if mine:
                self.losses.append(f"{now.name} is coming out, along with clips you added on it: {', '.join(sorted(mine))}.")

    def tidy(self):
        """Two clips can't share a spot on a track: the later one wins, and yours never pushes out the app's."""
        cut = set()
        for box, items in self.out.values():
            items.sort(key=lambda x: (x[0], x[3]))
            k = 1
            while k < len(items):
                before, this = items[k - 1], items[k]
                if before[1] <= this[0] + EPS:
                    k += 1
                elif this[0] - before[0] < EPS or (this[3] and not before[3]):
                    loser = this if this[3] or not before[3] else before
                    cut.add(loser[2].name if loser[2] else "")
                    items.remove(loser)
                    k = max(1, k - 1)
                else:
                    if before[3]:
                        cut.add(before[2].name)
                    before[1] = this[0]
                    k += 1
        if cut - {""}:
            self.losses.append("These clips of yours would sit on top of the app's, so they get cut or left out: "
                               + ", ".join(sorted(cut - {""})) + ".")

    def write_clips(self):
        for box, items in self.out.values():
            made = []
            for at, until, piece, yours, make, moved in items:
                if piece:                            # one clip can end up in several places
                    piece = Piece(piece.track, box, copy.deepcopy(piece.el), piece.lane)
                    if make:
                        make(piece)
                    piece.crop(at, until, moved)
                    made.append(piece.el)
                    continue
                el = make()
                if abs(float(value(el, "CurrentEnd")) - until) > EPS:
                    Piece(None, box, el).crop(at, until, 0.0)
                made.append(el)
            for el in list(box):
                box.remove(el)
            for k, el in enumerate(made):
                el.set("Id", str(k))
                box.append(el)
        empty = {id(t): self.live.name(t) for t in self.left if not len(self.live.events(t))}
        if empty:
            self.notes.append(f"nothing plays on {', '.join(empty.values())} any more, so you can delete "
                              f"{'that track' if len(empty) == 1 else 'those tracks'} in Ableton.")
        wanted = [list(m) for p in self.plans if p.song for m in p.song.more]
        dropped = {(name, midi) for p in self.plans if p.now and p.song for name, group, midi, *_ in
                   (m for m in p.now.base.get("more", []) if m not in wanted)}
        bare = [self.live.name(t) for t in self.live.tracks if (self.live.name(t), t.tag == "MidiTrack") in dropped
                and not any(t is x for x in self.live.wanted) and not any(el.tag in ("AudioClip", "MidiClip") for el in t.iter())]
        if bare:
            self.notes.append(f"your songs don't use the empty {'track' if len(bare) == 1 else 'tracks'} {', '.join(bare)} "
                              f"any more, so you can delete {'it' if len(bare) == 1 else 'them'} in Ableton.")
        for track in self.live.added:                # tracks that turned out not to be needed
            if not any(track is t for t in self.live.wanted) and not len(self.live.box(track)):
                self.live.tracks.remove(track)
        if self.live.folders:
            title = lambda p: p.song.title if p.song else (p.now.base or {}).get("title", p.now.name)
            self.notes += self.live.folders.settle([title(p) for p in self.plans], [now.base["title"] for now in self.gone])

    # ---- markers and automation

    def lay_marks(self, plan):
        now, begin = plan.now, plan.begin
        marks = self.now.marks_in(now) if now else []
        if plan.whole:
            ending = {"continue": "SONG END", "stop": "STOP"}.get(plan.changes.get("after", "").lower())
            for t, n, el in marks:
                if is_end(n) and ending and not n.strip().upper().startswith(ending):
                    n = ending
                self.marks.append((begin + t, n, el))
            return
        taken = []
        for t, name in plan.laid["locators"]:
            el, old = None, self.back(plan, t) if now else None
            if t < EPS and now:
                old = 0.0
            if old is not None:
                hit = next((m for m in marks if abs(m[0] - old) < EPS and not any(m[2] is x for x in taken)
                            and (is_end(m[1]) == is_end(name))), None)
                if hit:
                    el = hit[2]
                    taken.append(el)
                    was = next((n for x, n in plan.base_marks if abs(x - old) < EPS and is_end(n) == is_end(name)), None)
                    retitled = t < EPS and was is not None and re.sub(r"\{.*", "", was) != re.sub(r"\{.*", "", hit[1])
                    if retitled or (t >= EPS and was == name and not is_end(name)):
                        name = hit[1]                # you renamed it
            self.marks.append((begin + t, name, el))
        for t, name, el in marks:
            if any(el is x for x in taken) or name.lstrip().startswith(">") or is_end(name) or \
                    (now.mark and el is now.mark[2]):
                continue
            at = self.moved(plan, t)
            if at is not None:
                self.marks.append((begin + at, name, el))
            else:
                self.losses.append(f"{plan.song.title}: your marker '{name}', in a part that's gone.")

    def write_marks(self):
        box = self.live.live.find("Locators/Locators")
        kept = sorted(self.marks, key=lambda m: m[0])
        elements = [m[2] for m in kept]
        self.live.set_locators([(t, n) for t, n, _ in kept])
        for k, (new, old) in enumerate(zip(list(box), elements)):
            if old is not None:                      # keep its own notes and flags
                for path in ("Time", "Name"):
                    sb.val(old, path, value(new, path))
                old.set("Id", str(k))
                box.remove(new)
                box.insert(k, old)

    def write_automation(self):
        """Move every other track's automation with its song; the app writes tempo and time signature."""
        parts, tempo, sigs = [], [], []
        first = self.now.songs[0].begin if self.now.songs else 0.0
        if first > EPS:
            for x in (parts, tempo, sigs):
                x.append((0.0, first, 0.0, None))
        for plan in self.plans:
            end = plan.begin + plan.length if plan is not self.plans[-1] else FOREVER
            at, here = plan.begin, []
            for a, b, d in plan.segments:
                b = min(b, plan.now.stop - plan.now.begin)      # after that, it's another song's
                a, b = max(a + d, 0.0) + plan.begin, min(b + d + plan.begin, end)
                if a > at + EPS:
                    here.append((at, a, None, HOLD))
                if b > a:
                    here.append((a, b, plan.now.begin + a - plan.begin - d, None))
                    at = b
            if end > at + EPS:
                here.append((at, end, None, HOLD if plan.now else None))
            parts += here
            kept = plan.whole or (plan.now and apart(plan.now.changes) == apart(plan.changes) and len(plan.segments) == 1
                                  and plan.song and plan.record["stamp"] == plan.now.base["stamp"] and plan.record["lent"] == plan.now.base.get("lent", {})
                                  and plan.overlap == plan.now.base["overlap"])
            for out, own in ((tempo, None if kept else plan.laid["tempos"]),
                             (sigs, None if kept else [(t, sb.sig_number(s)) for t, s in plan.laid["sigs"]])):
                if own is None:
                    out += here
                else:
                    out.append((plan.begin, end, None, [(t, float(v)) for t, v in own]))
        still = lambda ps: all(own is None and old is not None and abs(old - new) < EPS or own == HOLD and end == FOREVER
                               for new, end, old, own in ps)
        special = []
        for param, ps in (("Tempo", tempo), ("TimeSignature", sigs)):
            events = envelope(self.live, param)
            if events is None:
                own = [(new + t, v) for new, _, _, mine in ps if mine != HOLD for t, v in mine or []]
                if own:
                    self.live.set_automation(param, "FloatEvent" if param == "Tempo" else "EnumEvent",
                                             own if param == "Tempo" else [(t, int(v)) for t, v in own])
                continue
            special.append(events)
            if not still(ps):
                retime(events, ps)
                target = next(e for e in self.live.main.iter(param) if e.find("AutomationTarget") is not None)
                sb.val(target, "Manual", events[0].get("Value"))
        if still(parts):
            return
        for owner in list(self.live.tracks) + [self.live.main]:
            for events in owner.iterfind("AutomationEnvelopes/Envelopes/AutomationEnvelope/Automation/Events"):
                if not any(events is x for x in special):
                    retime(events, parts)

    # ---- saving

    def save(self, to, name, template):
        """Check the result, keep the old version in Backup, and put the new one in its place."""
        spare = to.with_name(f".{to.stem}.part.als")
        try:
            self.live.save(spare)
            songs = []
            for plan in self.plans:
                if plan.whole and not plan.now.guest:
                    was, now = plan.now.base, plan.now
                    songs.append({**was, "changes": plan.changes, "frozen": now.frozen, "sections": now.sections,
                                  "count": now.count, "end": now.end, "next": plan.length, "overlap": plan.overlap,
                                  "joined": plan.joined, "locators": [[t - plan.begin, n] for t, n, _ in self.marks
                                                                      if plan.begin - EPS <= t < plan.begin + plan.length - EPS]})
                elif not plan.whole:
                    songs.append({**plan.record, "next": plan.length})
            data = {"version": 1, "setlist": name, "text": self.text, "seen": self.text,
                    "before": self.data["text"] if to == self.als else "", "digest": digest(spare),
                    "folders": self.shelf.folders, "sources": self.shelf.sources, "songs": songs,
                    "timecode output": self.aimed, "layout": self.data.get("layout", ""), "busses": self.data.get("busses", ""),
                    **{k: self.data[k] for k in ("template", "kind") if self.data.get(k)}}
            check = Ableton(spare, copy.deepcopy(data), template)
            if not same(check.text(), self.text):
                raise sb.BuildError("Something didn't line up when I checked the synced set, so I left your Ableton set as it "
                                    f"was. Setlist: {self.text.strip()!r}. Result: {check.text().strip()!r}.")
            if data.get("kind") == "song" and to == self.als:         # how it reads if Live saves the version from before over this one
                old = Ableton(to, copy.deepcopy(data), template).text()
                data["before"] = "" if same(old, self.text) else old
            sb.replace_set(spare, to)
            store(to, data)
        except BaseException:
            if spare.exists():
                spare.unlink()
            self.clean_up(set())
            raise
        rels = {p.rel for p in check.pieces}
        self.clean_up({self.als.parent / rel for rel in rels})


def sync(als, text, name, songs_dir, template, cues_dir, to=None, sure=False):
    """{'losses': [...]} if something of yours would go and you haven't said that's fine, else {'notes': [...]}."""
    if not sure:
        trial = Sync(als, text, songs_dir, template, cues_dir, trial=True)
        trial.clean_up(set())
        if trial.losses:
            return {"losses": trial.losses}
    job = Sync(als, text, songs_dir, template, cues_dir)
    job.save(to or als, name, template)
    return {"notes": job.notes}
