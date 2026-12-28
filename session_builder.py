#!/usr/bin/env python3
"""Build Ableton Live sets, marked up for AbleSet, from song folders.

    python3 session_builder.py new "Songs/Way Maker"      draft a song.txt
    python3 session_builder.py build "Songs/Way Maker"    build one song
    python3 session_builder.py build "Setlists/Sunday.txt"  build a setlist
    python3 session_builder.py check                      check template.als

Needs Python 3.8+ and nothing else. See README.md.
"""
import argparse
import array
import contextlib
import copy
import datetime
import filecmp
import gzip
import hashlib
import itertools
import json
import math
import os
import platform
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import urllib.parse
import wave
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import NamedTuple

AUDIO = {".wav", ".aif", ".aiff", ".flac", ".mp3", ".m4a", ".ogg"}
RATE = 48000
BEFORE_START = "-63072000"  # Live's time for "value before the first event"
SEND_OFF = "0.0003162277571"  # -inf dB
COMPLEX = 4                 # Live's warp mode for every clip, so the tempo can be changed later
REPITCH = 3                 # but timecode has to speed up and slow down like a tape, or it can't be read


class BuildError(Exception):
    """A problem the user can fix; shown without a traceback."""


# ------------------------------------------------------------ song files

@dataclass
class Section:
    name: str
    bars: int
    sig: tuple
    spot: str = ""               # for one from another song: what you call it there, like 'Chorus #2'
    song: str = ""               # and that song

    @property
    def beats(self):  # Live counts in quarter notes
        return self.bars * bar_beats(self.sig)

    @property
    def called(self):
        """Its name in an Arrangement: 'Chorus', or 'Chorus #2 from Way Maker'."""
        return lent_name(self.spot, self.song) if self.song else self.name


@dataclass
class Song:
    folder: Path
    title: str
    bpm: float
    original_bpm: float
    transpose: int
    count_in: int
    gap: int
    after: str
    lead_in: str
    click: str                   # make, pack (its own recording) or none
    cues: str
    key: str
    sections: list
    tempos: list                 # [(beats after the first section starts, bpm)]
    stems: list = field(default_factory=list)
    order: list = field(default_factory=list)   # [Turn], if rearranged
    empty: list = field(default_factory=list)   # sections nobody recorded here: empty ones, and ones from other songs. They're numbered on from `sections`
    guests: dict = field(default_factory=dict)  # {its name in small letters: the Song} for those other songs
    recorded_key: str = ""       # the key the stems are in
    left_out: str = ""           # stems that 'leave out' names
    routes: dict = field(default_factory=dict)  # {stem: (track name, group)} from 'tracks'; "" group: work it out
    loop: int = 4                # bars of click to loop after the song
    timecode: str = ""           # the time you gave it for lights and video, or none
    starts: str = ""             # the timecode it starts at in this set, if you want timecode
    placed: list = field(default_factory=list)   # your own cues: [(section number, beats into it, what it says)]
    misplaced: list = field(default_factory=list)            # ones whose place isn't there, as written
    more: list = field(default_factory=list)     # your own empty tracks: [(name, group, whether it's MIDI)]
    counts: str = "start"        # what the made cues count into: 'start' (only the song), 'sections' or nothing
    sound: str = ""              # the click sound this song asks for by name, or the one in Settings
    loops: list = field(default_factory=list)    # what you put under it from session_loops.py: [Use]
    lost_loops: list = field(default_factory=list)           # places for them that aren't there, as written
    absent: list = field(default_factory=list)   # stems you took out of a section, that aren't there

    @property
    def known(self):
        return self.sections + self.empty

    @property
    def flow(self):
        """Bars of click that loop after the song. A crossover goes straight on, so it has none."""
        return self.loop if self.after != "crossover" and self.click != "none" else 0


BUSSES = "BUSSES"         # the group of audio tracks that other groups play into
FLOWS = "#flow"           # marks a click in the template that loops at one tempo


def is_bpm_flow(name):
    return re.search(rf"{FLOWS}\b", name, re.I) is not None and not name.lstrip().startswith(">")


def flow_spans(marks):
    """[(start, end)] of the template's looping clicks among these [(beat, name)], in order."""
    spans, begin = [], None
    for t, name, *_ in marks:
        if is_bpm_flow(name):
            begin = t
        elif begin is not None and re.match(r"\s*(STOP|SONG END)\b", name, re.I):
            spans.append((begin, t))
            begin = None
    return spans


def bar_beats(sig):
    return sig[0] * 4 / sig[1]


def bar_starts(sections):
    """[(beat, time signature)] for every bar, counting from the first section."""
    out, at = [], 0.0
    for s in sections:
        out += [(at + i * bar_beats(s.sig), s.sig) for i in range(s.bars)]
        at += s.beats
    return out


NOTES = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def key_number(text):
    m = re.fullmatch(r"\s*([A-Ga-g])([#b♯♭]?)\s*(m|min|minor|maj|major)?\s*", text)
    if not m:
        raise BuildError(f"I don't recognise the key '{text}'. Use e.g. E, Bb or F#m.")
    shift = {"#": 1, "♯": 1, "b": -1, "♭": -1}.get(m[2], 0)
    return (NOTES[m[1].upper()] + shift) % 12, (m[3] or "") in ("m", "min", "minor")


def key_shift(original, target):
    """Smallest move between two keys: -5 to +6 semitones."""
    (a, minor_a), (b, minor_b) = key_number(original), key_number(target)
    if minor_a != minor_b:
        raise BuildError(f"Can't transpose from {original} to {target}: one is minor, one is major.")
    up = (b - a) % 12
    return up - 12 if up > 6 else up


def number(text, what, low, high, whole=False):
    try:
        value = int(text) if whole else float(text)
    except ValueError:
        value = math.nan
    if not low <= value <= high:
        raise BuildError(f"{what} should be a {'whole ' if whole else ''}number "
                         f"from {low} to {high}, not '{text}'.")
    return value


def parse_sig(text):
    m = re.fullmatch(r"(\d+)/(1|2|4|8|16)", text.strip())
    if not m or not 1 <= int(m[1]) <= 32:
        raise BuildError(f"'{text}' isn't a time signature I can use. Try 4/4 or 6/8.")
    return int(m[1]), int(m[2])


SETTINGS = {"title", "audio from", "bpm", "original bpm", "time", "key", "play in", "transpose",
            "count-in", "gap", "after", "start at", "leave out", "stem lead-in", "click", "cues", "loop", "tracks", "timecode",
            "my cues", "new tracks", "loops"}
SET_ONLY = {"arrangement"}       # what a setlist line can also change: 'arrangement: Verse; Chorus; Verse'
SECTION = re.compile(r"(?P<name>.+?)\s+(?P<bars>\d+)(?:\s*bars?)?"
                     r"(?P<extra>(?:\s+(?:@[\d.]+|\d+/\d+))*)", re.I)


TEMPO = re.compile(r"(?:bar\s+)?(\d+)(?:\s+beat\s+([\d.]+))?\s+@([\d.]+)", re.I)


FADE = re.compile(r"\s+fade\s+(in|out)\s+([\d.]+)\s*(bars?|beats?)\s*$", re.I)
LOOP_BARS = "4 bars"     # of click after each song, unless it says otherwise
JUMP_OUT, JUMP_IN = 1.0, 0.01   # beats: fades where two sections weren't recorded together
SEAM = 0.05                     # and where the end of a section goes round again
LOUD = (-60, 24)                # dB: how far a clip's gain goes
RING = 1                        # bar: how long a section rings out, unless you say so
PLAYS = re.compile(r"(?P<name>.+?)\s+play\s+(?P<bars>\d+)(?:\s*bars?)?"
                   r"(?:\s+(?:(?P<fill>ring\s+out|then\s+empty)|repeat(?:\s+(?P<again>\d+)(?:\s*bars?)?)?))?", re.I)
EMPTY = re.compile(r"(?P<name>.+?)\s+empty\s+(?P<bars>\d+)(?:\s*bars?)?(?:\s+(?P<sig>\d+/\d+))?", re.I)
WITHOUT = re.compile(r"(?P<name>.*\S)\s+without\s+(?P<out>\S.*)", re.I)
WITH = re.compile(r"(?P<name>.*\S)\s+with\s+(?P<levels>\S.*)", re.I)
LEVEL = re.compile(r"(?P<name>.*\S)\s+(?P<db>[+-]?\d+(?:\.\d+)?)\s*dB", re.I)
FROM = re.compile(r"(?P<spot>.+?)\s+from\s+(?P<song>\S.*)", re.I)
PART = re.compile(r"(?P<name>.*\S)\s+bars?\s+(?P<a>\d+)(?:\.(?P<b>\d+))?(?:\s*-\s*(?P<c>\d+)(?:\.(?P<d>\d+))?)?", re.I)


class Turn(NamedTuple):
    """One line of an Arrangement: a section, and how much of it plays."""
    i: int                      # its number in Song.known
    fade_in: float = None       # in beats. One nobody wrote is None
    fade_out: float = None
    bars: int = 0               # how many it plays, or 0 for as long as it is
    fill: str = ""              # after what was recorded: 'ring out', 'then empty', or else its last bars again
    again: int = 0              # how many of those
    out: tuple = ()             # the stems that stay out of it: ((name, cut or None), ...)
    levels: tuple = ()          # and the ones that are louder or softer in it: ((name, dB), ...)
    swaps: tuple = ()           # the stems that play another section's part in it: ((name, the number of that section in the song it's from), ...)


def hidden(name):
    """A name for an Arrangement line. Whatever would mean something there is written another way."""
    return re.sub(r"([%;|,#@])|(?<!\w)(without|with|from|fade|play|empty|bars?|beat)\s", lambda m: f"%{ord(m[1]):02X}" if m[1] else f"{m[2]}%20", name, flags=re.I)


def lent_name(spot, song):
    return re.sub(r"%23(?=\d+$)", "#", hidden(spot)) + " from " + hidden(song)


def lent_in(text):
    """(section, song) from 'Chorus #2 from Way Maker', or None."""
    m = FROM.fullmatch(text.strip())
    return m and (re.sub(r"\s+#1$", "", urllib.parse.unquote(m["spot"])), urllib.parse.unquote(m["song"]))


def find_section(text, sections, where):
    """The number of the section called 'Chorus', or 'Chorus #2' for the second one, or 'Chorus from Way Maker'."""
    m = re.fullmatch(r"(.+?)(?:\s+#(\d+))?", text.strip())
    which = int(m[2] or 1)
    same = [i for i, s in enumerate(sections) if s.name.lower() == m[1].lower() and not s.song]
    if not same and (lent := lent_in(text)):
        same, which = [i for i, s in enumerate(sections) if s.song and (s.spot.lower(), s.song.lower()) == (lent[0].lower(), lent[1].lower())], 1
    if not same:
        raise BuildError(f"{where}: there's no section '{m[1]}' under 'Sections:'.")
    if not 1 <= which <= len(same):
        raise BuildError(f"{where}: there {'is' if len(same) == 1 else 'are'} only "
                         f"{len(same)} '{m[1]}', so there's no #{which}.")
    return same[which - 1]


def cut_in(m):
    """(bar, beat, last bar, last beat) from a match of PART. The last bar and beat are in it, so '3.2-6.1' goes from beat 2 to the end of beat 1."""
    a, b, c, d = (int(m[k] or 0) for k in "abcd")
    return a, b or 1, c or a, d


def told(cut):
    """The other way round."""
    a, b, c, d = cut
    first, last = f"{a}.{b}" if b > 1 else f"{a}", f"{c}.{d}" if d else f"{c}"
    return f" bar {a}" if first == last == str(a) else f" bars {first}-{last}"


def beats_of(cut, sig):
    """(from, to) in beats for one of those, also when that's past the end of the section."""
    (bar, beat, last, end), (n, d) = cut, sig
    return ((bar - 1) * n + beat - 1) * 4 / d, ((last - 1) * n + (min(end, n) or n)) * 4 / d


def spans_of(cuts, section):
    """[(from, to)] in beats, for these cuts in that section."""
    out = []
    for cut in sorted(cuts):
        a, b = beats_of(cut, section.sig)
        b = min(section.beats, b)
        if out and a <= out[-1][1] + 1e-3:
            out[-1] = (out[-1][0], max(b, out[-1][1]))
        elif b > a + 1e-3:
            out.append((a, b))
    return out


def outs_in(text, where):
    """((stem, cut or None), ...) from 'Drums, Bass bars 1-4'."""
    out = []
    for part in filter(None, (x.strip() for x in text.split(","))):
        m = PART.fullmatch(part)
        cut = cut_in(m) if m else None
        if cut and not 1 <= cut[0] <= cut[2]:
            raise BuildError(f"{where}: I can't read '{part}'. Write it like 'Verse 2 without Drums, Bass bars 1-4'.")
        out.append((urllib.parse.unquote(m["name"] if m else part), cut))
    return tuple(out)


def outs_said(out):
    """The end of an Arrangement line that `outs_in` reads."""
    return " without " + ", ".join(hidden(name) + (told(cut) if cut else "") for name, cut in out) if out else ""


def levels_in(text, where):
    """((stem, dB), ...) from 'Drums -6 dB, Bass +2 dB', or None if it says something else."""
    found = [LEVEL.fullmatch(x.strip().replace("\u2212", "-")) for x in text.split(",") if x.strip()]
    return tuple((urllib.parse.unquote(m["name"]), number(m["db"], f"{where}: how loud a track is", *LOUD)) for m in found) if found and all(found) else None


def changes_in(text, where):
    """(levels, [(stem, 'Chorus #2')]) from 'Drums from Chorus #2, Bass +2 dB', or None if it says something else."""
    loud, swaps = [], []
    for part in filter(None, (x.strip() for x in text.split(","))):
        got, other = levels_in(part, where), FROM.fullmatch(part)
        if not got and (not other or re.search(r"\swithout\s", part, re.I)):
            return None
        if got:
            loud += got
        else:
            swaps.append((urllib.parse.unquote(other["spot"]), urllib.parse.unquote(other["song"])))
    return (tuple(loud), swaps) if loud or swaps else None


def levels_said(levels, swaps=()):
    """The part of an Arrangement line that `changes_in` reads. A swap has the name of its section here."""
    all_ = [f"{hidden(name)} from {re.sub(r'%23(?=[0-9]+$)', '#', hidden(label))}" for name, label, *_ in swaps or ()] + [f"{hidden(name)} {db:+g} dB" for name, db in levels or ()]
    return " with " + ", ".join(all_) if all_ else ""


def lent_section(text, lend, where):
    """A section from another song, or None if that isn't what this says. `lend` finds the song."""
    lent = lend and lent_in(text)
    if not lent:
        return None
    spot, song = lent
    guest = lend(song, where)
    try:
        i = find_section(spot, guest.sections, where)
    except BuildError:
        raise BuildError(f"{where}: {song} has no section called '{spot}'.")
    return replace(guest.sections[i], spot=label_of(i, guest.sections), song=song)


def read_order(path, lines, sections, empty, lend=None):
    """[Turn] from the lines of an Arrangement. It adds the sections they make up, or that come from another song, to `empty`."""
    order = []
    for n, line in lines:
        where, fades, name, out, levels, swaps, known = f"{path}, line {n}", {}, line, (), (), [], sections + empty
        named, plainly = {s.called.lower() for s in known}, lambda x: re.sub(r"\s+#\d+$", "", x.strip().lower())
        while True:
            while (m := FADE.search(name)):
                fades[m[1].lower()] = (number(m[2], "A fade", 0, 64), m[3].lower().startswith("bar"))
                name = name[:m.start()]
            m, plain, w = WITHOUT.fullmatch(name), PLAYS.fullmatch(name), WITH.fullmatch(name)
            loud = changes_in(w["levels"], where) if w else None
            if loud and not all(plainly(x) in named for _, x in loud[1]) and not lent_in(w["name"]):
                loud = None
            if not (m or loud) or EMPTY.fullmatch(name) or {plainly(x) for x in (name, plain["name"] if plain else name)} & named:
                break
            if loud:
                name, levels, swaps = w["name"], loud[0] + levels, loud[1] + swaps
            else:
                name, out = m["name"], outs_in(m["out"], where) + out
        i, bars, fill, again = None, 0, "", 0
        with contextlib.suppress(BuildError):        # a section may be called 'Vamp play 2'
            i = find_section(name, known, where)
            bars = 0 if i < len(sections) or known[i].song else known[i].bars     # one they made up, again
        if i is None and (m := EMPTY.fullmatch(name)):
            bars, sig = number(m["bars"], "A section's bar count", 1, 999, whole=True), parse_sig(m["sig"]) if m["sig"] else sections[0].sig
            k = next((k for k, s in enumerate(empty) if s.called.lower() == m["name"].lower()), len(empty))
            empty[k:k + 1] = [Section(m["name"], bars, sig)]
            i, known = len(sections) + k, sections + empty
        elif i is None:
            m = PLAYS.fullmatch(name)
            what = m["name"] if m else name
            try:
                i = find_section(what, sections, where)
            except BuildError:
                got = lent_section(what, lend, where)
                if got is None:
                    raise
                k = next((k for k, s in enumerate(empty) if s.called.lower() == got.called.lower()), len(empty))
                empty[k:k + 1] = [got]
                i, known = len(sections) + k, sections + empty
            if m:
                bars = number(m["bars"], "A section's bar count", 1, 999, whole=True)
                fill, again = " ".join((m["fill"] or "").lower().split()), int(m["again"] or 0)
                if bars == known[i].bars:
                    bars = 0
        beats = {k: v * bar_beats(known[i].sig) if long else v * 4 / known[i].sig[1] for k, (v, long) in fades.items()}
        whose = lend(known[i].song, where).sections if known[i].song else sections
        own = i if i < len(sections) else find_section(known[i].spot, whose, where) if known[i].song and swaps else None
        swaps = tuple((stem, at) for stem, x in swaps for at in [find_section(x, whose, where)] if at != own)
        if i >= len(sections) and not known[i].song:     # nobody recorded it, so there's only what you put in
            here = {stem.lower() for stem, _ in swaps}
            out, levels = (tuple(x for x in some if x[0].lower() in here) for some in (out, levels))
        order.append(Turn(i, beats.get("in"), beats.get("out"), bars, fill, again, out, levels, swaps))
    return order


def roomy(sections, *orders):
    """The sections, as long as the longest time each one plays. That's where cues and loops can go."""
    longest = {}
    for t in itertools.chain(*orders):
        longest[t.i] = max(longest.get(t.i, 0), t.bars)
    return [replace(s, bars=max(s.bars, longest.get(i, 0))) for i, s in enumerate(sections)]


PLACED = re.compile(r"(?P<say>[^@]+?)\s*@\s*(?P<section>.+?)(?:\s+bar\s+(?P<bar>\d+))?(?:\s+beat\s+(?P<beat>\d+(?:\.\d+)?))?", re.I)
MY_CUES = "MY CUES"       # the track for the cues you place yourself


def read_placed(text, sections, path):
    """(cues, ones that have no place) from 'Drums in @ Verse 1 bar 3 beat 2; Selah @ Chorus #2'."""
    cues, lost = [], []
    for part in filter(None, (x.strip() for x in text.split(";"))):
        m = PLACED.fullmatch(part)
        if not m:
            raise BuildError(f"{path}: I can't read '{part}' in 'my cues'. Write it like 'Drums in @ Verse 1 bar 3 beat 2'.")
        try:
            i = find_section(m["section"], sections, f"{path}, 'my cues'")
        except BuildError:
            lost.append(part)
            continue
        bar, beat, sig = int(m["bar"] or 1), float(m["beat"] or 1), sections[i].sig
        if 1 <= bar <= sections[i].bars and 1 <= beat < sig[0] + 1:
            cues.append((i, (bar - 1) * bar_beats(sig) + (beat - 1) * 4 / sig[1], m["say"].strip()))
        else:
            lost.append(part)
    return sorted(cues, key=lambda c: c[:2]), lost


def read_more(text, stems, path, sections=()):
    """[(name, group, whether it's MIDI)] from 'Pad > KEYS; Lead synth (MIDI)'.

    One that's only for a section, like 'Lead synth (MIDI) > SYNTH @ Verse 2', has the section's name after that.
    """
    more, taken = [], {label.lower() for label, _ in stems}
    for part in filter(None, (x.strip() for x in text.split(";"))):
        rest, at, where = part.rpartition(" @ ")
        name, _, group = (x.strip() for x in (rest if at else part).partition(">"))
        midi = re.search(r"\s*\(midi\)$", name, re.I)
        name = name[:midi.start()].strip() if midi else name
        if not name or kind(name) != "stem":
            raise BuildError(f"{path}: '{part}' in 'new tracks' needs another name." if name else
                             f"{path}: I can't read '{part}' in 'new tracks'. Write it like 'Pad > KEYS' or 'Lead synth (MIDI)'.")
        if name.lower() in taken:
            raise BuildError(f"{path}: 'new tracks' has '{name}', but there's already a track called that in this song.")
        taken.add(name.lower())
        spot = ()
        with contextlib.suppress(BuildError):        # without that section, it's for the whole song
            spot = (label_of(find_section(where, sections, path), sections),) if at else ()
        more.append((name, group, bool(midi), *spot))
    return more


def label_of(i, sections):
    """What you call a section when there's more than one with its name: 'Chorus #2'."""
    if sections[i].song:
        return sections[i].called
    names = [s.name.lower() for s in sections[:i + 1] if not s.song]
    nth = names.count(names[-1])
    return sections[i].name + (f" #{nth}" if nth > 1 else "")


@dataclass
class Piece:
    """A run of the recording that plays without a cut, in beats from the first section."""
    source: float
    at: float
    beats: float
    sig: tuple                  # of its first section
    fade_in: float = 0.0
    fade_out: float = None      # until pieces_of has worked it out
    called: bool = True         # a guide's last bar calls whatever comes next
    gain: float = 1.0           # how loud: 0.5 is half
    rings: bool = False         # it was cut, so what still sounds there rings on over whatever comes next


@dataclass
class Play:
    """A section as it plays, where you put it."""
    turn: Turn
    section: Section            # with as many bars as it plays
    at: float                   # in beats from the first section
    parts: list                 # [(where it starts, beats, where that is in the recording, or None where there's nothing)]


def near(a, b):
    return abs(a - b) < 1e-6


def again(extra, bars, have):
    """How many of its last bars a section repeats to fill `extra` bars and still finish where it always does."""
    return next(n for n in range(min(extra, have, bars or have), 0, -1) if extra % n == 0)


def begins_of(song):
    return [0.0, *itertools.accumulate(s.beats for s in song.sections)]


def parts_of(song, turn, at):
    """What a section plays of its recording, from beat `at`: `Play.parts`."""
    s, begins = song.sections[turn.i], begins_of(song)
    bar, bars, end = bar_beats(s.sig), turn.bars or s.bars, begins[turn.i + 1]
    have = min(bars, s.bars)
    extra, parts = bars - have, [(at, have * bar, begins[turn.i])]
    if extra and turn.fill:
        parts.append((at + have * bar, extra * bar, None))
    elif extra:
        n = again(extra, turn.again, have)
        parts += [(at + k * bar, n * bar, end - n * bar) for k in range(have, bars, n)]
    return parts


def plays_of(song):
    out, at = [], 0.0
    for turn in song.order or [Turn(i) for i in range(len(song.sections))]:
        s = song.known[turn.i]
        s = replace(s, bars=turn.bars or s.bars)
        out.append(Play(turn, s, at, parts_of(song, turn, at) if turn.i < len(song.sections) else [(at, s.beats, None)]))
        at += s.beats
    return out


def lent_plays(song, plays):
    """[(the other song, [Play] of what comes from it)]. A Turn there has the section's number in that song."""
    out = {}
    for p in plays:
        if p.section.song:
            guest = song.guests[p.section.song.lower()]
            turn = p.turn._replace(i=find_section(p.section.spot, guest.sections, guest.title))
            out.setdefault(p.section.song.lower(), (guest, []))[1].append(replace(p, turn=turn, parts=parts_of(guest, turn, p.at)))
    return list(out.values())


def swapped(song, plays, label, file):
    """The plays, the way one stem has them: where it plays another section's part, that one, over and over until it's full."""
    names, begins, out = names_of(label, file, song.routes), begins_of(song), []
    for p in plays:
        theirs = p.section.song and p.turn.i >= len(song.sections)      # another song plays there, with its own stems
        i = None if theirs else next((i for name, i in reversed(p.turn.swaps) if name.lower() in names), None)
        if i is not None:
            size, parts, at = song.sections[i].beats, [], 0.0
            while at < p.section.beats - 1e-6:
                parts.append((p.at + at, min(size, p.section.beats - at), begins[i]))
                at += size
            p = replace(p, turn=p.turn._replace(fill="", again=0), parts=parts)
        out.append(p)
    return out


def swaps_any(plays):
    return any(p.turn.swaps for p in plays)


def tempos_of(song, plays):
    """[(beat, bpm)] as it plays. Bars nobody recorded keep the tempo before them."""
    out, first = [], next((source for p in plays for _, _, source in p.parts if source is not None), 0.0)
    pace = lambda source: [bpm for t, bpm in song.tempos if t <= source + 1e-6][-1]
    for p in plays:
        for at, beats, source in p.parts:
            if source is None:
                out += [] if out else [(at, pace(first))]
                continue
            inside = [(at, pace(source))] + [(at + t - source, bpm) for t, bpm in song.tempos if source + 1e-6 < t < source + beats - 1e-6]
            out += [x for k, x in enumerate(inside) if k or not out or out[-1][1] != x[1]]
    return out


def steady_click(song, plays, n, sig, bpm):
    """(where the bars end, how many) of the recording's click that would do in bars nobody recorded: some that keep this tempo."""
    begins, k = begins_of(song), len(song.sections)
    for i in dict.fromkeys([p.turn.i for p in [*plays[n::-1], *plays[n:]] if p.turn.i < k] + [*range(k)]):
        end = begins[i + 1]
        since, pace = [x for x in song.tempos if x[0] < end - 1e-6][-1]
        bars = math.floor((end - max(since, begins[i])) / bar_beats(sig) + 1e-6)
        if song.sections[i].sig == sig and pace == bpm and bars:
            return end, bars
    return None


def pieces_of(song, plays, role="stem", long=None):
    """(the pieces of the recording a stem, click or cues track plays, [(at, beats)] that a click has nothing for).

    `long` is where the song they play in ends, when that's another one.
    """
    end, long = sum(s.beats for s in song.sections), sum(p.section.beats for p in plays) if long is None else long
    tempos, out, bare = tempos_of(song, plays), [], []
    for n, p in enumerate(plays):
        t, bar, mine = p.turn, bar_beats(p.section.sig), len(out)
        for k, (at, beats, source) in enumerate(p.parts):
            last, repeats, runs = out[-1] if out else None, k > 0 and source is not None, []
            if source is not None:
                runs = [(at, beats, source)] if role != "cues" or not k else []
            elif role == "click":
                bpm = [b for a, b in tempos if a <= at + 1e-6][-1]
                got = steady_click(song, plays, n, p.section.sig, bpm)
                if got:
                    bars, size = round(beats / bar), again(round(beats / bar), 0, got[1])
                    runs = [(at + x * bar, size * bar, got[0] - size * bar) for x in range(0, bars, size)]
                else:
                    bare.append((at, beats))
            elif role == "stem" and k and t.fill == "ring out":
                after = last.source + last.beats     # what comes next in the recording, on its way out
                size = min(beats, t.fade_out if t.fade_out is not None else beats if near(after, end) else RING * bar)
                runs = [(at, size, after)] if size else []
            elif role == "stem" and not k and not p.section.song and last and last.fade_out is None and near(last.at + last.beats, at) \
                    and last.source + last.beats > end - 1e-6:
                runs = [(at, beats, last.source + last.beats)]      # the end of the song rings on
            for at, beats, source in runs:
                last = out[-1] if out else None
                follows = last and near(last.at + last.beats, at) and near(last.source + last.beats, source)
                asked = t.fade_in if len(out) == mine else None
                if follows and last.fade_out is None and asked is None:
                    last.beats += beats
                    continue
                if last and last.fade_out is None and repeats:
                    last.fade_out = SEAM
                out.append(Piece(source, at, beats, p.section.sig, asked if asked is not None else 0.0 if follows or not last and source == 0 else JUMP_IN))
        if out and len(p.parts) > 1 and t.fill == "ring out" and role == "stem" and not (t.fade_out is None and out[-1].source + out[-1].beats > end + 1e-6):
            out[-1].fade_out = max(0.0, out[-1].at + out[-1].beats - p.parts[1][0])
        elif out and t.fade_out is not None and p.parts[0][2] is not None:
            out[-1].fade_out = t.fade_out
        # The recording's guide calls the section it was recorded with. That isn't the one that comes now.
        if role == "cues" and p.parts[0][2] is not None and (len(p.parts) > 1 or n + 1 < len(plays) and plays[n + 1].parts[0][2] is None):
            out[-1].beats, out[-1].called = out[-1].beats - bar, False
    for p, after in zip(out, out[1:] + [None]):
        if p.fade_out is None:
            on = near(p.at + p.beats, after.at) and near(p.source + p.beats, after.source) if after else \
                near(p.source + p.beats, end) and near(p.at + p.beats, long)
            p.fade_out, p.rings = (0.0, False) if on else (JUMP_OUT, role == "stem")
    return [p for p in out if p.beats > 1e-6 or role == "cues"], bare


def names_of(label, file, routes):
    """Everything you can call a stem."""
    return {label.lower(), file.name.lower(), file.stem.lower(), routes.get(label, (label,))[0].lower()}


def silences(song, plays, only=None):
    """{stem: [(from, to)]} where you took it out, in beats from the first section."""
    quiet = {}
    for label, file in song.stems:
        if only not in (None, label):
            continue
        names, gaps = names_of(label, file, song.routes), []
        for p in plays:
            if p.section.song and p.turn.i >= len(song.sections):       # another song plays there
                continue
            if p.turn.i >= len(song.sections) and not any(name.lower() in names for name, _ in p.turn.swaps) and gaps and near(gaps[-1][1], p.at):      # it doesn't ring on into an empty one
                gaps[-1] = (gaps[-1][0], p.at + p.section.beats)
            cuts = [cut or (1, 1, p.section.bars, 0) for name, cut in p.turn.out if name.lower() in names]
            for a, b in spans_of(cuts, p.section):
                if gaps and near(gaps[-1][1], p.at + a):
                    gaps[-1] = (gaps[-1][0], p.at + b)
                else:
                    gaps.append((p.at + a, p.at + b))
        if gaps:
            quiet[label] = gaps
    return quiet


def outside(pieces, gaps):
    """What's left of a stem's pieces around the gaps in it."""
    for a, b in gaps:
        left = []
        for p in pieces:
            until = p.at + p.beats
            if until < a + 1e-6 or p.at > b - 1e-6:
                left.append(p)
                continue
            if p.at < a - 1e-6:
                left.append(replace(p, beats=a - p.at, fade_in=min(p.fade_in, a - p.at), fade_out=SEAM, rings=True))
            if until > b + 1e-6:
                left.append(replace(p, source=p.source + b - p.at, at=b, beats=until - b, fade_in=JUMP_IN, fade_out=min(p.fade_out, until - b)))
        pieces = left
    return pieces


def louder(song, plays, only=None):
    """{stem: [(from, to, how loud)]} where you turned it up or down, in beats from the first section."""
    found = {}
    for label, file in song.stems:
        if only not in (None, label):
            continue
        names, spans = names_of(label, file, song.routes), []
        for p in plays:
            if p.turn.i >= len(song.sections) and (p.section.song or not any(name.lower() in names for name, _ in p.turn.swaps)):
                if spans and not p.section.song and near(spans[-1][1], p.at):      # it rings on as loud as it was
                    spans[-1] = (spans[-1][0], p.at + p.section.beats, spans[-1][2])
                continue
            gain = round(10 ** (next((db for name, db in reversed(p.turn.levels) if name.lower() in names), 0) / 20), 6)
            if spans and near(spans[-1][1], p.at) and spans[-1][2] == gain:
                spans[-1] = (spans[-1][0], p.at + p.section.beats, gain)
            elif gain != 1:
                spans.append((p.at, p.at + p.section.beats, gain))
        if spans:
            found[label] = spans
    return found


def graded(pieces, spans):
    """A stem's pieces, as loud as you want them. Live smooths the edges between two of them by itself."""
    for a, b, gain in spans:
        left = []
        for p in pieces:
            until = p.at + p.beats
            edges = [p.at, *(x for x in (a, b) if p.at + 1e-6 < x < until - 1e-6), until]
            for x, y in zip(edges, edges[1:]):
                left.append(replace(p, source=p.source + x - p.at, at=x, beats=y - x, gain=gain if a - 1e-6 < x < b - 1e-6 else p.gain,
                                    fade_in=min(p.fade_in, y - x) if x == p.at else 0.0, fade_out=min(p.fade_out, y - x) if y == until else 0.0,
                                    rings=p.rings and y == until))
        pieces = left
    return pieces


def stem_pieces(song, plays, label, file, usual=None, long=None):
    """What one stem plays of its recording: its own sections and others', around what you took out, as loud as you want it. `usual` is what a stem has that plays as recorded."""
    own = swapped(song, plays, label, file) if swaps_any(plays) else plays
    pieces = usual if usual is not None and all(p is q for p, q in zip(own, plays)) else pieces_of(song, own, long=long)[0]
    return graded(outside(pieces, silences(song, plays, label).get(label, [])), louder(song, plays, label).get(label, []))


def rearrange(song):
    """(the song as it will be played, what its stems play of the recording)."""
    plays = plays_of(song)
    return replace(song, sections=[p.section for p in plays], tempos=tempos_of(song, plays), order=[], empty=[]), pieces_of(song, plays)[0]


def clean_lines(path, text=None):
    text = path.read_text(encoding="utf-8-sig") if text is None else text
    for n, line in enumerate(text.splitlines(), 1):
        line = re.sub(r"(^|\s)#(\s.*|$)", "", line).strip()  # "# note", but not "F#"
        if line:
            yield n, line


def song_called(name, folder, songs=None):
    """The folder of another song: next to this one, in Songs, or where its path says."""
    name = Path(name).expanduser()
    places = [folder.resolve().parent / name, Path(songs or Path(__file__).resolve().parent / "Songs") / name]
    return next((p for p in places if p.is_dir()), None)


def read_song(folder, overrides=None, songs=None, alone=False, text=None):
    """`songs` is where to look for other songs that it has sections from. `alone` leaves out what you did with the song itself, for when it lends one.
    `text` is read instead of its song.txt."""
    path = folder / "song.txt"
    if text is None and not path.is_file():
        raise BuildError(f"No song.txt in '{folder}'. Create one with:\n"
                         f'  python3 session_builder.py new "{folder}"')
    settings, raw, changes, order, part = {}, [], [], [], ""
    for n, line in clean_lines(path, text):
        if line.lower() in ("sections:", "tempo changes:", "arrangement:"):
            part = line.lower()
        elif part == "arrangement:":
            order.append((n, line))
        elif part == "tempo changes:":
            m = TEMPO.fullmatch(line)
            if not m:
                raise BuildError(f"{path}, line {n}: write tempo changes like "
                                 f"'bar 12 beat 3 @66', not '{line}'.")
            changes.append((n, m))
        elif part:
            m = SECTION.fullmatch(line)
            if not m:
                raise BuildError(f"{path}, line {n}: write sections like 'Verse 1  8', not '{line}'.")
            raw.append(m)
        else:
            name, colon, value = line.partition(":")
            name = name.strip().lower()
            if not colon or name not in SETTINGS:
                raise BuildError(f"{path}, line {n}: I don't know the setting '{line}'.")
            settings[name] = value.strip()
    if (overrides or {}).get("play in"):             # a key you pick goes before what the song says about it
        settings.pop("transpose", None)
    settings.update(overrides or {})
    if alone:
        order = []
        for name in ("start at", "my cues", "new tracks", "loops"):
            settings.pop(name, None)
    get = lambda name, default="": settings.get(name) or default

    if not get("bpm"):
        raise BuildError(f"{path}: fill in the bpm.")
    if not raw:
        raise BuildError(f"{path}: add at least one section under 'Sections:'.")
    bpm = number(get("bpm"), "bpm", 20, 999)
    sig = parse_sig(get("time", "4/4"))
    if get("transpose"):
        transpose = number(get("transpose"), "transpose", -24, 24, whole=True)
    elif get("play in"):
        if not get("key"):
            raise BuildError(f"{path}: 'play in' needs 'key' (the key the stems are in).")
        transpose = key_shift(get("key"), get("play in"))
    else:
        transpose = 0
    loops = re.fullmatch(r"(\d+)(?:\s*bars?)?|none", get("loop", LOOP_BARS).strip(), re.I)
    if not loops or int(loops[1] or 0) > 64:
        raise BuildError(f"{path}: 'loop' should be a number of bars, like '4 bars', or none.")
    for name, allowed in (("after", ("stop", "continue", "crossover")), ("cues", (*COUNTS, "pack", "none"))):
        if get(name, allowed[0]).lower() not in allowed:
            raise BuildError(f"{path}: '{name}' should be {' or '.join(allowed)}.")

    # Any other word for the click is the name of a sound, like 'click: Cowbell'.
    click = get("click", "make").strip()
    sound = "" if click.lower() in ("make", "pack", "none") else click

    # A tempo or time signature on a section lasts until the next one given.
    sections, tempos, now_sig, at = [], {0.0: bpm}, sig, 0.0
    for m in raw:
        for extra in m["extra"].split():
            if extra[0] == "@":
                tempos[at] = number(extra[1:], "A section's tempo", 20, 999)
            else:
                now_sig = parse_sig(extra)
        bars = number(m["bars"], "A section's bar count", 1, 999, whole=True)
        sections.append(Section(m["name"].strip(), bars, now_sig))
        at += sections[-1].beats
    starts = bar_starts(sections)
    for n, m in changes:
        bar = int(m[1])
        beat = number(m[2] or "1", "A beat", 1, 33)
        if not 1 <= bar <= len(starts):
            raise BuildError(f"{path}, line {n}: the song has {len(starts)} bars, so there's no bar {bar}.")
        when = starts[bar - 1][0] + (beat - 1) * 4 / starts[bar - 1][1][1]
        if when < at:
            tempos[when] = number(m[3], "A tempo", 20, 999)

    guests = {}

    def lend(name, where):
        if name.lower() not in guests:
            there = song_called(name, folder, songs)
            if there is None:
                raise BuildError(f"{where}: I can't find the song '{name}'.")
            guests[name.lower()] = read_song(there, songs=songs, alone=True)
        return guests[name.lower()]

    empty, usual = [], []
    if get("arrangement"):                           # your cues and loops may be in a section the song's own order makes up
        with contextlib.suppress(BuildError):
            usual = read_order(path, order, sections, empty, lend)
        order = [("arrangement", x.strip()) for x in get("arrangement").split(";") if x.strip()]
    order = read_order(path, order, sections, empty, lend)
    room = roomy(sections + empty, usual, order)
    if get("start at"):
        i = find_section(get("start at"), sections + empty, f"{path}, 'start at'")
        order = order or [Turn(k) for k in range(len(sections))]
        skip = next((k for k, x in enumerate(order) if x[0] == i), None)
        if skip is None:
            raise BuildError(f"{path}: 'start at' is '{get('start at')}', but your Arrangement leaves it out.")
        order = order[skip:]

    view = get("audio from", "arrangement").lower()
    if view not in ("arrangement", "session"):
        raise BuildError(f"{path}: 'audio from' has to be 'arrangement' or 'session'.")
    found = find_stems(from_session().audio(folder) if view == "session" else folder)
    stems = leave_out(found, get("leave out"), path)
    placed, misplaced = read_placed(get("my cues"), room, path)
    loops_in, lost_loops = loop_tools().read(get("loops"), room, path, recorded=len(sections)) if get("loops") else ([], [])
    routes = read_routes(found, get("tracks"), path)
    there = lambda found, routes: {name for label, file in found if kind(label) == "stem" for name in names_of(label, file, routes)}
    mine, absent = there(found, routes), []
    for t in order:
        guest = guests.get((sections + empty)[t.i].song.lower())
        absent += [name for name, _ in t.out + t.levels + t.swaps if name.lower() not in (there(guest.stems, guest.routes) if guest else mine)]
    return Song(folder=folder, title=get("title", folder.name), bpm=bpm,
                original_bpm=number(get("original bpm", str(bpm)), "original bpm", 20, 999),
                transpose=transpose,
                count_in=number(get("count-in", "1"), "count-in", 0, 16, whole=True),
                gap=number(get("gap", "2"), "gap", 1, 64, whole=True),
                after=get("after", "stop").lower(), lead_in=get("stem lead-in", "0 bars"),
                click="make" if sound else click.lower(), sound=sound, cues="make" if get("cues", "make").lower() in COUNTS else get("cues").lower(),
                counts=COUNTS.get(get("cues", "make").lower(), ""),
                # The key it will be played in, when we know it.
                key="" if get("transpose") else get("play in", get("key")),
                sections=sections, tempos=sorted(tempos.items()),
                placed=placed, misplaced=misplaced, more=read_more(get("new tracks"), stems, path, room),
                stems=stems, routes=routes, absent=list(dict.fromkeys(absent)),
                order=order, empty=empty, guests=guests, recorded_key=get("key"), left_out=get("leave out"),
                loop=int(loops[1] or 0), loops=loops_in, lost_loops=lost_loops,
                timecode=timecode_tools().parse(get("timecode"), path) if get("timecode") else "")


def read_setlist(path, songs_dir, text=None, files=None):
    """`files` has the song.txt to use for songs that shouldn't use the one in their folder: {song: text}."""
    songs, files = [], files or {}
    for n, line in clean_lines(path, text):
        name, *changes = [part.strip() for part in line.split("|")]
        overrides = {}
        for change in changes:
            key, colon, value = change.partition(":")
            key = key.strip().lower()
            if not colon or key not in SETTINGS | SET_ONLY:
                raise BuildError(f"{path}, line {n}: I don't know the change '{change}'. "
                                 f"Try 'play in: D' or 'bpm: 70'.")
            overrides[key] = value.strip()
        if not (songs_dir / name).is_dir():
            raise BuildError(f"{path}, line {n}: there's no song folder '{songs_dir / name}'.")
        # A new bpm in a setlist must stretch the stems, not relabel them.
        if "bpm" in overrides and "original bpm" not in overrides:
            base = read_song(songs_dir / name, songs=songs_dir, text=files.get(name))
            overrides["original bpm"] = str(base.original_bpm)
            song = read_song(songs_dir / name, overrides, songs_dir, text=files.get(name))
            ratio = song.bpm / base.bpm
            song.tempos = [(at, bpm * ratio) for at, bpm in base.tempos]
        else:
            song = read_song(songs_dir / name, overrides, songs_dir, text=files.get(name))
        songs.append(song)
    if not songs:
        raise BuildError(f"{path} has no songs in it. Write one song folder name per line.")
    return songs


# ------------------------------------------------------------ stem names

ALIASES = {"gtr": "guitar", "gtrs": "guitar", "guitars": "guitar", "ac": "acoustic",
           "aco": "acoustic", "acous": "acoustic", "elec": "electric", "el": "electric",
           "kit": "drums", "drum": "drums", "perc": "percussion", "keyboard": "keys",
           "synths": "synth", "pads": "pad", "loops": "loop", "vox": "vocals",
           "vocal": "vocals", "bgv": "bgvs", "bv": "bgvs", "bvs": "bgvs", "strings": "strings",
           "arps": "arp", "fxs": "fx", "basses": "bass", "choirs": "choir"}
WHOLE = {"ag": "acoustic guitar", "eg": "electric guitar", "ags": "acoustic guitar", "egs": "electric guitar"}
UNPITCHED = {"drums", "kick", "snare", "hat", "hats", "hihat", "tom", "toms", "cymbal",
             "cymbals", "overhead", "overheads", "percussion", "shaker", "tambourine",
             "clap", "claps", "click", "clicktrack", "metronome", "guide", "cue", "cues", "rim", "rims",
             "snap", "snaps", "stomp", "stomps", "tamb", "conga", "congas", "bongo", "bongos", "cajon",
             "djembe", "cowbell"}


def is_unpitched(name):
    """Drums and the like. A plain 'Loop' is a drum loop; a 'Synth Loop' isn't."""
    found = set(words(name))
    return bool(found & UNPITCHED) or {w for w in found if not w.isdigit()} == {"loop"}


def fixed_pitch(stem, label, group=""):
    """Whether a stem stays put in another key: by its own name, or what you call it, or where you put it."""
    drums = lambda name: bool(set(words(name)) & UNPITCHED)
    return is_unpitched(label) or drums(stem) or drums(group)


# What a stem is, by the words in its name. The first line that fits counts, so 'Alto Sax' is brass
# and 'Bass Drum' is drums. app/index.html has the same list.
FAMILIES = [(name, set(found.split())) for name, found in (
    ("drums", "drums kick snare hat hats hihat tom toms cymbal cymbals overhead overheads beat beats breakbeat rim rims"),
    ("percussion", "percussion shaker shakers tambourine tamb clap claps snap snaps stomp stomps conga congas bongo "
                   "bongos cajon timpani djembe cowbell triangle"),
    ("brass", "brass horn horns trumpet trumpets trombone trombones sax saxophone flute clarinet oboe woodwind woodwinds"),
    ("bass", "bass sub 808"),
    ("choir", "choir"),
    ("vocals", "vocals bgvs soprano alto tenor baritone voice voices singer singers ooh oohs oo oos ohs aah aahs ahh ahhs ahs "
               "whoa whoas woah hum hums humming harmony harmonies gang chant chants shout shouts"),
    ("acoustic", "acoustic mandolin banjo ukulele uke dobro nylon"),
    ("keys", "piano pianos organ organs rhodes wurli wurly wurlis wurlitzer clav clavinet ep hammond harpsichord celeste mellotron "
             "accordion glockenspiel glock vibraphone vibes marimba"),
    ("synth", "synth pad arp arpeggio pluck plucks lead moog juno prophet"),
    ("strings", "strings string violin violins viola violas cello cellos orchestra orchestral harp"),
    ("electric", "electric guitar pedal slide lap steel"),
    ("synth", "synthesizer sequence sequencer"),
    ("keys", "keys"),
    ("fx", "fx sfx riser risers impact impacts sweep sweeps swell swells reverse noise ambience ambient atmosphere atmos "
           "texture textures drone drones transition transitions foley boom booms crowd"),
    ("percussion", "loop"))]
# Where it goes when the template has no group for it.
INSTEAD = {"percussion": "drums", "brass": "strings synth keys", "strings": "synth keys", "choir": "vocals",
           "vocals": "choir", "acoustic": "electric", "electric": "acoustic", "keys": "synth", "synth": "keys", "fx": "synth"}


def family(name):
    found = set(words(name))
    if {"guitar", "guitars"} & found and not found & {"acoustic", "nylon", "bass"}:
        return "electric"                        # 'Lead Guitar' isn't a synth lead
    return next((f for f, these in FAMILIES if these & found), "")


def kept_groups(template):
    """What you said about your groups, in groups.json: {family: group}, with in "stems" the group for a stem of one
    name, and in "renamed" what a group was called before."""
    folder = template.parent.parent if template.parent.name == "Templates" else template.parent
    try:
        kept = json.loads((folder / "groups.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    good = lambda box: {k: v for k, v in box.items() if isinstance(v, str) and k.strip() and v.strip()} if isinstance(box, dict) else {}
    return {**good(kept), **{k: got for k in ("stems", "renamed") for got in [good(kept.get(k))] if got}} if isinstance(kept, dict) else {}


def picked_groups(template):
    """{family: group}: where you said each kind of instrument goes in your template. NO_GROUP is an answer too."""
    kept = kept_groups(template)
    return {f: kept[f] for f, _ in FAMILIES if f in kept}


CLICK_WORDS, CUE_WORDS = {"click", "clicktrack", "metronome"}, {"guide", "cue", "cues"}


def is_timecode(name):
    return re.fullmatch(r"(time ?code|ltc|smpte)( (time ?code|ltc|smpte))*", " ".join(words(name))) is not None


def words(name):
    name = re.sub(r"\+[A-Za-z:]+", "", name)                 # AbleSet flags
    name = re.sub(r"([a-z])([A-Z])", r"\1 \2", name)
    name = re.sub(r"([A-Za-z])(\d)", r"\1 \2", name).lower()
    out = []
    for w in re.findall(r"[a-z]+|\d+", name):
        w = str(int(w)) if w.isdigit() else ALIASES.get(w, w)
        out.extend(WHOLE.get(w, w).split())
    return out


def is_my_cues(name):
    return words(name)[:2] == words(MY_CUES)


def track_key(name):
    """What two names must share to count as the same track.

    'Drums (Live)' is 'Drums', and 'AG 1' is 'AG'.
    """
    if kind(name) != "stem":
        return (kind(name),)
    found = words(re.sub(r"\(.*?\)", " ", name)) or words(name)
    return tuple(found[:-1] if len(found) > 1 and found[-1] == "1" else found)


def kind(name):
    found = set(words(name))
    return "click" if found & CLICK_WORDS else "cues" if found & CUE_WORDS else "stem"


EDITS = "Edits"     # sets built into a song's own folder; their audio isn't new stems


def song_files(folder, pattern="*"):
    return [p for p in folder.rglob(pattern)
            if EDITS.lower() not in (part.lower() for part in p.relative_to(folder).parts[:-1])]


def from_session():
    try:
        import session_import
    except ImportError as e:
        raise BuildError("This needs session_import.py and session_scenes.py next to session_builder.py.") from e
    return session_import


def timecode_tools():
    try:
        import session_timecode
    except ImportError as e:
        raise BuildError("Timecode needs session_timecode.py next to session_builder.py.") from e
    return session_timecode


def ring_tools():
    try:
        import session_rings
    except ImportError as e:
        raise BuildError("Smooth endings need session_rings.py next to session_builder.py.") from e
    return session_rings


def loop_tools():
    try:
        import session_loops
    except ImportError as e:
        raise BuildError("Loops need session_loops.py next to session_builder.py.") from e
    return session_loops


def long_stems(folder):
    """The files the Arrangement plays: not the pieces Live makes when you consolidate, if there are others."""
    files = sorted(p for p in song_files(folder)
                   if p.suffix.lower() in AUDIO and not p.name.startswith("."))
    whole = [p for p in files if "samples/processed/" not in p.relative_to(folder).as_posix().lower()]
    return whole or files


def find_stems(folder):
    """[(track name, file)], minus any 'Song-Key-BPM-' prefix every file shares."""
    files = long_stems(folder)
    # Keep '(Live)' out of the name, but show it: 'Drums (Live)' is still drums.
    names = [words(re.sub(r"\(.*?\)", " ", p.stem)) or words(p.stem) for p in files]
    skip = 0
    if len(files) > 1:
        while all(len(n) > skip + 1 for n in names) and len({n[skip] for n in names}) == 1:
            skip += 1
    stems, seen = [], set()
    for path, name in zip(files, names):
        name = name[skip:] or [path.stem]
        if len(name) > 1 and name[0].isdigit():              # "01 Drums"
            name = name[1:]
        label = " ".join(w.upper() if w == "bgvs" else w.capitalize() for w in name)
        label += "".join(f" {b}" for b in re.findall(r"\(.*?\)", path.stem))
        base, n = label, 2
        while label in seen:
            label, n = f"{base} {n}", n + 1
        seen.add(label)
        stems.append((label, path))
    return stems


def audio_view(path):
    """'session' if this song.txt takes its audio from Session View."""
    for _, line in clean_lines(path):
        name, _, value = line.partition(":")
        if name.strip().lower() == "audio from":
            return value.strip().lower() or "arrangement"
        if line.lower() in ("sections:", "tempo changes:", "arrangement:"):
            break
    return "arrangement"


def leave_out(stems, text, path):
    """The stems without the ones named, by track or by file: 'Bass; EG 2.wav'."""
    unwanted = [x.strip().lower() for x in text.split(";") if x.strip()]
    names = lambda label, file: {label.lower(), file.name.lower(), file.stem.lower()}
    for name in unwanted:
        if not any(name in names(*stem) for stem in stems):
            raise BuildError(f"{path}: 'leave out' names '{name}', but there's no such stem. You have: "
                             + ", ".join(label for label, _ in stems) + ".")
    return [stem for stem in stems if not names(*stem) & set(unwanted)]


NO_GROUP = "no group"


def read_routes(stems, text, path):
    """{stem: (track name, group)} from 'Wurli = Rhodes > KEYS; Oohs > CHOIR'. The name or the group can be missing."""
    routes = {}
    for part in filter(None, (x.strip() for x in text.split(";"))):
        m = re.fullmatch(r"([^=>]+?)\s*(?:=\s*([^=>]+?)\s*)?(?:>\s*([^=>]+?))?", part)
        if not m or not (m[2] or m[3]):
            raise BuildError(f"{path}: I can't read '{part}' in 'tracks'. Write it like 'Wurli = Rhodes > KEYS', "
                             "'Wurli = Rhodes' or 'Wurli > KEYS'.")
        wanted = m[1].strip().lower()
        stem = next((label for label, file in stems if wanted in (label.lower(), file.name.lower(), file.stem.lower())), None)
        if stem is None:
            raise BuildError(f"{path}: 'tracks' names '{m[1]}', but there's no such stem. You have: "
                             + ", ".join(label for label, _ in stems) + ".")
        name = (m[2] or stem).strip()
        if kind(stem) != "stem":
            raise BuildError(f"{path}: '{stem}' is the click or the guide, so it always goes on that track.")
        if kind(name) != "stem":
            raise BuildError(f"{path}: '{name}' would make '{stem}' a click or guide track. Pick another name.")
        routes[stem] = (name, (m[3] or "").strip())
    seen = {}
    for label, _ in stems:
        name = routes.get(label, (label,))[0].lower()
        if name in seen and (label in routes or seen[name] in routes):
            raise BuildError(f"{path}: '{seen[name]}' and '{label}' would both be called '{name}'. Give one another name.")
        seen[name] = label
    return routes


# ------------------------------------------------------------ audio files

@dataclass
class Audio:
    path: Path
    frames: int
    rate: int

    @property
    def seconds(self):
        return self.frames / self.rate


def audio_info(path):
    """Length and sample rate, read from the file header."""
    try:
        with open(path, "rb") as f:
            head = f.read(12)
            if head[:4] in (b"RIFF", b"RF64") and head[8:] == b"WAVE":
                rate = align = big = None
                while len(h := f.read(8)) == 8:
                    size = struct.unpack("<I", h[4:])[0]
                    if h[:4] == b"data":
                        return Audio(path, (big if size == 0xFFFFFFFF and big else size) // align, rate)
                    body = f.read(size + size % 2)
                    if h[:4] == b"fmt ":
                        rate, align = struct.unpack("<I", body[4:8])[0], struct.unpack("<H", body[12:14])[0]
                    elif h[:4] == b"ds64":
                        big = struct.unpack("<Q", body[8:16])[0]
            elif head[:4] == b"FORM":
                while len(h := f.read(8)) == 8:
                    size = struct.unpack(">I", h[4:])[0]
                    if h[:4] == b"COMM":
                        _, frames, _, exp, mantissa = struct.unpack(">hIhHQ", f.read(18))
                        return Audio(path, frames, round(mantissa * 2.0 ** (exp - 16383 - 63)))
                    f.seek(size + size % 2, 1)
            elif head[:4] == b"fLaC":
                f.seek(18)
                bits = int.from_bytes(f.read(8), "big")
                return Audio(path, bits & (1 << 36) - 1, bits >> 44)
    except (struct.error, TypeError, ZeroDivisionError):
        pass
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                              "stream=sample_rate:format=duration", "-of", "default=nw=1", str(path)],
                             capture_output=True, text=True, check=True).stdout
        info = dict(line.split("=", 1) for line in out.split())
        rate = int(info["sample_rate"])
        return Audio(path, round(float(info["duration"]) * rate), rate)
    except (OSError, subprocess.CalledProcessError, KeyError, ValueError):
        raise BuildError(f"Can't read '{path}'. Convert it to WAV or AIFF and try again.")


# The click, voice and timecode you picked in the app's Settings, kept in the 'Sounds' folder.
# `click` can also be one from a pack of sounds, and `pack` is the voice from one. See find_packs.
# `timecode` is its frame rate, "" for none, and `output` the one it plays from, 0 until you pick one.
# `rings` lets a section that was cut ring on over the next one, or else it fades out in its last beat.
# `library` is the folder for clicks and cues, which can be anywhere, so every folder you work in has them.
# `turn` goes up with every change, so a sync knows to put the new sounds in.
CLICKS = {"beep": "Beep", "wood": "Wood block", "stick": "Sticks", "cowbell": "Cowbell", "soft": "Soft", "own": "Your own sounds"}
PLAIN = {"click": "beep", "voice": "", "pack": "", "turn": 0, "timecode": "", "output": 0, "rings": True, "library": ""}
OWN_CUES, OWN_CLICKS = "My Cues", "My Clicks"        # what's yours in there. The rest is for packs
TIMECODES = ("24", "25", "29.97", "30")
sounds = {**PLAIN, "folder": None}

# Cues to have ready besides your songs' own sections.
SAY = ["Intro", "Verse", "Verse 1", "Verse 2", "Verse 3", "Verse 4", "Pre Chorus", "Chorus", "Chorus 1", "Chorus 2",
       "Chorus 3", "Post Chorus", "Bridge", "Bridge 1", "Bridge 2", "Bridge 3", "Refrain", "Tag", "Vamp", "Interlude",
       "Instrumental", "Turnaround", "Breakdown", "Solo", "Rap", "Outro", "Ending",
       "One more time", "Last time", "Repeat", "Keep going", "Build", "Hold", "Break", "All in", "Band out", "Drums in",
       "Just drums", "Just keys", "Just vocals", "Softly", "Big ending", "Key change", "Stand by", "Stop"]
# Numbers to count in with. '1.wav' or 'One.wav' in the Cues folder is your own voice.
NUMBERS = ["One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve"]


def use_sounds(base):
    """Read what you picked. `base` is the folder that holds 'Cues' and 'Sounds'."""
    now = {**PLAIN, "folder": Path(base) / "Sounds", "found": None, "ticks": {}}
    try:
        kept = json.loads((now["folder"] / "sounds.json").read_text(encoding="utf-8"))
        now.update({k: kept[k] for k in PLAIN if isinstance(kept.get(k), type(PLAIN[k]))})
    except (OSError, ValueError, AttributeError):
        pass
    if now["click"] not in CLICKS and "/" not in now["click"]:
        now["click"] = "beep"
    if now["timecode"] not in TIMECODES:
        now["timecode"] = ""
    sounds.update(now)


def library():
    """The folder for your clicks and cues, or None if you haven't picked one or it isn't there now."""
    path = Path(os.path.expanduser(sounds["library"])) if sounds.get("library") else None
    return path if path and path.is_dir() else None


def own_click(n):
    """The file for the first beat of your own click, or for the others with 2. None if you have none."""
    spots = ([library() / OWN_CLICKS] if library() else []) + ([sounds["folder"]] if sounds["folder"] else [])
    home = next((d for d in spots if (d / "Click 1.wav").exists()), None)
    return home / f"Click {n}.wav" if home and (home / f"Click {n}.wav").exists() else None


def recordings(cues_dir):
    """[[file]]: your recordings of cues, in the folder for clicks and cues and in the 'Cues' one here. The first ones win."""
    spots = ([library() / OWN_CUES] if library() else []) + [Path(cues_dir)]
    return [[p for p in sorted(d.iterdir()) if p.suffix.lower() in AUDIO and not p.name.startswith(".")] for d in spots if d.is_dir()]


def squash(name):
    """A cue's name without what people write differently: 'Pre-Chorus 1' and 'PreChorus 1' are the same."""
    name = re.sub(r"[\W_]+", "", name.lower())
    return str([n.lower() for n in NUMBERS].index(name) + 1) if name.capitalize() in NUMBERS else name


# What 'cues' can say about counting: into the song like a multitrack's guide does, into every section, or not at all.
COUNTS = {"make": "start", "count": "sections", "names": ""}


def big_beats(sig):
    """How many big beats 6/8 and the like have, or 0."""
    return sig[0] // 3 if sig[1] >= 8 and sig[0] % 3 == 0 and sig[0] > 3 else 0


def counted_in(sig, bpm, name=None, long=0.0):
    """[(beat, number)] to count in a bar, the way a multitrack's guide does.

    In the bar that starts with a section's `name` it's 2, 3, 4, or 3, 4 while the name is still being said.
    `long` is how many seconds that recording takes, if it's known. In the bar before that it's 1, 2 on the half bars.
    """
    top, step, big, first = sig[0], 4 / sig[1], big_beats(sig), 2
    if big and (name is None or big > 2 or step * 60 / bpm < .3):
        top, step = big, 3 * step                    # 6/8 is slow enough to count its eighths
    elif sig[1] >= 8:
        first = 4 if big else max(2, top - 2)
    if step * 60 / bpm < .25 or top > len(NUMBERS):
        return []
    if name is None:
        return [(0.0, 1), (top * step / 2, 2)] if top % 2 == 0 else [(n * step, n + 1) for n in range(top)]
    # The app's page has the same sum, so it shows what gets built.
    letters = len(re.sub(r"[\W\d_]", "", name))
    long = max(.35 + .05 * letters + (.25 if re.search(r"\d", name) else 0), long - .05)
    return [((n - 1) * step, n) for n in range(first, top + 1) if (n - 1) * step * 60 / bpm >= long - 1e-9]


def count_run(name, sig):
    """[(beats later, cue)]: '2 3 4' is three cues, each on its own beat. Anything else is one."""
    if not re.fullmatch(r"\d+(?:[\s,]+\d+)+", name) or not all(1 <= int(n) <= len(NUMBERS) for n in re.findall(r"\d+", name)):
        return [(0.0, name)]
    numbers = [int(n) for n in re.findall(r"\d+", name)]
    step = 4 / sig[1] * (3 if max(numbers) <= big_beats(sig) else 1)
    return [(k * step, str(n)) for k, n in enumerate(numbers)]


def is_cue(name):
    return name.isdigit() or squash(re.sub(r"\s*\d+$", "", name)) in {squash(n) for n in SAY + NUMBERS}


def cue_called(stem):
    """The cue in a file's name: 'English Female - Verse 1' is Verse 1, and 'Spanish - Coro 1 (Chorus 1)' is Chorus 1."""
    name = re.split(r"\s+-\s+", stem.strip())[-1].strip()
    both = re.fullmatch(r"(.+?)\s*\((.+)\)", name)
    return name if not both else both[2] if is_cue(both[2]) and not is_cue(both[1]) else both[1]


def find_packs(base, whole=False, skip=None, rest=None):
    """The packs of sounds in the builder's own folder, like MultiTracks' Click and Guide Samples.
    `whole` is for the folder with only clicks and cues, which can be a pack itself. The files in it that aren't in one go in `rest`.

    {"voices": {id: (name, {cue: file})}, "clicks": {id: (name, {note: file})}}. An id is the end of the
    folder's path, so a pack can move. A voice may be split over folders like 'Song Sections' and 'Dynamic Cues'.
    """
    ours = {"songs", "setlists", "setlist builds", "builds", "cues", "sounds", "samples", "backup", "app", "ableset",
            "edits", "ableton project info", "__macosx"}
    if whole:
        ours = {OWN_CUES.lower(), OWN_CLICKS.lower(), "replaced", "backup", "ableton project info", "__macosx"}
    voices, clicks, files = {}, {}, {}
    for here, folders, names in os.walk(base):
        here = Path(here)
        deep = len(here.relative_to(base).parts)
        folders[:] = sorted(d for d in folders if deep < 6 and d.lower() not in ours
                            and not d.startswith(".") and not d.lower().endswith(" project") and here / d != skip)
        for path in sorted(here / n for n in names if (deep or whole) and not n.startswith(".")):
            if path.suffix.lower() not in AUDIO:
                continue
            note = re.fullmatch(r"(.*?)[\s_-]*\b(accent|quarter|eighth|sixteenth)s?", path.stem.replace("_", " "), re.I)
            if note:
                name = re.split(r"\s+-\s+", note[1])[-1].strip() or here.name
                id = "/".join((*here.parts[-2:], name))
                clicks.setdefault(id, (name, {}))[1].setdefault(note[2].lower(), path)
                files.setdefault(id, []).append(path)
                continue
            home = here.parent if deep > (not whole) and re.search(r"section|cue|\bcounts?\b|\bnumbers?\b", here.name, re.I) else here
            name = re.sub(r"(?i)\s*\b(guides?|cues?|samples?)\b", "", home.name).strip().replace("Portugese", "Portuguese")
            voices.setdefault("/".join(home.parts[-2:]), (name or home.name, {}))[1].setdefault(cue_called(path.stem), path)
            files.setdefault("/".join(home.parts[-2:]), []).append(path)
    found = {"voices": {k: v for k, v in voices.items() if sum(map(is_cue, v[1])) >= 5},
             "clicks": {k: v for k, v in clicks.items() if set(v[1]) - {"accent"}}}
    if rest is not None:
        rest += sorted(p for k, some in files.items() if k not in found["voices"] and k not in found["clicks"] for p in some)
    return found


def pack_homes(found, sure=False):
    """{the folder of each pack: how much is in it}. With `sure` a voice has to count, or be called a guide, since
    a song can be cut into files like 'Verse 1.wav' and 'Chorus.wav' as well."""
    homes = {}
    for id, (_, files) in found["voices"].items():
        if not sure or re.search(r"guide|cue", id, re.I) or {"1", "2", "3", "4"} <= {squash(n) for n in files}:
            some = [p.parent for p in files.values()]
            home = next((q for p in some for q in (p, p.parent) if "/".join(q.parts[-2:]) == id), some[0])
            homes[home] = homes.get(home, 0) + len(files)
    for _, files in found["clicks"].values():
        home = next(iter(files.values())).parent
        if not sure or len(files) > 2 or re.search(r"click|metronome", str(home.name), re.I):
            homes[home] = homes.get(home, 0) + 1
    return homes


def pack_spot(path, songs=False):
    """The folder with the clicks and cues when you point at this one, or None if it has none. With `songs` there are
    songs in it too, so only the folder of the pack itself will do."""
    homes = pack_homes(find_packs(path, True), songs)
    if not homes:
        return None
    if not songs:
        return path
    top = Path(os.path.commonpath(homes))
    if top == path:                                  # more than one, next to each other: the one with the most in it
        most = {}
        for home, n in homes.items():
            if home != path:
                first = path / home.relative_to(path).parts[0]
                most[first] = most.get(first, 0) + n
        top = max(most, key=most.get) if most else None
    return top


def packs():
    if sounds.get("found") is None:
        spot, rest = library(), []
        found = find_packs(sounds["folder"].parent, skip=spot) if sounds["folder"] else {"voices": {}, "clicks": {}}
        if spot:
            more = find_packs(spot, True, rest=rest)
            found = {kind: {**found[kind], **more[kind]} for kind in found}
        sounds["found"], sounds["rest"] = found, rest
    return sounds["found"]


def loose():
    """The files in your folder for clicks and cues that aren't in a pack, and that you haven't named yet."""
    packs()
    return sounds.get("rest") or []


def pack_cue(name, exact=False):
    """The file for this cue in the voice you picked from a pack, or None. 'Verse' does for 'Verse 9'."""
    _, files = packs()["voices"].get(sounds["pack"], ("", {})) if sounds["pack"] else ("", {})
    files = {squash(k): p for k, p in reversed(list(files.items()))}
    return next((files[k] for k in cue_keys(name, exact) if k in files), None)


def cue_keys(name, exact=False):
    """What a recording of this cue can be called, best first."""
    names = [name] if exact else [name, re.sub(r"\s*\d+$", "", name)]
    return [k for n in names for k in (n.strip().lower(), squash(n)) if k]


def recording(name, cues_dir):
    """(the file for this cue, whether it's from a pack), or (None, False). Yours comes first, unless
    it's only 'Verse' and the pack has 'Verse 1' itself."""
    for exact in (True, False):
        for path, theirs in ((find_cue(name, cues_dir, exact), False), (pack_cue(name, exact), True)):
            if path:
                return path, theirs
    return None, False


def click_names():
    """{click sound: the name a song asks for it by}. One that shares its name says which pack it's from."""
    found = {k: re.sub(r"[|#;\s]+", " ", name).strip() for k, (name, _) in packs()["clicks"].items()}
    taken = [squash(n) for n in (*CLICKS.values(), *found.values())]
    return {**CLICKS, **{k: name if taken.count(squash(name)) == 1 else f"{name} ({k.split('/')[0]})" for k, name in found.items()}}


def click_called(name):
    """The click sound with this name, or None if there's none like it."""
    names = {k: squash(n) for k, n in click_names().items() if k != "own" or own_click(1)}
    plain = {k: squash(n) for k, (n, _) in packs()["clicks"].items()}      # its pack may have another name by now
    asked, short = squash(name), squash(re.sub(r"\s*\([^()]*\)\s*$", "", name))
    return next((k for want, known in ((asked, names), (asked, {k: squash(k) for k in names}), (short, plain))
                 for k, n in known.items() if n == want), None)


def missing_pack():
    """What to say when sounds you picked from a pack are gone, or ''."""
    if sounds.get("library") and not library():
        return f"Your folder for clicks and cues isn't there: {sounds['library']}. Until it's back, some of its sounds are replaced."
    gone = [k.split("/")[0] for kind, k in (("voices", sounds["pack"]), ("clicks", sounds["click"])) if "/" in k and k not in packs()[kind]]
    return f"'{gone[0]}' isn't in your folder any more, so some of its sounds are replaced." if gone else ""


def as_wav(path, tmp):
    """This recording as a WAV that Python can read. `tmp` is a folder for a copy, when it needs one."""
    try:
        with wave.open(str(path), "rb"):
            return path
    except (wave.Error, EOFError, OSError):
        spare = Path(tmp) / "plain.wav"
    try:                                             # wave doesn't know this kind, but macOS does
        subprocess.run(["afconvert", "-f", "WAVE", "-d", f"LEI16@{RATE}", str(path), str(spare)],
                       check=True, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        raise BuildError(f"I can't read '{path.name}'. Save it as a WAV file and try again.")
    return spare


def read_sound(path):
    """The samples of a short recording: one channel at RATE, 16 bits."""
    with tempfile.TemporaryDirectory() as tmp, wave.open(str(as_wav(path, tmp)), "rb") as w:
        channels, size, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
        raw = w.readframes(min(w.getnframes(), 60 * rate))
    frames = len(raw) // (channels * size)
    raw, wide = raw[:frames * channels * size], bytearray(frames * channels * 4)
    for k in range(size):                            # every size as 32 bits
        wide[4 - size + k::4] = raw[k::size]
    if size == 1:                                    # 8 bits count from 0
        wide[3::4] = bytes(v ^ 128 for v in raw)
    values = array.array("i", bytes(wide))
    if sys.byteorder == "big":
        values.byteswap()
    full = channels * (1 << 31)
    mono = [v / full for v in (values if channels == 1 else map(sum, zip(*(values[c::channels] for c in range(channels)))))]
    if rate != RATE and mono:
        far, last = len(mono) * RATE // rate, len(mono) - 1
        mono = [mono[min(last, k)] * (1 - x) + mono[min(last, k + 1)] * x
                for k, x in (divmod(i * rate / RATE, 1) for i in range(far)) for k in [int(k)]]
    return array.array("h", (max(-32767, min(32767, int(v * 32767))) for v in mono))


def trimmed(samples, before=0.0, loudest=0.8):
    """From where the sound starts, `before` seconds early, as loud as the others."""
    top = max(map(abs, samples), default=0)
    if top < 30:
        raise BuildError("That recording is silent.")
    first = next(i for i, v in enumerate(samples) if abs(v) > top * .08)
    by = loudest * 32767 / top
    return array.array("h", (int(v * by) for v in samples[max(0, first - int(before * RATE)):]))


def write_wav(path, samples):
    if sys.byteorder == "big":
        samples = samples[:]
        samples.byteswap()
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, RATE, 0, "NONE", ""))
        w.writeframes(samples.tobytes())


def ticks(kind=None):
    """The click's sounds: the first beat, the big beats of 6/8 and the like, and the others.

    One from a pack has a fourth, for the beats of 4/4 and the like. The third is only its eighths.
    """
    kind = kind or sounds["click"]
    if "/" in kind:
        try:
            if kind not in sounds["ticks"]:
                sounds["ticks"][kind] = pack_ticks(packs()["clicks"][kind][1])
            return sounds["ticks"][kind]
        except (BuildError, OSError, KeyError):
            kind = "beep"

    def make(level, long, parts, attack=0.0, noise=0.0):
        rng = random.Random(1)
        return array.array("h", (int(32767 * level * min(1, i / (attack * RATE + 1e-9) if attack else 1) * (
            sum(a * math.sin(2 * math.pi * f * i / RATE) * math.exp(-i / (RATE * d)) for f, a, d in parts)
            + (noise * (rng.random() * 2 - 1) * math.exp(-i / (RATE * .004)) if noise else 0))) for i in range(int(RATE * long))))
    if kind == "own":
        try:
            first, other = read_sound(own_click(1)), own_click(2)
            again = read_sound(other) if other else array.array("h", (int(v * .6) for v in first))
            return first, again, array.array("h", (int(v * .8) for v in again))
        except (BuildError, OSError, TypeError, AttributeError):
            kind = "beep"
    if kind == "wood":
        return [make(v, .08, [(f, .7, .012), (f * 2.42, .3, .006)], noise=.12) for f, v in ((1180, .85), (900, .7), (780, .5))]
    if kind == "stick":
        return [make(v, .06, [(f, .5, .005), (f * 1.61, .25, .004)], noise=.5) for f, v in ((2600, .85), (2100, .65), (1900, .45))]
    if kind == "cowbell":
        return [make(v, .14, [(f, .4, .035), (f * 1.48, .4, .03), (f * 3.1, .15, .01)]) for f, v in ((640, .85), (560, .65), (560, .42))]
    if kind == "soft":
        return [make(v, .12, [(f, .8, .03), (f * 2, .15, .015)], attack=.003) for f, v in ((880, .7), (660, .55), (587, .42))]
    return [make(v, .05, [(f, 1, .012)]) for f, v in ((1600, .8), (1200, .6), (1000, .45))]


def pack_ticks(files):
    """The same from a pack's files. Its accent plays on top of the first beat."""
    def sound(*notes):
        path = next((files[n] for n in notes if n in files), None)
        heard = read_sound(path) if path else array.array("h")
        last = next((i for i in range(len(heard) - 1, -1, -1) if abs(heard[i]) > 30), -1)
        return heard[:min(last + 1, RATE // 2)]
    beat, small, accent = sound("quarter", "eighth", "sixteenth"), sound("eighth", "sixteenth", "quarter"), sound("accent")
    if not beat:
        raise BuildError("That click is silent.")
    first = array.array("h", (max(-32767, min(32767, a + b)) for a, b in itertools.zip_longest(beat, accent, fillvalue=0)))
    return first, beat, small, beat


def write_click(path, song, markers, kind=None):
    """A click for the count-in and every section, following the tempo map."""
    strong, medium, weak, *beats = ticks(kind)
    samples = array.array("h", bytes(2 * math.ceil(markers[-1][0] * RATE)))
    count_in = [Section("", song.count_in, song.sections[0].sig)]
    for start, sig in bar_starts(count_in + song.sections):
        for beat in range(sig[0]):
            compound = sig[1] == 8 and sig[0] % 3 == 0
            sound = strong if beat == 0 else medium if compound and beat % 3 == 0 else beats[0] if beats and sig[1] < 8 else weak
            at = round(seconds_at(markers, start + beat * 4 / sig[1]) * RATE)
            chunk = sound[:max(0, len(samples) - at)]
            samples[at:at + len(chunk)] = chunk
    write_wav(path, samples)


def speak(text, path):
    """Say text into a WAV with the computer's own voice. False if it has none."""
    system = platform.system()
    if system == "Darwin":
        cmd = ["say", *(["-v", sounds["voice"]] if sounds["voice"] else []), "-o", str(path), "--file-format=WAVE", f"--data-format=LEI16@{RATE}", "--", text]
    elif system == "Windows":
        quote = lambda s: "'" + str(s).replace("'", "''") + "'"
        cmd = ["powershell", "-NoProfile", "-Command",
               "Add-Type -AssemblyName System.Speech; "
               "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
               f"$s.SetOutputToWaveFile({quote(path)}); $s.Speak({quote(text)}); $s.Dispose()"]
    else:
        cmd = ["espeak-ng", "-w", str(path), "--", text]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    return path.is_file() and path.stat().st_size > 1000


def spoken_as(name, pack=False):
    """What a spoken cue's file is called. Another voice gets files of its own."""
    voice = packs()["voices"][sounds["pack"]][0] if pack else sounds["voice"]
    return re.sub(r"[^A-Za-z0-9 _-]", "_", name) + (f" ({re.sub(r'[^A-Za-z0-9 _-]', '_', voice)})" if voice else "")


def find_cue(name, cues_dir, exact=False):
    """Your own recording: 'Verse 1.wav', else 'Verse.wav'."""
    for files in recordings(cues_dir):
        there = {}
        for p in files:
            there[p.stem.lower()] = p
            there.setdefault(squash(p.stem), p)
        found = next((there[k] for k in cue_keys(name, exact) if k in there), None)
        if found:
            return found
    return None


# ------------------------------------------------------------ the Live set

def val(parent, path, value):
    """Set Value on an element, if this Live version has it."""
    for el in parent.findall(path):
        el.set("Value", str(value).lower() if isinstance(value, bool) else
               f"{value:.10g}" if isinstance(value, float) else str(value))


def is_pointee(el):
    return "Id" in el.attrib and (el.tag == "Pointee" or el.tag.endswith("Target")
                                  or el.tag.startswith("ControllerTargets."))


@dataclass
class Clip:
    """One audio clip on the timeline, in beats."""
    label: str                  # what its track was asked for
    name: str
    rel: str                    # its file, inside the project
    at: float
    start: float                # the part of the file it plays
    end: float
    markers: list
    pitch: int = 0
    leader: bool = False
    fade_in: float = 0.0
    fade_out: float = 0.0
    track: object = None
    audio: object = None
    stem: str = ""              # the stem it plays, whatever its track is called
    loop: dict = None           # for one of your loops: what it goes round, and how. Your own audio only has a warp mode
    like: object = None         # and the clip to copy for it
    gain: float = 1.0           # how loud: 0.5 is half
    lent: str = ""              # the song it's from, when that's another one

    @property
    def until(self):
        return self.at + self.end - self.start

    @property
    def turns(self):
        """Whether it goes round."""
        return bool(self.loop) and "from" in self.loop

    @property
    def warp(self):
        return self.loop["warp"] if self.loop else REPITCH if self.label == TIMECODE else COMPLEX


class LiveSet:
    """Edits a set saved by Live, copying its own track and clip as patterns.

    With a `template`, `path` is a set that was built from it before, and
    everything in it stays where it is.
    """

    folders = None                                  # the songs' groups, in a set where each has its own

    def __init__(self, path, template=None):
        self.clips, self.section_clips = [], []     # everything placed, in order
        self.empties = []                            # and the empty clips on your own MIDI tracks
        self.sketch = False                         # note the clips, but leave the set alone
        self.homes = {}                             # {label: track} that beat matching by name
        self.picks, kept = picked_groups(template or path), kept_groups(template or path)
        self.named = {track_key(name): group for name, group in kept.get("stems", {}).items()}
        self.renamed = {old.strip().lower(): new for old, new in kept.get("renamed", {}).items()}
        if not path.is_file():
            raise BuildError(f"There's no {path.name} in '{path.parent}'. The app's Template page can put one there.")
        try:
            self.root = ET.fromstring(gzip.decompress(path.read_bytes()))
        except (OSError, EOFError, ET.ParseError):
            raise BuildError(f"'{path}' isn't a Live set I can read.")
        self.version = self.root.get("Creator", "an unknown version of Live")
        self.live = self.root.find("LiveSet")
        self.tracks = self.live.find("Tracks") if self.live is not None else None
        if self.tracks is None:
            raise BuildError(f"'{path}' has no tracks in it.")
        self.main = self.live.find("MainTrack")
        if self.main is None:
            self.main = self.live.find("MasterTrack")   # Live 11
        if self.main is None:
            raise BuildError(f"'{path}' has no Main track.")
        audio = self.tracks.findall("AudioTrack")
        self.path, self.lender, self.known = path, None, None
        if template is not None:
            return self.reopen(audio, LiveSet(template))
        self.pattern = next((t for t in audio if words(self.name(t)) == ["stem"]), None)
        clip = None
        if self.pattern is not None:
            clip = self.events(self.pattern).find("AudioClip")
            if clip is None and self.main_template():    # a small template for songs can use the main one's
                clip = self.main_template().clip_pattern
        if clip is None:
            raise BuildError("The template needs an audio track named STEM with one audio clip on it in Arrangement View. "
                             "The app's Template page can add it for you.")
        self.clip_pattern = copy.deepcopy(clip)
        events = self.events(self.pattern)
        for old in list(events):
            events.remove(old)
        self.next_id = self.first_free_id()
        # A silent track for the clip that leads the tempo, if the template has one.
        self.tempo = next((t for t in audio if words(self.name(t)) == ["tempo"]), None)
        self.flows = None                            # looping clicks, which go after the last song
        if any(is_bpm_flow(el.get("Value", "")) for el in self.live.iterfind("Locators/Locators/Locator/Name")):
            import session_template
            self.flows = session_template.lift(self)
            for track, el, _ in self.flows["clips"] if self.flows else []:
                self.events(track).remove(el)
        if self.tempo is not None:
            box = self.events(self.tempo)
            for old in list(box):
                box.remove(old)
            for send in self.tempo.iter("Send"):      # nobody should hear this click
                val(send, "Manual", SEND_OFF)
        self.timecode = self.find_timecode(audio)
        if self.timecode is not None and sounds["timecode"]:
            box = self.events(self.timecode)
            for old in list(box):
                box.remove(old)
        self.originals = [t for t in audio if t is not self.pattern and t is not self.tempo and t is not self.timecode
                          and not self.is_tool(t)]
        # AbleSet's Sections track, if the template has one, and any MIDI clip to copy.
        self.sections = self.find_sections()
        midi = next(self.tracks.iter("MidiClip"), None)
        self.midi_pattern = None if midi is None else self.emptied(midi)
        if midi is None and self.main_template():
            self.midi_pattern = self.main_template().midi_pattern
        if self.sections is not None:
            box = self.section_events()
            for old in list(box):
                box.remove(old)
        self.added, self.wanted = [], []             # new tracks, and ones that can stay empty
        self.last = self.pattern
        # The template's own samples: find them by full path, since the new set
        # is saved in a different folder.
        for ref in self.root.iter("FileRef"):
            full = ref.find("Path")
            if (ref.find("RelativePathType") is not None and full is not None
                    and ref.find("RelativePathType").get("Value") in ("1", "3")
                    and re.match(r"/|[A-Za-z]:", full.get("Value"))):
                val(ref, "RelativePathType", 0)
                val(ref, "RelativePath", "")
        # Start at the top with looping off, whatever the template was doing.
        val(self.live, "Transport/LoopOn", False)
        val(self.live, "Transport/CurrentTime", 0)

    def main_template(self):
        """The template next to this one that has what a small one for songs leaves out, or None."""
        if self.lender is None:
            main = next((p for p in (self.path.parent / MAIN, self.path.parent.parent / MAIN) if p.is_file()), None)
            self.lender = LiveSet(main) if main and is_song_template(self.path) else False
        return self.lender or None

    # ---- loops

    def loops(self):
        """The loops on this template's own tracks."""
        if self.known is None:
            self.known = loop_tools().own_loops(self)
        return self.known

    def lenders(self):
        """The templates to look for loops in, this set's own first."""
        yield self
        if self.main_template():
            yield from self.main_template().lenders()

    def box(self, track):
        """Where a track keeps its clips in Arrangement View."""
        el = track.find("DeviceChain/MainSequencer/ClipTimeable/ArrangerAutomation/Events") if track.tag == "MidiTrack" else self.events(track)
        if el is None:
            raise BuildError(f"The template's {self.name(track)} track isn't laid out the way I expect. Re-save the template from Live 12.")
        return el

    def borrow(self, own, source):
        """A loop's track from another template, in the same group."""
        there = self.named_group(own.group)
        same = [t for t in self.tracks if t.tag == own.track.tag and there is not None and self.parent(t) == there.get("Id")
                and self.name(t).strip().lower() == source.name(own.track).strip().lower()]
        if same:
            return same[0]
        if there is None:
            group = next(g for g in source.tracks.findall("GroupTrack") if g.get("Id") == source.parent(own.track))
            there = self.taken_over(group, source)
            val(there, "TrackGroupId", "-1")
            returns = self.tracks.find("ReturnTrack")
            self.tracks.insert(len(self.tracks) if returns is None else list(self.tracks).index(returns), there)
        t = self.taken_over(own.track, source)
        val(t, "TrackGroupId", there.get("Id"))
        self.tracks.insert(max(i for i, x in enumerate(self.tracks) if x is there or self.parent(x) == there.get("Id")) + 1, t)
        self.added.append(t)
        return t

    def taken_over(self, track, source):
        """A copy of another set's track that fits this one: as many scenes and sends, and nothing on it."""
        t = self.copied(track, source.name(track))
        for box in [*t.iter("Events"), *t.iterfind("DeviceChain/MainSequencer/ClipSlotList/ClipSlot/ClipSlot/Value"),
                    *t.iterfind("TakeLanes/TakeLanes"), *t.iterfind("AutomationEnvelopes/Envelopes")]:
            for el in [el for el in box if el.tag in ("AudioClip", "MidiClip", "TakeLane", "AutomationEnvelope")]:
                box.remove(el)
        for parent in list(t.iter()):                # a knob on your controller keeps its own track
            for el in parent.findall("KeyMidi"):
                parent.remove(el)
        rows = len(self.live.findall("Scenes/Scene"))
        for slots in [*t.iter("ClipSlotList"), *t.iter("Slots")]:
            blank = copy.deepcopy(slots[0]) if len(slots) else None
            for el in list(slots)[rows:]:
                slots.remove(el)
            while blank is not None and len(slots) < rows:
                more = copy.deepcopy(blank)
                more.set("Id", str(len(slots)))
                slots.append(more)
        sends, wanted = t.find("DeviceChain/Mixer/Sends"), len(self.tracks.findall("ReturnTrack"))
        if sends is not None and len(sends):
            for el in list(sends)[wanted:]:
                sends.remove(el)
            while len(sends) < wanted:
                more = copy.deepcopy(sends[-1])
                more.set("Id", str(1 + max(int(x.get("Id")) for x in sends)))
                for el in more.iter():
                    if is_pointee(el):
                        el.set("Id", str(self.new_id()))
                val(more, "Send/Manual", SEND_OFF)
                sends.append(more)
        val(t, "LinkedTrackGroupId", "-1")
        out = t.find("DeviceChain/AudioOutputRouting/Target")
        if out is not None and out.get("Value").startswith("AudioOut/Track."):      # a bus that isn't here
            for path, value in (("Target", "AudioOut/Main"), ("UpperDisplayString", "Master"), ("LowerDisplayString", "")):
                val(t, f"DeviceChain/AudioOutputRouting/{path}", value)
        return t

    def loop_track(self, name, group, taken):
        """A track for a loop that comes from a file."""
        if self.named_group(group) is None:
            for source in self.lenders():
                own = next((x for x in source.loops() if x.group.lower() == group.lower()), None)
                if own and source is not self:       # its group comes along, with its own effects
                    empty = self.borrow(own, source)
                    self.tracks.remove(empty)
                    self.added = [t for t in self.added if t is not empty]
                    break
        taken = [*taken, *(x.track for x in self.loops())]
        return self.track(name, "", taken, group if self.named_group(group) is not None else NO_GROUP, shared=True)

    def add_loop(self, track, label, name, like, at, until, audio, rel, view, soft, into=0.0):
        """Have a clip go round from beat `at` to `until`. It's `into` beats on by then. `soft`: whether it fades in, and out."""
        value = lambda path, default="": getattr(like.find(path), "attrib", {}).get("Value", default)
        first, last = float(value("Loop/LoopStart", "0")), float(value("Loop/LoopEnd", "0"))
        start, fade = first + float(value("Loop/StartRelative", "0")) + into, 1.0 if until - at >= 4 and like.tag == "AudioClip" else 0.0
        about = {"from": first, "to": last, "warp": int(value("WarpMode", "0")), "volume": float(value("SampleVolume", "1")),
                 "fine": float(value("PitchFine", "0")), "view": view, "drawn": like.find("Envelopes/Envelopes/*") is not None}
        marks = sorted((float(m.get("SecTime")), float(m.get("BeatTime"))) for m in like.iterfind("WarpMarkers/WarpMarker"))
        clip = Clip(label, name, rel, float(at), start, start + until - at, marks, int(float(value("PitchCoarse", "0"))), False,
                    fade * soft[0], fade * soft[1], track, audio, "", about, like)
        self.clips.append(clip)
        if not self.sketch:
            self.box(track).append(self.element(clip))

    def looped(self, clip):
        """One of your loops the way Live writes it."""
        c, about = copy.deepcopy(clip.like), clip.loop
        c.set("Id", str(len(self.box(clip.track))))
        c.set("Time", f"{clip.at:.10g}")
        for path, value in {"CurrentStart": float(clip.at), "CurrentEnd": float(clip.until), "Loop/LoopOn": True,
                            "Loop/StartRelative": round_to(clip.start, about) - about["from"], "Name": clip.name,
                            "Annotation": loop_tools().VIEWS.get(about["view"], ""), "Color": clip.track.find("Color").get("Value"),
                            "Disabled": about["view"] == "session", "IsSongTempoLeader": False, "FollowAction/FollowActionEnabled": False,
                            "Fades/CrossfadeInState": 0, "Fade": True}.items():
            val(c, path, value)
        for side, beats in (("In", clip.fade_in), ("Out", clip.fade_out)):
            val(c, f"Fades/Fade{side}Length", beats)
            val(c, f"Fades/IsDefaultFade{side}", not beats)
        return c

    def first_free_id(self):
        return 1 + max([int(e.get("Id")) for e in self.root.iter() if is_pointee(e)]
                       + [int(t.get("Id")) for t in self.tracks]
                       + [int(e.get("Value")) for e in self.live.findall("NextPointeeId")])

    def is_tool(self, track):
        """The live cues, the looping clicks and the busses aren't for songs."""
        group = track.find("TrackGroupId")
        names = [self.name(track)] + [self.name(g) for g in self.tracks.findall("GroupTrack")
                                      if group is not None and g.get("Id") == group.get("Value")]
        return names[0].strip().upper() == "LIVE CUES" or is_my_cues(names[0]) or any(re.fullmatch(rf"\s*(\d+/\d+ FLOWS|{BUSSES})\s*", n, re.I) for n in names)

    def add_flows(self, begin):
        """Put the template's looping clicks from this beat on. Returns (locators, tempos, sigs)."""
        for track, el, at in self.flows["clips"]:
            length = float(el.find("CurrentEnd").get("Value")) - float(el.find("CurrentStart").get("Value"))
            el.set("Time", f"{begin + at:.10g}")
            el.set("Id", str(len(self.events(track))))
            val(el, "CurrentStart", begin + at)
            val(el, "CurrentEnd", begin + at + length)
            self.events(track).append(el)
        return [[(begin + at, x) for at, x in self.flows[kind]] for kind in ("locators", "tempos", "sigs")]

    def find_timecode(self, audio):
        return next((t for t in audio if is_timecode(self.name(t))), None)

    def timecode_track(self):
        """Yours, or a new one that only goes where you send it."""
        if self.timecode is None:
            self.timecode = self.track(TIMECODE, "+NEVERMUTE", group=NO_GROUP, shared=True)     # AbleSet leaves it on when you solo
            for send in self.timecode.iter("Send"):
                val(send, "Manual", SEND_OFF)
        return self.timecode

    def output(self, track):
        """Where a track plays, past the groups it's in."""
        while track is not None:
            el = track.find("DeviceChain/AudioOutputRouting/Target")
            if el is None or el.get("Value") != "AudioOut/GroupTrack":
                return "" if el is None else el.get("Value")
            track = next((g for g in self.tracks.findall("GroupTrack") if g.get("Id") == self.parent(track)), None)
        return "AudioOut/Main"

    def send_to(self, track, output):
        """`output` is a number, or 0 for nowhere."""
        for path, value in (("Target", f"AudioOut/External/M{output - 1}" if output else "AudioOut/None"),
                            ("UpperDisplayString", "Ext. Out" if output else "Sends Only"),
                            ("LowerDisplayString", str(output) if output else "")):
            val(track, f"DeviceChain/AudioOutputRouting/{path}", value)

    def timecode_bus(self):
        """(which return track is for timecode, that track)"""
        for k, t in enumerate(self.tracks.findall("ReturnTrack")):
            own = t.find("Name/UserName")
            if is_timecode(own.get("Value") if own is not None and own.get("Value") else re.sub(r"^[A-L]-", "", self.name(t))):
                return k, t
        return None, None

    def add_timecode_bus(self):
        """A return track for timecode, like the ones your click and guide may have. Every track gets a send for it."""
        returns, pre = self.tracks.findall("ReturnTrack"), self.live.find("SendsPre")
        everyone = list(self.tracks) + [t for t in [self.pattern] if not any(t is x for x in self.tracks)]
        homes, count = [t.find("DeviceChain/Mixer/Sends") for t in everyone], len(returns)
        if not 0 < count < 12 or pre is None or len(pre) != count or any(h is None or len(h) != count for h in homes):
            return None, None                        # Live allows 12, and there has to be one to copy
        for home in [*homes, pre]:
            more = copy.deepcopy(home[-1])
            more.set("Id", str(1 + max(int(x.get("Id")) for x in home)))
            for el in more.iter():
                if is_pointee(el):
                    el.set("Id", str(self.new_id()))
                for key in el.findall("KeyMidi"):
                    el.remove(key)
            val(more, "Send/Manual", SEND_OFF)
            if home is pre:
                more.set("Value", "false")
            home.append(more)
        bus, moved = copy.deepcopy(returns[-1]), {}
        bus.set("Id", str(self.new_id()))
        for el in bus.iter():
            if is_pointee(el):
                moved[el.get("Id")] = str(self.new_id())
                el.set("Id", moved[el.get("Id")])
            for key in el.findall("KeyMidi"):
                el.remove(key)
        for path in ("AutomationEnvelopes/Envelopes", "DeviceChain/DeviceChain/Devices"):
            for el in bus.findall(path):
                for child in list(el):
                    el.remove(child)
        for path, value in (("Name/EffectiveName", f"{'ABCDEFGHIJKL'[count]}-{TIMECODE}"), ("Name/UserName", TIMECODE), ("Name/Annotation", ""),
                            ("Color", color(TIMECODE)), ("DeviceChain/Mixer/Volume/Manual", 1), ("DeviceChain/Mixer/Pan/Manual", 0),
                            ("DeviceChain/Mixer/Speaker/Manual", True), ("DeviceChain/Mixer/SoloSink", False)):
            val(bus, path, value)
        for send in bus.iter("Send"):
            val(send, "Manual", SEND_OFF)
        self.tracks.insert(list(self.tracks).index(returns[-1]) + 1, bus)
        return count, bus

    def aim_timecode(self, before=None):
        """Put timecode on a bus of its own, that plays from the output you picked and never from the speakers.

        Returns (where it plays, what to tell you). `before` is where the app sent it last time. If you've sent it
        anywhere else in this set, it stays there.
        """
        track, number = self.timecode, sounds["output"]
        if track is None:
            return "", ""
        now, (k, bus) = self.output(track), self.timecode_bus()
        sends = [x for x in track.iterfind("DeviceChain/Mixer/Sends/TrackSendHolder/Send/Manual")]
        up = [i for i, x in enumerate(sends) if float(x.get("Value")) > 0.001]
        yours = now not in ("AudioOut/Main", "AudioOut/None", before) or up not in ([], [k])
        if yours and (before is not None or not number):
            return now, ""
        heard = now == "AudioOut/Main" and track not in self.added
        if bus is None:
            k, bus = self.add_timecode_bus()
        end = track if bus is None else bus
        if bus is not None:                          # without returns, the track itself has the output
            self.send_to(track, 0)
            for i, x in enumerate(track.iterfind("DeviceChain/Mixer/Sends/TrackSendHolder/Send/Manual")):
                x.set("Value", "1" if i == k else SEND_OFF)
            now = self.output(bus)
            if now == "AudioOut/Main":
                self.send_to(bus, 0)
        elif heard or not number:
            self.send_to(track, 0)
        if number and (before is None or now in ("AudioOut/Main", "AudioOut/None", before)):
            self.send_to(end, number)
        now = self.output(end)
        if now != "AudioOut/None":
            return now, ""
        return now, "timecode has no output yet, so nothing gets it. Pick one in the app's Settings, or on the " \
            f"{self.name(end)} {'track' if bus is None else 'bus'} in Ableton." \
            + (" Your track for it went to Main, where people would hear it, so I took it off." if heard else "")

    def find_sections(self):
        return next((t for t in self.tracks.findall("MidiTrack")
                     if re.fullmatch(r"\s*sections\s*", self.name(t), re.I) or "+SECTIONS" in self.name(t)), None)

    def reopen(self, audio, source):
        """Take only the patterns from the template."""
        self.clip_pattern, self.midi_pattern = source.clip_pattern, source.midi_pattern
        self.lender = source                         # its loops still have their clips where I expect them
        self.pattern = copy.deepcopy(source.pattern)
        self.next_id = self.first_free_id()
        self.tempo = next((t for t in audio if words(self.name(t)) == ["tempo"]), None)
        self.timecode = self.find_timecode(audio)
        self.originals = [t for t in audio if t is not self.tempo and t is not self.timecode and not self.is_tool(t)]
        self.sections = self.find_sections()
        self.added, self.wanted = [], []             # new tracks, and ones that can stay empty
        self.last = [t for t in self.tracks if t.tag != "ReturnTrack"][-1]
        group = self.pattern.find("TrackGroupId")
        if group is not None and group.get("Value") not in {t.get("Id") for t in self.tracks.findall("GroupTrack")}:
            group.set("Value", "-1")
        # A new track needs one send for each return track there is now.
        sends = self.pattern.find("DeviceChain/Mixer/Sends")
        if sends is not None:
            wanted = len(self.tracks.findall("ReturnTrack"))
            spare = next((h for t in [self.pattern] + audio for h in t.findall("DeviceChain/Mixer/Sends/TrackSendHolder")),
                         None)
            for extra in list(sends)[wanted:]:
                sends.remove(extra)
            while spare is not None and len(sends) < wanted:
                more = copy.deepcopy(spare)
                more.set("Id", str(len(sends)))
                val(more, "Send/Manual", SEND_OFF)
                sends.append(more)

    @staticmethod
    def name(track):
        el = track.find("Name/EffectiveName")
        return el.get("Value") if el is not None else ""

    @staticmethod
    def events(track):
        el = track.find("DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events")
        if el is None:
            raise BuildError("An audio track in the template isn't laid out the way I expect. "
                             "Re-save the template from Live 12.")
        return el

    def groups(self):
        """The groups a stem can go in."""
        songs = self.folders.made if self.folders else []
        return [g for g in self.tracks.findall("GroupTrack") if not self.is_tool(g) and not any(g is x for x in songs)]

    def only_loops(self):
        """Whether your template has groups for loops, and none for stems. Then stems stay out of them all."""
        names = [self.name(g) for g in self.groups()]
        return bool(names) and all(loop_tools().lane_in(n) for n in names)

    @staticmethod
    def parent(track):
        el = track.find("TrackGroupId")
        return "-1" if el is None else el.get("Value")

    def is_texture(self, track):
        """'arp' among your live loops isn't the place for a stem called Arp, if there's a group for those."""
        if not self.name(track).islower() or self.parent(track) == "-1":
            return False
        if loop_tools().more_of(self, track) or self.only_loops():
            return True
        home = self.home_group(family(self.name(track)) or loop_tools().sort_of(self, track))
        return home is not None and not self.name(home).islower() and self.parent(track) != home.get("Id")

    def named_group(self, name):
        for name in self.also_called(name.strip()):  # a song can ask for it by a name it had before, or got later
            same = [g for g in self.groups() if self.name(g).strip().lower() == name.lower()]
            if same:
                return next((g for g in same if self.name(g).strip() == name), same[0])
        return None

    def also_called(self, name):
        """This name of a group, and the others it has had, in the app."""
        names = [name]
        for n in names:
            near = [self.renamed.get(n.lower(), ""), *(old for old, new in self.renamed.items() if new.strip().lower() == n.lower())]
            names += [x.strip() for x in near if x and x.strip().lower() not in [q.lower() for q in names]]
        return names

    def copied(self, track, name):
        """A new track like this one."""
        t = copy.deepcopy(track)
        t.set("Id", str(self.new_id()))
        moved = {}
        for el in t.iter():
            if is_pointee(el):
                moved[el.get("Id")] = str(self.new_id())
                el.set("Id", moved[el.get("Id")])
        for el in t.iter("PointeeId"):
            el.set("Value", moved.get(el.get("Value"), el.get("Value")))
        val(t, "Name/EffectiveName", name)
        val(t, "Name/UserName", name)
        return t

    def midi_track(self):
        """An empty MIDI track to copy, or None if the set has none."""
        every = self.tracks.findall("MidiTrack")
        devices = lambda t: sum(len(el) for el in t.iterfind("DeviceChain/DeviceChain/Devices"))
        like = self.sections if self.sections is not None else min(every, key=devices, default=None)
        if like is None:
            return None
        t = copy.deepcopy(like)
        for box in [*t.iter("Events"), *t.iterfind("DeviceChain/DeviceChain/Devices"), *t.iter("Value")]:
            for clip in [el for el in box if el.tag == "MidiClip" or box.tag == "Devices"]:
                box.remove(clip)
        val(t, "TrackGroupId", "-1")
        val(t, "DeviceChain/Mixer/Speaker/Manual", True)
        return t

    def cue_track(self):
        """The track for the cues you place yourself. It goes where your guide goes, so both can speak at once."""
        audio, home = self.tracks.findall("AudioTrack"), self.homes.get(MY_CUES)
        found = home if home is not None else next((t for t in audio if is_my_cues(self.name(t))), None)
        if found is not None:
            return found
        guide = next((t for t in self.originals + self.added if kind(self.name(t)) == "cues"), None)
        t = self.copied(self.pattern, f"{MY_CUES} +GUIDE")
        val(t, "DeviceChain/Mixer/Speaker/Manual", True)
        val(t, "TrackGroupId", "-1")
        val(t, "Color", color("Cues"))
        after = self.last
        if guide is not None:
            after = guide
            for path in ("TrackGroupId", "Color", "DeviceChain/Mixer/Volume/Manual",
                         *(f"DeviceChain/AudioOutputRouting/{x}" for x in ("Target", "UpperDisplayString", "LowerDisplayString"))):
                if guide.find(path) is not None:
                    val(t, path, guide.find(path).get("Value"))
            for mine, theirs in zip(t.iterfind("DeviceChain/Mixer/Sends/TrackSendHolder/Send/Manual"),
                                    guide.iterfind("DeviceChain/Mixer/Sends/TrackSendHolder/Send/Manual")):
                mine.set("Value", theirs.get("Value"))
        self.tracks.insert(list(self.tracks).index(after) + 1, t)
        if guide is None:
            self.last = t
        self.added.append(t)
        return t

    def asked(self, label, group=""):
        """(the group you want this stem in, whether you want it in none)"""
        if not group and kind(label) == "stem":
            key = track_key(label)
            group = self.named.get(key) or key[-1:] and key[-1].isdigit() and self.named.get(key[:-1]) or self.picks.get(family(label), "")
        return self.named_group(group) if group and group.lower() != NO_GROUP else None, group.lower() == NO_GROUP

    def alike(self, label, asked=None, apart=False, midi=False):
        """The tracks that are for this name, the best one first."""
        key = track_key(label)
        there = self.tracks.findall("MidiTrack") if midi else [t for t in self.originals + self.added if t.tag != "MidiTrack"]
        same = [t for t in there if track_key(self.name(t)) == key and not is_my_cues(self.name(t))
                and not (asked is None and self.is_texture(t))
                and (asked is None or self.parent(t) == asked.get("Id")) and not (apart and self.parent(t) != "-1")]
        # Exact names first. Between 'Loop' and 'loop', take the capitalised one:
        # lower-case names tend to be textures, not stems.
        return sorted(same, key=lambda t: (words(self.name(t)) != words(label), self.name(t).islower()))

    def knows_group(self, name):
        """Whether your template has a group with this name."""
        return (self.folders.model if self.folders else self).named_group(name) is not None

    def track(self, label, flag="", taken=(), group="", midi=False, shared=False, own=False):
        """The track for this name, or a new copy of 'Stem'.

        `taken` holds tracks this song already uses, so two stems never overlap.
        `group` is the one you asked for, if you did. `shared` ones are for every song. `own` audio, which
        isn't a stem, can go with your loops.
        """
        if self.folders and not shared and kind(label) == "stem":
            return self.folders.track(label, taken, group, midi)
        asked, apart = self.asked(label, group)
        home = self.homes.get(label)
        if home is not None and not any(home is other for other in taken):
            return home
        for t in self.alike(label, asked, apart, midi):
            if not any(t is other for other in taken):
                return t
        t = self.copied(self.midi_track() if midi else self.pattern, f"{label} {flag}".strip())
        val(t, "DeviceChain/Mixer/Speaker/Manual", True)      # STEM can be muted, this one can't
        val(t, "Color", color(label))
        if asked is None and not apart and kind(label) == "stem":
            asked = self.home_group(family(label), own=own)
        friend = self.relative(label, asked)
        if asked is not None and friend is None:     # an empty group, or one with only MIDI tracks in it
            val(t, "TrackGroupId", asked.get("Id"))
            val(t, "Color", asked.find("Color").get("Value"))
            for path, value in (("Target", "AudioOut/GroupTrack"), ("UpperDisplayString", "Group"), ("LowerDisplayString", "")):
                val(t, f"DeviceChain/AudioOutputRouting/{path}", value)
            self.tracks.insert(max(i for i, x in enumerate(self.tracks) if x is asked or self.parent(x) == asked.get("Id")) + 1, t)
            self.added.append(t)
            return t
        if friend is not None:       # join its group and use the same output
            for path in ("TrackGroupId", "Color"):
                val(t, path, friend.find(path).get("Value"))
            chain, old, new = t.find("DeviceChain"), *(x.find("DeviceChain/AudioOutputRouting")
                                                       for x in (t, friend))
            if old is not None and new is not None:
                spot = list(chain).index(old)
                chain.remove(old)
                chain.insert(spot, copy.deepcopy(new))
        after = friend if friend is not None else self.last
        self.tracks.insert(list(self.tracks).index(after) + 1, t)
        if friend is None:
            self.last = t
        self.added.append(t)
        return t

    def relative(self, label, group):
        """A track in the group this stem belongs in: the most alike one, like 'Bass' for 'Synth Bass 2'."""
        if group is None:
            return None
        near = [t for t in self.originals if self.parent(t) == group.get("Id")]
        mine = {w for w in words(label) if not w.isdigit()}
        return max(near, key=lambda t: len(mine & set(words(self.name(t)))), default=None)

    def home_group(self, sort, picks=None, own=False):
        """The group for this family of instruments. Lower-case groups tend to hold textures you play live, so they come last."""
        if not sort:
            return None
        said = (self.picks if picks is None else picks).get(sort, "")
        if said.lower() == NO_GROUP:
            return None
        if said and self.named_group(said) is not None:
            return self.named_group(said)
        if self.only_loops() and not own:
            return None
        def members(g):
            return [t for t in self.originals if self.parent(t) == g.get("Id") and kind(self.name(t)) == "stem"]
        for small in (False, True):
            here = [g for g in self.groups() if self.name(g).islower() == small and self.name(g).strip() not in loop_tools().MORE]
            for want in [sort] + INSTEAD.get(sort, "").split():
                named = next((g for g in here if family(self.name(g)) == want), None)
                if named is not None:
                    return named
                held = [(sum(family(self.name(t)) == want and not (self.name(t).islower() and not small) for t in members(g)), g)
                        for g in here]
                best = max(held, key=lambda x: x[0], default=(0, None))
                if best[0]:
                    return best[1]
        return None

    def new_id(self):
        self.next_id += 1
        return self.next_id - 1

    def add_clip(self, track, name, audio, rel_path, at, start, end, markers, pitch=0,
                 leader=False, fades=(0.0, 0.0), label="", stem="", loop=None, gain=1.0, lent=""):
        """Place content beats start..end of a warped file at arrangement beat `at`."""
        # Fades can't cross, so long ones share a short clip.
        fit = min(1.0, (end - start) / (sum(fades) or 1.0))
        clip = Clip(label, name, rel_path, float(at), float(start), float(end), markers, pitch, leader,
                    fades[0] * fit, fades[1] * fit, track, audio, stem, loop, gain=gain, lent=lent)
        self.clips.append(clip)
        if not self.sketch:
            self.events(track).append(self.element(clip))

    def in_order(self, track):
        """Put a track's clips in the order they play, like Live keeps them."""
        if not self.sketch:
            events = self.events(track)
            events[:] = sorted(events, key=lambda c: float(c.get("Time", 0)))

    def element(self, clip):
        """The clip as Live writes it."""
        if clip.turns:
            return self.looped(clip)
        track, audio, at, start, end = clip.track, clip.audio, clip.at, clip.start, clip.end
        c = copy.deepcopy(self.clip_pattern)
        c.set("Id", str(len(self.events(track))))
        c.set("Time", f"{at:.10g}")
        for path, value in {
            "CurrentStart": float(at), "CurrentEnd": float(at + end - start),
            "Loop/LoopStart": float(start), "Loop/LoopEnd": float(end), "Loop/StartRelative": 0,
            "Loop/LoopOn": False, "Loop/OutMarker": float(end),
            "Loop/HiddenLoopStart": float(start), "Loop/HiddenLoopEnd": float(end),
            "Name": clip.name, "Annotation": "", "Color": track.find("Color").get("Value"), "Disabled": False,
            "IsWarped": True, "WarpMode": clip.warp, "IsSongTempoLeader": clip.leader,
            "PitchCoarse": clip.pitch, "PitchFine": 0,
            "SampleVolume": float(clip.gain),
        }.items():
            val(c, path, value)
        for side, beats in (("In", clip.fade_in), ("Out", clip.fade_out)):
            val(c, f"Fades/Fade{side}Length", beats)
            val(c, f"Fades/IsDefaultFade{side}", not beats)
        val(c, "Fades/CrossfadeInState", 0)
        val(c, "Fade", True)
        for path in ("Envelopes/Envelopes", "SavedWarpMarkersForStretched", "Onsets/UserOnsets",
                     "WarpMarkers"):
            for el in c.findall(path):
                for child in list(el):
                    el.remove(child)
        warp = c.find("WarpMarkers")
        ref = c.find("SampleRef")
        if warp is None or ref is None or ref.find("FileRef") is None:
            raise BuildError("The clip on the 'Stem' track isn't an ordinary audio clip. "
                             "Drag in a normal WAV file and re-save the template.")
        for i, (sec, beat) in enumerate(clip.markers):
            ET.SubElement(warp, "WarpMarker", Id=str(i), SecTime=f"{sec:.12g}", BeatTime=f"{beat:.12g}")
        for file_ref in ref.iter("FileRef"):
            for path, value in {"RelativePathType": 3, "RelativePath": clip.rel,
                                "Path": audio.path.resolve().as_posix(),
                                "LivePackName": "", "LivePackId": "",
                                "OriginalFileSize": audio.path.stat().st_size, "OriginalCrc": 0}.items():
                val(file_ref, path, value)
        val(ref, "DefaultDuration", audio.frames)
        val(ref, "DefaultSampleRate", audio.rate)
        val(ref, "LastModDate", int(audio.path.stat().st_mtime))
        for el in ref.findall("SourceContext"):
            for child in list(el):
                el.remove(child)
        return c

    @staticmethod
    def emptied(clip):
        clip = copy.deepcopy(clip)
        for path in ("Notes/KeyTracks", "Notes/PerNoteEventStore/EventLists",
                     "Notes/NoteProbabilityGroups", "Envelopes/Envelopes"):
            for el in clip.findall(path):
                for child in list(el):
                    el.remove(child)
        val(clip, "Notes/NoteIdGenerator/NextId", 1)
        val(clip, "Notes/ProbabilityGroupIdGenerator/NextId", 1)
        return clip

    def tempo_is_heard(self):
        out = self.tempo.find("DeviceChain/AudioOutputRouting/Target")
        return out is not None and out.get("Value") != "AudioOut/None"

    def section_events(self):
        el = self.sections.find("DeviceChain/MainSequencer/ClipTimeable/ArrangerAutomation/Events")
        if el is None:
            raise BuildError("The template's Sections track isn't laid out the way I expect. "
                             "Re-save the template from Live 12.")
        return el

    def add_section(self, name, at, beats, sig):
        """An empty clip on the Sections track, as long as the section."""
        self.section_clips.append((name, at, beats, sig))
        if not self.sketch:
            self.section_events().append(self.section_element(name, at, beats, sig))

    def add_empty(self, track, name, at, beats, sig):
        """An empty clip on one of your MIDI tracks."""
        self.empties.append((track, name, at, beats, sig))
        if not self.sketch:
            self.box(track).append(self.section_element(name, at, beats, sig, track))

    def section_element(self, name, at, beats, sig, track=None):
        track = self.sections if track is None else track
        events = self.box(track)
        c = copy.deepcopy(self.midi_pattern)
        c.set("Id", str(len(events)))
        c.set("Time", f"{at:.10g}")
        for path, value in {
            "CurrentStart": float(at), "CurrentEnd": float(at + beats),
            "Loop/LoopStart": 0, "Loop/LoopEnd": float(beats), "Loop/StartRelative": 0,
            "Loop/LoopOn": False, "Loop/OutMarker": float(beats),
            "Loop/HiddenLoopStart": 0, "Loop/HiddenLoopEnd": float(beats),
            "ScrollerTimePreserver/LeftTime": 0, "ScrollerTimePreserver/RightTime": float(beats),
            "Name": name, "Annotation": "", "Color": track.find("Color").get("Value"),
            "Disabled": False, "TimeSignature/TimeSignatures/RemoteableTimeSignature/Numerator": sig[0],
            "TimeSignature/TimeSignatures/RemoteableTimeSignature/Denominator": sig[1],
        }.items():
            val(c, path, value)
        return c

    def set_locators(self, locators):
        box = self.live.find("Locators/Locators")
        if box is None:
            raise BuildError("The template has nowhere to put locators. Re-save it from Live 12.")
        for old in list(box):
            box.remove(old)
        for i, (time, name) in enumerate(locators):
            loc = ET.SubElement(box, "Locator", Id=str(i))
            for tag, value in (("LomId", "0"), ("Time", f"{time:.10g}"), ("Name", name),
                               ("Annotation", ""), ("IsSongStart", "false")):
                ET.SubElement(loc, tag, Value=value)

    def set_automation(self, param, tag, points):
        """points: [(beat, value)], each held until the next."""
        target = next((e for e in self.main.iter(param) if e.find("AutomationTarget") is not None), None)
        if target is None:
            raise BuildError(f"The template's Main track has no {param} control.")
        val(target, "Manual", points[0][1])
        target_id = target.find("AutomationTarget").get("Id")
        box = self.main.find("AutomationEnvelopes/Envelopes")
        if box is None:
            raise BuildError("The template's Main track can't hold automation. Re-save it from Live 12.")
        for env in list(box):
            pointee = env.find("EnvelopeTarget/PointeeId")
            if pointee is not None and pointee.get("Value") == target_id:
                box.remove(env)
        new_id = 1 + max([int(e.get("Id")) for e in box], default=-1)
        env = ET.SubElement(box, "AutomationEnvelope", Id=str(new_id))
        ET.SubElement(ET.SubElement(env, "EnvelopeTarget"), "PointeeId", Value=target_id)
        automation = ET.SubElement(env, "Automation")
        events = ET.SubElement(automation, "Events")
        steps = [(BEFORE_START, points[0][1])]
        for (_, before), (time, value) in zip([points[0]] + points, points):
            if tag == "FloatEvent" and value != before:   # hold, then jump
                steps.append((f"{time:.10g}", before))
            steps.append((f"{time:.10g}", value))
        for i, (time, value) in enumerate(steps):
            ET.SubElement(events, tag, Id=str(i), Time=time,
                          Value=f"{value:.10g}" if isinstance(value, float) else str(value))
        view = ET.SubElement(automation, "AutomationTransformViewState")
        ET.SubElement(view, "IsTransformPending", Value="false")
        ET.SubElement(view, "TimeAndValueTransforms")

    def save(self, path):
        if any(t is self.pattern for t in self.tracks):
            self.tracks.remove(self.pattern)
        val(self.live, "NextPointeeId", self.next_id)
        body = ET.tostring(self.root, encoding="unicode")
        data = '<?xml version="1.0" encoding="UTF-8"?>\n' + body + "\n"
        path.write_bytes(gzip.compress(data.encode("utf-8")))


TIMECODE = "TIMECODE"
RING_OUT = "Ring out"
MAIN = "template.als"


def is_song_template(path):
    """'template(song).als', a small template to build single songs from. Kept versions have a date and a mark after that."""
    return set(words(re.sub(r"\[.*", "", path.stem))) == {"template", "song"}


def song_template(template):
    """The template for single songs next to the main one, or the main one."""
    return next((p for p in sorted(template.parent.glob("*.als")) if is_song_template(p) and not p.name.startswith(".")), template)


def round_to(beat, loop):
    """The same spot in a loop, before its end."""
    size = loop["to"] - loop["from"]
    return beat if beat < loop["to"] - 1e-9 or size <= 0 else loop["from"] + (beat - loop["from"]) % size


COLORS = [({"click", "cues", "cue", "guide"}, 13), ({"drums", "kick", "snare", "percussion", "loop"}, 0),
          ({"bass"}, 1), ({"guitar"}, 3), ({"keys", "piano", "organ", "synth", "pad", "strings"}, 9),
          ({"vocals", "bgvs", "choir", "soprano", "alto", "tenor", "baritone"}, 11)]


def color(name):
    found = set(words(name))
    return next((c for group, c in COLORS if found & group), 12)


# ------------------------------------------------------------ building

def tempo_markers(tempos, length, scale=1.0, sec=0.0, beat=0.0):
    """Warp markers [(seconds, beat)] for audio `length` beats long.

    `tempos` is [(beat, bpm)] from beat 0; the audio runs at those times `scale`.
    """
    markers = [(sec, beat)]
    for i, (at, bpm) in enumerate(tempos):
        until = tempos[i + 1][0] if i + 1 < len(tempos) else length
        sec += (until - at) * 60 / (bpm * scale)
        markers.append((sec, beat + until))
    return markers


def interpolate(points, x):
    (x0, y0), (x1, y1) = next((p for p in zip(points, points[1:]) if x <= p[1][0]), points[-2:])
    return y0 + (x - x0) * (y1 - y0) / (x1 - x0)


def content_beat(markers, sec):
    """The beat Live would play at `sec` in the file."""
    return interpolate(markers, sec)


def seconds_at(markers, beat):
    return interpolate([(b, s) for s, b in markers], beat)


def lead_in(song, scale):
    """(seconds, beats) in the stems before the first section starts."""
    m = re.fullmatch(r"([\d.]+)\s*(bars?|s|sec|seconds?)", song.lead_in, re.I)
    if not m:
        raise BuildError(f"{song.title}: 'stem lead-in' should look like '1 bar' or '2.5 s'.")
    first, amount = song.sections[0], number(m[1], "stem lead-in", 0, 600)
    spb = 60 / (song.tempos[0][1] * scale)
    if m[2].lower().startswith("b"):
        beats = amount * bar_beats(first.sig)
        return beats * spb, beats
    return amount, amount / spb


def ring_out(pieces, audio):
    """(a stem's pieces, the ones that ring on after they're cut). Those play right up to there. They fade out in the last beat if they can't."""
    tools = ring_tools() if sounds["rings"] and any(p.rings for p in pieces) else None
    if tools is None or tools.sound(audio.path) is None:
        return pieces, []
    pieces = [replace(p, fade_out=min(tools.CUT, p.beats)) if p.rings else p for p in pieces]
    return pieces, [p for p in pieces if p.rings]


def cuts(pieces, role, lead, first, last, start, begin):
    """[(arrangement beat, from, to, fades, how loud)] for one stem, in beats of its own file.

    The file's music starts at `lead`; only first..last of it can be used.
    """
    # A guide calls each section in the bar before it, so cut that track a bar early.
    early = [bar_beats(p.sig) if role == "cues" else 0.0 for p in pieces]
    spans = []
    if pieces and pieces[0].source == pieces[0].at == 0:
        early[0] = lead - first                     # the recording's own count-in
    elif pieces and role != "stem":
        spans.append((start - lead + first, first, lead - early[0], (0.0, 0.0), 1.0))
    for i, p in enumerate(pieces):
        a = lead + p.source - early[i]
        b = lead + p.source + p.beats - (early[i + 1] if p.called and i + 1 < len(pieces) else 0.0)
        at = start + p.at - early[i]
        skip = max(0.0, first - a, begin - at)
        fades = (p.fade_in, p.fade_out) if role == "stem" else (0.0, 0.0)
        spans.append((at + skip, a + skip, b, fades, p.gain))
    # Stop where the file does, and be faded out by then.
    return [(at, a, min(b, last), (f[0], max(0.0, f[1] - max(0.0, b - last))), gain)
            for at, a, b, f, gain in spans if min(b, last) > a + 1e-9]


class Shelf:
    """A set's own copies of its audio, in Samples/Imported/<song>. It never replaces a file.

    `trial` works out the same names without adding anything to the project. With `past`, a file is the copy
    that's in the project, also when you changed the file since.
    """

    def __init__(self, project, base, state=None, trial=None, past=False):
        self.project, self.base, self.trial, self.past = project, base, trial, past
        self.folders = dict((state or {}).get("folders", {}))    # {song folder: its folder here}
        self.sources = dict((state or {}).get("sources", {}))    # {original file: [copy, size, modified]}
        self.made, self.claimed = [], set()
        self.voiced = {}                             # {(cue, its recording): its samples}, or None without a voice

    def key(self, path):
        try:
            return Path(os.path.relpath(path, self.base)).as_posix()
        except ValueError:                           # another drive, on Windows
            return str(path)

    def open(self, song):
        key = self.key(song.folder)
        if key not in self.folders:
            safe = re.sub(r'[<>:"/\\|?*]', "_", song.title).strip(" .") or "Song"
            name, n = safe, 2
            while name in self.folders.values() or (self.project / "Samples" / "Imported" / name).exists():
                name, n = f"{safe} {n}", n + 1
            self.folders[key] = name
        self.here = f"Samples/Imported/{self.folders[key]}"

    def spot(self, name):
        """(where a file goes, its name in the project, whether it's there already)"""
        rel = f"{self.here}/{name}"
        return self.project / rel, rel, rel in self.claimed or (self.project / rel).exists()

    def add(self, path, *names):
        """(audio, its name in the project) for a copy of this file, under the first free name."""
        key, stat = self.key(path), path.stat()
        rel, size, modified = self.sources.get(key, ("", 0, 0))
        if rel.startswith(self.here + "/") and (self.past or (size, modified) == (stat.st_size, int(stat.st_mtime))) \
                and (rel in self.claimed or (self.project / rel).exists()):
            there = self.project / rel
            return audio_info(there if there.exists() else path), rel
        spares = (f"{Path(names[-1]).stem} {n}{path.suffix.lower()}" for n in itertools.count(2))
        target, rel = next((t, r) for t, r, there in map(self.spot, itertools.chain(names, spares)) if not there)
        self.sources[key] = [rel, stat.st_size, int(stat.st_mtime)]
        self.claimed.add(rel)
        if self.trial:
            return audio_info(path), rel
        target.parent.mkdir(parents=True, exist_ok=True)
        self.made.append(target)
        shutil.copy2(path, target)
        return audio_info(target), rel

    def make(self, name, write):
        """The same for a file that `write` makes, reusing one that came out identical."""
        with tempfile.TemporaryDirectory(dir=self.trial) as tmp:
            fresh = Path(tmp) / name
            if write(fresh) is False:
                return None
            for n in itertools.count(1):
                target, rel, there = self.spot(name if n == 1 else f"{fresh.stem} {n}{fresh.suffix}")
                if target.exists() and filecmp.cmp(fresh, target, shallow=False):
                    return audio_info(target), rel
                if there:
                    continue
                if self.trial:
                    return audio_info(fresh), rel
                target.parent.mkdir(parents=True, exist_ok=True)
                self.made.append(target)
                shutil.move(str(fresh), str(target))
                return audio_info(target), rel

    def cue(self, name, cues_dir):
        safe, (path, theirs) = f"Cue - {spoken_as(name)}", recording(name, cues_dir)
        if theirs:
            return self.add(path, f"Cue - {spoken_as(name, True)}{path.suffix.lower()}")
        if path:
            mine = path
            return self.add(mine, f"My cue - {re.sub(r'[^A-Za-z0-9 _-]', '_', name)}{mine.suffix.lower()}")
        target, rel, there = self.spot(safe + ".wav")
        if target.exists():                          # spoken last time
            return audio_info(target), rel
        return self.make(safe + ".wav", lambda path: speak(name, path))


    def placed(self, name, cues_dir):
        """A cue for the MY CUES track. They're all one kind of file, so Session View can join the ones in a section."""
        path, theirs = recording(name, cues_dir)
        safe = spoken_as(name, theirs) if theirs or not path else re.sub(r"[^A-Za-z0-9 _-]", "_", name)
        target, rel, _ = self.spot(f"Placed cue - {safe}.wav")
        if not path and target.exists():             # spoken last time
            self.voiced.setdefault((name, path), read_sound(target))
            return audio_info(target), rel
        if (name, path) not in self.voiced:
            with tempfile.TemporaryDirectory() as tmp:
                spoken = path or Path(tmp) / "spoken.wav"
                self.voiced[name, path] = read_sound(spoken) if path or speak(name, spoken) else None
        sound = self.voiced[name, path]
        return self.make(target.name, lambda out: write_wav(out, sound)) if sound else None

    def how_long(self, name, cues_dir):
        """Seconds until a cue from placed() has been said, or 0 if it's silent."""
        sound = self.voiced.get((name, recording(name, cues_dir)[0])) or []
        top = max(map(abs, sound), default=0)
        return next((i + 1 for i in range(len(sound) - 1, -1, -1) if abs(sound[i]) > top * .05), 0) / RATE if top > 30 else 0.0


LOOP = "+LOOP"            # makes AbleSet loop from this locator to the next one


def add_song(live, song, begin, shelf, cues_dir, notes, overlap=0.0, joined=False):
    """Lay a song out from beat `begin`. Returns (next begin, locators, tempos, sigs).

    The next song's count-in plays over the last `overlap` beats of this one, and
    `joined` says the song before did the same to this one's count-in.
    """
    say = lambda text: notes.append(f"{song.title}: {text}")
    if live.folders:
        live.folders.enter(song.title)
    recorded, plays, (song, pieces) = song, plays_of(song), rearrange(song)
    first = song.sections[0]
    if song.click == "pack" and all(p.parts[0][2] is None for p in plays):
        song = replace(song, click="make")          # none of it was recorded
    if song.absent:
        say("I found no track called " + ", ".join(song.absent) + ", so I couldn't change what that plays in a section.")
    start = begin + song.count_in * bar_beats(first.sig)
    length = sum(s.beats for s in song.sections)

    def hand_over(pieces):                           # in a crossover, the end fades into the next song
        if pieces and plays[-1].turn.fade_out is None and near(pieces[-1].at + pieces[-1].beats, length):
            pieces[-1].fade_out, pieces[-1].rings = overlap, False
    end = start + length
    # Then only the click, looping until you move on.
    flow = 0.0 if overlap else song.flow * bar_beats(song.sections[-1].sig)
    limit = end + flow + song.gap * bar_beats(song.sections[-1].sig)
    # Click, guide, tempo and markers all pass to the next song here. The stems play on to `end`.
    handover = end - overlap
    if overlap:
        limit = handover
        if handover <= start:
            raise BuildError(f"{song.title}: it's shorter than the next song's count-in, so they can't cross over.")
        hand_over(pieces)

    about = ", ".join(filter(None, [song.key, f"{song.bpm:g} BPM"]))   # shown in AbleSet's setlist
    locators, tempos, sigs = [(begin, f"{song.title} {{{about}}}")], [], [(begin, first.sig)]
    at, starts = start, []
    for s in song.sections:
        starts.append(at)
        if at >= handover:
            at += s.beats
            continue
        if at > begin:
            locators.append((at, f"> {s.name}"))
        else:
            say(f"no count-in, so '{s.name}' shares the song's locator and has none of its own.")
        if s.sig != sigs[-1][1]:
            sigs.append((at, s.sig))
        if live.sections is not None and live.midi_pattern is not None:
            live.add_section(s.name, at, min(s.beats, handover - at), s.sig)
        at += s.beats
    # The count-in runs at the opening tempo.
    tempos = [(begin, song.tempos[0][1])] + [(start + at, bpm) for at, bpm in song.tempos[1:]]
    tempos = [t for t in tempos if t[0] < handover]
    if flow:
        locators.append((end, f"> {song.title} {LOOP}"))
        if live.sections is not None and live.midi_pattern is not None:
            live.add_section(f"{song.title} {LOOP}", end, flow, song.sections[-1].sig)
    if not overlap:
        locators.append((end + flow, "SONG END" if song.after == "continue" else "STOP"))

    # Your own tracks. They have nothing on them. A MIDI track for one section gets an empty clip there, to play into.
    for name, group, midi, *where in song.more:
        if group and group.lower() != NO_GROUP and not live.knows_group(group):
            say(f"your template has no group called {group}, so I picked a place for {name} myself.")
        if midi and live.midi_track() is None:
            say(f"your template has no MIDI track to copy, so I left out {name}.")
            continue
        track = live.track(name, "", (), group, midi)
        live.wanted.append(track)
        if midi and where and live.midi_pattern is not None:
            i = find_section(where[0], recorded.known, song.title)
            for p, s, t in zip(plays, song.sections, starts):
                if p.turn.i == i and t < handover:
                    live.add_empty(track, f"{song.title} - {name}", t, min(s.beats, handover - t), s.sig)

    shelf.open(song)
    # Spoken cues: one per section, on the bar before it.
    cue_files, missing = {}, []
    if song.cues == "make":
        for s in song.sections:
            if s.name in cue_files or s.name in missing:
                continue
            # With counting there's more than one cue in a scene, and Session View can only join files of one kind.
            got = shelf.placed(s.name, cues_dir) if song.counts else shelf.cue(s.name, cues_dir)
            if got:
                cue_files[s.name] = got
            else:
                missing.append(s.name)
        if missing:
            say("no voice or recording for these cues: " + ", ".join(missing) + ".")
    use_pack_cues = song.cues == "pack"
    if song.cues == "make" and not cue_files and any(kind(n) == "cues" for n, _ in song.stems):
        use_pack_cues = True
        say("using the guide track that came with the stems instead.")

    # Stems, following the tempo they were recorded at.
    scale = song.original_bpm / song.bpm
    stretched = abs(scale - 1) > 1e-9
    lead_sec, lead_beats = lead_in(recorded, scale)
    markers = tempo_markers(recorded.tempos, sum(s.beats for s in recorded.sections), scale,
                            lead_sec, lead_beats)
    if lead_beats > 0 and lead_sec > 0:
        markers.insert(0, (0.0, 0.0))
    total = markers[-1][1]
    clip_start = max(0.0, lead_beats - (start - begin))
    lengths, taken, added, leader, click_track, unclicked = [], [], len(live.added), None, None, []
    rings = []                                       # [(beat, track, pitch, audio, second, how loud)] where a stem was cut
    # Exact names choose first, so 'Drums 1' can't take the track 'Drums' needs.
    exact = [words(live.name(t)) for t in live.originals + live.added]
    called = lambda stem: song.routes.get(stem, (stem, ""))
    lost = sorted({group for stem, _ in song.stems for group in [called(stem)[1]]
                   if group and group.lower() != NO_GROUP and not live.knows_group(group)})
    if lost:
        say("your template has no group called " + ", ".join(lost) + ", so I picked the group myself.")
    for stem, path in sorted(song.stems, key=lambda x: (words(called(x[0])[0]) not in exact, len(words(called(x[0])[0])))):
        role, (label, group) = kind(stem), called(stem)
        if (role == "click" and song.click != "pack") or (role == "cues" and not use_pack_cues):
            continue
        audio, rel = shelf.add(path, path.name, f"{stem}{path.suffix}")
        reach = content_beat(markers, audio.seconds)
        if role == "stem":
            lengths.append(reach)
        # In a crossover the last song still has the stem tracks during this count-in.
        opening = lead_beats if joined and role == "stem" else clip_start
        mine, bare = (stem_pieces(recorded, plays, stem, path, pieces), []) if role == "stem" else pieces_of(recorded, plays, role)
        if role == "stem" and overlap and mine and swaps_any(plays):
            hand_over(mine)
        ringing = max([lead_beats + p.source + p.beats for p in mine], default=0.0)      # past the last section
        mine, rung = ring_out(mine, audio) if role == "stem" else (mine, [])
        spans = cuts(mine, role, lead_beats, opening, min(reach, max(total, ringing)), start, begin)
        if role != "stem":
            spans = [(at, a, min(b, a + handover - at), *x) for at, a, b, *x in spans if at < handover]
        if not spans:
            if reach > clip_start and recorded.order:
                continue         # it only plays in sections you left out
            say(f"'{path.name}' is too short to use, so I left it out.")
            continue
        pitch = 0 if fixed_pitch(stem, label, group) else song.transpose
        # A leader plays at its recorded speed, so it can't lead a song at another bpm.
        leads = role == "click" and leader is None and not stretched \
            and reach >= lead_beats + recorded.tempos[-1][0]
        name, flag = {"click": ("Click", "+CLICK"), "cues": ("Cues", "+GUIDE")}.get(role, (label, ""))
        track = live.track(name, flag, taken, group)
        taken.append(track)
        rings += [(start + p.at + p.beats, track, pitch, audio, seconds_at(markers, lead_beats + p.source + p.beats), p.gain) for p in rung]
        clips = [(audio, rel, at, a, b, markers) for at, a, b, *_ in spans]
        for clip, (*_, fades, gain) in zip(clips, spans):
            live.add_clip(track, f"{song.title} - {label}", *clip, pitch, leads and live.tempo is None,
                          fades, name, stem, gain=gain)
        if leads:
            leader = clips
        if role == "click":
            click_track = track
            unclicked += [(track, *x) for x in bare]
    lent = 0
    for guest, theirs in lent_plays(recorded, plays):
        got = add_guest(live, song, guest, theirs, shelf, start, overlap if theirs[-1].at == plays[-1].at else 0.0, say, rings)
        taken += [t for t in got if not any(t is other for other in taken)]
        lent += len(got)
    shelf.open(song)
    fresh = [live.name(t) for t in live.added[added:] if not (live.folders and any(t is x for x in live.folders.copies))]
    if fresh:
        say("no matching track in your template, so I added: " + ", ".join(fresh) + ".")
    loose = [live.name(t) for t in live.added[added:] if live.parent(t) == "-1" and kind(live.name(t)) == "stem"
             and not any(label == live.name(t) and group.lower() == NO_GROUP for label, group in song.routes.values())]
    if loose and live.groups() and not live.only_loops():
        say("I couldn't tell which group these belong in: " + ", ".join(loose) + ". Pick one in the app: click the track, then Group.")
    if lengths:
        bar = bar_beats(song.sections[-1].sig)
        extra = (max(lengths) - total) / bar
        if abs(extra) >= 1:
            say(f"the stems run about {abs(extra):.0f} bar(s) "
                f"{'longer' if extra > 0 else 'shorter'} than your sections. "
                "Check the bpm, bar counts and stem lead-in.")
    elif not lent:
        say("it has no stems, so you get its markers, click and cues.")

    sound = click_called(song.sound) if song.sound else None
    if song.sound and not sound:
        say(f"I have no click sound called {song.sound}, so it gets the one in Settings.")

    def made_click(name, at=0.0, beats=math.inf):
        clicks = tempo_markers([(at - begin, bpm) for at, bpm in tempos], end - begin)
        audio, rel = shelf.make(name, lambda path: write_click(path, song, clicks, sound))
        return [(audio, rel, begin + at, at, min(at + beats, handover - begin), clicks)]

    if sounds["timecode"] and song.starts:
        # It follows the tempo like everything else, so a cue stays on its bar when you jump, loop or change the BPM.
        beats = tempo_markers([(at - begin, bpm) for at, bpm in tempos], end - begin)
        audio, rel = shelf.make(f"Timecode {song.starts.replace(':', '.')} {sounds['timecode']} fps.wav", lambda path:
                                timecode_tools().write_ltc(path, song.starts, sounds["timecode"], beats[-1][0]))
        live.add_clip(live.timecode_track(), f"{song.title} - Timecode {song.starts}", audio, rel, begin, 0.0,
                      handover - begin, beats, label=TIMECODE)

    recorded_click = song.click == "pack" and any(kind(n) == "click" for n, _ in song.stems)
    if song.click == "pack" and not recorded_click:
        say("I found no click among its stems, so it gets the one in Settings.")
    for track, at, beats in unclicked:              # bars nobody recorded, in a tempo or time the recording doesn't have
        if start + at < handover:
            clip = made_click("Click.wav", start - begin + at, beats)[0]
            live.add_clip(track, f"{song.title} - Click", *clip, leader=bool(leader) and live.tempo is None, label="Click")
            leader = leader and leader + [clip]
    if song.click != "none" and not recorded_click:
        leader = made_click("Click.wav")
        live.add_clip(live.track("Click", "+CLICK"), f"{song.title} - Click", *leader[0],
                      leader=live.tempo is None, label="Click")

    if cue_files:
        times = []
        for i, (s, at) in enumerate(zip(song.sections, starts)):
            before = song.sections[i - 1] if i else first
            when = at - bar_beats(before.sig)
            if s.name in cue_files and begin <= when < handover:
                bpm = [b for t, b in tempos if t <= when][-1]
                times.append((when, bpm, cue_files[s.name], s.name))
                if song.counts == "sections" or song.counts and i == 0:
                    bars = [(when, counted_in(before.sig, song.bpm, s.name, shelf.how_long(s.name, cues_dir)))]
                    if i == 0 and when - bar_beats(before.sig) >= begin:
                        bars.append((when - bar_beats(before.sig), counted_in(before.sig, song.bpm)))
                    for bar, numbers in bars:
                        for beat, n in numbers:
                            if str(n) not in cue_files:
                                cue_files[str(n)] = shelf.placed(str(n), cues_dir)
                            if cue_files[str(n)] and bar + beat < handover:
                                times.append((bar + beat, [b for t, b in tempos if t <= bar + beat + 1e-9][-1], cue_files[str(n)], str(n)))
        times.sort(key=lambda t: t[0])
        for (when, bpm, (audio, rel), name), after in zip(times, [t[0] for t in times[1:]] + [limit]):
            beats = min(audio.seconds * bpm / 60, after - when)
            live.add_clip(live.track("Cues", "+GUIDE"), name, audio, rel, when, 0.0, beats,
                          [(0.0, 0.0), (32 * 60 / bpm, 32.0)], label="Cues")
    # The cues you placed yourself come in wherever you put their section, on a track of their own.
    if song.misplaced:
        say("these cues of yours have no place in the song any more: " + "; ".join(song.misplaced) + ".")
    mine = sorted((start + p.at + beat + later, name) for p in plays for j, beat, said in song.placed
                  if p.turn.i == j and beat < p.section.beats - 1e-6
                  for later, name in count_run(said, p.section.sig) if start + p.at + beat + later < handover)
    if use_pack_cues and any(kind(n) == "cues" for n, _ in song.stems):      # its guide can't call a section that nobody recorded
        calls = [(at - bar_beats((before or p).section.sig), p.section.name) for before, p, at in zip([None, *plays], plays, starts)
                 if p.parts[0][2] is None]
        mine = sorted(mine + [x for x in calls if begin - 1e-6 <= x[0] < handover])
    spoken = {}
    for name in dict.fromkeys(name for _, name in mine):
        spoken[name] = shelf.placed(name, cues_dir)
    silent = [name for name, got in spoken.items() if got is None]
    if silent:
        say("no voice or recording for these cues of yours: " + ", ".join(silent) + ".")
    mine = [(at, name) for at, name in mine if spoken[name]]
    for (when, name), after in zip(mine, [at for at, _ in mine[1:]] + [limit]):
        audio, rel = spoken[name]
        bpm = [b for t, b in tempos if t <= when + 1e-9][-1]
        beats = min(audio.seconds * bpm / 60, after - when)
        if beats > 0.01:
            live.add_clip(live.cue_track(), name, audio, rel, when, 0.0, beats, [(0.0, 0.0), (32 * 60 / bpm, 32.0)], label=MY_CUES)
    if song.lost_loops:
        say("these loops have no place in the song any more: " + "; ".join(song.lost_loops) + ".")
    if song.loops:
        loop_tools().lay(live, song, recorded.known, plays, starts, shelf, Path(cues_dir).parent, taken, say)
    if rings:
        ring_tools().lay(live, song.title, rings, shelf, tempos, end if overlap else limit)      # like the stems, up to the end of a crossover
    if live.tempo is not None:   # a copy of the click leads, whatever click you hear
        leader = leader or made_click("Tempo.wav")
        for clip in leader:
            live.add_clip(live.tempo, f"{song.title} - Tempo", *clip, leader=True, label="Tempo")
    if flow:
        sig, bpm = song.sections[-1].sig, tempos[-1][1]
        bars = replace(song, count_in=0, sections=[Section("", song.flow, sig)])
        beats = tempo_markers([(0.0, bpm)], flow)
        audio, rel = shelf.make("Loop.wav", lambda path: write_click(path, bars, beats, sound))
        if click_track is None:
            click_track = live.track("Click", "+CLICK")
        lead = leader is not None and live.tempo is None
        live.add_clip(click_track, f"{song.title} - Loop click", audio, rel, end, 0.0, flow, beats, leader=lead, label="Click")
        if live.tempo is not None:
            live.add_clip(live.tempo, f"{song.title} - Loop tempo", audio, rel, end, 0.0, flow, beats, leader=True, label="Tempo")
    if leader:
        tempos = tempos[:1]      # the leading clip makes every change after this
    elif len(tempos) > 1:
        say("no click clip can lead the tempo here, so its changes are automation on the Main track.")
    return limit, locators, tempos, [x for x in sigs if x[0] < handover]


def add_guest(live, song, guest, plays, shelf, start, overlap, say, rings):
    """Put in the sections that `song` has from another one, in the key and the tempo of `song`. Returns the tracks they're on."""
    what, tools = ", ".join(dict.fromkeys(p.section.spot for p in plays)) + f" from {guest.title}", loop_tools()
    if not any(kind(stem) == "stem" for stem, _ in guest.stems):
        say(f"{guest.title} has no stems, so {what} is only click and cues.")
        return []
    here, there = tools.song_key(song), tools.song_key(replace(guest, key="", transpose=0))
    shift = tools.nearest(here - there) if None not in (here, there) else 0
    if None in (here, there):
        say(f"I don't know the key of {song.title if here is None else guest.title}, so {what} stays in its own key.")
    pace, bpm = guest.original_bpm, {b for _, b in tempos_of(song, plays_of(song))}
    if max(max(b / pace, pace / b) for b in bpm) > 1.2:
        say(f"{what} was recorded at {pace:g} BPM, a long way from this song's tempo, so listen to how it sounds.")
    long = sum(p.section.beats for p in plays_of(song))

    def hand_over(pieces):
        if overlap and pieces and plays[-1].turn.fade_out is None and near(pieces[-1].at + pieces[-1].beats, plays[-1].at + plays[-1].section.beats):
            pieces[-1].fade_out, pieces[-1].rings = overlap, False
        return pieces

    pieces = hand_over(pieces_of(guest, plays, long=long)[0])
    lead_sec, lead = lead_in(guest, guest.original_bpm / guest.bpm)
    markers = tempo_markers(guest.tempos, sum(s.beats for s in guest.sections), guest.original_bpm / guest.bpm, lead_sec, lead)
    total = markers[-1][1]
    if lead > 0 and lead_sec > 0:
        markers.insert(0, (0.0, 0.0))
    shelf.open(guest)
    taken, exact = [], [words(live.name(t)) for t in live.originals + live.added]
    called = lambda stem: guest.routes.get(stem, (stem, ""))
    for stem, path in sorted(guest.stems, key=lambda x: (words(called(x[0])[0]) not in exact, len(words(called(x[0])[0])))):
        if kind(stem) != "stem":                     # this song's own click and cues go on
            continue
        label, group = called(stem)
        mine = hand_over(stem_pieces(guest, plays, stem, path, pieces, long))
        ringing = max([lead + p.source + p.beats for p in mine], default=0.0)
        audio = audio_info(path)
        mine, rung = ring_out(mine, audio)
        spans = cuts(mine, "stem", lead, lead, min(content_beat(markers, audio.seconds), max(total, ringing)), start, start)
        if not spans:
            continue
        audio, rel = shelf.add(path, path.name, f"{stem}{path.suffix}")
        own = f"{label} from {plays[0].section.song}"        # a track that you gave another name in Ableton
        track = live.homes.get(own)
        if track is None or any(track is t for t in taken):
            track = live.track(label, "", taken, group)
        taken.append(track)
        rings += [(start + p.at + p.beats, track, 0 if fixed_pitch(stem, label, group) else shift, audio, seconds_at(markers, lead + p.source + p.beats), p.gain)
                  for p in rung]
        for at, a, b, fades, gain in spans:
            live.add_clip(track, f"{guest.title} - {label}", audio, rel, at, a, b, markers, 0 if fixed_pitch(stem, label, group) else shift,
                          fades=fades, label=own, stem=stem, gain=gain, lent=plays[0].section.song)
        live.in_order(track)
    return taken


def joins(songs, notes):
    """[(beats the next song's count-in overlaps this one, whether the last song did that to this one)]"""
    out, joined = [], False
    for song, after in zip(songs, songs[1:] + [None]):
        overlap = 0.0
        if song.after == "crossover" and after:
            opening = rearrange(after)[0]
            overlap = opening.count_in * bar_beats(opening.sections[0].sig)
            if not overlap:
                notes.append(f"{song.title}: {after.title} has no count-in, so it starts right after "
                             "instead of crossing over.")
            elif opening.tempos[0][1] != rearrange(song)[0].tempos[-1][1]:
                notes.append(f"{song.title}: the crossover plays at {after.title}'s "
                             f"{opening.tempos[0][1]:g} BPM, so the count-in is right.")
        elif song.after == "crossover":
            notes.append(f"{song.title}: no song comes after it to cross over to, so it ends with STOP.")
        out.append((overlap, joined))
        joined = bool(overlap)
    return out


def give_timecodes(songs, notes):
    """Each song with the time it starts at, if you want timecode."""
    return timecode_tools().give_starts(songs, notes) if sounds["timecode"] else songs


def sig_number(sig):
    """A time signature the way Live stores it."""
    return sig[0] - 1 + 99 * int(math.log2(sig[1]))


def keep_template(template):
    """Keep this version in the Templates folder beside it, once. Returns its mark."""
    if template.parent.name == "Templates":          # it's one of those
        return template.stem[-12:]
    return keep_version(template, template.read_bytes()).stem[-12:]


def keep_version(template, data):
    """Keep `data` as a version of this template. Returns the file."""
    mark, folder = hashlib.sha256(data).hexdigest()[:12], template.parent / "Templates"
    if not any(p.stem.endswith(mark) for p in kept_templates(template)):
        folder.mkdir(exist_ok=True)
        when = datetime.datetime.now().strftime("%Y-%m-%d %H%M%S")
        spare = folder / f".{mark}.part"
        spare.write_bytes(data)
        os.replace(spare, folder / f"{template.stem} [{when}] {mark}.als")
    return next(p for p in kept_templates(template) if p.stem.endswith(mark))


def kept_templates(template):
    """Every version kept so far, oldest first."""
    folder = template.parent / "Templates"
    return sorted(p for p in folder.iterdir() if p.suffix == ".als" and p.name.startswith(f"{template.stem} [")) if folder.is_dir() else []


def template_of(als, template):
    """The version of the template this set was built from, so that changing the template leaves the set alone.

    Sets from before versions were kept belong to the oldest one.
    """
    note, kept, mark = als.parent / "Session Builder" / "template.txt", kept_templates(template), ""
    with contextlib.suppress(OSError, ValueError, AttributeError):       # sets in one project can come from different versions
        mark = json.loads(note.with_name(f"{als.stem}.json").read_text(encoding="utf-8")).get("template") or ""
    if not mark:
        mark = note.read_text(encoding="utf-8").strip() if note.is_file() else ""
    if mark and (template.parent / "Templates").is_dir():     # it may be from the one for songs
        kept = sorted((template.parent / "Templates").glob("*.als"))
    own = [p for p in kept if mark and p.stem.endswith(mark)] if mark else kept[:1]
    return own[0] if own else template


def safe_name(name):
    return re.sub(r'[<>:"/\\|?*]', "_", name).strip(" .") or "Set"


def free_set(project, name):
    """The first name with this one in it that no set in the project has."""
    there = {p.stem.lower() for p in project.glob("*.als")}
    return next(x for n in itertools.count(1) for x in [name if n == 1 else f"{name} {n}"] if x.lower() not in there)


def replace_set(spare, to):
    """Put a finished set in its place. The one that was there goes to the project's Backup folder."""
    if to.exists():
        backup = to.parent / "Backup"
        backup.mkdir(exist_ok=True)
        name = f"{to.stem} [{datetime.datetime.now().strftime('%Y-%m-%d %H%M%S')}]"
        shutil.copy2(to, backup / f"{free_set(backup, name)}.als")
    os.replace(spare, to)


def audio_in(project, songs, base):
    """What the app copied into this project before, for a Shelf, so another set there shares it."""
    got, shelf = {"folders": {}, "sources": {}}, Shelf(project, base)
    records = [p for p in (project / "Session Builder").glob("*.json") if not p.name.startswith(".")]
    for path in sorted(records, key=lambda p: p.stat().st_mtime):
        with contextlib.suppress(OSError, ValueError, AttributeError, TypeError):
            data = json.loads(path.read_text(encoding="utf-8"))
            for what, box in got.items():
                box.update(data.get(what) or {})
    for song in songs:                               # a set from before the app wrote that down
        home = project / "Samples" / "Imported" / (safe_name(song.title) if song.title.strip(" .") else "Song")
        if shelf.key(song.folder) in got["folders"] or home.name in got["folders"].values() or not home.is_dir():
            continue
        got["folders"][shelf.key(song.folder)] = home.name
        look = lambda p: (p.stat().st_size, int(p.stat().st_mtime))
        there = {look(p): p.name for p in sorted(home.iterdir()) if p.is_file()}
        for _, path in song.stems:
            if path.is_file() and look(path) in there:
                got["sources"].setdefault(shelf.key(path), [f"Samples/Imported/{home.name}/{there[look(path)]}", *look(path)])
    return got


def build(songs, name, template, cues_dir, out_dir, log=None, busses="", layout="", into=None, over=None, base=None):
    """(the new set, notes). `log`, a dict, is filled with what went where. `busses` is for a set that has other ones than the template,
    and with the `layout` 'songs' every song has a group of its own.

    It gets a project of its own, unless it goes `into` one you have. There it takes the place of the set `over`, or gets a free name.
    `base` is the folder your songs are in."""
    use_sounds(Path(cues_dir).parent)
    if busses:
        import session_template
        template = session_template.bussed(template, busses)
    live = LiveSet(template)
    if layout == "songs":
        import session_folders
        live.folders = session_folders.Folders(live)
    if log is not None:
        log.update(layout=layout, busses=busses, template=keep_template(template))
    if live.flows and songs[-1].after == "continue":    # there's no next song, only the looping clicks
        songs = songs[:-1] + [replace(songs[-1], after="stop")]
    safe, n = safe_name(name), 2
    label = safe if into is None else over.stem if over else free_set(into, safe)
    while into is None and (out_dir / f"{label} Project").exists():      # never overwrite a set you may have edited
        label, n = f"{safe} {n}", n + 1
    out_dir.mkdir(parents=True, exist_ok=True)
    base = base or songs[0].folder.parent
    notes = list(filter(None, [missing_pack()]))
    if live.sections is not None and live.midi_pattern is None:
        notes.append("your Sections track is empty, because the template has no MIDI clip for me to copy. "
                     "Add one to any MIDI track and re-save it.")
    if live.tempo is not None and live.tempo_is_heard():
        notes.append("your Tempo track holds a copy of the click, so set its output to Sends Only "
                     "or you'll hear the click twice.")
    # Build aside and move into place, so a failed build leaves nothing behind.
    with contextlib.ExitStack() as undo:
        if into is None:
            project = Path(undo.enter_context(tempfile.TemporaryDirectory(dir=out_dir, prefix=".building-"))) / f"{label} Project"
            (project / "Ableton Project Info").mkdir(parents=True)
            (project / "Session Builder").mkdir()
            (project / "Session Builder" / "template.txt").write_text(keep_template(template) + "\n", encoding="utf-8")
            shelf = Shelf(project, base)
        else:                                        # with the audio that's there, and without what a failed build adds
            project, shelf = into, Shelf(into, base, audio_in(into, songs, base))
            undo.callback(lambda: [path.unlink() for path in shelf.made if path.exists()])
        at, locators, tempos, sigs = 0.0, [], [], []
        songs = give_timecodes(songs, notes)
        for song, (overlap, joined) in zip(songs, joins(songs, notes)):
            seen, begin = (len(live.clips), len(live.section_clips)), at
            at, a, b, c = add_song(live, song, begin, shelf, cues_dir, notes, overlap, joined)
            if log is not None:
                log.setdefault("songs", []).append(
                    {"begin": begin, "next": at, "overlap": overlap, "joined": joined, "starts": song.starts, "locators": a,
                     "clips": live.clips[seen[0]:], "section clips": live.section_clips[seen[1]:]})
            locators += a
            tempos += b
            sigs += c
        sigs = [(t, sig_number(s)) for t, s in sigs]
        if live.folders:
            notes += live.folders.clear()
        if live.flows:
            a, b, c = live.add_flows(math.ceil(max(at, locators[-1][0] + 4) / 4) * 4.0)
            locators += a
            tempos += b
            sigs += c
        if sounds["timecode"]:
            aimed, told = live.aim_timecode()
            notes += filter(None, [told])
            if log is not None:
                log["timecode output"] = aimed
        live.set_locators(locators)
        dedupe = lambda pts: [p for i, p in enumerate(pts) if i == 0 or p[1] != pts[i - 1][1]]
        live.set_automation("Tempo", "FloatEvent", dedupe(tempos))
        live.set_automation("TimeSignature", "EnumEvent", dedupe(sigs))
        if log is not None:
            log.update(folders=shelf.folders, sources=shelf.sources)
        final = into or out_dir / project.name
        for path in live.root.iter("Path"):
            here = project.resolve().as_posix()
            if path.get("Value", "").startswith(here):
                path.set("Value", final.resolve().as_posix() + path.get("Value")[len(here):])
        if into is None:
            live.save(project / f"{label}.als")
            project.rename(final)
        else:
            spare = into / f".{label}.part.als"
            undo.callback(lambda: spare.exists() and spare.unlink())
            live.save(spare)
            replace_set(spare, into / f"{label}.als")
            shelf.made = []                          # it's in use now
    return final / f"{label}.als", notes


def read_pack(path):
    """The arrangement in a multitrack pack's own Live set, as song.txt text."""
    try:
        root = ET.fromstring(gzip.decompress(path.read_bytes()))
    except (OSError, EOFError, ET.ParseError):
        return None
    marks = sorted((float(x.find("Time").get("Value")), x.find("Name").get("Value").strip())
                   for x in root.iter("Locator"))
    main = root.find("LiveSet/MasterTrack")
    main = root.find("LiveSet/MainTrack") if main is None else main
    if len(marks) < 3 or main is None:
        return None

    def points(param, tag):
        for el in main.iter(param):
            events = list(el.iter(tag))                                   # Live 8
            target = el.find("AutomationTarget")
            for env in main.iter("AutomationEnvelope"):                   # Live 9 and later
                ref = env.find("EnvelopeTarget/PointeeId")
                if target is not None and ref is not None and ref.get("Value") == target.get("Id"):
                    events = list(env.iter(tag))
            if events:
                return [(max(0.0, float(e.get("Time"))), float(e.get("Value"))) for e in events]
        return []

    tempo, sigs = points("Tempo", "FloatEvent"), points("TimeSignature", "EnumEvent")
    if not tempo:
        return None
    sigs = [(t, (int(v) % 99 + 1, 2 ** (int(v) // 99))) for t, v in sigs] or [(0.0, (4, 4))]

    lead = 0.0
    if re.search(r"count|click", marks[0][1], re.I):
        lead = marks[1][0]
        marks = marks[1:]
    else:
        lead = marks[0][0]
    end = marks[-1][0]
    names = [m for m in marks[:-1]]
    if marks[-1][1] and not re.fullmatch(r"end|stop|song end", marks[-1][1], re.I):
        return None                                  # no marker says where the song ends
    # Steps stay as they are. A ramp becomes one step per beat, timed to match.
    steps = {}
    for (t0, v0), (t1, v1) in zip(tempo, tempo[1:] + [(math.inf, tempo[-1][1])]):
        if t1 <= t0:
            continue
        if v0 == v1:
            steps[t0] = v0
            continue
        at = t0
        while at < t1 - 1e-9:
            to = min(t1, at + 1)
            a, b = (v0 + (v1 - v0) * (x - t0) / (t1 - t0) for x in (at, to))
            steps[at] = (b - a) / math.log(b / a)
            at = to
    return section_text(names, sigs, steps, lead, end)


def pack_text(names, sigs, steps, end):
    """The same for scenes: [(beat, name)], with any count-off in front."""
    lead = names[1][0] if len(names) > 1 and re.search(r"count|click", names[0][1], re.I) else 0.0
    return section_text([n for n in names if n[0] >= lead], sigs, steps, lead, end)


def section_text(names, sigs, steps, lead, end):
    sig_at = lambda t: [s for at, s in sigs if at <= t][-1]
    cuts = sorted({t for t, _ in names} | {t for t, _ in sigs if lead < t < end}) + [end]
    first_sig = now = sig_at(lead)
    sections, lines = [], []
    for start, stop in zip(cuts, cuts[1:]):
        name = [n for t, n in names if t <= start][-1] or "Section"
        sig, beats = sig_at(start), stop - start
        whole = int(beats / bar_beats(sig) + 1e-6)
        left = beats - whole * bar_beats(sig)
        if abs(left - round(left)) > 1e-6:
            return None                              # a marker sits between beats
        for bars, s in ((whole, sig), (1, (round(left), 4))):
            if bars and s[0]:
                sections.append(Section(name, bars, s))
                lines.append(f"{name} {bars}" + (f" {s[0]}/{s[1]}" if s != now else ""))
                now = s

    bpm = [v for t, v in sorted(steps.items()) if t <= lead][-1]
    starts, changes, last = bar_starts(sections), [], bpm
    for t, v in sorted(steps.items()):
        if lead < t < end and v != last:
            n = max(i for i, (at, _) in enumerate(starts) if at <= t - lead + 1e-9)
            beat = (t - lead - starts[n][0]) * starts[n][1][1] / 4 + 1
            changes.append(f"bar {n + 1}" + (f" beat {beat:.6g}" if beat > 1 + 1e-6 else "") + f" @{v:.8g}")
            last = v
    bars = lead / bar_beats(first_sig)
    return {"bpm": f"{bpm:.8g}", "time": f"{first_sig[0]}/{first_sig[1]}", "sections": lines, "changes": changes,
            "lead": f"{bars:g} bars" if bars == int(bars) else f"{seconds_before(steps, lead):.6f} s",
            "count": math.ceil(bars)}


def seconds_before(steps, beat):
    times = sorted(t for t in steps if t < beat)
    return sum((b - a) * 60 / steps[a] for a, b in zip(times, times[1:] + [beat]))


def song_title(name):
    """'Way Maker' from a pack's folder name: 'Way Maker-Better Word-E-68.00bpm'."""
    m = re.fullmatch(r"(.+)(?<! )-(?! )[^-]*-[A-G][#b]?m?-[\d.]+\s*bpm", name, re.I)
    return m[1].strip() if m else name


def new_song(folder, view=None):
    """Draft song.txt. `view` says which of the pack's views the audio comes from."""
    path = folder / "song.txt"
    if path.exists():
        raise BuildError(f"'{path}' already exists, so I left it alone. "
                         "To start it again, delete or rename it first.")
    folder.mkdir(parents=True, exist_ok=True)
    stems, scenes = find_stems(folder), None
    pieces = bool(stems) and all("samples/processed/" in p.relative_to(folder).as_posix().lower() for _, p in stems)
    if view == "session" or view is None and pieces:       # only Session View has audio
        scenes = from_session().find(folder)
        if scenes is None and view:
            raise BuildError(f"The Ableton set in '{folder.name}' has no clips in Session View.")
    # Packs put these in file or folder names: 'Song-Artist-E-68.00bpm'.
    text = " ".join(str(p.relative_to(folder)) for _, p in stems)
    text += " " + " ".join(p.name for p in [folder, *folder.iterdir()])
    found = {float(x) for x in re.findall(r"(\d{2,3}(?:\.\d+)?)\s*bpm", text, re.I)}
    keys = set(re.findall(r"-([A-G][#b]?m?)-\d+(?:\.\d+)?\s*bpm", text))
    sets = [p for p in sorted(song_files(folder, "*.als")) if "Backup" not in p.parts]
    pack = scenes.text() if scenes else next(filter(None, map(read_pack, sets)), None)
    if scenes and pack is None:
        raise BuildError(f"I couldn't work out the bars of the scenes in '{folder.name}'.")
    has = {kind(name) for name, _ in (scenes.audio if scenes else stems)}
    bpm = pack["bpm"] if pack else f"{found.pop():g}" if len(found) == 1 else ""
    lines = [f"title: {song_title(folder.name)}"] + (["audio from: session"] if scenes else [])
    if scenes and not pack["changes"] and scenes.bpm and abs(scenes.bpm / float(bpm) - 1) > 0.001:
        lines.append(f"original bpm: {bpm}")            # the set plays the files at another tempo
        bpm = f"{scenes.bpm:.8g}"
    lines += [f"bpm: {bpm}", f"time: {pack['time'] if pack else '4/4'}",
             f"key: {keys.pop() if len(keys) == 1 else ''}", "play in:",
             f"count-in: {max(1, pack['count']) if pack else 1}", "after: stop"]
    if pack:
        lines.append(f"stem lead-in: {pack['lead']}")
        lines += [f"{name}: pack" for name in ("click", "cues") if name in has]
    lines += ["", "Sections:"]
    if pack:
        lines += pack["sections"]
        if pack["changes"]:
            lines += ["", "Tempo changes:"] + pack["changes"]
    else:
        lines += ["# Name and number of bars. Change these to match the song.",
                  "Intro 4", "Verse 1 8", "Chorus 1 8", "Verse 2 8", "Chorus 2 8", "Outro 4"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Created {path}")
    print("Stems found: " + (", ".join(n for n, _ in stems) or "none yet"))
    if pack:
        print(f"Read {len(pack['sections'])} sections and {len(pack['changes'])} tempo changes "
              "from the pack's own Ableton set.")
        print("Set 'play in' if you want another key, then build it.")
    else:
        print("Fill in the bpm, key and sections, then build it.")


def main(argv=None):
    here = Path(__file__).resolve().parent
    p = argparse.ArgumentParser(description="Build Ableton sets for AbleSet.")
    p.add_argument("--template", type=Path, default=here / "template.als")
    p.add_argument("--songs", type=Path, default=here / "Songs")
    p.add_argument("--cues", type=Path, default=here / "Cues")
    p.add_argument("--out", type=Path, default=here / "Builds")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("new", help="draft a song.txt for a folder of stems")
    new = sub.choices["new"]
    new.add_argument("path", type=Path)
    new.add_argument("--from", dest="view", choices=("arrangement", "session"),
                     help="which view of the pack's Ableton set the audio comes from")
    made = sub.add_parser("build", help="build a song folder or a setlist file")
    made.add_argument("path", type=Path)
    made.add_argument("--layout", choices=("shared", "songs"), default="shared", help="songs share their tracks, or each has its own group")
    made.add_argument("--busses", choices=("template", "group", "returns", "audio"), default="template", help="where groups play into, for this set")
    sub.add_parser("check", help="check your template")
    args = p.parse_args(argv)
    try:
        if args.command == "new":
            new_song(args.path, args.view)
        elif args.command == "check":
            live = LiveSet(args.template)
            names = ", ".join(live.name(t) for t in live.originals) or "none"
            print(f"The template looks good. Saved by {live.version}.\nTracks stems can match: {names}")
        else:
            if args.path.is_dir():
                songs, name = [read_song(args.path, songs=args.songs)], args.path.resolve().name
            elif args.path.is_file():
                songs, name = read_setlist(args.path, args.songs), args.path.stem
            else:
                raise BuildError(f"There's nothing at '{args.path}'.")
            als, notes = build(songs, name, args.template, args.cues, args.out, layout=args.layout.replace("shared", ""), busses=args.busses.replace("template", ""))
            for note in notes:
                print(f"Note: {note}")
            print(f"Built {als}")
    except BuildError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    import session_builder                  # the same copy its helpers use
    sys.exit(session_builder.main())
