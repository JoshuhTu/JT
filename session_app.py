#!/usr/bin/env python3
"""Session Builder: the app window for session_builder.py.

    python3 session_app.py install    make "Session Builder" in Applications (Mac)
    python3 session_app.py            open it without installing

The Mac app in the 'mac' folder runs this file too, with a window of its own.
It runs on this computer only: a small server that answers nobody else, and a
window that talks to it. Keep this file and the 'app' folder next to
session_builder.py. Needs Python 3.8+ and nothing else.
"""
import array
import base64
import contextlib
import filecmp
import functools
import hashlib
import itertools
import io
import json
import math
import os
import platform
import plistlib
import queue
import re
import secrets
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import TCPServer
from pathlib import Path
from types import SimpleNamespace

try:
    import session_builder as sb
    import session_busses as busses
    import session_cues as spoken
    import session_import as pieces
    import session_loops as sounds
    import session_mixes as mixes
    import session_planning as church
    import session_practice as made_up
    import session_scenes as scenes
    import session_sync as sync
    import session_template as tools
except ImportError as e:
    raise SystemExit(f"{e.name}.py has to sit next to session_app.py. Copy it into this folder, then try again.")

HERE = Path(__file__).resolve().parent
PAGE = HERE / "app"
MAC = platform.system() == "Darwin"
HOME = Path(os.environ.get("SESSION_APP_HOME") or
            (Path.home() / "Library/Application Support/Session Builder" if MAC
             else Path.home() / ".session-builder"))
IDLE = 300                       # seconds without a window before the server stops
LOOK = 2                         # seconds between checks for updated files
READABLE = sb.AUDIO | {".txt"}
OTHER_AUDIO = {".aac", ".aifc", ".caf"}     # these become WAV files
MOST = 4 << 30                   # bytes of one file you drop on the window
POUR = 32 << 20                  # and of one piece of a practice mix
PARTS = ("sections:", "tempo changes:", "arrangement:")
LOOKS = {"theme": ("stage", "desk", "colour"), "views": ("arr", "ses", "both"), "tab": ("views", "focus"),
         "layout": ("shared", "songs"), "busses": ("", *busses.KINDS)}      # the first is the usual one
SAVED = {"play in", "transpose", "click", "cues", "after", "leave out", "loop", "tracks", "timecode",
         "my cues", "new tracks", "loops"}     # settings the app may change


class Refused(Exception):
    """Something the window should show as it is."""


def plain(text, what, limit=200):
    if not isinstance(text, str) or len(text) > limit or re.search(r"[\r\n\x00]", text):
        raise Refused(f"I can't use that {what}.")
    return text.strip()


# ------------------------------------------------------------ song files

def draft(folder, view=None):
    """(the song.txt that 'new' would write, whether its sections are placeholders). Writes nothing there."""
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / folder.name
        copy.mkdir()
        for path in folder.rglob("*"):               # the same tree, as links
            spot = copy / path.relative_to(folder)
            if path.is_dir():
                spot.mkdir(parents=True, exist_ok=True)
            elif path.name.lower() != "song.txt":
                spot.parent.mkdir(parents=True, exist_ok=True)
                spot.symlink_to(path)
        with contextlib.redirect_stdout(io.StringIO()):
            sb.new_song(copy, view)
        text = (copy / "song.txt").read_text(encoding="utf-8")
    return text, "# Name and number of bars." in text


def save_song(folder, settings, order=None, also=()):
    """Change only these settings and, if `order` is given, the Arrangement. [] removes it. `also` has more settings that may change."""
    path = folder / "song.txt"
    lines = (path.read_text(encoding="utf-8-sig") if path.exists() else draft(folder)[0]).splitlines()
    code = [re.sub(r"(^|\s)#(\s.*|$)", "", x).strip().lower() for x in lines]
    first = next((i for i, x in enumerate(code) if x in PARTS), len(lines))
    top, rest = lines[:first], lines[first:]
    for name, value in settings.items():
        if name not in SAVED and name not in also:
            raise Refused(f"I can't change '{name}'.")
        value = plain(str(value), name, 50000 if name == "loops" else 5000)
        if name == "timecode":
            value = sb.timecode_tools().parse(value, "This song")
        hits = [i for i, x in enumerate(top)
                if re.sub(r"(^|\s)#(\s.*|$)", "", x).partition(":")[0].strip().lower() == name]
        for i in reversed(hits[:-1] if value or name == "play in" else hits):
            del top[i]
        if hits and (value or name == "play in"):
            top[hits[-1] - (len(hits) - 1)] = f"{name}: {value}".rstrip()
        elif value:
            at = max((i + 1 for i, x in enumerate(top) if x.strip()), default=0)
            top.insert(at, f"{name}: {value}")
    if order is not None:
        names = [plain(x, "section", 5000) for x in order]
        kept, inside = [], False
        for x in rest:
            low = re.sub(r"(^|\s)#(\s.*|$)", "", x).strip().lower()
            if low in PARTS:
                inside = low == "arrangement:"
            if not inside:
                kept.append(x)
        while kept and not kept[-1].strip():
            kept.pop()
        rest = kept + (["", "Arrangement:"] + names if names else [])
    write(path, "\n".join(top + rest) + "\n")
    return path


def at_tempo(text, ratio):
    """A song.txt with every tempo in its sections and tempo changes this much faster."""
    out, part = [], ""
    for x in text.splitlines():
        code = re.sub(r"(^|\s)#(\s.*|$)", "", x)
        part = code.strip().lower() if code.strip().lower() in PARTS else part
        if part in ("sections:", "tempo changes:"):
            x = re.sub(r"(?<=\s@)[\d.]+", lambda m: f"{round(float(m[0]) * ratio, 3):g}", code) + x[len(code):]
        out.append(x)
    return "\n".join(out) + "\n"


def take_over(folder, name, changes, songs):
    """Write what you changed in a song's Ableton set into its song.txt. `name` is what a setlist calls the song."""
    path, changes = folder / "song.txt", dict(changes)
    was = path.read_text(encoding="utf-8-sig")
    if "arrangement" in changes:                     # it says what plays from the first bar on
        changes["start at"] = ""
    for one, other in (("play in", "transpose"), ("transpose", "play in")):
        if changes.get(one):
            changes[other] = ""
    old, want = sb.read_song(folder, songs=songs), sb.read_setlist(Path("your song"), songs, sync.line(name, changes))[0]
    order = [x.strip() for x in changes.pop("arrangement").split(";") if x.strip()] if "arrangement" in changes else None
    if "bpm" in changes:                             # the stems stay what they are, and everything in the song follows
        changes["original bpm"] = f"{want.original_bpm:g}"
    gist = lambda s: (s.bpm, s.original_bpm, s.transpose, s.loop, s.after, s.left_out, s.count_in,
                      [(s.known[t.i].name, s.known[t.i].beats, *t[1:]) for t in s.order], [at for at, _ in s.tempos])
    try:
        if "bpm" in changes:
            write(path, at_tempo(was, want.bpm / old.bpm))
        save_song(folder, changes, order, also=("bpm", "original bpm", "start at", "count-in"))
        got = sb.read_song(folder, songs=songs)
        if gist(got) != gist(want) or any(abs(a - b) > 0.01 for (_, a), (_, b) in zip(got.tempos, want.tempos)):
            raise Refused("I couldn't write what you changed in Ableton into song.txt, so I left it as it was.")
    except BaseException:
        write(path, was)
        raise


def told(changes, before):
    """What you changed in a song's Ableton set, in a few words each."""
    says = {"arrangement": lambda v: "sections in another order", "bpm": "{} BPM".format, "play in": "the key of {}".format, "transpose": "{} semitones from the recording".format,
            "leave out": lambda v: "without " + v.replace("; ", ", "), "after": lambda v: "a stop at the end" if v == "stop" else "no stop at the end",
            "loop": lambda v: "no click loop after it" if v == "none" else f"a click loop of {v} after it", "count-in": "a count-in of {} bars".format}
    return [say(changes[k]) for k, say in says.items() if changes.get(k) and before.get(k) != changes[k]]


def map_in(text):
    """What the map window shows of a song.txt: its settings, and [name, bars, tempo or time changes] rows."""
    found, rows, changes, part = settings_in(text), [], 0, ""
    for _, line in sb.clean_lines(None, text):
        if line.lower() in PARTS:
            part = line.lower()
        elif part == "sections:":
            m = sb.SECTION.fullmatch(line)
            if m:
                rows.append([m["name"].strip(), int(m["bars"]), m["extra"].strip()])
        elif part == "tempo changes:":
            changes += 1
    return {"title": found.get("title", ""), "bpm": found.get("bpm", ""), "time": found.get("time") or "4/4", "key": found.get("key", ""),
            "count": found.get("count-in") or "1", "rows": rows, "changes": changes}


def move_cues(text, old, new, was):
    """Your own cues once the sections are `new`. `was` says which of the `old` ones each of them is, if any."""
    kept, lost = [], []
    for part in filter(None, (x.strip() for x in text.split(";"))):
        m = sb.PLACED.fullmatch(part)
        try:
            i = sb.find_section(m["section"], [sb.Section(n, 1, (4, 4)) for n in old], "")
            name = new[was.index(i)]
        except (sb.BuildError, TypeError, ValueError):
            lost.append(m["say"].strip() if m else part)
            continue
        nth = sum(n.lower() == name.lower() for n in new[:was.index(i) + 1])
        kept.append(f"{m['say'].strip()} @ {name}" + (f" #{nth}" if nth > 1 else "")
                    + (f" bar {m['bar']}" if m["bar"] else "") + (f" beat {m['beat']}" if m["beat"] else ""))
    return kept, lost


def move_tracks(text, old, new, was):
    """The same for your own empty tracks. One whose section is gone is for the whole song."""
    names = [[sb.Section(n, 1, (4, 4)) for n in some] for some in (old, new)]
    def moved(part):
        track, at, where = part.rpartition(" @ ")
        with contextlib.suppress(sb.BuildError, ValueError):
            return f"{track.strip()} @ {sb.label_of(was.index(sb.find_section(where, names[0], '')), names[1])}" if at else part
        return track.strip()
    return "; ".join(moved(x.strip()) for x in text.split(";") if x.strip())


def extras_in(lines, own=()):
    """The names of the sections in an Arrangement's lines that aren't among its `own`: 'Break empty 4 bars' and 'Chorus from Way Maker'."""
    found, own = {}, {x.lower() for x in own}
    for x in lines:
        x = re.sub(r"(^|\s)#(\s.*|$)", "", x).strip()
        while True:
            fade, loud, less = sb.FADE.search(x), sb.WITH.fullmatch(x), sb.WITHOUT.fullmatch(x)
            if fade:
                x = x[:fade.start()]
            elif loud and sb.changes_in(loud["levels"], "") or less and x.lower() not in own:
                x = (loud if loud and sb.changes_in(loud["levels"], "") else less)["name"]
            else:
                break
        m = sb.EMPTY.fullmatch(x)
        if m:
            found.setdefault(m["name"].lower(), m["name"])
        elif lent := sb.lent_in((sb.PLAYS.fullmatch(x) or {"name": x})["name"]) if re.sub(r"\s+#\d+$", "", x.lower()) not in own else None:
            name = sb.lent_name(*lent)
            found.setdefault(name.lower(), name)
    return list(found.values())


def same_rows(old, new):
    """Which old section each new one is, going by the name, when the window didn't say."""
    left = list(enumerate(n.lower() for n in old))
    out = []
    for n in new:
        hit = next((x for x in left if x[1] == n.lower()), None)
        out.append(hit[0] if hit else None)
        left = [x for x in left if x is not hit]
    return out


def write_map(path, ask, songs=None):
    """Put the window's song, tempo, key and sections in song.txt. Everything else in it stays. Returns what had to go."""
    rows, names, came = [], [], []                   # `came`: the section it was before, counted from 0
    for name, bars, rest, *before in ask["rows"]:
        name, rest = re.sub(r"\s+", " ", plain(name, "section name", 80)), plain(rest, "section", 80)
        m = sb.SECTION.fullmatch(f"{name} {int(bars)} {rest}".strip())
        if not m or m["name"].strip() != name or name.startswith((">", "#")) or " #" in name or name.lower() + " 1" in PARTS \
                or not 1 <= int(bars) <= 999:
            raise Refused(f"I can't use the section '{name}' with {bars} bars. Give it a name and at least 1 bar.")
        rows.append(f"{name} {int(bars)} {rest}".strip())
        names.append(name)
        came.append(before[0] if before and isinstance(before[0], int) else None)
    if not rows:
        raise Refused("Add at least one section.")
    fresh = {k: plain(str(ask[k]), k, 100) for k in ("title", "bpm", "time", "key", "count")}
    if any(re.search(r"(^|\s)#", v) for v in fresh.values()):
        raise Refused("Leave out the # sign, because song.txt uses it for notes.")
    fresh["count-in"] = fresh.pop("count")
    old = path.read_text(encoding="utf-8-sig") if path.exists() else ""
    if not fresh["title"] or not fresh["bpm"]:
        raise Refused("Fill in the song title." if not fresh["title"] else "Fill in the BPM.")
    top, parts, part = [], {}, ""
    for line in old.splitlines():
        code = re.sub(r"(^|\s)#(\s.*|$)", "", line).strip().lower()
        if code in PARTS:
            part = code
            parts.setdefault(part, [])
        elif part:
            parts[part].append(line)
        elif code.partition(":")[0].strip() not in fresh:
            top.append(line)
    was = settings_in(old)
    if was.get("bpm") and not was.get("original bpm") and was["bpm"] != fresh["bpm"] and "stem lead-in" in was:
        top.append(f"original bpm: {was['bpm']}")        # the stems were recorded at that tempo
    if not fresh["key"]:
        top = [x for x in top if x.partition(":")[0].strip().lower() != "play in"]
    while top and not top[-1].strip():
        top.pop()
    gone, old_names = [], [r[0] for r in map_in(old)["rows"]]
    if not any(len(r) > 3 for r in ask["rows"]):
        came = same_rows(old_names, names)
    more = extras_in(parts.get("arrangement:", []), old_names)       # cues and loops can be in those too
    came += range(len(old_names), len(old_names) + len(more))
    recorded = len(old_names), len(names)
    old_names, names = old_names + more, names + more
    if was.get("my cues"):
        kept, lost = move_cues(was["my cues"], old_names, names, came)
        top = [x for x in top if x.partition(":")[0].strip().lower() != "my cues"] + [f"my cues: {'; '.join(kept)}"] * bool(kept)
        gone += [lost] * bool(lost)                  # a list is cues
    if " @ " in was.get("new tracks", ""):
        top = [x for x in top if x.partition(":")[0].strip().lower() != "new tracks"] + [f"new tracks: {move_tracks(was['new tracks'], old_names, names, came)}"]
    if was.get("loops"):
        kept, lost = sounds.moved(was["loops"], old_names, names, came, recorded)
        top = [x for x in top if x.partition(":")[0].strip().lower() != "loops"] + [f"loops: {kept}"] * bool(kept)
        gone += [tuple(lost)] * bool(lost)           # and these are loops
    head = [f"{k}: {v}".rstrip() for k, v in fresh.items()] + [x for x in top if x.strip()]
    try:
        while True:
            text = head + ["", "Sections:"] + rows
            for part in ("tempo changes:", "arrangement:"):
                lines = [x for x in parts.get(part, []) if x.strip()]
                if lines:
                    text += ["", part.capitalize()] + lines
            write(path, "\n".join(text) + "\n")
            try:
                song = sb.read_song(path.parent, songs=songs)
                if fresh["key"]:
                    sb.key_number(fresh["key"])
                if song.lost_loops:                  # they only played in bars their section doesn't have any more
                    kept = sounds.said(song.loops, song.known, len(song.sections))
                    head = [x for x in head if not x.startswith("loops:")] + [f"loops: {kept}"] * bool(kept)
                    gone.append(tuple(song.lost_loops))
                    song.lost_loops = []
                    write(path, "\n".join([*head, "", "Sections:", *text[text.index("Sections:") + 1:]]) + "\n")
                if song.misplaced:                   # their section is shorter now
                    kept = [x.strip() for x in settings_in("\n".join(text)).get("my cues", "").split(";") if x.strip() not in song.misplaced]
                    head = [x for x in head if not x.startswith("my cues:")] + [f"my cues: {'; '.join(kept)}"] * bool(kept)
                    gone.append([x.partition("@")[0].strip() for x in song.misplaced])
                    song.misplaced = []
                    write(path, "\n".join([*head, "", "Sections:", *text[text.index("Sections:") + 1:]]) + "\n")
                return song, gone
            except sb.BuildError:                    # the order or tempo changes were for the old sections
                extra = next((p for p in ("arrangement:", "tempo changes:") if parts.get(p)), None)
                if extra is None:
                    raise
                del parts[extra]
                gone.append(extra[:-1])
    except BaseException:
        if old:
            write(path, old)
        elif path.exists():
            path.unlink()
        raise


def settings_in(text):
    """{name: value} for the settings above a song.txt's sections."""
    found = {}
    for line in text.splitlines():
        name, colon, value = re.sub(r"(^|\s)#(\s.*|$)", "", line).strip().partition(":")
        if (name + colon).lower() in PARTS and not value:
            break
        if colon:
            found[name.strip().lower()] = value.strip()
    return found


def switch(folder, view):
    """Take a song's audio from the other view of its Ableton set. Each view keeps its own sections."""
    path = folder / "song.txt"
    old = path.read_text(encoding="utf-8-sig") if path.exists() else ""
    now = sb.audio_view(path) if old else None
    if now == view:
        return
    spare = lambda v: folder / f"song from {v}.txt"
    new = spare(view).read_text(encoding="utf-8-sig") if spare(view).exists() else draft(folder, view)[0]
    if view == "session" and settings_in(new).get("audio from", "").lower() != "session":
        new = "audio from: session\n" + new
    stems = sb.find_stems(pieces.audio(folder) if view == "session" else folder)      # before anything changes
    was, own = settings_in(old), settings_in(new)
    if old:
        write(spare(now), old)
    for name in ("title", "key"):
        if was.get(name) and not own.get(name):
            new = re.sub(rf"(?im)^{name}\s*:.*\n", "", new)
            new = f"{name}: {was[name]}\n{new}"
    write(path, new)
    if old:                                          # what you chose for the song goes with it
        names = {n.lower() for label, p in stems for n in (label, p.name, p.stem)}
        out = [x.strip() for x in was.get("leave out", "").split(";") if x.strip().lower() in names]
        keep = {k: was.get(k, "") for k in ("play in", "transpose", "after", "loop")}
        routes = [x.strip() for x in was.get("tracks", "").split(";") if re.split("[=>]", x)[0].strip().lower() in names]
        try:
            sb.read_routes(stems, "; ".join(routes), path)
        except sb.BuildError:
            routes = []
        save_song(folder, {**keep, "leave out": "; ".join(out), "tracks": "; ".join(routes)})


def write(path, text):
    """Replace a file in one step, so a crash can't leave half of it."""
    spare = path.with_name(f".{path.name}.{os.getpid()}.part")
    spare.write_text(text, encoding="utf-8")
    os.replace(spare, path)


def away(path, now=None):
    """Whether macOS only has the file's name here, and Dropbox would have to download it first."""
    with contextlib.suppress(OSError):
        return bool(getattr(now or os.stat(path), "st_flags", 0) & 0x40000000)
    return False


def peaks(path, x, count=800):
    """How loud the file is at `count` even steps, 0 to 1. `x` is where its samples are."""
    start, frame, bits, frames = (int(x[k]) for k in ("start", "frame", "bits", "frames"))
    size, little = bits // 8, bool(x["little"])
    if size not in (2, 3, 4) or not size <= frame <= 1024 or frames < 1:
        raise Refused("I can't draw that file.")
    out, read = [], 2048
    with open(path, "rb") as f:
        for i in range(count):
            f.seek(start + i * frames // count * frame)
            block, top = f.read(read * frame), 0
            for at in range(0, len(block) - frame + 1, 32 * frame):
                raw = block[at:at + size]
                value = (struct.unpack("<f" if little else ">f", raw)[0] if x.get("float") else
                         int.from_bytes(raw, "little" if little else "big", signed=True) / (1 << bits - 1))
                top = max(top, abs(value))
            out.append(round(min(1.0, top), 3) if top == top else 0)
    return out


APPS = [Path("/Applications"), Path.home() / "Applications"]


@functools.lru_cache(1)
def lives():
    """[(version, name)] of each Ableton Live on this Mac, the newest last. None when I can't look."""
    if not MAC:
        return None
    out = []
    for path in [p for apps in APPS for p in apps.glob("Ableton Live*.app")]:
        with contextlib.suppress(OSError, ValueError, KeyError, plistlib.InvalidFileException):
            about = plistlib.loads((path / "Contents" / "Info.plist").read_bytes())
            out.append((number(about["CFBundleShortVersionString"]), path.stem))
    return sorted(x for x in out if x[0])


def number(version):
    """(12, 4) for 'Ableton Live 12.4.17', or () if there's none."""
    found = re.search(r"\d+\.\d+", version)
    return tuple(int(x) for x in found[0].split(".")) if found else ()


def fits(live):
    """Whether the Live on this Mac can open what this template makes: a set doesn't open in an older Live than it was saved in."""
    have, need = lives(), number(live.version)
    if have is None or not need:
        return []
    if not have:
        return [["Note", "I can’t find Ableton Live in your Applications folder. You can build sets here, and open them on a Mac that has it"]]
    if have[-1][0] < need:
        return [["Fix", "Update Ableton Live. This template was saved by Live %d.%d, and yours is %d.%d, which can’t open it" % (*need, *have[-1][0])]]
    return []


def template_report(path):
    try:
        live = sb.LiveSet(path)
    except sb.BuildError as e:
        return {"error": str(e)}
    names = [live.name(t) for t in live.tracks]
    flagged = lambda kind, flag: (any(sb.kind(n) == kind for n in names), any(flag in n for n in names))
    checks = [*fits(live), ["Ready", "STEM track with an audio clip, copied for any new stem"]]
    checks.append(["Ready", "SECTIONS track, filled with a clip for each section"]
                  if live.sections is not None and live.midi_pattern is not None else
                  ["Fix", "Add a MIDI clip to any MIDI track, so SECTIONS can be filled"] if live.sections is not None else
                  ["Optional", "Add a MIDI track named SECTIONS to get a clip for each section"])
    checks.append(["Optional", "Add an audio track named TEMPO to lead the tempo without being heard"] if live.tempo is None else
                  ["Fix", "Set TEMPO's output to Sends Only, or you'll hear the click twice"] if live.tempo_is_heard() else
                  ["Ready", "TEMPO track, silent, leads the tempo with a copy of the click"])
    if live.timecode is not None:
        checks.append(["Ready", f"{live.name(live.timecode)} track, on a bus of its own when you turn on timecode in Settings"])
    for kind, flag, label, why in (("click", "+CLICK", "Click", "so AbleSet knows it is the click"),
                                   ("cues", "+GUIDE", "Guide", "so AbleSet mutes it when you jump or loop")):
        there, marked = flagged(kind, flag)
        if there:
            checks.append(["Ready", f"{label} track is marked {flag}"] if marked else
                          ["Rename", f"Add {flag} to the end of your {label} track's name, {why}"])
    cues, flows = tools.CUES in names, bool(live.flows)
    checks.append(["Ready", f"{tools.CUES} track, with a clip for each spoken cue in Session View"] if cues else
                  ["Optional", "Add a track of spoken cues, to call sections on the fly"])
    checks.append(["Ready", f"Looping clicks at {len(live.flows['tempos'])} tempos, placed after the last song"] if flows else
                  ["Optional", "Add looping clicks for each BPM, in 4/4 and 6/8 folders in Arrangement View"])
    scenes, lanes = tools.tempo_scenes(live), tools.missing_lanes(live)
    checks.append(["Ready", f"BPM clicks in Session View too, a scene for each of {scenes} tempos"] if scenes else
                  ["Optional", "Add a scene for each BPM in Session View"])
    checks.append(["Ready", "Groups for drones, textures, loops and percussion"] if not lanes else
                  ["Optional", f"Add {'a group' if len(lanes) == 1 else 'groups'} for {' and '.join(', '.join(lanes).rsplit(', ', 1))}, to drop your own on".replace("perc,", "percussion,")])
    bus = busses.Busses(live)
    groups = []
    for g in live.tracks.findall("GroupTrack"):
        if live.is_tool(g):
            continue
        n = sum(1 for t in live.tracks if t.find("TrackGroupId") is not None
                and t.find("TrackGroupId").get("Value") == g.get("Id"))
        if n:
            groups.append([live.name(g), n])
    rows = [track_row(live, t) for t in [*live.tracks, live.main]]
    # Where a stem with the same name as a template track goes: capitalised tracks first, like the builder.
    inside = {g.get("Id"): live.name(g) for g in live.groups()}
    homes = {}
    for t in sorted((t for t in live.originals if not live.is_texture(t)), key=lambda t: live.name(t).islower()):
        homes.setdefault(" ".join(sb.track_key(live.name(t))), inside.get(live.parent(t), ""))
    called, kept = (lambda g: live.name(found) if (found := live.named_group(g)) is not None else g), sb.kept_groups(path)
    return {"version": live.version, "checks": checks, "groups": groups, "cues": cues, "flows": flows, "scenes": scenes, "missing": lanes, "more": tools.missing_lanes(live, sounds.MORE),
            "busses": {"kind": bus.kind(), "of": bus.now(), "names": bus.names(), "list": bus.shown(), "groups": bus.rows(),
                       "lanes": [live.name(g) for g in bus.groups() if sounds.lane_in(live.name(g))], "spare": [live.name(g) for g in bus.groups() if tools.spare_group(live, g)]},
            "stems": {name: called(g) for name, g in kept.get("stems", {}).items()}, "renamed": {old.lower(): called(old) for old in kept.get("renamed", {})},
            "homes": {f: live.name(g) for f, _ in sb.FAMILIES for g in [live.home_group(f)] if g is not None}, "picks": {f: called(g) for f, g in live.picks.items()},
            "auto": {f: live.name(g) for f, _ in sb.FAMILIES for g in [live.home_group(f, {})] if g is not None},
            "tracks": homes, "rows": rows, "loops": sounds.shown(live, path.parent)}


def track_row(live, track):
    """How a track of the template looks in the window."""
    value = lambda path: getattr(track.find(path), "attrib", {}).get("Value", "")
    out, inside = value("DeviceChain/AudioOutputRouting/UpperDisplayString"), live.parent(track)
    if out == "Sends Only":                          # say which, the buses are what you'd want to know
        buses = [live.name(t) for t in live.tracks.findall("ReturnTrack")]
        on = [n for n, send in zip(buses, track.iterfind("DeviceChain/Mixer/Sends/TrackSendHolder"))
              if float(getattr(send.find("Send/Manual"), "attrib", {}).get("Value", 0)) > .0004]
        out = ", ".join(on) or "Nowhere"
    level = float(value("DeviceChain/Mixer/Volume/Manual") or 1)
    return {"id": track.get("Id") or "main", "in": "" if inside == "-1" else inside, "name": live.name(track),
            "kind": track.tag.replace("Track", "").replace("Midi", "MIDI").replace("Return", "Bus").replace("Master", "Main"),
            "color": int(value("Color") or value("ColorIndex") or 13), "out": "" if out == "Group" else "Main" if out == "Master" else out,
            "level": round(20 * math.log10(level), 1) if level > .0004 else None, "off": value("DeviceChain/Mixer/Speaker/Manual") == "false"}


def what_changed(was, now):
    """What you did to the template's tracks, in words."""
    before, after = ({r["id"]: r for r in rows} for rows in (was, now))
    some = lambda names: ", ".join(names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")
    both = [(before[i], r) for i, r in after.items() if i in before]
    renamed = [f"{a['name']} to {b['name']}" for a, b in both if a["name"] != b["name"]]
    other = [b["name"] for a, b in both if {**a, "name": ""} != {**b, "name": ""}]
    order = [i for i in before if i in after] != [i for i in after if i in before]
    said = [("Added ", [r["name"] for i, r in after.items() if i not in before]),
            ("Removed ", [r["name"] for i, r in before.items() if i not in after]), ("Renamed ", renamed), ("Changed ", other)]
    return " ".join([head + some(names) + "." for head, names in said if names] + ["The order changed."] * order) or \
        "The tracks are the same."


# ------------------------------------------------------------ the server's work

def lend_sounds(base, places):
    """Have this folder use your folder for clicks and cues, and if it's new, what you picked from there."""
    want, path = places.get("library"), base / "Sounds" / "sounds.json"
    if not isinstance(want, str):
        return
    try:
        was = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        was = None
    now = was if isinstance(was, dict) else {}
    if now.get("library", "") != want:
        picks = places.get("picks") if want and was is None and isinstance(places.get("picks"), dict) else {}
        path.parent.mkdir(parents=True, exist_ok=True)
        write(path, json.dumps({**picks, **now, "library": want}))


class Desk:
    """What the window can ask for. `base` is the folder with session_builder.py in it."""

    def __init__(self, base):
        self.base, self.songs = base, base / "Songs"
        self.lock = threading.Lock()
        self.seen = 0                                # when a window last asked for something
        self.busy = 0
        self.built = set()                           # the sets this window may open
        self.reading, self.joining = threading.Lock(), threading.Lock()
        self.gate = threading.Semaphore(4)
        self.takes = None                            # the guide or the file you're cutting cues from
        self.last = (None, None)                     # the set read last: (what it looked like, the set)
        self.report, self.rows = (None, None), None  # the same for the template
        self.news, self.peeking = None, threading.Lock()     # what changed in it while the app was open
        self.offered = None                          # the set you may want for a template
        with contextlib.suppress(OSError):           # sets you built before belong to this one
            if not sb.kept_templates(base / "template.als"):
                sb.keep_template(base / "template.als")
        self.coming, self.missed = {}, set()         # stems on their way from Dropbox, and ones that didn't come
        self.fetching = threading.Lock()
        self.url, self.menu = "", None               # this app's address, and its menu bar icon
        self.unsaved, self.latest = False, None      # what the window says, and the set built last
        try:
            self.added = [x for x in json.loads((HOME / "folders.json").read_text())
                          if isinstance(x.get("path"), str)]
        except (OSError, ValueError, AttributeError):
            self.added = []
        self.mixer, self.mixing = mixes.Mixes(), threading.Lock()
        self.church = church.Planning(church.Keychain() if MAC and not os.environ.get("SESSION_APP_HOME") else
                                      church.KeyFile(HOME / "planning.key"), HOME / "planning.json")
        self.lengths = {}                            # of your own audio
        self.sought = set()                          # the folders of songs where I looked for clicks and cues
        self.own, self.labels, self.heard_of = [], {}, set()      # the template's loops, what I know of your files, and the ones to play
        self.shelves = {"folders": [], "liked": []}
        with contextlib.suppress(OSError, ValueError, AttributeError, TypeError):
            got = json.loads((HOME / "loops.json").read_text())
            self.shelves = {k: [x for x in got.get(k, []) if isinstance(x, str)] for k in self.shelves}
        try:
            self.places = json.loads((HOME / "settings.json").read_text())
            self.places = {k: v for k, v in self.places.items()
                           if k in ("own", "songs", "sets", "library", "picks") or v in LOOKS.get(k, ())}
        except (OSError, ValueError, AttributeError):
            self.places = {}
        lend_sounds(base, self.places)
        sb.use_sounds(base)
        if "library" not in self.places and sb.library():        # a folder you picked in Terminal, or on another Mac
            self.keep_places({**self.places, "library": sb.sounds["library"]})

    # Where finished sets go. Songs go into their own folder unless you pick one folder for all.
    def usual(self, which):
        return self.base / ("Builds" if which == "songs" else "Setlist Builds")

    def place(self, which, folder=None):
        if which == "songs" and self.places.get("own", True) and folder:
            return folder / sb.EDITS
        picked = self.places.get(which)
        if picked and not Path(picked).is_dir():
            raise Refused(f"The folder for your builds isn't there: {picked}. Connect its drive, or change it in Settings.")
        return Path(picked) if picked else self.usual(which)

    def looks(self):
        return {what: self.places.get(what, known[0]) for what, known in LOOKS.items()}

    def keep_places(self, places):
        if places != self.places:
            self.places = places
            HOME.mkdir(parents=True, exist_ok=True)
            write(HOME / "settings.json", json.dumps(places))

    def settings(self, ask):
        """Change where sets go or how the window looks, and say how things are now."""
        places = dict(self.places)
        for what, known in LOOKS.items():
            if what in ask:
                if ask[what] not in known:
                    raise Refused("I don't know that look.")
                places[what] = ask[what]
        if "own" in ask:
            places["own"] = bool(ask["own"])
        for which in ("songs", "sets"):
            if ask.get("usual") == which:
                places.pop(which, None)
            if ask.get("choose") == which:
                picked = pick_folder(f"Choose where your {'song' if which == 'songs' else 'setlist'} builds go")
                if picked:
                    path = Path(os.path.abspath(picked))
                    for root in [self.songs] + [Path(x["path"]) for x in self.added]:
                        if path == root or root in path.parents:
                            raise Refused("That's inside your song folders, where builds would look like songs. "
                                          "Pick a folder outside them.")
                    places[which] = str(path)
        self.keep_places(places)
        return {"own": places.get("own", True), "home": str(self.base), **self.looks(),
                **{w: {"path": str(places.get(w) or self.usual(w)), "usual": w not in places}
                   for w in ("songs", "sets")}}

    # Only files under the song folders can be read, whatever the window asks for,
    # the ones joined from their Session View clips, and your own audio.
    def readable(self, text):
        path, joined = Path(os.path.abspath(plain(text, "path", 4000))), pieces.CACHE / "Session audio"
        if joined in path.parents and path.suffix.lower() == ".wav" or str(path) in self.heard_of or self.base / "Audio" in path.parents:
            return path                              # the second are loops the window was told about
        return self.allowed(text)

    def allowed(self, text):
        path = Path(os.path.abspath(plain(text, "path", 4000)))
        for root in [self.songs] + [Path(x["path"]) for x in self.added]:
            if path == root or root in path.parents:
                return path
        raise Refused("That isn't in one of your song folders.")

    def folder(self, text):
        path = self.allowed(text)
        if not path.is_dir() or path == self.songs:
            raise Refused(f"The song folder '{path.name}' isn't there any more. Press Refresh.")
        return path

    def listing(self, root, master):
        files, not_songs = [], {sb.library(), sb.pack_spot(root, True) if master else None}
        for here, folders, names in os.walk(root):
            folders[:] = sorted(d for d in folders if not d.startswith(".") and d.lower() not in
                          ("builds", "backup", "setlist builds", sb.EDITS.lower()) and Path(here) / d not in not_songs)
            for name in sorted(names):
                path = Path(here) / name
                if name.startswith(".") or path.suffix.lower() not in sb.AUDIO | {".txt", ".als"}:
                    continue
                with contextlib.suppress(OSError):
                    now, about = path.stat(), None
                    if name.lower() == "song.txt":   # for songs without audio, whose names say nothing
                        found = settings_in(path.read_text(encoding="utf-8-sig", errors="replace"))
                        about = [found.get("key", ""), found.get("bpm", "")]
                    files.append([path.relative_to(root).as_posix(), now.st_size, about, now.st_mtime, away(path, now)])
        return {"path": str(root), "master": master, "files": files}

    def library(self, _):
        self.songs.mkdir(exist_ok=True)
        self.sought.clear()
        roots = [self.listing(self.songs, True)]
        roots += [self.listing(Path(x["path"]), bool(x.get("master"))) for x in self.added if Path(x["path"]).is_dir()]
        sets = []
        for path in sorted((self.base / "Setlists").glob("*.txt")):
            with contextlib.suppress(OSError, UnicodeDecodeError):
                sets.append({"name": path.stem, "text": path.read_text(encoding="utf-8-sig")})
        return {"roots": roots, "setlists": sets, "songs": str(self.songs), "settings": self.settings({}),
                "template": self.template(), "song template": sb.song_template(self.base / "template.als").name,
                "audio": self.recordings(), "sections": self.saved_sections()}

    def recordings(self):
        """Your own audio, that you put on sections."""
        root = self.base / "Audio"
        return [self.recording(p) for p in sorted(root.rglob("*")) if p.suffix.lower() in sb.AUDIO
                and not any(x.startswith(".") for x in p.relative_to(root).parts) and p.is_file()] if root.is_dir() else []

    # ---- sections you saved to use again: a small text file each, that the window reads and writes

    def saved_sections(self):
        out = []
        for path in sorted((self.base / "Sections").glob("*.txt")):
            with contextlib.suppress(OSError, UnicodeDecodeError):
                out.append({"name": path.stem, "text": path.read_text(encoding="utf-8-sig")})
        return out

    def section(self, ask):
        """Save a section under this name, give it another name, or remove it. Returns all of them."""
        folder, name, was = self.base / "Sections", plain(ask["name"], "name", 80), ask.get("was")
        if not name or re.search(r'[<>:"/\\|?*]', name) or name.startswith("."):
            raise Refused("Give the section a name without any of these: / \\ : * ? \" < > |")
        path = folder / f"{name}.txt"
        with self.lock:
            if ask.get("drop"):
                if path.is_file():
                    bin = folder / "Removed"         # so a slip isn't the end of it
                    bin.mkdir(exist_ok=True)
                    os.replace(path, bin / path.name)
                return {"sections": self.saved_sections()}
            if path.exists() and not ask.get("sure") and was != name:
                raise Refused(f"You already have a section called '{name}'. Pick another name.")
            text = ask["text"]
            if not isinstance(text, str) or len(text) > 100000:
                raise Refused("That section is too long to save.")
            folder.mkdir(exist_ok=True)
            write(path, text)
            if was and was != name and re.search(r'[<>:"/\\|?*]', was) is None and (folder / f"{was}.txt").is_file():
                (folder / f"{was}.txt").unlink()
        return {"sections": self.saved_sections()}

    def recording(self, path):
        now = path.stat()
        gone, key = away(path, now), (path, now.st_size, now.st_mtime)
        if key not in self.lengths and not gone:     # how long it is, from the start of the file
            try:
                self.lengths[key] = sb.audio_info(path).seconds
            except (sb.BuildError, OSError):
                self.lengths[key] = 0
        return {"what": sounds.written(path, self.base), "path": str(path), "size": now.st_size, "time": now.st_mtime,
                "away": gone, "seconds": self.lengths.get(key, 0)}

    def keep(self, name, size, read):
        """Put audio that you dropped on the window in the Audio folder. `read` gives the next bytes of it."""
        name = re.sub(r"[/:\\]", " ", plain(name, "file name", 250)).strip().lstrip(". ")
        kind, root = Path(name).suffix.lower(), self.base / "Audio"
        with tempfile.TemporaryDirectory() as spare:
            came = Path(spare) / "in"
            with open(came, "wb") as f:
                left = size
                while left:
                    piece = read(min(left, 1 << 20))
                    if not piece:
                        raise Refused(f"'{name}' didn't come in whole. Try it again.")
                    f.write(piece)
                    left -= len(piece)
            if kind not in sb.AUDIO | OTHER_AUDIO or not Path(name).stem.strip():
                raise Refused(f"'{name}' isn't audio I can use. WAV, AIFF, MP3 and M4A files work.")
            if kind not in (".wav", ".aif", ".aiff"):          # Live and the preview both like WAV best
                kind, ready = ".wav", Path(spare) / "out.wav"
                try:
                    subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI24", str(came), str(ready)] if MAC else
                                   ["ffmpeg", "-v", "error", "-i", str(came), "-c:a", "pcm_s24le", str(ready)], capture_output=True, check=True)
                except (OSError, subprocess.CalledProcessError):
                    raise Refused(f"I can't read '{name}'. Save it as a WAV file and try again.") from None
                came = ready
            try:
                seconds = sb.audio_info(came).seconds if size else 0
            except sb.BuildError:
                raise Refused(f"I can't read '{name}'. Save it as a WAV file and try again.") from None
            if seconds <= 0:
                raise Refused(f"'{name}' has no sound in it.")
            root.mkdir(exist_ok=True)
            with self.fetching:
                for n in itertools.count(1):
                    path = root / f"{Path(name).stem.strip()}{f' {n}' if n > 1 else ''}{kind}"
                    if not path.exists():
                        part = root / f".{path.name}.part"           # Dropbox and the window only see all of it
                        shutil.move(str(came), str(part))
                        os.replace(part, path)
                        break
                    if filecmp.cmp(came, path, shallow=False):           # you dropped it before
                        break
        return self.recording(path)

    def template(self, ask=None):
        """The report on the template, read again only when the file has changed. The window says which one it `saved`."""
        path = self.base / "template.als"
        with self.peeking:
            try:
                stat = path.stat()
            except OSError:
                return {**template_report(path), **self.choices()}
            now, (then, was) = (stat.st_mtime_ns, stat.st_size), self.report
            if then == now and ask and ask.get("saved") == stat.st_mtime:
                return {"same": True}
            if then != now:
                got = template_report(path)
                own = got.pop("loops", [])
                if "error" in got and was and "error" not in was and time.time() - stat.st_mtime < 15:
                    return {**was, "saved": then[0] / 1e9, "news": self.news}     # Ableton is in the middle of saving it
                if "rows" in got:
                    if self.rows:
                        self.news = {"at": stat.st_mtime, "text": what_changed(self.rows, got["rows"])}
                    self.rows = got["rows"]          # what it was the last time I could read it
                self.report, self.own = (now, got), own
            return {**self.report[1], "saved": stat.st_mtime, "news": self.news, **self.choices()}

    def choices(self):
        """The templates you can pick from, and what you last put in a new one."""
        return {"mine": tools.mine(self.base), "want": tools.choices(tools.noted(self.base).get("want")), "parts": tools.choices({"lanes": tools.ALL_LANES})}

    def swap(self, ask):
        """Another template: one you choose, or the starter. The first time it only says what's in the set you chose, or in the one
        you have when that needs something. Nothing changes until you `use` it."""
        if not ask.get("use") and not ask.get("starter"):
            self.offered = self.base / "template.als" if ask.get("mine") else pick_set("Choose the Ableton set you use as your template")
            return {"found": tools.look_over(self.offered)} if self.offered else {}
        with self.lock:
            self.busy += 1
            try:
                if not ask.get("starter") and not self.offered:
                    raise Refused("Choose the set again.")
                if ask.get("starter"):
                    got = tools.start(self.base, ask.get("want"), plain(ask.get("name") or "", "name", 200))
                else:
                    got = {"backup": tools.adopt(self.base, self.offered, bool(ask.get("empty")))}
                self.offered = None
                self.mine_now()
            finally:
                self.busy -= 1
        return {**got, **self.which()}

    def mine_now(self):
        """The app changed the template, not you, so there's no news about it."""
        self.rows = None
        self.template()
        self.news = None

    def which(self):
        return {"template": self.template(), "song template": sb.song_template(self.base / "template.als").name}

    def templates(self, ask):
        """The templates you switch between, and the busses of the one in use."""
        do, got = ask.get("do"), {}
        with self.lock:
            self.busy += 1
            try:
                if do == "use":
                    got["name"] = tools.switch(self.base, plain(ask["file"], "file", 500))
                elif do == "save":
                    got["name"] = tools.save_as(self.base, plain(ask["name"], "name", 200))
                elif do == "remove":
                    tools.take_off(self.base, plain(ask["file"], "file", 500))
                elif do == "busses" and ask.get("kind") in busses.KINDS:
                    of = ask.get("of") or {}
                    got["backup"] = tools.set_busses(self.base, ask["kind"], {plain(k, "group", 200): plain(v, "bus", 60) for k, v in of.items()})
                elif do == "routing":
                    steps = ask.get("steps", [ask])
                    if not isinstance(steps, list) or not 0 < len(steps) <= 500:
                        raise Refused("There's nothing to change.")
                    got["backup"] = tools.edit_routing(self.base, [self.step(x) for x in steps])
                    self.report = (None, None)       # where your stems go isn't in the template itself
                else:
                    raise Refused("I don't know that one.")
                self.mine_now()
            finally:
                self.busy -= 1
        return {**got, **self.which()}

    def step(self, ask):
        """One change to your routing, with only what I know in it."""
        of = {plain(k, "group", 200): plain(v, "bus", 60) for k, v in ask["of"].items()} if isinstance(ask.get("of"), dict) else None
        if ask.get("kind") in busses.KINDS:
            return {"kind": ask["kind"], **({"of": of} if of else {})}
        if of:
            return {"of": of}
        if "stem" in ask or "family" in ask:
            stem, family, group = self.stem_ask({**ask, "group": ask.get("to")})
            return {**({"stem": stem} if stem else {"family": family}), "to": group}
        what = "bus" if "bus" in ask else "group"
        return {what: plain(ask[what], what, 200), **{k: True for k in ("add", "remove") if ask.get(k)}, **({"level": ask["level"]} if "level" in ask else {}),
                **{k: plain(ask[k], "name", 200) for k in ("rename", "out", "to") if isinstance(ask.get(k), str)}}

    def stem_ask(self, ask):
        """(stem, kind of instrument, group) that you say something about."""
        stem, family, group = plain(ask.get("stem") or "", "name", 100), ask.get("family"), plain(ask.get("group") or "", "group", 200)
        if stem and (sb.kind(stem) != "stem" or not sb.words(stem)):
            raise Refused("Your click and your cues have places of their own." if sb.words(stem) else "Use letters or numbers in the name.")
        if not stem and family not in dict(sb.FAMILIES):
            raise Refused("I don't know that kind of instrument.")
        return stem, family, group

    def groups(self, ask):
        """Where you say a kind of instrument goes, in every song you build from now on, or a stem of one name. '' lets the app choose."""
        stem, family, group = self.stem_ask(ask)
        with self.lock:
            kept = sb.kept_groups(self.base / "template.als")
            tools.send_stems(kept, group, stem, family)
            write(self.base / "groups.json", json.dumps({k: v for k, v in kept.items() if v}, indent=1))
            self.report = (None, None)
            news, got = self.news, self.template()
            self.news = news
        return {"template": {**got, "news": news}}

    def practice(self, _):
        """A song to try things with, made on this computer."""
        with self.lock:
            return {"path": str(made_up.write(self.songs))}

    def loops(self, ask):
        """Every loop you can put under a song, from the template and your folders. It can change those, and what you like, first."""
        kept = {k: list(v) for k, v in self.shelves.items()}
        if ask.get("like"):
            name = plain(ask["like"], "loop", 5000)
            kept["liked"] = [x for x in kept["liked"] if x != name] + [name] * bool(ask.get("on"))
        if ask.get("drop"):
            kept["folders"] = [x for x in kept["folders"] if x != ask["drop"]]
        if ask.get("add"):
            picked = pick_folder("Choose a folder with loops or samples")
            if picked and os.path.abspath(picked) not in kept["folders"]:
                kept["folders"].append(os.path.abspath(picked))
        if kept != self.shelves:
            self.shelves = kept
            HOME.mkdir(parents=True, exist_ok=True)
            write(HOME / "loops.json", json.dumps(kept))
        self.template()
        own, known = [], {}
        for x in self.own:
            for path, *_ in x["rows"].values():
                if path not in known:
                    known[path] = self.on_disk(Path(path))
            files = {path: known[path] for path, *_ in x["rows"].values()}
            own.append({**x, "missing": bool(files) and not any(files.values()), "files": {p: f for p, f in files.items() if f}})
        files, folders, more = [], [], tuple(lane for lane in self.lanes() if lane in sounds.MORE)
        for name, root, sure in self.sample_folders():
            n = len(files)
            for path in sounds.listing(root, sure) if root.is_dir() else []:
                if str(path) in known or not (now := self.on_disk(path)):
                    continue
                known[str(path)] = now
                files.append({**self.labelled(path, root, more), "from": len(folders), "size": now[0], "time": now[1], "away": now[2]})
            folders.append({"name": name, "path": str(root), "count": len(files) - n, "there": root.is_dir(), "mine": str(root) in kept["folders"]})
        self.heard_of = {os.path.abspath(p) for p, now in known.items() if now}
        got = {"own": own, "files": files, "folders": folders, "liked": kept["liked"], "groups": self.lanes()}
        got["stamp"] = hashlib.sha256(json.dumps(got).encode()).hexdigest()[:16]
        return {"stamp": got["stamp"], "same": True} if ask.get("stamp") == got["stamp"] else got

    def sample_folders(self):
        """(name, folder, whether everything in it counts as a loop)"""
        splice = Path.home() / "Splice"
        yield "Splice", splice / "sounds" if (splice / "sounds").is_dir() else splice, False
        yield "Loops folder", self.base / "Loops", True
        for path in self.shelves["folders"]:
            yield Path(path).name, Path(path), True

    def lanes(self):
        """The template's group for each kind of loop. There are four, and the others you have."""
        names = [n for n, _ in (self.report[1] or {}).get("groups", [])]
        found = {sounds.lane_in(n): n for n in reversed(names)}
        return {lane: found.get(lane, lane) for lane in (*sounds.LANES, *sounds.MORE) if lane in sounds.LANES or lane in found}

    def labelled(self, path, root, more):
        if (path, root, more) not in self.labels:    # reading thousands of names again would hold up the window
            self.labels[path, root, more] = sounds.about(path, root, self.base, more)
        return self.labels[path, root, more]

    @staticmethod
    def on_disk(path):
        with contextlib.suppress(OSError, ValueError):
            now = path.stat()
            return [now.st_size, now.st_mtime, away(path, now)] if path.is_file() else None

    def remember(self):
        HOME.mkdir(parents=True, exist_ok=True)
        write(HOME / "folders.json", json.dumps(self.added))

    def choose(self, ask):
        master = bool(ask.get("master"))
        picked = pick_folder("Choose the folder that holds all your songs" if master else "Choose a song's folder")
        if not picked:
            return {}
        path = Path(os.path.abspath(picked))
        found = any(Path(n).suffix.lower() in sb.AUDIO for n, *_ in self.listing(path, master)["files"])
        if found and path != self.songs and self.songs not in path.parents:
            self.added = [x for x in self.added if x["path"] != str(path)] + [{"path": str(path), "master": master}]
            self.remember()
        return {"path": str(path), "found": found}

    def forget(self, _):
        self.added = []
        self.remember()
        return {}

    def draft(self, ask):
        text, guessed = draft(self.folder(ask["folder"]))
        return {"text": text, "guessed": guessed}

    def views(self, ask):
        """What the song's Ableton set has in each view, and with `joined` the files made from Session View."""
        folder = self.folder(ask["folder"])
        scenes = pieces.find(folder)
        got = {"scenes": len(scenes.rows) if scenes else 0,
               "arrangement": any("samples/processed/" not in p.relative_to(folder).as_posix().lower()
                                  for p in sb.long_stems(folder)) or not scenes}
        if ask.get("joined"):
            with self.joining:
                self.busy += 1
                try:
                    out = pieces.audio(folder)
                finally:
                    self.busy -= 1
            got.update(root=str(out), files=[[p.name, p.stat().st_size] for p in sorted(out.glob("*.wav"))])
        return got

    def view(self, ask):
        """Take the song's audio from 'arrangement' or 'session'."""
        folder = self.folder(ask["folder"])
        if ask["view"] not in ("arrangement", "session"):
            raise Refused("I don't know that view.")
        with self.lock, self.joining:
            self.busy += 1
            try:
                switch(folder, ask["view"])
            finally:
                self.busy -= 1
        return {}

    def save(self, ask):
        folder = self.folder(ask["folder"])
        with self.lock:
            path = save_song(folder, ask.get("settings") or {}, ask.get("order"))
        return {"path": str(path), "size": path.stat().st_size}

    def map(self, ask):
        """A song's sections, to change them in the window."""
        folder = self.folder(ask["folder"])
        path = folder / "song.txt"
        return map_in(path.read_text(encoding="utf-8-sig") if path.exists() else draft(folder)[0])

    def save_map(self, ask):
        """Write a song's sections, or make a song that has no audio."""
        with self.lock:
            if ask.get("folder"):
                folder, made = self.folder(ask["folder"]), False
                if not (folder / "song.txt").exists():
                    write(folder / "song.txt", draft(folder)[0])
            else:
                title = plain(ask["title"], "title", 80)
                name = re.sub(r"\s+", " ", re.sub(r'[<>:"/\\|?*]', " ", title)).strip(" .")
                if not name:
                    raise Refused("Fill in the song title.")
                folder, made = self.songs / name, True
                if any(p.name.lower() == name.lower() for p in self.songs.glob("*")):
                    raise Refused(f"You already have a song called '{name}'. Give this one another title.")
                folder.mkdir(parents=True)
            try:
                _, gone = write_map(folder / "song.txt", ask, self.songs)
            except BaseException:
                if made:
                    folder.rmdir()
                raise
        return {"folder": str(folder), "gone": [x for x in gone if isinstance(x, str)], "cues": [n for x in gone if isinstance(x, list) for n in x],
                "loops": [n for x in gone if isinstance(x, tuple) for n in x]}

    # ---- the click and the cues

    def cue_names(self):
        names = [str(n + 1) for n in range(len(tools.NUMBERS))] + tools.SAY
        mine = sorted(p.stem for files in sb.recordings(self.base / "Cues") for p in files)
        there = set(map(sb.squash, names))
        return names + [n for n in dict.fromkeys(mine + self.voice()[1]) if sb.squash(n) not in there]

    def voice(self):
        """(name, [its cues]) of the voice you picked from a pack."""
        name, files = sb.packs()["voices"].get(sb.sounds["pack"], ("", {}))
        return name, list(files)

    def my_cue(self, name):
        """Your recording, when that's what this cue uses, or None."""
        path, packed = sb.recording(name, self.base / "Cues")
        return None if packed else path

    def exact(self, name):
        """The files that are this very cue. 'Pre-Chorus' can be called 'Pre Chorus', and '1' can be 'One'."""
        called = set(sb.cue_keys(name, True))
        return [p for files in sb.recordings(self.base / "Cues") for p in files if called & set(sb.cue_keys(p.stem, True))]

    def kept(self, what):
        """Where your own cues or clicks are saved: in your folder for them, or in this one if you haven't picked any."""
        if sb.sounds["library"]:
            if not sb.library():
                raise Refused(f"Your folder for clicks and cues isn't there: {sb.sounds['library']}. Connect its drive, or change it in Settings.")
            return sb.library() / what
        return self.base / ("Cues" if what == sb.OWN_CUES else "Sounds")

    def roots(self):
        return [self.songs] + [Path(x["path"]) for x in self.added]

    def settle(self, path):
        """(the folder for clicks and cues when you point at this one, the voice you pointed at or '').

        You can point at the pack, at anything in it, or at the folder with all your songs when the pack is in there."""
        with os.scandir(path) as there:              # says so when macOS keeps it shut. Looking for packs doesn't
            next(there, None)
        shared = lambda p: p == self.base or p in self.base.parents or any(p == r or p in r.parents for r in self.roots())
        if path in (Path.home(), Path(path.anchor)) or path.parent == Path("/Users"):
            raise Refused("That's too much to look through. Point me at the folder with your clicks and cues.")
        rest, much = [], lambda found: (sum(map(bool, found.values())), max((len(f) for _, f in found["voices"].values()), default=0))
        here = sb.find_packs(path, True, rest=rest)
        full, own = shared(path) or self.has_songs(rest), any(r in path.parents for r in self.roots())
        spot = sb.pack_spot(path, full)
        if not spot and (full or own and rest and not re.search(r"cue|click|section|count|guide|sound", path.name, re.I)):
            raise Refused(f"I found no clicks or cues in '{path.name}'. Point me at the folder your MultiTracks pack is in, "
                          "usually called 'Click and Guide Samples', or make a new folder for your own.")
        spot, want = spot or path, ""
        if not full and (spot != path or rest or any(here.values())):     # you may be a step too deep in it
            best = much(here)
            for up in path.parents[:3]:
                if shared(up) or up == Path.home() or not re.search(r"guide|cue|click|sound|sample", up.name, re.I):
                    break
                more = sb.find_packs(up, True)
                if much(more) > best:
                    best, spot = much(more), up
            said = [k for k, (_, files) in sb.find_packs(spot, True)["voices"].items() if any(path in p.parents for p in files.values())]
            want = said[0] if len(said) == 1 else ""
        return spot, want

    def has_songs(self, files):
        """Whether these loose files are the stems of songs."""
        by = {}
        for p in files:
            by.setdefault(p.parent, set()).add(sb.kind(p.stem))
        return any({"click", "cues", "stem"} <= kinds or (kinds and re.search(r"\d\s*bpm\b", str(folder), re.I)) for folder, kinds in by.items())

    def seek(self):
        """Find the pack that's next to your songs, when you haven't picked a folder for clicks and cues. Says where, or ''."""
        kept = {}
        with contextlib.suppress(OSError, ValueError):
            kept = json.loads((self.base / "Sounds" / "sounds.json").read_text(encoding="utf-8"))
        new = not isinstance(kept, dict) or "pack" not in kept
        if "library" in self.places or sb.packs()["voices"]:
            if new and sb.packs()["voices"]:
                tools.pick_guide(self.base, click=True)
            return ""
        for root in (Path(x["path"]) for x in self.added if x.get("master")):
            spot = sb.pack_spot(root, True) if root.is_dir() and root not in self.sought else None
            self.sought.add(root)
            if spot:
                self.keep_places({**self.places, "library": self.short(spot)})
                lend_sounds(self.base, self.places)
                tools.pick_guide(self.base, click=new)
                return self.short(spot)
        return ""

    def short(self, path):
        return f"~/{path.relative_to(Path.home()).as_posix()}" if Path.home() in path.parents else str(path)

    def collect(self, how):
        """Pick the folder for clicks and cues, or stop using it. Every folder you work in has what's in there. Returns whether a cue sounds different now."""
        spot = want = ""
        if how == "choose":
            picked = pick_folder("Choose the folder for your clicks and cues")
            if not picked:
                return False
            path, want = self.settle(Path(os.path.abspath(picked)))
            spot = self.short(path)
        sizes = lambda: {n: p.stat().st_size for n in self.cue_names() for p in [sb.recording(n, self.base / "Cues")[0]] if p}
        was, click = sizes(), [sb.own_click(n) for n in (1, 2)]
        if how == "choose":
            for name, files in ((sb.OWN_CUES, [p for some in sb.recordings(self.base / "Cues") for p in some]), (sb.OWN_CLICKS, [p for p in click if p])):
                (path / name).mkdir(exist_ok=True)       # what you have comes along. The files you have now stay where they are
                there = {k for p in (path / name).iterdir() for k in sb.cue_keys(p.stem, True)}
                for p in files:
                    if not there & set(sb.cue_keys(p.stem, True)):
                        shutil.copyfile(p, path / name / p.name)
        self.keep_places({**self.places, "library": spot})
        lend_sounds(self.base, self.places)
        sb.use_sounds(self.base)
        if spot:
            tools.pick_guide(self.base, True, want, True)
        return was != sizes()

    def shelf(self):
        """What's in the folder for clicks and cues, as the window shows it."""
        spot, files, got = sb.library(), sb.loose(), []
        for p in files[:100]:
            try:
                key = (str(p), p.stat().st_mtime)
                if key not in self.lengths:
                    self.lengths[key] = 0 if away(p) else round(sb.audio_info(p).seconds, 1)
                got.append({"path": str(p), "name": p.name, "seconds": self.lengths[key]})
            except (OSError, sb.BuildError):
                continue
        inside = lambda kind: [name for _, (name, some) in sb.packs()[kind].items() if spot and any(spot in p.parents for p in some.values())]
        return {"path": sb.sounds["library"], "there": bool(spot), "voices": inside("voices"), "clicks": inside("clicks"), "loose": got,
                "mine": len(next(iter(sb.recordings(self.base / "Cues")), [])) if spot and (spot / sb.OWN_CUES).is_dir() else 0}

    def retire(self, path):
        """Your old recordings go into a folder of their own."""
        old = path.parent / "Replaced"
        old.mkdir(exist_ok=True)
        target = next(t for n in itertools.count(1) for t in [old / f"{path.stem}{f' {n}' if n > 1 else ''}{path.suffix}"] if not t.exists())
        os.replace(path, target)

    def sounds(self, ask):
        """Change the click, the voice, your own cues or the timecode, and say what they are now."""
        with self.lock:
            sb.use_sounds(self.base)
            changed, clicked, folder = False, False, self.base / "Sounds"
            before = {k: sb.sounds[k] for k in ("click", "pack", "voice")}
            if ask.get("library") in ("choose", "none"):
                changed, news = self.collect(ask["library"]), ""
            else:
                news = self.seek()
            changed = changed or before != {k: sb.sounds[k] for k in before}
            now = {k: sb.sounds[k] for k in sb.PLAIN}
            if self.is_click(ask.get("click")) and ask["click"] != now["click"]:
                if ask["click"] == "own" and not sb.own_click(1):
                    raise Refused("Choose a sound for the first beat, then your own click is ready.")
                now["click"], clicked = ask["click"], True
            if ask.get("own") in (1, 2):
                for picked in pick_files("Choose the sound for the first beat" if ask["own"] == 1 else "Choose the sound for the other beats"):
                    sound = sb.trimmed(sb.read_sound(picked), 0.0, .85 if ask["own"] == 1 else .6)[:sb.RATE // 5]
                    fade = min(len(sound), sb.RATE // 100)
                    for i in range(fade):
                        sound[-1 - i] = sound[-1 - i] * i // fade
                    self.kept(sb.OWN_CLICKS).mkdir(exist_ok=True)
                    sb.write_wav(self.kept(sb.OWN_CLICKS) / f"Click {ask['own']}.wav", sound)
                    if sb.own_click(1):
                        now["click"] = "own"
                    clicked = True
            if "voice" in ask and ask["voice"] in [""] + [v for v, _ in voices()] and (ask["voice"] != now["voice"] or now["pack"]):
                now["voice"], now["pack"], changed = ask["voice"], "", True
            if isinstance(ask.get("pack"), str) and ask["pack"] in sb.packs()["voices"] and ask["pack"] != now["pack"]:
                now["pack"], changed = ask["pack"], True
            name = plain(str(ask.get("cue", "")), "cue", 80)
            if name and name in self.cue_names():
                picked = pick_files(f"Choose your recording of {name}") if ask.get("do") == "choose" else []
                if picked or ask.get("do") == "drop":
                    old, cues = self.exact(name), self.kept(sb.OWN_CUES) if picked else None
                    ready = keep_sound(picked[0], cues, name) if picked else None
                    for path in old:
                        self.retire(path)
                    if ready:
                        os.replace(ready, cues / f"{name}{ready.suffix}")
                    changed = changed or bool(old or ready)
            if ask.get("add"):
                for picked in pick_files("Choose your cue recordings. Each file's name is its cue", True):
                    name = sb.cue_called(picked.stem) if sb.is_cue(sb.cue_called(picked.stem)) else picked.stem
                    cues = self.kept(sb.OWN_CUES)
                    ready = keep_sound(picked, cues, name)
                    for path in self.exact(name):
                        self.retire(path)
                    os.replace(ready, cues / f"{name}{ready.suffix}")
                    changed = True
            if ask.get("cut"):
                changed = self.keep_cut(ask["cut"]) or changed
            timed = {k: ask[k] for k, known in (("timecode", ("", *sb.TIMECODES)), ("output", range(65)), ("rings", (True, False)))
                     if k in ask and type(ask[k]) is type(sb.PLAIN[k]) and ask[k] in known and ask[k] != now[k]}
            now.update(timed)
            if changed or clicked or timed:
                now["turn"] += 1
                folder.mkdir(exist_ok=True)
                write(folder / "sounds.json", json.dumps(now))
                sb.use_sounds(self.base)
            if now["library"]:                       # the next folder you work in starts with these
                self.keep_places({**self.places, "picks": {k: now[k] for k in ("click", "voice", "pack")}})
            if clicked:
                tools.new_clicks(self.base)
            mine, found, called = [(n, self.my_cue(n)) for n in self.cue_names()], sb.packs(), sb.click_names()
            listed = lambda kind: [[k, name, k.split("/")[0], called.get(k, name)] for k, (name, _) in found[kind].items()]
            return {"click": now["click"] if now["click"] in (*sb.CLICKS, *found["clicks"]) else "beep",
                    "own": [bool(sb.own_click(n)) for n in (1, 2)], "voice": now["voice"], "library": self.shelf(),
                    "counts": [[f"{a}/{b}", [[name.replace(f"({a}/{b}", "").strip(" )"), [[at, str(n)] for at, n in run]] for name, run in tools.counts((a, b))]]
                               for a, b in tools.METERS],
                    "pack": now["pack"] if now["pack"] in found["voices"] else "", "missing": sb.missing_pack(),
                    "packs": {"voices": listed("voices"), "clicks": listed("clicks")},
                    "voices": voices(), "cues": [[n, p.name if p else "", p in self.exact(n),
                                                  self.voice()[0] if not p and sb.pack_cue(n) else ""] for n, p in mine],
                    "tones": self.tones({}), "changed": changed, "found": news, "timecode": now["timecode"], "output": now["output"], "rings": now["rings"]}

    def find_cues(self, ask):
        """The cues in a song's guide or any recording, and whether you have each one already. They're cut when you save them."""
        file = None
        if ask.get("pick"):
            file = next(iter(pick_files("Choose a recording with your cues or counts in it")), None)
            if not file:
                return {"folder": "", "takes": []}
        elif ask.get("file"):
            file = next((p for p in sb.loose() if str(p) == ask["file"]), None)
            if not file:
                raise Refused("That file isn't in your folder any more.")
        folder = file or self.folder(ask["folder"])
        with self.lock:
            if not file and not (folder / "song.txt").exists():
                write(folder / "song.txt", draft(folder)[0])
            sb.use_sounds(self.base)
        guide = file or spoken.guide_of(folder)[1]
        if away(guide):
            raise Refused(f"{'This file' if file else 'The guide of this song'} is still in Dropbox. In Finder, right-click '{folder.name}' and choose Make Available Offline.")
        own = [(p.stem, p) for n in self.cue_names() for p in self.exact(n)]
        found = sb.packs()["voices"]
        theirs = found.get(sb.sounds["pack"]) or next(iter(found.values()), ("", {}))
        having = own + list(theirs[1].items())
        takes = spoken.look_in(file, having) if file else spoken.look(folder, having)[0]
        self.takes = {"folder": str(folder), "guide": guide, "takes": takes}
        have = lambda n: "Your recording" if n and self.exact(n) else \
            self.voice()[0] if n and sb.squash(n) in map(sb.squash, self.voice()[1]) else ""
        return {"folder": str(folder), "file": file.name if file else "", "takes": [{"name": t.name, "at": round(t.start, 2), "place": t.place, "have": have(t.name)} for t in takes]}

    def take(self, ask, n):
        if not self.takes or self.takes["folder"] != ask.get("folder") or not str(n).isdigit() or int(n) >= len(self.takes["takes"]):
            raise Refused("Choose the song again, then listen.")
        return self.takes["guide"], self.takes["takes"][int(n)]

    def keep_cut(self, ask):
        """Save the cues you picked from a guide: [[which, name]]."""
        cues, ready = self.kept(sb.OWN_CUES), {}
        try:
            for n, name in ask["takes"]:
                name = plain(name, "cue name", 80)
                if not name or re.search(r'[<>:"/\\|?*]', name) or name.startswith("."):
                    raise Refused(f"'{name}' can't be the name of a cue." if name else "Give every cue you ticked a name.")
                if sb.squash(name) in map(sb.squash, ready):
                    raise Refused(f"Two of these are called '{name}'. Untick one or change its name.")
                guide, take = self.take(ask, n)
                cues.mkdir(exist_ok=True)
                ready[name] = cues / f".{name}.part.wav"
                spoken.cut(guide, take, ready[name])
            for name, path in ready.items():
                for old in self.exact(name):
                    self.retire(old)
                os.replace(path, cues / f"{name}.wav")
        finally:
            for path in ready.values():
                path.unlink() if path.exists() else None
        return bool(ready)

    def tones(self, ask):
        """A click's sounds for the preview, as 16-bit samples: this one's, or the one in Settings."""
        out = []
        for sound in sb.ticks(ask["click"] if self.is_click(ask.get("click")) else None):
            if sys.byteorder == "big":
                sound = sound[:]                     # they're kept, so leave them as they are
                sound.byteswap()
            out.append(base64.b64encode(sound.tobytes()).decode())
        return out

    def is_click(self, name):
        return isinstance(name, str) and (name in sb.CLICKS or name in sb.packs()["clicks"])

    def hear(self, ask):
        """A click or a cue to listen to, as a file."""
        sb.use_sounds(self.base)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sound.wav"
            if ask.get("take"):
                spoken.cut(*self.take(ask, ask["take"]), path)
                return path.read_bytes()
            if ask.get("file"):                      # one that's in your folder for clicks and cues
                found = next((p for p in sb.loose() if str(p) == ask["file"]), None)
                if not found or away(found):
                    raise Refused("That file isn't in your folder any more." if not found else "That file is still in Dropbox.")
                sb.write_wav(path, sb.read_sound(found))
                return path.read_bytes()
            if self.is_click(ask.get("click")):
                sb.write_click(path, SimpleNamespace(count_in=0, sections=[sb.Section("", 1, (4, 4)), sb.Section("", 1, (6, 8))]),
                               sb.tempo_markers([(0.0, 90)], 7), ask["click"])
                return path.read_bytes()
            if not ask.get("run"):                   # any words, since you can place your own
                return self.spoken(plain(str(ask.get("cue", "")), "cue", 80).strip(), path).read_bytes()
            try:
                run = sorted((float(at), plain(str(name), "cue", 80).strip()) for at, name in json.loads(ask["run"]))
                beat = 60 / min(300, max(30, float(ask.get("bpm", 90))))
            except (TypeError, ValueError):
                raise Refused("I can't read those cues.") from None
            if not 0 < len(run) <= 60 or not 0 <= run[0][0] <= run[-1][0] <= 64:
                raise Refused("That's too long to listen to here.")
            said = {name: sb.read_sound(self.spoken(name, path)) for name in dict.fromkeys(name for _, name in run)}
            whole = array.array("h")
            for at, name in run:                     # each on its beat, cut off by the next
                first = int(at * beat * sb.RATE)
                del whole[first:]
                whole.extend([0] * (first - len(whole)))
                whole.extend(said[name])
            sb.write_wav(path, whole)
            return path.read_bytes()

    def spoken(self, name, spare):
        """A recording of this cue: yours, the pack's, or the computer's voice in the file `spare`."""
        if not name:
            raise Refused("I don't know that cue.")
        mine, _ = sb.recording(name, self.base / "Cues")
        if not mine and not sb.speak(tools.NUMBERS[int(name) - 1] if name.isdigit() and 1 <= int(name) <= len(tools.NUMBERS) else name, spare):
            raise Refused("This computer has no voice to say that.")
        return mine or spare

    def prepare(self, ask):
        """Add the live cues and looping clicks to the template."""
        with self.lock:
            self.busy += 1
            try:
                lanes = ask.get("lanes")
                got = tools.prepare(self.base, bool(ask.get("cues")), bool(ask.get("flows")),
                                    lanes=[x for x in tools.ALL_LANES if x in lanes] if isinstance(lanes, list) else bool(lanes))
                self.mine_now()
            finally:
                self.busy -= 1
        return {**got, "template": self.template()}

    def peaks(self, ask):
        path = self.readable(ask["path"])
        if path.suffix.lower() not in sb.AUDIO:
            raise Refused("That isn't an audio file.")
        if away(path):
            raise Refused("That stem is still in Dropbox.")
        now = path.stat()                            # kept, so a song's stems are only read for this once
        name = hashlib.sha256(repr((str(path), now.st_size, now.st_mtime_ns, sorted(ask["info"].items()))).encode()).hexdigest()
        kept = HOME / "Waveforms" / f"{name[:32]}.json"
        with contextlib.suppress(OSError, ValueError):
            return {"peaks": json.loads(kept.read_text())}
        got = peaks(path, ask["info"])
        with contextlib.suppress(OSError):
            kept.parent.mkdir(parents=True, exist_ok=True)
            write(kept, json.dumps(got))
        return {"peaks": got}

    def fetch(self, ask):
        """Have Dropbox download these stems. Returns at once with the ones that aren't here yet."""
        paths = [self.readable(p) for p in ask["paths"]]
        with self.fetching:
            if ask.get("start"):
                self.missed -= set(paths)
            for path in paths:
                if away(path) and path not in self.coming and path not in self.missed:
                    self.coming[path] = threading.Thread(target=self.bring, args=(path,), daemon=True)
                    self.coming[path].start()
            return {"left": [str(p) for p in paths if p in self.coming], "missed": [str(p) for p in paths if p in self.missed]}

    def bring(self, path):
        with self.gate:                              # a few at a time
            try:
                with open(path, "rb") as f:          # reading any of it brings all of it
                    f.read(1)
                came = not away(path)
            except OSError:
                came = False
        with self.fetching:
            self.coming.pop(path, None)
            if not came:
                self.missed.add(path)

    def free_name(self, name, was=None):
        name = plain(name, "name", 80)
        if not name or re.search(r'[<>:"/\\|?*]', name) or name.startswith("."):
            raise Refused("Give the setlist a name without any of these: / \\ : * ? \" < > |")
        if (self.base / "Setlists" / f"{name}.txt").exists() and was != name:
            raise Refused(f"You already have a setlist called '{name}'. Open that one, or pick another name.")
        return name

    def save_set(self, ask):
        name = self.free_name(ask["name"], ask.get("was"))
        path = self.base / "Setlists" / f"{name}.txt"
        path.parent.mkdir(exist_ok=True)
        text = ask["text"]
        if not isinstance(text, str) or len(text) > 100000:
            raise Refused("That setlist is too long.")
        write(path, text)
        return {"name": name, "path": str(path)}

    # ---- Planning Center

    def mixes(self, ask):
        """Practice mixes, a step at a time: begin, open and close for every song, finish or stop. The sound comes in through `pour`."""
        do, n = ask.get("do"), ask.get("n")
        with self.mixing:
            try:
                if do == "begin":
                    folder = self.folder(ask["folder"]) if ask.get("folder") else None
                    goal = self.place("songs" if folder else "sets", folder) / "Practice Mixes"
                    return {"n": self.mixer.begin(goal if folder else goal / mixes.tidy(plain(ask["set"], "name", 200)))}
                if do == "open":
                    return self.mixer.open(n, ask["rate"], [plain(x, "name", 400) for x in ask["files"]])
                if do == "close":
                    return self.mixer.close(n)
                if do == "finish":
                    made = self.mixer.finish(n)
                    self.built.update(made)
                    return {"path": str(made[0]) if made else "", "folder": str(self.mixer.goal), "files": len(made)}
                if do == "stop":
                    if n == self.mixer.n:
                        self.mixer.stop()
                    return {}
            except mixes.Trouble as e:
                raise Refused(str(e)) from None
        raise Refused("I don't know that one.")

    def pour(self, n, k, data):
        with self.mixing:
            try:
                return self.mixer.pour(n, k, data)
            except mixes.Trouble as e:
                raise Refused(str(e)) from None

    def planning(self, ask):
        """Your service plans. When it's the key that's wrong, `problem` says so and the window asks for it again."""
        do = ask.get("do", "status")
        try:
            if do == "status":
                return self.church.status()
            if do == "connect":
                return self.church.connect(plain(ask["id"], "Client ID", 400), plain(ask["secret"], "Secret", 400), ask.get("again"))
            if do == "forget":
                return self.church.forget(ask.get("account"))
            if do == "use":
                return self.church.use(ask["account"])
            if do == "rename":
                return self.church.rename(ask["account"], plain(ask["name"], "name", 200))
            if do == "plans":
                return self.church.plans(plain(ask.get("kind", ""), "service", 40))
            if do == "songs":
                return self.church.songs(plain(ask["kind"], "service", 40), plain(ask["plan"], "plan", 40))
            if do == "same":
                for song, name in list(ask["songs"].items())[:200]:
                    self.church.same_song(plain(song, "song", 40), plain(name, "song", 1000))
                return self.church.status()
        except church.Trouble as e:
            if e.key:
                now = self.church.status()           # wrong codes for a new account leave the ones you have alone
                return {**now, "on": now["on"] and do == "connect", "problem": str(e)}
            raise Refused(str(e)) from e
        raise Refused("I don't know that one.")

    # ---- a setlist and the Ableton set built from it

    def called(self, folder):
        """What a setlist calls the song in this folder."""
        return folder.relative_to(self.songs).as_posix() if self.songs in folder.parents else str(folder)

    def linked(self, name, folder=None):
        """The newest Ableton set built from this setlist, or None. With `folder`, the one of that song by itself."""
        found, song = [], folder and self.called(folder)
        with contextlib.suppress(Refused):
            for place in {self.place("songs", folder), folder / sb.EDITS} if folder else {self.place("sets"), self.usual("sets")}:
                for path in place.glob("*/Session Builder/*.json"):
                    als = path.parent.parent / f"{path.stem}.als"
                    with contextlib.suppress(OSError, ValueError, AttributeError):
                        data = json.loads(path.read_text(encoding="utf-8")) if als.is_file() else {}
                        if data.get("kind") == "song" and data["songs"][0]["name"] == song if folder else data.get("setlist") == name and data.get("kind") != "song":
                            found.append((path.stat().st_mtime, als))
        return max(found)[1] if found else None

    def newest(self, folder):
        """The Ableton set of a song that was saved last, or None."""
        out, found = self.place("songs", folder), []
        for als in out.glob("*/*.als"):
            shared = out != folder / sb.EDITS and not re.fullmatch(re.escape(folder.name) + r"( \d+)? Project", als.parent.name)
            if not shared and not als.name.startswith(".") and not re.search(r" - (Session|Both)( \d+)?$", als.stem):
                found.append((als.stat().st_mtime, als))
        return max(found)[1] if found else None

    def last_build(self, name, out, folder=None):
        """(the project that new builds of this go into, the set in it that the app built last), or None where there isn't one.
        `folder` is the song's, or None for a setlist."""
        safe, found = sb.safe_name(name), []
        ours = lambda als: not (said := self.record(als)) or (said.get("kind") == "song" and said["songs"][0]["name"] == self.called(folder) if folder
                                                              else said.get("kind") != "song")                 # one without a record can be either
        if (als := self.linked(name, folder)) is not None and (als.parent.parent == out or not folder):
            return (als.parent, als) if als.parent.parent == out else (None, None)
        for project in out.glob("*") if out.is_dir() else ():
            if re.fullmatch(re.escape(safe) + r"( \d+)? Project", project.name) and project.is_dir():
                found += [(als.stat().st_mtime, als) for als in project.glob("*.als") if re.fullmatch(re.escape(safe) + r"( \d+)?", als.stem) and ours(als)]
        if found:
            return max(found)[1].parent, max(found)[1]
        project = out / f"{safe} Project"
        return (project, None) if project.is_dir() and all(ours(als) for als in project.glob("*.als")) else (None, None)

    def record(self, als):
        """What the app wrote down about a set, or {}."""
        with contextlib.suppress(OSError, ValueError):
            got = json.loads(sync.record_path(als).read_text(encoding="utf-8"))
            return got if isinstance(got, dict) else {}
        return {}

    def before(self, als, free):
        """What to ask before a build takes the place of this one: {"ask": ...}."""
        said = self.record(als).get("digest")
        return {"ask": {"name": als.stem, "when": als.stat().st_mtime, "where": self.where(als.parent), "free": free, "touched": bool(said) and sync.digest(als) != said}}

    def look(self, als):
        """(what the files look like now, the set as Ableton last saved it)"""
        shape = lambda: tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size)
                              for p in (als, sync.record_path(als), template))
        with self.reading:
            template = sb.template_of(als, self.base / "template.als")
            now = shape()
            if self.last[0] != now:
                try:
                    self.last = (now, sync.read(als, template))
                except sb.BuildError:
                    if shape() == now:               # not just Ableton in the middle of saving
                        raise
                    raise Refused("Ableton is saving that set. Try again in a moment.")
            return hashlib.sha256(repr(now).encode()).hexdigest()[:16], self.last[1]

    def state(self, ask):
        """How the setlist in the window compares with its Ableton set, or the song by itself with the one of its own."""
        folder = self.folder(ask["folder"]) if ask.get("folder") else None
        als = self.linked(folder.name if folder else plain(ask["name"], "name", 80), folder)
        if als is None or folder and sync.parse(self.called(folder)) != [(self.called(folder), {})]:
            return {}
        self.built.add(als)
        found = {"path": str(als), "name": als.stem, "saved": als.stat().st_mtime}
        try:
            seen, now = self.look(als)
            if folder:
                mine = [s for s in now.songs if not s.guest]
                if not mine:
                    raise Refused("I can't find the song in that set any more. Build it again.")
                who, theirs, stale, undone = sync.compare_song(now, folder, self.songs)
                before = sync.parse(now.data.get("live", now.data["seen"]))[0][1]
                return {**found, "seen": seen, "status": who, "stale": stale, "undone": undone, "songs": now.summary(),
                        "cues": who == "mine" and not sync.edited(now.data, folder) and any(s.old_cues for s in mine),
                        "changed": told(mine[0].changes, before), "free": sb.free_set(als.parent, sb.safe_name(folder.name))}
            who, theirs, stale, undone = sync.compare(now, ask["text"], self.songs)
        except (sb.BuildError, Refused) as e:
            return {**found, "status": "unreadable", "why": str(e)}
        return {**found, "seen": seen, "status": who, "text": theirs, "stale": stale, "undone": undone, "songs": now.summary(),
                "made": {"layout": now.data.get("layout") or "shared", "busses": now.data.get("busses", "")}}

    def take_song(self, ask):
        """What you changed in a song's own Ableton set goes into its song.txt."""
        folder = self.folder(ask["folder"])
        with self.lock:
            als = self.linked(folder.name, folder)
            if als is None or self.look(als)[0] != ask["seen"]:
                raise Refused("Ableton saved that set again just now. Give it a moment.")
            now = self.last[1]
            theirs, fresh = now.text(), not sync.edited(now.data, folder)
            name, changes = sync.parse(theirs)[0]
            take_over(folder, name, changes, self.songs)
            sync.adopt_song(als, folder, theirs, fresh)
        return {}

    def adopt(self, ask):
        """The window took over Ableton's version."""
        name = plain(ask["name"], "name", 80)
        with self.lock:
            als = self.linked(name)
            if als is None or self.look(als)[0] != ask["seen"]:
                raise Refused("Ableton saved that set again just now. Give it a moment.")
            theirs = self.last[1].text()
            self.save_set({"name": name, "text": ask["text"], "was": name})
            sync.adopt(als, ask["text"], theirs)
        return {}

    def sync(self, ask):
        """Put the window's version into the Ableton set, or with `new` into another set beside it."""
        folder, new = self.folder(ask["folder"]) if ask.get("folder") else None, ask.get("new")
        name = folder.name if folder else plain(ask["name"], "name", 80)
        with self.lock:
            self.busy += 1
            try:
                als = self.linked(name, folder)
                if als is None:
                    raise Refused(f"I can't find the Ableton set for this {'song' if folder else 'setlist'} any more. Build it again.")
                seen, now = self.look(als)
                text = sync.line_of(now.data, folder) if folder else ask["text"]
                who = (sync.compare_song(now, folder, self.songs) if folder else sync.compare(now, text, self.songs))[0]
                if seen != ask["seen"] or not ask.get("mine") and who in ("both", "theirs"):
                    raise Refused("Ableton saved changes to that set just now. Look at them first, then sync.")
                to = None
                if folder and new:
                    to = als.parent / f"{sb.free_set(als.parent, sb.safe_name(name))}.als"
                elif new is not None:
                    new = self.free_name(new)
                    to = als.parent / f"{new}.als"
                    if to.exists():
                        raise Refused(f"There's already an Ableton set called '{new}' in that project. Pick another name.")
                got = sync.sync(als, text, name if folder else new or name, self.songs, sb.template_of(als, self.base / "template.als"), self.base / "Cues",
                                to=to, sure=bool(ask.get("sure")))
                if "losses" in got:
                    return got
                if not folder:
                    self.save_set({"name": new or name, "text": text, "was": None if new else name})
                self.finished(to or als)
            finally:
                self.busy -= 1
        return {"path": str(to or als), "name": (to or als).stem, "notes": got["notes"], "where": self.where(als.parent)}

    def session(self, ask):
        """A setlist's or a song's Ableton set, as it was last saved, in Session View or with `both` views."""
        with self.lock:
            self.busy += 1
            try:
                folder = self.folder(ask["folder"]) if ask.get("folder") else None
                als = self.newest(folder) if folder else self.linked(plain(ask["name"], "name", 80))
                if als is None:
                    raise Refused(f"Build this {'song' if folder else 'setlist'} first. "
                                  "The version with scenes is made from that set.")
                how, over = ask.get("over"), als.parent / f"{scenes.label(als, bool(ask.get('both')))}.als"
                if over.exists() and how not in ("rewrite", "beside"):
                    return self.before(over, sb.free_set(als.parent, over.stem))
                path, notes = scenes.build(als, sb.template_of(als, self.base / "template.als"), both=bool(ask.get("both")),
                                           over=over if how == "rewrite" and over.exists() else None)
                if folder:
                    notes = [f"It's made from {als.stem}, as you last saved it in Ableton.", *notes]
                self.finished(path)
            finally:
                self.busy -= 1
        return {"path": str(path), "name": path.stem, "notes": notes, "where": self.where(als.parent)}

    def finished(self, als):
        self.built.add(als)
        self.latest = als
        if FRAME:                                    # the panel still knows it the next time you open the app
            HOME.mkdir(parents=True, exist_ok=True)
            write(HOME / "last.json", json.dumps(str(als)))
        self.tell()

    # ---- the menu bar icon

    def tell(self):
        """What the menu bar panel shows."""
        if self.menu:
            with contextlib.suppress(OSError, ValueError):
                self.menu.stdin.write(json.dumps({"last": self.latest.stem if self.latest else "",
                                                  "unsaved": self.unsaved and self.open_now()}) + "\n")
                self.menu.stdin.flush()

    def open_now(self):
        """Whether a window has been in touch. A hidden one may only do that once a minute."""
        return time.time() - self.seen < 75

    def heard(self, word):
        """Someone used the menu bar panel. False means quit."""
        if word in ("open", "settings"):
            bring(self.url + ("#settings" if word == "settings" else ""), self.open_now())
        elif word == "live" and self.latest and self.latest.exists():
            with contextlib.suppress(Refused):
                show(self.latest, "live")
        return word != "quit"

    def home(self, _):
        """You want another Session Builder folder. The Mac app asks which one, and starts again there."""
        if not FRAME:
            raise Refused("That only works in the Mac app.")
        if self.unsaved:
            raise Refused("Save your changes first.")
        FRAME.say(home=True)
        return {}

    def window(self, _):
        """The app was opened again."""
        threading.Thread(target=self.heard, args=("open",), daemon=True).start()
        return {}

    def where(self, out):
        home = self.songs if self.songs in out.parents else self.base
        return out.relative_to(home).as_posix() if home in out.parents else str(out)

    def build(self, ask):
        """Build a song or a setlist, in the project it has or in a new one. If that has a build already, this only says so,
        until you ask to 'rewrite' it or to keep both, with the new one 'beside' it."""
        with self.lock:
            self.busy += 1
            try:
                folder = self.folder(ask["folder"]) if ask.get("folder") else None
                name = folder.name if folder else self.free_name(ask["name"], ask.get("was"))
                out, how = self.place("songs" if folder else "sets", folder), ask.get("over")
                into, last = self.last_build(name, out, folder)
                if last and how not in ("rewrite", "beside"):
                    return self.before(last, sb.free_set(into, sb.safe_name(name)))
                over = last if how == "rewrite" else None
                if folder:
                    songs = [sb.read_song(folder, songs=self.songs)]
                else:
                    path = Path(self.save_set(ask)["path"])
                    songs = sb.read_setlist(path, self.songs)
                log, template, how = {}, self.base / "template.als", {}
                if not folder:
                    layout, kind = ask.get("layout", "shared"), ask.get("busses", "")
                    if layout not in LOOKS["layout"] or kind not in LOOKS["busses"]:
                        raise Refused("I don't know that kind of set.")
                    how = {"layout": "" if layout == "shared" else layout, "busses": kind}
                als, notes = sb.build(songs, name, sb.song_template(template) if folder else template, self.base / "Cues", out, log,
                                      into=into, over=over, base=self.songs, **how)
                sync.remember(als, name, self.called(folder) if folder else ask["text"], songs, log, kind="song" if folder else "")
                self.finished(als)
            finally:
                self.busy -= 1
        return {"path": str(als), "name": als.stem, "notes": notes, "where": self.where(als.parent)}

    def open(self, ask):
        if ask.get("template"):
            path, how = self.base / "template.als", "finder" if ask.get("how") == "finder" else "live"
            if ask["template"] == "song":            # the one for single songs
                path = sb.song_template(path)
            if not path.exists():
                raise Refused("There's no template.als in your folder.")
            self.template()                          # so I can tell what you change
            show(path, how)
            return {}
        if ask.get("library"):
            show(self.kept(sb.OWN_CUES).parent, "finder")
            return {}
        path, how = Path(os.path.abspath(plain(ask["path"], "path", 4000))), ask.get("how")
        if how in ("live", "finder") and path in self.built:
            if not path.exists():
                raise Refused("That set isn't there any more.")
            show(path, how)
        elif how == "text" and path.name.lower() == "song.txt":
            self.allowed(str(path))
            show(path, how)
        else:
            raise Refused("I can't open that.")
        return {}


class Frame:
    """The Mac app this runs in. It has the window and the menu bar icon, and it asks you for files and folders.

    Both sides send lines of JSON: this one on `out`, the app on `back`, where a line can also be a single word."""

    def __init__(self, back, out):
        self.stdout, self.stdin = back, out          # named the way they are for the icon in menu.js
        self.asked, self.number = {}, itertools.count(1)

    def say(self, **what):
        self.stdin.write(json.dumps(what) + "\n")
        self.stdin.flush()

    def pick(self, what, prompt, many=False):
        """The paths you choose. [] if you change your mind."""
        number, answer = next(self.number), queue.SimpleQueue()
        self.asked[number] = answer
        self.say(pick=number, what=what, prompt=prompt, many=many)
        return answer.get()

    def picked(self, line):
        """Whether this line answers a question."""
        try:
            got = json.loads(line)
            self.asked.pop(got["picked"]).put([x for x in got["paths"] if isinstance(x, str)])
        except (ValueError, KeyError, TypeError):
            return False
        return True

    def gone(self):
        """Nobody is there to answer any more."""
        while self.asked:
            self.asked.popitem()[1].put([])


FRAME = None


def pick_folder(prompt):
    if FRAME:
        return (FRAME.pick("folder", prompt) or [""])[0]
    if not MAC:
        raise Refused("Choosing a folder only works on a Mac so far. Put the songs in 'Songs' instead.")
    out = subprocess.run(["osascript", "-e", "tell current application to activate", "-e",
                          f'POSIX path of (choose folder with prompt "{prompt}")'], capture_output=True, text=True)
    return out.stdout.strip() if out.returncode == 0 else ""


def pick_files(prompt, many=False):
    """Audio files you choose. [] if you change your mind."""
    if FRAME:
        return [Path(x) for x in FRAME.pick("files", prompt, many)]
    if not MAC:
        raise Refused("Choosing a file only works on a Mac so far. Put recordings in 'Cues' instead.")
    prompt = prompt.replace("\\", "").replace('"', "'")
    one = f'choose file with prompt "{prompt}" of type {{"public.audio"}}'
    lines = ["tell current application to activate", 'set out to ""', f"set picked to {one} with multiple selections allowed" if many
             else f"set picked to {{{one}}}", "repeat with f in picked", "set out to out & POSIX path of f & linefeed", "end repeat", "out"]
    out = subprocess.run(["osascript", *(x for line in lines for x in ("-e", line))], capture_output=True, text=True)
    return [Path(x) for x in out.stdout.splitlines() if x.strip()] if out.returncode == 0 else []


def pick_set(prompt):
    """An Ableton set you choose, or None."""
    if FRAME:
        found = FRAME.pick("set", prompt)
    elif not MAC:
        raise Refused("Choosing a set only works on a Mac so far. Save it as template.als in your folder instead.")
    else:
        out = subprocess.run(["osascript", "-e", "tell current application to activate", "-e",
                              f'POSIX path of (choose file with prompt "{prompt}" of type {{"als"}})'], capture_output=True, text=True)
        found = [out.stdout.strip()] if out.returncode == 0 else []
    if found and not found[0].lower().endswith(".als"):
        raise Refused("That isn't an Ableton set. Choose a file that ends in .als.")
    return Path(found[0]) if found else None


def keep_sound(path, folder, name):
    """A copy of a recording under a passing name, as WAV when this Mac can make one."""
    plain(name, "cue", 80)
    if "/" in name or name.startswith("."):
        raise Refused(f"'{name}' can't be the name of a cue.")
    folder.mkdir(exist_ok=True)
    if path.suffix.lower() == ".wav" or not MAC:
        sb.read_sound(path)                          # says so now if it can't be played
        ready = folder / f".{name}.part{path.suffix.lower()}"
        shutil.copyfile(path, ready)
        return ready
    ready = folder / f".{name}.part.wav"
    done = subprocess.run(["afconvert", "-f", "WAVE", "-d", f"LEI16@{sb.RATE}", str(path), str(ready)], capture_output=True)
    if done.returncode:
        ready.unlink(missing_ok=True)
        raise Refused(f"I can't read '{path.name}'. Save it as a WAV file and try again.")
    return ready


@functools.lru_cache(1)
def voices():
    """[[name, language]] of the voices on this Mac."""
    if not MAC:
        return []
    try:
        text = subprocess.run(["say", "-v", "?"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found = [[m[1].strip(), m[2]] for m in re.finditer(r"(?m)^(.+?)\s+([a-z]{2,3}[_-]\w+)\s+#", text)]
    return sorted(found, key=lambda v: (not v[1].startswith("en"), v[1], v[0]))


def english_voice():
    """A voice for the cues on a Mac that's in another language, or '' when its own will do: they're English words."""
    if not MAC:
        return ""
    try:
        own = subprocess.run(["defaults", "read", "-g", "AppleLanguages"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    own, there = re.search(r"[a-z]{2,3}\b", own), [v for v, speaks in voices() if speaks.startswith("en")]
    if not own or own[0] == "en":
        return ""
    return next((v for v in ("Samantha", "Daniel", "Karen", *there) if v in there), "")


def show(path, how):
    if MAC:
        done = subprocess.run(["open"] + {"live": [], "finder": ["-R"], "text": ["-t"]}[how] + [str(path)], check=False)
        if done.returncode and how == "live":
            raise Refused("Nothing on this Mac opens Ableton sets. Is Ableton Live in your Applications folder?")
    else:
        raise Refused(f"Open it yourself: {path}")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    desk = token = stamp = None

    def log_message(self, *args):
        pass

    def reply(self, code, body, kind="application/json", extra=()):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        for name, value in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                            ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"), *extra):
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def trusted(self):
        """Other web pages open in the browser can't use this: they don't know the token."""
        host = f"127.0.0.1:{self.server.server_address[1]}"
        if self.headers.get("Host") != host or self.headers.get("Origin") not in (None, f"http://{host}"):
            return False
        return secrets.compare_digest(self.headers.get("X-App") or "", self.token)

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        font = re.fullmatch(r"/fonts/([\w-]+\.(?:woff2|css))", url.path)
        if url.path in ("/", "/support.js") or font:
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_address[1]}":
                return self.reply(403, {"error": "No."})
            if url.path == "/support.js":
                return self.reply(200, (PAGE / "support.js").read_bytes(), "text/javascript; charset=utf-8")
            if font:
                path = PAGE / "fonts" / font[1]
                if not path.is_file():
                    return self.reply(404, {"error": "I don't have that font."})
                return self.reply(200, path.read_bytes(), "font/woff2" if path.suffix == ".woff2" else "text/css; charset=utf-8")
            page = (PAGE / "index.html").read_text(encoding="utf-8")
            if (PAGE / "fonts" / "fonts.css").is_file():     # so it looks right without the internet too
                page = WEB_FONTS.sub('<link rel="stylesheet" href="/fonts/fonts.css">', page)
            if self.stamp != stamp():                # the page is newer than this program, which is about to restart
                return self.reply(200, WAIT, "text/html; charset=utf-8")
            about = (f"window.SESSION_APP = {json.dumps(self.token)}; window.SESSION_STAMP = {json.dumps(self.stamp)}; "
                     f"window.SESSION_LOOKS = {json.dumps(self.desk.looks())}; window.SESSION_INSIDE = {json.dumps(bool(FRAME))}")
            page = page.replace("<head>", f"<head>\n<script>{about}</script>", 1)
            return self.reply(200, page.encode(), "text/html; charset=utf-8")
        if not self.trusted():
            return self.reply(403, {"error": "No."})
        if url.path == "/api/hello":
            told = urllib.parse.parse_qs(url.query).get("unsaved")
            if told:                                 # only the window says this
                self.desk.seen, self.desk.unsaved = time.time(), told == ["1"]
                self.desk.tell()
            return self.reply(200, {"stamp": self.stamp})
        self.desk.seen = time.time()
        if url.path == "/api/file":
            return self.file(urllib.parse.parse_qs(url.query).get("path", [""])[0])
        if url.path == "/api/hear":
            try:
                body = self.desk.hear({k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()})
            except (Refused, sb.BuildError, OSError) as e:
                return self.reply(404, {"error": str(e)})
            return self.reply(200, body, "application/octet-stream")
        if url.path == "/api/library":
            return self.work(self.desk.library, None)
        self.reply(404, {"error": "I don't know that one."})

    do_HEAD = do_GET

    def file(self, text):
        try:
            path = self.desk.readable(text)
            if path.suffix.lower() not in READABLE:
                raise Refused("I don't read that kind of file.")
            size = path.stat().st_size
            if size > 5000000 and away(path):        # reading it now would hold up the window
                raise Refused("That file is still in Dropbox.")
            m = re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers.get("Range") or "")
            first, last = (int(m[1]), min(int(m[2]), size - 1)) if m else (0, size - 1)
            with open(path, "rb") as f:
                f.seek(first)
                body = f.read(max(0, last - first + 1))
        except (Refused, OSError) as e:
            return self.reply(404, {"error": str(e)})
        self.reply(206 if m else 200, body, "application/octet-stream",
                   [("Content-Range", f"bytes {first}-{last}/{size}")] if m else [])

    def do_POST(self):
        size, url = int(self.headers.get("Content-Length") or 0), urllib.parse.urlsplit(self.path)
        if url.path == "/api/keep" and self.trusted() and 0 <= size <= MOST:
            self.close_connection = True             # if it stops halfway, the rest of the file isn't a new question
            self.desk.seen, self.desk.busy = time.time(), self.desk.busy + 1
            try:
                return self.work(lambda name: self.desk.keep(name, size, self.rfile.read), urllib.parse.parse_qs(url.query).get("name", [""])[0])
            finally:
                self.desk.busy -= 1
        if url.path == "/api/pour" and self.trusted() and 0 <= size <= POUR:
            ask, self.desk.seen = urllib.parse.parse_qs(url.query), time.time()
            data = self.rfile.read(size)
            return self.work(lambda x: self.desk.pour(int(x["n"][0]), int(x["k"][0]), data), ask)
        if not self.trusted() or not 0 <= size <= 1000000:
            self.close_connection = True
            return self.reply(403, {"error": "No."})
        body = self.rfile.read(size)
        what = self.path[5:] if self.path.startswith("/api/") else ""
        if what == "quit":
            self.reply(200, {})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        if what == "window":
            return self.work(self.desk.window, None)
        self.desk.seen = time.time()
        if what not in ("choose", "forget", "draft", "save", "peaks", "save_set", "build", "open", "settings",
                        "state", "adopt", "take_song", "sync", "session", "views", "view", "map", "save_map", "prepare", "fetch", "sounds", "tones", "find_cues", "template", "loops", "section", "home", "swap", "groups",
                        "practice", "planning", "mixes", "templates"):
            return self.reply(404, {"error": "I don't know that one."})
        try:
            ask = json.loads(body or b"{}")
        except ValueError:
            return self.reply(400, {"error": "I couldn't read that."})
        self.work(getattr(self.desk, what), ask)

    def work(self, job, ask):
        try:
            got = job(ask)
        except (Refused, sb.BuildError) as e:
            return self.reply(400, {"error": str(e)})
        except PermissionError as e:
            return self.reply(400, {"error": f"macOS didn't let me use '{e.filename}'. Allow it in System Settings, "
                                             "Privacy & Security, Files and Folders."})
        except (OSError, KeyError, TypeError, ValueError, UnicodeDecodeError) as e:
            print(time.strftime("%F %T"), repr(e), file=sys.stderr, flush=True)
            return self.reply(500, {"error": f"Something went wrong: {e}"})
        self.reply(200, got)


CODE = [Path(__file__).resolve(), HERE / "session_builder.py", HERE / "session_sync.py", HERE / "session_scenes.py",
        HERE / "session_import.py", HERE / "session_template.py", HERE / "session_timecode.py", HERE / "session_cues.py",
        HERE / "session_loops.py", HERE / "session_practice.py", HERE / "session_planning.py", HERE / "session_mixes.py",
        HERE / "session_rings.py", HERE / "session_busses.py"]
WEB_FONTS = re.compile(r'<link rel="stylesheet" href="https://fonts\.googleapis\.com/[^"]*">')
WAIT = b"""<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="2"><title>Session Builder</title>
<body style="font: 15px -apple-system, sans-serif; background: #d4d4d4; padding: 40px">
<p><strong>Session Builder was updated and is restarting.</strong></p>
<p>If this stays here, save your changes in the other Session Builder window, or close it.</p>"""


def stamp():
    files = CODE + [PAGE / "menu.js", PAGE / "index.html", PAGE / "support.js"]
    try:
        return f"{HERE}|" + "|".join(str(f.stat().st_mtime_ns) for f in files)
    except OSError:                                  # a file is being replaced right now
        return ""


def whole():
    """Whether every program file is there and reads as Python, so starting again is safe."""
    try:
        for f in CODE:
            compile(f.read_bytes(), str(f), "exec")
    except (OSError, SyntaxError, ValueError):
        return False
    return True


class Local(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):                           # without looking up this computer's name, which takes some Macs seconds
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


def make_server(base=HERE, port=0, token=None):
    desk, token = Desk(base), token or secrets.token_urlsafe(24)
    handler = type("Bound", (Handler,), {"desk": desk, "token": token, "stamp": stamp()})
    server = Local(("127.0.0.1", port), handler)
    desk.url = f"http://127.0.0.1:{server.server_address[1]}/"
    return server, desk, token


def serve(again=False):
    was = {}
    if again:                                        # the open window goes on with the same address
        with contextlib.suppress(OSError, ValueError):
            was = json.loads((HOME / "running.json").read_text())
    try:
        server, desk, token = make_server(port=was.get("port", 0), token=was.get("token"))
    except OSError:
        server, desk, token = make_server()
    mine, renew = server.RequestHandlerClass.stamp, []
    HOME.mkdir(parents=True, exist_ok=True)
    state = HOME / "running.json"
    fd = os.open(state, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"port": server.server_address[1], "token": token}, f)

    def watch():                                     # without the icon, it stops once no window is left
        start, before = time.time(), mine
        while desk.menu or time.time() - max(start, desk.seen) < IDLE or desk.busy:
            time.sleep(LOOK)
            now = stamp()
            if now and now != mine and now == before and not desk.busy and not (desk.unsaved and desk.open_now()) and whole():
                renew.append(now)                    # the files were updated and have settled
                break
            before = now
        server.shutdown()

    def listen(menu):
        for line in menu.stdout:
            if not desk.heard(line.strip()):
                return server.shutdown()
        desk.menu = None

    if MAC:
        desk.menu = subprocess.Popen(["/usr/bin/osascript", "-l", "JavaScript", str(PAGE / "menu.js")], text=True,
                                     encoding="utf-8", stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        desk.tell()
        threading.Thread(target=listen, args=(desk.menu,), daemon=True).start()
    threading.Thread(target=watch, daemon=True).start()
    server.serve_forever()
    if desk.menu:
        with contextlib.suppress(OSError):
            desk.menu.terminate()
    if renew:
        server.server_close()
        restart()


def inside():
    """Work for the Mac app, which starts this and has the window. It stops when the app does."""
    global FRAME
    FRAME = Frame(io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8"), io.TextIOWrapper(os.fdopen(os.dup(1), "wb"), encoding="utf-8"))
    os.dup2(2, 1)                                    # anything else that prints goes to the log
    ask = json.loads(FRAME.stdout.readline())
    base = Path(ask["folder"])
    if ask.get("new"):
        tools.progress = lambda part: FRAME.say(done=round(part, 3))
        with contextlib.suppress(OSError, ValueError, AttributeError):
            lend_sounds(base, json.loads((HOME / "settings.json").read_text()))
        tools.set_up(base, english_voice())
    try:
        server, desk, token = make_server(base, ask.get("port") or 0, ask.get("token"))
    except OSError:
        server, desk, token = make_server(base)
    desk.menu = FRAME
    with contextlib.suppress(OSError, ValueError, TypeError):
        last = Path(json.loads((HOME / "last.json").read_text()))
        desk.latest = last if last.exists() else None

    def listen():
        for line in FRAME.stdout:
            if not FRAME.picked(line) and not desk.heard(line.strip()):
                break
        FRAME.gone()
        while desk.busy:                             # a set you're building gets finished
            time.sleep(0.1)
        server.shutdown()

    threading.Thread(target=listen, daemon=True).start()
    FRAME.say(url=desk.url, token=token)
    desk.tell()
    server.serve_forever()


def restart():
    """This program again, as its files are now."""
    os.execv(sys.executable, [sys.executable, str(Path(__file__).resolve()), "serve", "again"])


# ------------------------------------------------------------ the window

def running():
    """(address, stamp, token) of a server that's already up, or None."""
    try:
        state = json.loads((HOME / "running.json").read_text())
        url = f"http://127.0.0.1:{int(state['port'])}"
        ask = urllib.request.Request(url + "/api/hello", headers={"X-App": state["token"]})
        with DIRECT.open(ask, timeout=3) as r:
            return url, json.load(r)["stamp"], state["token"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # never through a proxy


def launch():
    up = running()
    if up and up[1] != stamp():                      # the files were updated since it started
        with contextlib.suppress(OSError):
            DIRECT.open(urllib.request.Request(up[0] + "/api/quit", b"{}", {"X-App": up[2]}), timeout=3).close()
        up = None
        time.sleep(0.5)
    if not up:
        HOME.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            (HOME / "running.json").unlink()
        with open(HOME / "log.txt", "w") as log:
            subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "serve"], stdin=subprocess.DEVNULL,
                             stdout=log, stderr=log, start_new_session=True, cwd=str(HERE))
        for _ in range(100):
            time.sleep(0.1)
            up = running()
            if up:
                break
        else:
            raise SystemExit(f"Session Builder didn't start. See {HOME / 'log.txt'}")
    if MAC:
        DIRECT.open(urllib.request.Request(up[0] + "/api/window", b"{}", {"X-App": up[2]}), timeout=5).close()
    else:
        window(up[0] + "/")


BROWSERS = ("Google Chrome", "Microsoft Edge", "Brave Browser")
FIND = """on run a
  tell application "%s"
    if not running then return "no"
    repeat with w in windows
      if URL of active tab of w starts with (item 1 of a) then
        if (count of a) > 1 then set URL of active tab of w to (item 2 of a)
        set index of w to 1
        activate
        return "yes"
      end if
    end repeat
  end tell
  return "no"
end run"""


def browser():
    """(name, where it is) of a browser that can open a window without tabs, or None."""
    for name in BROWSERS:
        for apps in (Path("/Applications"), Path.home() / "Applications"):
            if (apps / f"{name}.app").is_dir():
                return name, apps / f"{name}.app"
    return None


def bring(url, there):
    """Put the window in front, or open one."""
    name = (browser() or [None])[0]
    if there and name:
        home, _, part = url.partition("#")
        with contextlib.suppress(subprocess.TimeoutExpired):
            got = subprocess.run(["osascript", "-e", FIND % name, home] + ([url] if part else []),
                                 capture_output=True, text=True, timeout=60)
            if got.stdout.strip() == "yes":
                return
    window(url)


def window(url):
    """A window of its own if there's a browser that can do that, else a tab."""
    if MAC:
        found = browser()
        if found and subprocess.run(["open", "-na", str(found[1]), "--args", f"--app={url}",
                                     "--window-size=1360,900"], check=False).returncode == 0:
            return
        subprocess.run(["open", url], check=False)
    else:
        print(f"Open {url} in your browser.")


PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleName</key><string>Session Builder</string>
<key>CFBundleDisplayName</key><string>Session Builder</string>
<key>CFBundleIdentifier</key><string>local.session-builder</string>
<key>CFBundleVersion</key><string>1</string>
<key>CFBundleShortVersionString</key><string>1.0</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleExecutable</key><string>launch</string>
<key>CFBundleIconFile</key><string>icon</string>
<key>LSUIElement</key><true/>
<key>NSAppleEventsUsageDescription</key><string>To bring the Session Builder window to the front.</string>
<key>NSFileProviderDomainUsageDescription</key><string>Your songs and sets are in this folder.</string>
<key>NSDocumentsFolderUsageDescription</key><string>Your songs and sets are in this folder.</string>
<key>NSDesktopFolderUsageDescription</key><string>Your songs and sets are in this folder.</string>
<key>NSDownloadsFolderUsageDescription</key><string>Your songs and sets are in this folder.</string>
<key>NSRemovableVolumesUsageDescription</key><string>Your songs and sets are on this drive.</string>
</dict></plist>
"""


def make_app(apps):
    """Write Session Builder.app into `apps`. It runs the files in this folder, so updates need no reinstall."""
    app = apps / "Session Builder.app"
    if app.exists():
        if "local.session-builder" not in (app / "Contents/Info.plist").read_text(errors="ignore"):
            raise SystemExit(f"There's another app at {app}, so I left it alone.")
        shutil.rmtree(app)
    (app / "Contents/MacOS").mkdir(parents=True)
    (app / "Contents/Resources").mkdir()
    (app / "Contents/Info.plist").write_text(PLIST)
    shutil.copyfile(PAGE / "icon.icns", app / "Contents/Resources/icon.icns")
    script = app / "Contents/MacOS/launch"
    script.write_text(f"""#!/bin/bash
python={shlex.quote(sys.executable)}
file={shlex.quote(str(Path(__file__).resolve()))}
say() {{ /usr/bin/osascript -e 'on run a' -e 'display dialog (item 1 of a) with title "Session Builder" buttons {{"OK"}} default button 1' -e 'end run' "$1"; exit 1; }}
[ -x "$python" ] || python=/usr/bin/python3
[ -f "$file" ] || say "I can't find my folder. If you moved it, open Terminal there and run: python3 session_app.py install"
problem=$("$python" "$file" 2>&1) && exit
case "$problem" in   # macOS keeps apps out of Dropbox and the like, but lets Terminal in
  *"not permitted"*|*"ermission denied"*) open -a Terminal "$(dirname "$0")/../Resources/open.command" && exit ;;
esac
say "$(printf '%s' "$problem" | tail -n 3)"
""")
    helper = app / "Contents/Resources/open.command"
    helper.write_text(f"""#!/bin/bash
clear
python={shlex.quote(sys.executable)}
[ -x "$python" ] || python=/usr/bin/python3
"$python" {shlex.quote(str(Path(__file__).resolve()))} && echo "Session Builder is open. You can close this window."
""")
    script.chmod(0o755)
    helper.chmod(0o755)
    return app


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    missing = [n for n in ("index.html", "support.js", "menu.js", "icon.icns") if not (PAGE / n).is_file()]
    if missing:
        raise SystemExit("The 'app' folder has to sit next to session_app.py. Missing: " + ", ".join(missing))
    if not hasattr(sb, "LOOP_BARS"):
        raise SystemExit("Your session_builder.py is an older version. Replace it with the newest one first.")
    if args in (["serve"], ["serve", "again"]):
        serve(again=len(args) > 1)
    elif args == ["inside"]:
        inside()
    elif args == ["install"]:
        if not MAC:
            raise SystemExit("Installing works on a Mac. Here, run: python3 session_app.py")
        apps = Path("/Applications")
        if not os.access(apps, os.W_OK):
            apps = Path.home() / "Applications"
            apps.mkdir(exist_ok=True)
        app = make_app(apps)
        print(f"Made {app}\nOpen it from Applications or Spotlight. Opening it now.")
        subprocess.run(["open", str(app)], check=False)
    elif not args:
        launch()
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
