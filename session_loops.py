"""Loops, percussion, drones and textures to put under a song. Used by session_builder.py and session_app.py.

They come from the template's own tracks, which have a Session View clip for every key, or from audio files:
your Splice folder, the 'Loops' folder and any other folder you add. Each one gets a track of its own, in the
template's group for it. In song.txt:

    loops: Altar > drones @ Verse 1, Chorus #2; ~/Splice/shaker 120.wav > perc @ Chorus bars 5-8 (beats)

Your own audio goes there too, marked 'once'. It plays one time from where you put it, and may run on past the
section's end. Like the song's stems, it follows the tempo and the key:

    loops: Audio/crowd.wav @ Break (once); Audio/riser.wav > SYNTH @ Verse 2 bars 7-9 (once)
"""
import copy
import math
import os
import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

import session_builder as sb

LANES = ("perc", "loops", "drones", "textures")
MORE = ("arps", "strings", "vox", "fx")          # if your template has them, in small letters: a group called FX is for stems
CALLED = {"perc": "perc percussion percs shakers", "loops": "loop loops arps", "drones": "drone drones pad pads",
          "textures": "texture textures ambience atmos ambient"}
WORDS = {"arps": "arp arps arpeggio arpeggios arpeggiated", "vox": "vox vocal vocals voice voices choir chant chop chops",
         "fx": "fx sfx riser risers uplifter downlifter impact impacts sweep sweeps swell swells boom booms transition transitions reverse",
         "strings": "strings string violin violins viola cello guitar guitars ukulele ukelele mandolin banjo dulcimer trumpet horn horns brass sax flute"}
STILL = ("drones", "textures")   # they have no beat, so they play straight through, and come in and out softly
MODES = {"beats": 0, "complex": sb.COMPLEX}
VIEWS = {"arrangement": "Only in Arrangement View", "session": "Only in Session View"}      # said on the clip itself
LIMIT = 6000                     # files to list from one folder
EPS = 1e-3
DOWN, START = .0011, 10 ** (-12 / 20)      # a fader that's all the way down, and where it starts instead: -12 dB
FADER = "DeviceChain/Mixer/Volume/Manual"


@dataclass
class Use:
    """One loop in a song, as you wrote it."""
    what: str                    # a template track, or a file
    group: str
    where: list                  # the numbers of the sections it plays in
    warp: str = ""               # 'beats' or 'complex', or whatever suits it
    stay: bool = False           # in its own key
    view: str = ""               # only in this view
    bpm: float = 0.0             # its own tempo, if its name doesn't say
    cuts: dict = field(default_factory=dict)     # {section: [(bar, beat, last bar, last beat)]} where it doesn't play through
    once: bool = False           # your own audio, that doesn't go round

    def spans(self, i, section, whole=None):
        """[(from, to)] in beats, for where it plays in that section in the arrangement. `whole` is the section at its longest."""
        if not self.once or i not in self.cuts:
            return sb.spans_of(self.cuts[i], section) if i in self.cuts else [(0.0, section.beats)]
        # Every one of these starts it again. It can run on past the end of the section, but not because that got shorter.
        full, starts = (whole or section).beats, [(sb.beats_of(cut, section.sig)) for cut in sorted(self.cuts[i])]
        return [(a, b if b > full + EPS else min(b, section.beats)) for a, b in starts if a < section.beats - EPS]

    @property
    def file(self):
        return is_file(self.what)

    @property
    def name(self):
        return Path(self.what).stem if self.once else tidy(Path(self.what).stem) if self.file else self.what

    @property
    def label(self):
        return f"{'audio' if self.once else 'loop'}: {self.what} > {self.group}".lower()


def is_file(what):
    return Path(what).suffix.lower() in sb.AUDIO and re.search(r"[/\\]", what) is not None


def written(path, base=None):
    """A file's name in song.txt: short if it's in your home folder or next to the songs, and safe to read back."""
    for root, start in ((base, ""), (Path.home(), "~/")):
        if root and Path(root) in Path(path).parents:
            path = start + Path(path).relative_to(root).as_posix()
            break
    return escaped(str(path))


def escaped(name):
    """'#2' stays as it is. That's how you tell two tracks with one name apart."""
    return re.sub(r"[%;|@>]|#(?!\d+$)", lambda m: f"%{ord(m[0]):02X}", name)


def place(what, base):
    """The file that `written` wrote."""
    path = Path(what).expanduser()
    return path if path.is_absolute() else Path(base) / path


def options(text):
    """What's in the brackets after a loop, or None if they belong to the section's name."""
    out = {}
    for part in filter(None, (x.strip().lower() for x in text.split(","))):
        if part in MODES:
            out["warp"] = part
        elif part == "own key":
            out["stay"] = True
        elif part == "once":
            out["once"] = True
        elif m := re.fullmatch(r"(arrangement|session) only", part):
            out["view"] = m[1]
        elif m := re.fullmatch(r"(\d+(?:\.\d+)?) ?bpm", part):
            out["bpm"] = float(m[1])
        else:
            return None
    return out


def part_of(text, sections):
    """(section, what `Use.cuts` holds) for 'Verse 1 bars 3-6'."""
    i = spot(text, sections)
    m = sb.PART.fullmatch(text.strip()) if i is None else None
    return (i, None) if m is None else (spot(m["name"], sections), sb.cut_in(m))


def read(text, sections, path, sure=True, recorded=None):
    """(loops, places that aren't there any more) from the setting. Not `sure`: `sections` only has their names right.

    'all' is the first `recorded` of them: the empty sections come after those, and stay empty until you name them.
    """
    uses, lost = [], []
    for part in filter(None, (x.strip() for x in text.split(";"))):
        what, at, where = part.rpartition(" @ ")
        what, _, group = (x.strip() for x in what.partition(">"))
        what, how = urllib.parse.unquote(what), {}
        m = re.fullmatch(r"(.*\S)\s*\(([^()]*)\)", where)
        if m and options(m[2]) is not None:
            where, how = m[1], options(m[2])
        if not at or not what or not 0 <= how.get("bpm", 60) <= 999:
            raise sb.BuildError(f"{path}: I can't read '{part}' in 'loops'. Write it like 'Altar > drones @ Verse 1, Chorus #2'.")
        found, cuts = [], {}
        for name in [where] if part_of(where, sections)[0] is not None else where.split(","):
            i, cut = part_of(name, sections)
            if name.strip().lower() == "all" and i is None:
                found += range(len(sections) if recorded is None else recorded)
            elif i is None or cut and (not 1 <= cut[0] <= cut[2] or sure and not Use(what, group, [], cuts={i: [cut]}, **how).spans(i, sections[i])):
                lost.append(f"{Use(what, group, []).name} @ {name.strip()}")
            elif cut:
                cuts.setdefault(i, []).append(cut)
            else:
                found.append(i)
        if found or cuts:
            uses.append(Use(what, group, sorted({*found, *cuts}), **how, cuts={i: c for i, c in cuts.items() if i not in found}))
    return uses, lost


def said(uses, sections, recorded=None):
    """The setting that `read` reads."""
    names, out = [s.called for s in sections], []
    whole = [*range(len(names) if recorded is None else recorded)]
    for use in uses:
        for lone in (True, False):                   # a name with a comma in it needs a line to itself
            at = [i for i in use.where if ("," in names[i]) == lone]
            places = [label_of(i, names) + end for i in at for end in ([sb.told(c) for c in use.cuts[i]] if i in use.cuts else [""])]
            if len(whole) > 1 and at[:len(whole)] == whole and not use.cuts and not lone:
                places[:len(whole)] = ["all"]
            for places in [[x] for x in places] if lone else [places] if at else []:
                how = ["once"] * use.once + [use.warp] * bool(use.warp) + ["own key"] * use.stay + [f"{use.view} only"] * bool(use.view) + [f"{use.bpm:g} bpm"] * bool(use.bpm)
                out.append(f"{escaped(use.what)}{f' > {use.group}' if use.group else ''} @ {', '.join(places)}" + (f" ({', '.join(how)})" if how else ""))
    return "; ".join(out)


def label_of(i, names):
    nth = sum(n.lower() == names[i].lower() for n in names[:i + 1])
    return names[i] + (f" #{nth}" if nth > 1 else "")


def moved(text, old, new, was, recorded=(None, None)):
    """(the setting, what has no place any more) once the sections are `new`. `was` says which of the `old` ones they were,
    and `recorded` how many of the old and of the new ones aren't empty."""
    made = [[sb.Section(n, 1, (4, 4)) for n in names] for names in (old, new)]
    try:
        uses, lost = read(text, made[0], "", False, recorded[0])
    except sb.BuildError:
        return "", [text]
    for use in uses:
        lost += [f"{use.name} @ {old[i]}" for i in use.where if i not in was]
        use.where, use.cuts = [k for k, i in enumerate(was) if i in use.where], {k: use.cuts[i] for k, i in enumerate(was) if i in use.cuts}
    return said([u for u in uses if u.where], made[1], recorded[1]), lost


def spot(name, sections):
    try:
        return sb.find_section(name, sections, "")
    except sb.BuildError:
        return None


# ------------------------------------------------------------ what a file's name says

def pieces_of(name):
    return [x for x in re.split(r"[\s_()\[\],]+|(?<=[A-Za-z#])-|-(?=[A-Za-z])", re.sub(r"\[[^\]]*\d{6}[^\]]*\]", " ", name)) if x]


def said_tempo(name):
    """The tempo in a file's name if it says that's what it is: 'riser 80bpm', and not 'take 80'."""
    m = re.search(r"(?<![\d.])(\d{2,3}(?:\.\d+)?)[\s_-]*bpm", name, re.I)
    return float(m[1]) if m and 20 <= float(m[1]) <= 999 else 0.0


def tempo_of(name):
    """The tempo in a file's name: 'sweep B 80bpm' or 'cw_170_Siberia'. 0 if there is none."""
    m = re.search(r"(?<![\d.])(\d{2,3}(?:\.\d+)?)[\s_-]*bpm", name, re.I)
    found = [float(m[1])] if m else [float(x) for x in pieces_of(name) if re.fullmatch(r"\d{2,3}", x)]
    return next((x for x in found if 50 <= x <= 220), 0.0)


KEY = re.compile(r"([A-Ga-g])(#|b|♯|♭|sharp|flat)?(m|min|minor|maj|major)?")


def key_of(name):
    """The key in a file's name, like 'Eb' or 'F#m'. "" if there is none."""
    parts = pieces_of(name)
    for i, part in enumerate(parts):
        m = KEY.fullmatch(part)
        if not m or (m[1].islower() and not m[2]) or part.lower() in ("am", "em") and part.islower():
            continue
        if not m[2] and not m[3]:                    # a letter alone is often only a word
            near = " ".join(parts[max(0, i - 1):i] + parts[i + 1:i + 2]).lower()
            sure = f"({part})" in name or re.search(r"\bin\b|bpm|\b\d{2,3}\b", near) or i == len(parts) - 1
            if not sure and not (i == 0 and m[1] != "A" and not re.match(r"(e|a) (piano|guitar|bass)", " ".join(parts[:2]).lower())):
                continue
        flat = {"#": "#", "♯": "#", "sharp": "#", "b": "b", "♭": "b", "flat": "b"}.get(m[2] or "", "")
        return m[1].upper() + flat + ("m" if (m[3] or "") in ("m", "min", "minor") else "")
    return ""


def lane_in(group):
    """The kind of loops a group is for, by its name, or nothing if it's for stems."""
    name = group.strip()
    return name if name in MORE else next((lane for lane, names in CALLED.items() if name.lower() in names.split()), "")


def more_in(live):
    """The groups for loops that a set has on top of the four."""
    return tuple(lane for lane in MORE if any(live.name(g).strip() == lane for x in live.lenders() for g in x.groups()))


def lane_of(*names, more=()):
    """Which group a loop belongs in, by the words in its name, and then its folders. `more` are the ones you have on top of the four."""
    for name in names:
        found = set(sb.words(name)) | set(re.findall(r"[a-z]+", name.lower()))
        for lane, these in (("drones", "drone drones pad pads"),
                            ("textures", "texture textures ambience ambient atmos atmosphere atmospheric foley noise field birds rain vinyl"),
                            ("perc", "perc percussion shaker shakers tamb tambourine tambourines clap claps snap snaps hat hats hihat rim rims kick "
                                     "snare drum drums top tops conga congas bongo bongos stomp stomps cajon ride cymbal beat beats breakbeat")):
            if found & set(these.split()):
                return lane
        for lane in more:
            if found & set(WORDS[lane].split()):
                return lane
    return "loops"


def tidy(name):
    """A name to read: 'SO_AM_120_shaker_dust' is 'so am 120 shaker dust' to nobody."""
    name = re.sub(r"\[[^\]]*\d{6}[^\]]*\]", " ", name)
    parts = [x for x in re.split(r"[\s_]+", name) if x]
    while len(parts) > 2 and re.fullmatch(r"[A-Z0-9]{2,5}", parts[0]) and not re.fullmatch(r"\d{2,3}", parts[0]):
        parts.pop(0)                                 # the pack's initials
    kept = [x for x in parts if not re.fullmatch(r"\(?\d{2,3}(\.\d+)?(bpm)?\)?", x, re.I) and x.lower() != "bpm"]
    return " ".join(kept or parts).strip(" -") or name


def one_shot(path):
    return re.search(r"one[\s_-]?shot|(^|[\s_/-])(hit|stab)s?([\s_/.-]|$)", path, re.I) is not None


def listing(root, sure=True):
    """Every audio file in a folder that could be a loop. `sure` takes all but the one-shots."""
    out = []
    for here, folders, names in os.walk(root):
        folders[:] = sorted(d for d in folders if not d.startswith("."))
        for name in sorted(names):
            path = Path(here) / name
            if name.startswith(".") or path.suffix.lower() not in sb.AUDIO:
                continue
            inside = path.relative_to(root).as_posix()
            if one_shot(inside) or not sure and not (tempo_of(path.stem) or re.search(
                    r"loop|drone|pad|atmos|texture|ambien|foley|noise|field", inside, re.I)):
                continue
            out.append(path)
            if len(out) >= LIMIT:
                return out
    return out


# ------------------------------------------------------------ the template's own

ROW = re.compile(r"([A-G][#b]?)(?:/[A-G][#b]?)?(?![a-z])", re.I)


def key_row(text):
    """The key a clip or scene is for: 'KEY: Db (Bounce)', 'C#/Db PAD', 'eb' or 'F# - Plucky'. None if it isn't for one."""
    m = ROW.match(re.sub(r"^\s*key\s*:\s*", "", text.strip(), flags=re.I))
    return sb.key_number(m[1][0].upper() + m[1][1:].lower())[0] if m and (len(text.strip()) <= 3 or m[1][0].isupper()) else None


@dataclass
class Own:
    """A track of loops in the template, with the clip for each key."""
    name: str
    group: str
    track: object
    clips: dict = field(default_factory=dict)        # {key number: clip}

    @property
    def lane(self):
        return lane_in(self.group) or "loops"

    @property
    def midi(self):
        return self.track.tag == "MidiTrack"

    @property
    def keyed(self):
        """Whether another key sounds different."""
        about = lambda c: tuple(value(c, p) for p in ("PitchCoarse", "SampleRef/FileRef/Path"))
        return len(self.clips) > 1 and (self.midi or len({about(c) for c in self.clips.values()}) > 1)


def value(el, path, default=""):
    found = el.find(path)
    return default if found is None else found.get("Value", default)


def own_loops(live):
    """The loops in an open template, in its order."""
    groups = {g.get("Id"): live.name(g) for g in live.groups()}
    lanes = {i for i, n in groups.items() if lane_in(n)}
    scenes = [value(s, "Name") for s in live.live.iterfind("Scenes/Scene")]
    out, seen = [], {}
    for track in live.tracks:
        if track.tag not in ("AudioTrack", "MidiTrack") or live.parent(track) not in lanes:
            continue
        clips = {}
        for k, slot in enumerate(track.iterfind("DeviceChain/MainSequencer/ClipSlotList/ClipSlot")):
            clip = next(iter(slot.iterfind("ClipSlot/Value/*")), None)
            if clip is None:
                continue
            for text in (scenes[k] if k < len(scenes) else "", value(clip, "Name")):
                if key_row(text) is not None:
                    clips.setdefault(key_row(text), clip)
                    break
            else:
                clips.setdefault(None, clip)
        if clips:
            name, group = live.name(track).strip(), groups[live.parent(track)].strip()
            seen[name.lower(), group.lower()] = n = seen.get((name.lower(), group.lower()), 0) + 1
            if len(clips) > 1:
                clips.pop(None, None)
            out.append(Own(name if n == 1 else f"{name} #{n}", group, track, clips))
    return out


def on_lane(live, track):
    """Whether a track is in one of the groups for loops."""
    group = next((g for g in live.tracks.findall("GroupTrack") if g.get("Id") == live.parent(track)), None)
    return group is not None and bool(lane_in(live.name(group)))


def more_of(live, track):
    """Whether a track is in one of the groups that never take stems, like 'vox'."""
    return any(live.name(g).strip() in MORE for g in live.tracks.findall("GroupTrack") if g.get("Id") == live.parent(track))


def sort_of(live, track):
    """The kind of stem that a track for loops could be taken for: 'perc 1' for percussion."""
    group = next((live.name(g) for g in live.tracks.findall("GroupTrack") if g.get("Id") == live.parent(track)), "")
    return {"perc": "percussion", "loops": "percussion", "drones": "fx", "textures": "fx", "arps": "synth", "strings": "strings", "vox": "vocals",
            "fx": "fx"}.get(lane_in(group), "")


def markers_of(clip):
    return sorted((float(m.get("SecTime")), float(m.get("BeatTime"))) for m in clip.iterfind("WarpMarkers/WarpMarker"))


def seconds_at(marks, beat):
    """Where a beat of a warped clip is in its file."""
    a, b = next((p for p in zip(marks, marks[1:]) if beat < p[1][1]), marks[-2:])
    return a[0] + (beat - a[1]) * (b[0] - a[0]) / (b[1] - a[1])


def shown(live, near=None):
    """The template's loops as the window lists them. Each one has a row for every key: what plays, and which part of it."""
    out = []
    level = lambda t: float(value(t, FADER, "1"))
    groups = {g.get("Id"): g for g in live.groups()}
    for own in live.loops():
        rows, fader = {}, level(own.track)
        loud = (fader if fader > DOWN else START) * level(groups[live.parent(own.track)])
        for key, clip in own.clips.items():
            marks, path = markers_of(clip), value(clip, "SampleRef/FileRef/Path")
            if own.midi or len(marks) < 2 or value(clip, "Loop/LoopOn") != "true" or marks[-1][1] <= marks[-2][1]:
                continue
            spare = near / value(clip, "SampleRef/FileRef/RelativePath") if near and value(clip, "SampleRef/FileRef/RelativePath") else None
            if spare is not None and not there(path) and there(spare):
                path = os.path.normpath(spare)
            ends = [seconds_at(marks, float(value(clip, f"Loop/{p}"))) for p in ("LoopStart", "LoopEnd")]
            tune = float(value(clip, "PitchCoarse", "0")) + float(value(clip, "PitchFine", "0")) / 100
            rows["" if key is None else str(key)] = [str(path), *(round(max(0.0, x), 4) for x in ends), round(pace_of(clip), 3), tune,
                                                     round(loud * float(value(clip, "SampleVolume", "1")), 3)]
        some = next(iter(own.clips.values()))
        out.append({"what": escaped(own.name), "name": own.name, "group": own.group, "lane": own.lane, "midi": own.midi, "keyed": own.keyed,
                    "keys": sorted(k for k in own.clips if k is not None), "color": int(value(own.track, "Color", "13")), "rows": rows,
                    "warp": next((n for n, v in MODES.items() if str(v) == value(some, "WarpMode")), "")})
    return out


def there(path):
    try:
        return os.path.isfile(path)
    except (OSError, ValueError):
        return False


def about(path, root, base, more=()):
    """What the window shows of a file."""
    inside = path.relative_to(root)
    return {"what": written(path, base), "name": tidy(path.stem), "lane": lane_of(path.stem, *reversed(inside.parts[:-1]), more=more),
            "bpm": tempo_of(path.stem), "key": key_of(path.stem), "in": " / ".join(inside.parts[-3:-1]), "path": str(path)}


def pace_of(clip):
    """The tempo a warped clip was made at."""
    marks = markers_of(clip)
    if len(marks) < 2 or marks[-1][0] <= marks[0][0]:
        return 0.0
    first = marks[:2] if len(marks) == 2 else [marks[0], marks[-2]] if marks[-2][0] > marks[0][0] else marks[:2]
    return (first[1][1] - first[0][1]) / (first[1][0] - first[0][0]) * 60


def major(number, minor):
    """Pads and loops go by the major key with the same notes, so a song in Am gets the ones for C."""
    return (number + 3) % 12 if minor else number


def nearest(shift):
    shift %= 12
    return shift - 12 if shift > 6 else shift


def song_key(song):
    """The number of the key the song is played in, or None."""
    text = song.key or song.recorded_key
    if not text:
        return None
    number = major(*sb.key_number(text))
    return number if song.key else (number + song.transpose) % 12


def times(bpm, song_bpm):
    """1, or 2 or a half when the loop fits better at double or half time: 136 plays along with 68."""
    if not bpm:
        return 1.0
    return min((1.0, 0.5, 2.0), key=lambda f: abs(math.log2(bpm * f / song_bpm)) + (0 if f == 1 else .02))


def guess(seconds, near):
    """A tempo that makes this many seconds a whole number of bars, like Live does with a loop it doesn't know."""
    found = [(abs(bpm - round(bpm)) + .1 * abs(math.log2(bpm / near)), bpm) for bars in (1, 2, 4, 8, 16, 32)
             for bpm in [bars * 240 / seconds] if 55 <= bpm <= 185]
    return min(found)[1] if found else 0.0


# ------------------------------------------------------------ into a set

def lay(live, song, known, order, starts, shelf, base, taken, say):
    """Put a song's loops in, each on its own track. `known` is its sections, `order` is how they play, and `starts` is where they go."""
    here = recordings(live, song, known, order, starts, shelf, base, taken, say)
    target, busy, unkeyed, raised, switched = song_key(song), {}, [], [], False
    for use in [x for x in song.loops if not x.once]:
        got = (from_file if use.file else from_template)(live, song, use, target, shelf, base, [*taken, *here], say)
        alike = {x.group.lower() for home in live.lenders() for x in home.loops() if x.name.lower() == use.name.lower()}
        called = f"{use.name} ({use.group})" if len(alike) > 1 else use.name
        if got is None:
            if target is None and not use.file:
                unkeyed.append(use.name)
            continue
        track, clip, audio, rel = got
        if use.label not in live.homes:              # you ride the template's faders, and a loop you picked should be heard
            sb.val(track, "DeviceChain/Mixer/Speaker/Manual", True)
            down = float(value(track, FADER, "1")) <= DOWN
            if down or use.file:                     # samples are recorded much louder than stems
                sb.val(track, FADER, START)
            raised += [use.name] * down
        here.append(track)
        live.homes = {**live.homes, use.label: track}
        size = float(value(clip, "Loop/LoopEnd")) - float(value(clip, "Loop/LoopStart"))
        still, runs, plays = use.group.strip().lower() in " ".join(CALLED[x] for x in STILL).split(), [], []
        # Sections that go on in only one view have a clip of their own, and it takes over where the other one is by then.
        alike = [use] if use.view == "session" else [x for x in song.loops if x.view != "session" and x.label in (use.label, f"loop: {use.what} > ".lower())
                                                    and (x.warp, x.stay, x.bpm) == (use.warp, use.stay, use.bpm)]
        edges = [set(), set()]                       # where one of them starts, and where one stops
        for p, at in zip(order, starts):
            i, beats = p.turn.i, p.section.beats
            for x in alike:
                for a, b in x.spans(i, p.section) if i in x.where else ():
                    edges[0].add(round(at + a, 4))
                    edges[1].add(round(at + b, 4))
            if not any(i in x.where for x in alike):
                continue
            # Carry on into the next section, unless a beat would come out of step with its bars.
            if runs and abs(runs[-1][1] - at) < EPS and (still or abs((at - runs[-1][0]) / size - round((at - runs[-1][0]) / size)) < EPS):
                runs[-1][1] += beats
            else:
                runs.append([at, at + beats])
            if i not in use.where:
                continue
            for a, b in use.spans(i, p.section):     # where you cut it short, the rest stays where it was
                if plays and plays[-1][0] == runs[-1][0] and abs(plays[-1][2] - at - a) < EPS:
                    plays[-1][2] = at + b
                else:
                    plays.append([runs[-1][0], at + a, at + b])
        mine = busy.setdefault(id(track), [])
        for begins, at, until in plays:
            if any(a < until - EPS and b > at + EPS for a, b in mine):
                say(f"{use.name} is in the same place twice, so I put it in once.")
                continue
            mine.append((at, until))
            live.add_loop(track, use.label, f"{song.title} - {called}", clip, at, until, audio, rel, use.view,
                          [still and round(t, 4) not in met for t, met in ((at, edges[1]), (until, edges[0]))], at - begins)
            switched = switched or use.view == "session"
    if unkeyed:
        say("I don't know this song's key, so I left these out: " + ", ".join(unkeyed) + ". Fill in its key first.")
    if raised:
        say("the faders of these loops are all the way down in your template, so I started them at -12 dB: " + ", ".join(raised) + ".")
    if switched:
        say("loops you want only in Session View are in the arrangement too, switched off.")


def recordings(live, song, known, order, starts, shelf, base, taken, say):
    """Put in your own audio, once from every place you gave it. Returns the tracks it's on."""
    here, laid, end, room = [], {}, starts[-1] + order[-1].section.beats, sb.roomy(known, [p.turn for p in order])
    for use in [x for x in song.loops if x.once]:
        path, spots = place(use.what, base), []
        for p, at in zip(order, starts):
            if p.turn.i in use.where:
                spots += [(at + a, at + b) for a, b in use.spans(p.turn.i, p.section, room[p.turn.i])]
        if not spots:
            continue
        if not path.is_file():
            say(f"I can't find {path.name}, so I left it out. It was in {path.parent}.")
            continue
        try:
            audio, rel = shelf.add(path, path.name)
        except sb.BuildError as e:
            say(str(e))
            continue
        track = live.homes.get(use.label)
        if track is None:
            if use.group and use.group.lower() != sb.NO_GROUP and not live.knows_group(use.group):
                say(f"your template has no group called {use.group}, so I picked a place for {use.name} myself.")
            track = live.track(use.name if sb.kind(use.name) == "stem" else "Your audio", "", [*taken, *here, live.tempo], use.group, own=True)
            live.homes = {**live.homes, use.label: track}
        here.append(track)
        said = use.bpm or said_tempo(path.stem)      # or else it was made for this song, at the tempo of its stems
        pace = said * times(said, song.bpm) if said else song.original_bpm
        pitch = 0 if use.stay or sb.fixed_pitch(path.stem, use.name, use.group) else song.transpose
        laid.setdefault(use.label, (track, []))[1].extend((at, until, use, audio, rel, audio.seconds * pace / 60, pitch) for at, until in spots)
    for label, (track, spots) in laid.items():       # it can be there more than once, with something else in the brackets
        spots.sort(key=lambda x: x[:2])
        for (at, until, use, audio, rel, beats, pitch), then in zip(spots, [x[0] for x in spots[1:]] + [end]):
            long = min(until, then, at + beats) - at
            if long > EPS:
                live.add_clip(track, f"{song.title} - {use.name}", audio, rel, at, 0.0, long, [(0.0, 0.0), (audio.seconds, beats)], pitch,
                              label=label, loop={"warp": MODES[use.warp or "complex"]})
    return here


def from_template(live, song, use, target, shelf, base, taken, say):
    own, source = next(((x, home) for home in live.lenders() for x in home.loops()
                        if x.name.lower() == use.what.lower() and use.group.lower() in ("", x.group.lower())), (None, None))
    if own is None:
        say(f"your template has no loop called {use.name}" + (f" in {use.group}" if use.group else "") + ", so I left it out.")
        return None
    use.group = own.group
    asis = [k for k, c in own.clips.items() if value(c, "PitchCoarse", "0") == "0"]
    home = asis[0] if use.stay and len(asis) == 1 else target
    if None in own.clips or not own.keyed:
        clip, shift = next(iter(own.clips.values())), 0
        if own.clips.keys() != {None} and len(own.clips) == 1 and home is not None and not own.midi and own.lane != "perc":
            shift = 0 if use.stay else nearest(home - next(iter(own.clips)))      # it's there in one key only
    elif home in own.clips:
        clip, shift = own.clips[home], 0
    elif home is None and target is not None:        # none of them is as it was recorded
        clip, shift = own.clips.get(target, next(iter(own.clips.values()))), 0
    elif home is None:
        return None
    elif own.midi:
        say(f"{use.name} has no clip for this song's key, so I left it out.")
        return None
    else:
        near = min(own.clips, key=lambda k: abs(nearest(home - k)))
        clip, shift = own.clips[near], nearest(home - near)
    track = live.homes.get(use.label)
    if track is None:
        track = own.track if source is live else live.borrow(own, source)
    if own.midi:
        return track, copy.deepcopy(clip), None, ""
    path = Path(value(clip, "SampleRef/FileRef/Path"))
    if value(clip, "IsWarped", "true") != "true" or value(clip, "Loop/LoopOn") != "true":
        if not path.is_file():
            say(f"turn on Warp and Loop for the {use.name} clip in your template, so it can follow the song. I left it out.")
            return None
        return made(live, song, use, path, target if shift or own.keyed else None, track, shelf, say)
    clip = copy.deepcopy(clip)
    if shift:
        sb.val(clip, "PitchCoarse", int(float(value(clip, "PitchCoarse", "0"))) + shift)
    if use.warp:
        sb.val(clip, "WarpMode", MODES[use.warp])
    if clip.find("Envelopes/Envelopes/*") is None:
        paced(clip, times(pace_of(clip), song.bpm))
    return track, clip, None, ""


def paced(clip, factor):
    """Have a clip's beats go by at double or half time."""
    if factor == 1:
        return
    spots = ("LoopStart", "LoopEnd", "StartRelative", "OutMarker", "HiddenLoopStart", "HiddenLoopEnd")
    for el in [e for p in spots for e in clip.findall(f"Loop/{p}")]:
        el.set("Value", f"{float(el.get('Value')) * factor:.12g}")
    for el in list(clip.iterfind("WarpMarkers/WarpMarker")) + list(clip.iterfind("SavedWarpMarkersForStretched/*")):
        if el.get("BeatTime") is not None:
            el.set("BeatTime", f"{float(el.get('BeatTime')) * factor:.12g}")


def from_file(live, song, use, target, shelf, base, taken, say):
    path = place(use.what, base)
    if not path.is_file():
        say(f"I can't find {path.name}, so I left it out. It was in {path.parent}.")
        return None
    use.group = use.group or lane_of(path.stem, path.parent.name, more=more_in(live))
    track = live.homes.get(use.label)
    if track is None:
        track = live.loop_track(use.name, use.group, taken)
    return made(live, song, use, path, None if use.stay else target, track, shelf, say)


def made(live, song, use, path, target, track, shelf, say):
    """(track, clip, audio, its name in the project) for a file."""
    try:
        audio, rel = shelf.add(path, path.name)
    except sb.BuildError as e:
        say(str(e))
        return None
    still = lane_of(use.group) in STILL
    known = use.bpm or tempo_of(path.stem)
    bpm = known or (song.bpm if still else guess(audio.seconds, song.bpm) or song.bpm)
    bpm *= times(known, song.bpm)
    beats = audio.seconds * bpm / 60
    bar = sb.bar_beats(song.sections[0].sig) if still and not known else 4.0
    whole = round(beats / bar) * bar                 # to the bar, whether it's a hair short or rings out
    loop = whole if whole and abs(beats - whole) < .02 * beats else max(1, beats // bar) * bar if beats >= bar else beats
    own = key_of(path.stem)
    pitch = nearest(target - major(*sb.key_number(own))) if own and target is not None and lane_of(use.group) != "perc" else 0
    plain = sb.Clip("", "", rel, 0.0, 0.0, float(loop), [(0.0, 0.0), (audio.seconds, audio.seconds * bpm / 60)], pitch,
                    track=track, audio=audio)
    clip = live.element(plain)
    for name, v in (("LoopOn", True), ("LoopStart", 0.0), ("LoopEnd", float(loop)), ("OutMarker", float(loop)),
                    ("HiddenLoopStart", 0.0), ("HiddenLoopEnd", float(loop))):
        sb.val(clip, f"Loop/{name}", v)
    sb.val(clip, "WarpMode", MODES[use.warp or ("beats" if lane_of(use.group) == "perc" else "complex")])
    return track, clip, audio, rel
