"""Add tools to the template: a track of spoken cues, and a click that loops at any tempo. Used by session_app.py.

LIVE CUES has one Session View clip for each cue, in scenes that play nothing else.
The 4/4 FLOWS and 6/8 FLOWS folders have a click for each tempo in Arrangement View,
with markers that make AbleSet loop it. session_builder.py puts those after the last song.
Session View has a scene for each of those tempos too. And there are groups for the loops,
percussion, textures and drones you play live, with a row for every key.
"""
import array
import copy
import datetime
import gzip
import io
import itertools
import json
import os
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import session_builder as sb
import session_busses
import session_folders
from session_loops import MORE, lane_in, on_lane
from session_sync import envelope, points_of, value, value_at

CUES = "LIVE CUES"
LEAD, BARS, GAP = 1, 4, 1        # bars to count in, to loop, and before the next tempo
USUAL = [(bpm, sig) for sig in ((4, 4), (6, 8)) for bpm in range(60, 101, 4)]
SAY, NUMBERS = sb.SAY, sb.NUMBERS
FLOW_COLORS = {(4, 4): 9}            # the others get 25, like Live's own colors in a row
# The groups for what you play live, and the tracks in them to start with. They're in small letters, so that no song's stems go there.
LANES = [("drones", 42, ("drone 1", "drone 2")), ("textures", 44, ("texture 1", "texture 2")), ("loops", 33, ("loop 1", "loop 2", "loop 3")),
         ("perc", 49, ("perc 1", "perc 2")),
         # these are for a set you play from loops, so they only come if you ask
         ("arps", 0, ("arp 1", "arp 2", "arp 3")), ("strings", 6, ("strings 1", "strings 2", "strings 3")), ("vox", 12, ("vox 1", "vox 2")),
         ("fx", 13, ("fx 1", "fx 2"))]
ALL_LANES = [row[0] for row in LANES]
FEW_LANES = [lane for lane in ALL_LANES if lane not in MORE]
PADS = "DRONES/LOOPS"
KEYS = ("C", "C#/Db", "D", "D#/Eb", "E", "F", "F#/Gb", "G", "G#/Ab", "A", "A#/Bb", "B")
METERS = [(4, 4), (3, 4), (2, 4), (5, 4), (6, 4), (6, 8), (9, 8), (12, 8), (5, 8), (7, 8)]


def counts(sig):
    """[(name, [(beat, number)])]: the bar of counting you'd want in this time signature, and its pickups.

    6/8, 9/8 and 12/8 count their big beats. 6/8 is slow enough to count all six as well.
    """
    top, bottom = sig
    step, out = 4 / bottom, []

    def add(numbers, size, note=""):
        said = " ".join(map(str, numbers))
        out.append((f"{said} ({top}/{bottom}{note})", [((n - 1) * size, n) for n in numbers]))
    if bottom >= 8 and top % 3 == 0 and top > 3:
        big = top // 3
        for first in range(1, max(2, big)):
            add(range(first, big + 1), 3 * step, " big beats" if top == 6 else "")
        if top == 6:
            add(range(1, 7), step)
            add(range(4, 7), step)
    elif top <= len(NUMBERS):
        firsts = [1] + [n for n in range(2, top) if top - n < (4 if bottom < 8 else 3)]
        for first in firsts:
            add(range(first, top + 1), step)
    return out


# ------------------------------------------------------------ what the builder needs

def lift(live):
    """The looping clicks in a template that was just opened, or None: {locators, tempos, sigs, clips, length}."""
    marks = sorted((float(value(m, "Time", "0")), value(m, "Name")) for m in live.live.iterfind("Locators/Locators/Locator"))
    spans = sb.flow_spans(marks)
    if not spans:
        return None
    first, last = spans[0][0], spans[-1][1]
    inside = lambda t: any(a - 1e-3 <= t < b - 1e-3 for a, b in spans)
    tempo, meter = envelope(live, "Tempo"), envelope(live, "TimeSignature")
    if tempo is None or meter is None:
        return None
    clips = []
    for track in live.tracks.findall("AudioTrack"):
        if live.is_tool(track) or track is live.tempo:
            clips += [(track, el, float(el.get("Time")) - first) for el in live.events(track) if inside(float(el.get("Time")))]
    return {"locators": [(t - first, n) for t, n in marks
                         if inside(t) or any(abs(t - b) < 1e-3 for _, b in spans)], "clips": clips,
            "tempos": [(a - first, value_at(points_of(tempo), a, True)) for a, _ in spans],
            "sigs": [(a - first, int(value_at(points_of(meter), a, True, True))) for a, _ in spans],
            "length": last - first}


# ------------------------------------------------------------ changing the template

class Template:
    def __init__(self, path, root=None):
        """`root` is a set that isn't a template yet."""
        self.pattern = sb.LiveSet(path) if root is None else None      # checks it, and knows what a clip looks like
        self.path = path
        self.root = ET.fromstring(gzip.decompress(path.read_bytes())) if root is None else root
        self.live = self.root.find("LiveSet")
        self.tracks = self.live.find("Tracks")
        self.main = self.live.find("MainTrack")
        if self.main is None:
            self.main = self.live.find("MasterTrack")
        self.starter = STARTER / "template.als"
        self.next_id = self.pattern.next_id if root is None else self.first_free_id()
        self.notes = []

    name = staticmethod(sb.LiveSet.name)
    events = staticmethod(sb.LiveSet.events)
    parent = staticmethod(sb.LiveSet.parent)
    copied = sb.LiveSet.copied
    taken_over = sb.LiveSet.taken_over
    new_id = sb.LiveSet.new_id
    first_free_id = sb.LiveSet.first_free_id
    is_tool = sb.LiveSet.is_tool
    find_sections = sb.LiveSet.find_sections
    groups, folders = sb.LiveSet.groups, None
    set_automation = sb.LiveSet.set_automation

    def lent(self):
        """The starter template, if this set was saved by the same Live, so that they can share clips. Or None."""
        same = lambda r: (r.get("MajorVersion"), r.get("MinorVersion"))
        root = opened(self.starter) if Path(self.starter).is_file() else None
        return root if root is not None and same(root) == same(self.root) else None

    def audio(self, kind):
        """The template's own click or guide track. One that's always muted on a jump comes last."""
        found = [t for t in self.tracks.findall("AudioTrack") if sb.kind(self.name(t)) == kind and self.name(t) != CUES]
        return min(found, key=lambda t: "+" in self.name(t), default=None)

    def top(self, track):
        """The last track of the outermost folder this one is in, or the track itself."""
        every = list(self.tracks)
        parent = lambda t: next((g for g in every if g.tag == "GroupTrack" and g.get("Id") == value(t, "TrackGroupId")), None)
        while parent(track) is not None:
            track = parent(track)
        last = track
        for t in every[every.index(track) + 1:]:
            up = parent(t)
            while up is not None and up is not track:
                up = parent(up)
            if up is None:
                break
            last = t
        return last

    def clone(self, track, name, after):
        """A copy of a track with nothing on it, behind another one."""
        t = copy.deepcopy(track)
        t.set("Id", str(self.new_id()))
        for box in [*t.findall("AutomationEnvelopes/Envelopes"), *t.findall("TakeLanes/TakeLanes"),
                    *t.findall("DeviceChain/DeviceChain/Devices"),
                    *t.findall("DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events"),
                    *t.findall("DeviceChain/MainSequencer/ClipTimeable/ArrangerAutomation/Events"),
                    *t.findall("DeviceChain/MainSequencer/ClipSlotList/ClipSlot/ClipSlot/Value")]:
            for el in list(box):
                box.remove(el)
        for parent in list(t.iter()):                # a knob on your controller keeps its own track
            for el in parent.findall("KeyMidi"):
                parent.remove(el)
        for el in t.iter():
            if sb.is_pointee(el):
                el.set("Id", str(self.new_id()))
        for path, v in (("Name/EffectiveName", name), ("Name/UserName", name), ("TrackGroupId", -1), ("LinkedTrackGroupId", -1),
                        ("DeviceChain/Mixer/Speaker/Manual", True), ("DeviceChain/Mixer/SoloSink", False), ("Freeze", False)):
            sb.val(t, path, v)
        self.tracks.insert(list(self.tracks).index(after) + 1, t)
        return t

    def clip(self, track, name, audio, start, end, markers, at=0.0, leader=False):
        """A clip of a file that stays in the app's own folder."""
        el = self.pattern.element(sb.Clip("", name, "", at, start, end, markers, 0, leader, 0.0, 0.0, track, audio))
        for ref in el.iterfind("SampleRef/FileRef"):
            sb.val(ref, "RelativePathType", 0)
        return el

    # ---- cues

    def add_cues(self, cues_dir, samples, more=(), meters=()):
        """One clip for each cue. Doing it again brings the cues up to date."""
        names = list(SAY)
        more = [p.stem for files in sb.recordings(cues_dir) for p in files] + list(more)
        more = list(more) + list(sb.packs()["voices"].get(sb.sounds["pack"], ("", {}))[1])
        for name in more:
            if not sb.squash(name).isdigit() and sb.squash(name) not in map(sb.squash, names):
                names.append(name)
        samples.mkdir(parents=True, exist_ok=True)

        def sound(name):
            found, packed = sb.recording(name, cues_dir)
            mine, theirs = (None, found) if packed else (found, None)
            path = mine or samples / f"{sb.spoken_as(name, bool(theirs))}{theirs.suffix.lower() if theirs else '.wav'}"
            if theirs:                               # a copy, so the pack can move
                spare = path.with_name(f".{path.stem}.part{path.suffix}")
                shutil.copyfile(theirs, spare)
                os.replace(spare, path)
            elif not mine and not path.exists():
                spare = path.with_name(f".{path.stem}.part.wav")
                if not sb.speak(name, spare):
                    spare.unlink(missing_ok=True)
                    return None
                os.replace(spare, path)
            return sb.audio_info(path)
        with ThreadPoolExecutor(4) as pool:
            sounds = []
            for n, a in zip(names, pool.map(sound, names)):
                sounds += [(n, a)] if a else []
                progress((names.index(n) + 1) / len(names))
        counted = self.count_clips(cues_dir, samples, list(dict.fromkeys(METERS + list(meters)))) if sounds else []
        if not sounds:
            raise sb.BuildError("There's no voice here to speak the cues, and no recordings in the 'Cues' folder.")
        if len(sounds) < len(names):
            self.notes.append("no voice or recording for: " + ", ".join(n for n in names if n not in dict(sounds)) + ".")

        track = next((t for t in self.tracks.findall("AudioTrack") if self.name(t) == CUES), None)
        if track is not None:
            self.drop_scenes(track)
        else:
            like = self.audio("cues")
            if like is None:
                like = next(t for t in self.tracks.findall("AudioTrack") if sb.words(self.name(t)) == ["stem"])
                self.notes.append(f"your template has no guide track to copy, so check where {CUES} is sent.")
            track = self.clone(like, CUES, self.top(like))

        rows = [(f"{CUES}:", 14, None, None)]
        for name, audio, *bar in counted + sounds:
            if bar:                                  # a count follows the tempo
                el = self.clip(track, name, audio, 0.0, bar[0], [(0.0, 0.0), (audio.seconds, bar[0])])
            else:
                el = self.clip(track, name, audio, 0.0, audio.seconds, [(0.0, 0.0), (0.5, 1.0)])
                sb.val(el, "IsWarped", False)        # it sounds the same at every tempo
            rows.append((name, 13, None, el))
        self.add_scenes(rows, [track])
        return len(counted) + len(sounds)

    def add_scenes(self, rows, stops):
        """New rows at the end of Session View. `rows` is [(name, colour, (bpm, time signature) or None, a clip for the first of `stops`)].
        Those tracks stop for the row when it has nothing for them. Everything else plays on."""
        scenes = self.live.find("Scenes")
        count, free = len(scenes), 1 + max(int(s.get("Id")) for s in scenes)
        for k, (name, color, pace, _) in enumerate(rows):
            el = copy.deepcopy(scenes[0])
            el.set("Id", str(free + k))
            for path, v in (("Name", name), ("Annotation", ""), ("Color", color), ("IsTempoEnabled", bool(pace and pace[0])), ("IsTimeSignatureEnabled", bool(pace)),
                            ("FollowAction/FollowActionEnabled", False)):
                sb.val(el, path, v)
            if pace:
                sb.val(el, "TimeSignatureId", sb.sig_number(pace[1]))
                if pace[0]:
                    sb.val(el, "Tempo", pace[0])
            scenes.append(el)
        for owner, slots in self.slot_lists(count):
            blank = copy.deepcopy(slots[0])
            for v in blank.iterfind("ClipSlot/Value"):
                for el in list(v):
                    v.remove(el)
            sb.val(blank, "HasStop", any(owner is t for t in stops))
            for k, (*_, clip) in enumerate(rows):
                slot = copy.deepcopy(blank)
                slot.set("Id", str(count + k))
                if clip is not None and owner is stops[0] and slot.find("ClipSlot/Value") is not None:
                    clip.set("Id", "0")
                    slot.find("ClipSlot/Value").append(clip)
                slots.append(slot)

    def clear_scenes(self):
        """Take out the rows with no name and nothing in them."""
        scenes = self.live.find("Scenes")
        lists = [slots for _, slots in self.slot_lists(len(scenes))]
        spare = [k for k, s in enumerate(scenes) if not value(s, "Name") and not any(slots[k].find("ClipSlot/Value/*") is not None for slots in lists)]
        for k in reversed(spare if len(spare) < len(scenes) else spare[1:]):
            for box in (scenes, *lists):
                box.remove(box[k])
        for slots in lists:
            for k, slot in enumerate(slots):
                slot.set("Id", str(k))

    def count_clips(self, cues_dir, samples, meters):
        """[(name, audio, beats)]: a bar for each count, every number on its beat and silence before a pickup."""
        words = {}

        def word(n):
            mine, packed = sb.recording(str(n), cues_dir)
            with tempfile.TemporaryDirectory() as tmp:
                path = mine or Path(tmp) / f"{n}.wav"
                if not mine and not sb.speak(NUMBERS[n - 1], path):
                    return None
                try:
                    sound = sb.read_sound(path)      # a pack's numbers stay as loud as its other cues
                    return sb.trimmed(sound, .03, max(map(abs, sound), default=0) / 32767 if packed else .8)
                except sb.BuildError:
                    if mine:
                        self.notes.append(f"I couldn't use '{mine.name}', so the counts with {n} are missing.")
                    return None
        wanted = [(name, sig, beats) for sig in meters for name, beats in counts(sig)]
        every = sorted({n for *_, beats in wanted for _, n in beats})
        with ThreadPoolExecutor(4) as pool:
            words = {n: w for n, w in zip(every, pool.map(word, every)) if w}
        out = []
        for name, sig, beats in wanted:
            if not all(n in words for _, n in beats):
                continue
            beat = 60 / (72 if sig[1] >= 8 else 84)  # in the middle of the usual tempos, so Live stretches it little
            bar, size = sb.bar_beats(sig), (beats[1][0] - beats[0][0]) * beat
            sound = array.array("h", bytes(2 * round(bar * beat * sb.RATE)))
            for at, n in beats:
                said, first = words[n], round((at * beat - .03) * sb.RATE)
                said = said[max(0, -first):round(size * sb.RATE)]
                first, soft = max(0, first), round(.02 * sb.RATE)
                said = said[:len(sound) - first]
                for i in range(min(soft, len(said))):
                    said[-1 - i] = said[-1 - i] * i // soft
                sound[first:first + len(said)] = said
            path = samples / f"Count {sb.spoken_as(name.replace('/', '-').replace('(', '').replace(')', ''), bool(sb.pack_cue('1')))}.wav"
            spare = path.with_name(f".{path.stem}.part.wav")
            sb.write_wav(spare, sound)
            os.replace(spare, path)
            out.append((name, sb.audio_info(path), bar))
        return out

    def slot_lists(self, count):
        for owner in [*self.tracks, self.main]:
            for slots in [*owner.iter("ClipSlotList"), *owner.iter("Slots")]:
                if len(slots) == count:
                    yield owner, slots

    def drop_scenes(self, track):
        """Take out the cue scenes from last time, except any that you put something else in."""
        scenes = self.live.find("Scenes")
        lists = list(self.slot_lists(len(scenes)))
        full = lambda slots, k: slots[k].find("ClipSlot/Value/*") is not None
        cues = next(s for owner, s in lists if owner is track)
        header = next((k for k, s in enumerate(scenes) if value(s, "Name") == f"{CUES}:"), None)
        rows = [k for k in range(len(scenes)) if (k == header or full(cues, k))
                and not any(full(s, k) for owner, s in lists if owner is not track)]
        for k in reversed(rows):
            scenes.remove(scenes[k])
            for _, slots in lists:
                slots.remove(slots[k])
        for _, slots in lists:
            for k, slot in enumerate(slots):
                slot.set("Id", str(k))

    # ---- the looping click

    def wanted(self):
        """[(bpm, time signature, your clip or None)], from scenes called '62 BPM' and the like."""
        found = {}
        scenes = list(self.live.find("Scenes"))
        lists = [s for owner, s in self.slot_lists(len(scenes)) if owner.tag == "AudioTrack" and sb.kind(self.name(owner)) == "click"]
        for k, scene in enumerate(scenes):
            m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*bpm\s*", value(scene, "Name"), re.I)
            clip = next((c for c in (s[k].find("ClipSlot/Value/AudioClip") for s in lists) if c is not None), None)
            if m and clip is not None and value(clip, "Loop/LoopOn") == "true" and value(clip, "IsWarped") == "true":
                number = int(float(value(scene, "TimeSignatureId", "201")))
                found.setdefault((float(m[1]), (number % 99 + 1, 2 ** (number // 99))), clip)
        rows = [(bpm, sig, clip) for (bpm, sig), clip in found.items()] or [(float(b), s, None) for b, s in USUAL]
        return sorted(rows, key=lambda r: (r[1] != (4, 4), r[1], r[0]))

    def add_flows(self, samples):
        """The folders, their clips and their markers. Returns how many tempos there are."""
        if any(sb.is_bpm_flow(value(m, "Name")) for m in self.live.iterfind("Locators/Locators/Locator")):
            return 0
        box = self.live.find("Locators/Locators")
        rows = self.wanted()
        size = sum((LEAD + BARS + GAP) * sb.bar_beats(sig) for _, sig, _ in rows)
        ends = [float(value(c, "CurrentEnd", "0")) for path in ("Sample", "ClipTimeable") for t in self.tracks
                for c in t.findall(f"DeviceChain/MainSequencer/{path}/ArrangerAutomation/Events/*")]
        starts = [float(c.get("Time")) for path in ("Sample", "ClipTimeable") for t in self.tracks
                  for c in t.findall(f"DeviceChain/MainSequencer/{path}/ArrangerAutomation/Events/*")]
        marks = [float(value(m, "Time", "0")) for m in box]
        at = 0.0 if min(starts + marks, default=size) >= size else -(-max(ends + marks) // 4) * 4 + 8.0

        homes = {sig: self.folder(sig) for sig in dict.fromkeys(sig for _, sig, _ in reversed(rows))}
        tempo = next((t for t in self.tracks.findall("AudioTrack") if sb.words(self.name(t)) == ["tempo"]), None)
        samples.mkdir(parents=True, exist_ok=True)
        locators, tempos, sigs = [], [], []
        for bpm, sig, mine in rows:
            bar, track = sb.bar_beats(sig), homes[sig]
            beats, label = (LEAD + BARS) * bar, f"{bpm:g} BPM"
            made = None
            if mine is not None:                     # your own click, starting so that the loop begins on its first beat
                el = copy.deepcopy(mine)
                loop = float(value(el, "Loop/LoopEnd")) - float(value(el, "Loop/LoopStart"))
                for path, v in (("CurrentStart", at), ("CurrentEnd", at + beats), ("Loop/StartRelative", -LEAD * bar % loop),
                                ("Name", label), ("IsSongTempoLeader", False), ("FollowAction/FollowActionEnabled", False)):
                    sb.val(el, path, v)
                el.set("Time", f"{at:.10g}")
                el.set("Id", str(len(self.events(track))))
                self.events(track).append(el)
            if mine is None or tempo is not None:
                audio, markers = self.flow_click(samples, bpm, sig)
                made = (audio, 0.0, beats, markers, at)
            if mine is None:
                self.events(track).append(self.clip(track, label, *made, leader=tempo is None))
            if tempo is not None:                    # it leads here like it does for a song
                self.events(tempo).append(self.clip(tempo, f"{label} - Tempo", *made, leader=True))
            locators += [(at, f"{label} {sig[0]}/{sig[1]} [nosong] [0:00] {sb.FLOWS}"), (at + LEAD * bar, f"> {label} {sb.LOOP}"),
                         (at + beats, "STOP")]
            tempos.append((at, bpm))
            sigs.append((at, sb.sig_number(sig)))
            at += beats + GAP * bar
        free = 1 + max((int(m.get("Id")) for m in box), default=-1)
        for k, (t, name) in enumerate(locators):
            loc = ET.SubElement(box, "Locator", Id=str(free + k))
            for tag, v in (("LomId", "0"), ("Time", f"{t:.10g}"), ("Name", name), ("Annotation", ""), ("IsSongStart", "false")):
                ET.SubElement(loc, tag, Value=v)
        for t in [tempo] if tempo is not None else []:
            box = self.events(t)
            for k, el in enumerate(sorted(box, key=lambda c: float(c.get("Time")))):
                box.remove(el)
                box.insert(k, el)
                el.set("Id", str(k))
        self.set_automation("Tempo", "FloatEvent", tempos)
        steps = [p for i, p in enumerate(sigs) if i == 0 or p[1] != sigs[i - 1][1]]
        self.set_automation("TimeSignature", "EnumEvent", steps)
        return len(rows)

    def add_flow_scenes(self, samples):
        """The same tempos in Session View: a scene for each, with a click that goes round. Returns how many it added."""
        track = self.audio("click")
        if track is None or any(clip is not None for *_, clip in self.wanted()):
            return 0
        said = [re.match(r"\s*(\d+(?:\.\d+)?) BPM (\d+)/(\d+)", value(m, "Name")) for m in self.live.iterfind("Locators/Locators/Locator") if sb.is_bpm_flow(value(m, "Name"))]
        rows = [(float(m[1]), (int(m[2]), int(m[3]))) for m in said if m] or [(float(b), s) for b, s in USUAL]
        samples.mkdir(parents=True, exist_ok=True)
        scenes, last = [], None
        for bpm, sig in rows:
            color, bar = FLOW_COLORS.get(sig, 25), sb.bar_beats(sig)
            if sig != last:
                scenes.append((f"{sig[0]}/{sig[1]} FLOWS:", color, (0, sig), None))
                last = sig
            audio, markers = self.flow_click(samples, bpm, sig)
            el = self.clip(track, f"{sig[0]}/{sig[1]} Click", audio, 0.0, BARS * bar, markers)
            for path, v in (("Loop/LoopOn", True), ("Color", color)):
                sb.val(el, path, v)
            for one in el.iterfind("TimeSignature/TimeSignatures/RemoteableTimeSignature"):
                sb.val(one, "Numerator", sig[0])
                sb.val(one, "Denominator", sig[1])
            scenes.append((f"{bpm:g} BPM", color, (bpm, sig), el))
        self.add_scenes(scenes, [track])
        return len(rows)

    @staticmethod
    def flow_click(samples, bpm, sig):
        """(the sound of a click at this tempo, where its beats are)"""
        path = samples / f"{bpm:g} BPM {sig[0]}-{sig[1]}.wav"
        markers = sb.tempo_markers([(0.0, bpm)], (LEAD + BARS) * sb.bar_beats(sig))
        if not path.exists():
            sb.write_click(path, SimpleNamespace(count_in=0, sections=[sb.Section("", LEAD + BARS, sig)]), markers)
        return sb.audio_info(path), markers

    # ---- the groups you play live from

    def add_lanes(self, only=None):
        """A group each for drones, textures, loops and percussion, with a few tracks to drop clips on. Returns the ones it added.
        `only` names the ones you want, which can be others too."""
        groups = self.tracks.findall("GroupTrack")
        there = {lane_in(self.name(g)) for g in groups}
        missing = [row for row in LANES if row[0] in (FEW_LANES if only is None else only) and row[0] not in there]
        inner = next((t for t in self.tracks.findall("AudioTrack") if value(t, "DeviceChain/AudioOutputRouting/Target") == "AudioOut/GroupTrack"
                      and not self.is_tool(t)), None)
        plain = [g for g in groups if not self.is_tool(g)]
        if not missing or not plain or inner is None:
            if missing:
                self.notes.append("your template has no group to copy, so I couldn't add the groups for loops. Make one group in Ableton, then try again.")
            return []
        home = self.pattern.home_group("fx")         # sounds like these go where your effects go
        like = next((g for g in plain if home is not None and g.get("Id") == home.get("Id")), plain[0])
        every = list(self.tracks)
        after, fresh = every[every.index(plain[0]) - 1] if every.index(plain[0]) else None, []
        if after is None or value(after, "TrackGroupId", "-1") != "-1" and not self.is_tool(after):
            after = [t for t in every if t.tag != "ReturnTrack"][-1]
        mine = [g.get("Id") for g in groups if lane_in(self.name(g))]
        beside = [t for t in every if t.get("Id") in mine or self.parent(t) in mine]
        after = beside[-1] if beside else after      # with the ones you have
        for name, color, inside in missing:
            group = after = self.clone(like, name, after)
            for path, v in (("Color", color), ("TrackUnfolded", True), ("DeviceChain/Mixer/Volume/Manual", 1), ("DeviceChain/Mixer/Pan/Manual", 0)):
                sb.val(group, path, v)
            for called in inside:
                after = self.clone(inner, called, after)
                self.quiet(after)
                sb.val(after, "Color", color)
                sb.val(after, "TrackGroupId", group.get("Id"))
                fresh.append(after)
        if not any(value(s, "Name").strip().upper() == PADS for s in self.live.iterfind("Scenes/Scene")):
            self.add_scenes([(PADS, 23, None, None)] + [(f"{k} PAD", 22, None, None) for k in KEYS] + [("ANY KEY", 23, None, None)], fresh)
        return [name for name, *_ in missing]

    def new_group_name(self, name, but=None):
        name = session_busses.good_name(name, "group")
        if lane_in(name) and (but is None or lane_in(self.name(but)) != lane_in(name)):
            raise sb.BuildError(f"A group called {name} is for the loops you play live. You can add those on the Template tab.")
        if any(g is not but and self.name(g).strip().lower() == name.lower() for g in self.tracks.findall("GroupTrack")):
            raise sb.BuildError(f"There's already a group called {name}.")
        return name

    def add_group(self, name, bus=""):
        """A group for stems, with one empty track in it. It plays into the bus you say."""
        name, busses = self.new_group_name(name), session_busses.Busses(self)
        kind, groups = busses.kind(), busses.groups()
        like = ([g for g in groups if not lane_in(self.name(g))] or groups)[-1:]
        inner = next((t for t in self.tracks.findall("AudioTrack") if value(t, "DeviceChain/AudioOutputRouting/Target") == "AudioOut/GroupTrack"
                      and not self.is_tool(t)), None)
        if not like or inner is None:
            raise sb.BuildError("There's no group in your template to copy. Make one in Ableton first.")
        used = {value(g, "Color") for g in groups}
        color = next((c for c in session_folders.COLORS if str(c) not in used), session_folders.COLORS[len(groups) % len(session_folders.COLORS)])
        group = self.clone(like[0], name, self.top(like[0]))
        for path, v in (("Color", color), ("TrackUnfolded", True), ("DeviceChain/Mixer/Volume/Manual", 1), ("DeviceChain/Mixer/Pan/Manual", 0), ("DeviceChain/Mixer/Speaker/Manual", True)):
            sb.val(group, path, v)
        track = self.clone(inner, name, group)
        self.quiet(track)
        for path, v in (("Color", color), ("TrackGroupId", group.get("Id")), ("DeviceChain/Mixer/Speaker/Manual", True)):
            sb.val(track, path, v)
        if kind in ("returns", "audio"):
            busses.change(kind, {name: bus or session_busses.usual(name)})

    def rename_group(self, group, name):
        name = self.new_group_name(name, group)
        if lane_in(self.name(group)) != lane_in(name):
            raise sb.BuildError(f"{self.name(group)} is where your loops go, and I find it by that name. Keep the word {lane_in(self.name(group))} in it.")
        for path in ("Name/EffectiveName", "Name/UserName"):
            sb.val(group, path, name)

    def remove_group(self, group):
        if not spare_group(self, group):
            raise sb.BuildError(f"There's something of yours in {self.name(group)}, so take it out in Ableton.")
        if sum(not lane_in(self.name(g)) for g in session_busses.Busses(self).groups()) < 2:
            raise sb.BuildError("Your template needs a group for stems, so this one has to stay.")
        for t in [t for t in self.tracks if t is group or self.parent(t) == group.get("Id")]:
            self.tracks.remove(t)

    def drop_groups(self, keep):
        """Take out the groups for instruments that aren't in `keep`, with the tracks in them."""
        for g in self.groups():
            if not lane_in(self.name(g)) and self.name(g) not in keep:
                for t in [t for t in self.tracks if t is g or self.parent(t) == g.get("Id")]:
                    self.tracks.remove(t)

    def quiet(self, track):
        """As Live makes a new one: 0 dB, in the middle, sent nowhere."""
        for path, v in (("DeviceChain/Mixer/Volume/Manual", 1), ("DeviceChain/Mixer/Pan/Manual", 0), ("DeviceChain/MainSequencer/MonitoringEnum", 1),
                        ("DeviceChain/MainSequencer/Recorder/IsArmed", False), ("TrackDelay/Value", 0)):
            sb.val(track, path, v)
        for send in track.iter("Send"):
            sb.val(send, "Manual", sb.SEND_OFF)

    def folder(self, sig):
        """A group with a click track in it, sent where your click goes. Returns the track."""
        name = f"{sig[0]}/{sig[1]} FLOWS"
        like = self.audio("click")
        if like is None:
            like = next(t for t in self.tracks.findall("AudioTrack") if sb.words(self.name(t)) == ["stem"])
            self.notes.append(f"your template has no click track to copy, so check where {name} is sent.")
        cues = next((t for t in self.tracks if self.name(t) == CUES), None)
        guide = self.audio("cues")
        after = next(t for t in (cues, guide, like) if t is not None)
        group = next((t for t in self.tracks.findall("GroupTrack")), None)
        inner = next((t for t in self.tracks.findall("AudioTrack") if value(t, "DeviceChain/AudioOutputRouting/Target") == "AudioOut/GroupTrack"), None)
        if group is None or inner is None:           # no folder to copy, so only the track
            return self.clone(like, name, self.top(after))
        folder = self.clone(group, name, self.top(after))
        for path in ("DeviceChain/AudioOutputRouting", "DeviceChain/Mixer/Sends"):
            home, new = folder.find("DeviceChain" if path.count("/") == 1 else "DeviceChain/Mixer"), copy.deepcopy(like.find(path))
            old = folder.find(path)
            spot = list(home).index(old)
            home.remove(old)
            for el in new.iter():
                if sb.is_pointee(el):
                    el.set("Id", str(self.new_id()))
            for parent in list(new.iter()):
                for el in parent.findall("KeyMidi"):
                    parent.remove(el)
            home.insert(spot, new)
        for path, v in (("DeviceChain/Mixer/Volume/Manual", 1), ("DeviceChain/Mixer/Pan/Manual", 0), ("TrackUnfolded", True),
                        ("Color", value(like, "Color"))):
            sb.val(folder, path, v)
        track = self.clone(like, f"{sig[0]}/{sig[1]} BPMs", folder)
        sb.val(track, "TrackGroupId", folder.get("Id"))
        chain, old = track.find("DeviceChain"), track.find("DeviceChain/AudioOutputRouting")
        spot = list(chain).index(old)
        chain.remove(old)
        chain.insert(spot, copy.deepcopy(inner.find("DeviceChain/AudioOutputRouting")))
        for send in track.iter("Send"):              # the folder does the sending
            sb.val(send, "Manual", sb.SEND_OFF)
        return track

    def packed(self):
        """The file. The same template always gives the same one."""
        sb.val(self.live, "NextPointeeId", self.next_id)
        packed = io.BytesIO()
        with gzip.GzipFile(filename="", mode="wb", fileobj=packed, mtime=0) as out:
            out.write(f'<?xml version="1.0" encoding="UTF-8"?>\n{ET.tostring(self.root, encoding="unicode")}\n'.encode("utf-8"))
        return packed.getvalue()

    def save(self, keep=True):
        """Keep the old template in Backup, then replace it."""
        spare = self.path.with_name(f".{self.path.stem}.part.als")
        try:
            spare.write_bytes(self.packed())
            sb.LiveSet(spare)                        # it still has everything a build needs
            kept = None
            if keep and self.path.exists():
                backup = self.path.parent / "Backup"
                backup.mkdir(exist_ok=True)
                kept = backup / f"{self.path.stem} [{datetime.datetime.now().strftime('%Y-%m-%d %H%M%S')}].als"
                shutil.copy2(self.path, kept)
            os.replace(spare, self.path)
        finally:
            if spare.exists():
                spare.unlink()
        return kept


# ------------------------------------------------------------ somebody's own set, or the one that comes with the app

STARTER = Path(__file__).resolve().parent / "app" / "starter"


SPARE = "Leave this clip here"


def plain_clip(clip, name=SPARE):
    """A clip to copy, without what it was used for: a bar long, at the start, playing nothing by itself."""
    c = copy.deepcopy(clip)
    c.set("Id", "0")
    c.set("Time", "0")
    for path, v in (("CurrentStart", 0), ("CurrentEnd", 4), ("Loop/LoopStart", 0), ("Loop/LoopEnd", 4), ("Loop/StartRelative", 0), ("Loop/LoopOn", False),
                    ("Loop/OutMarker", 4), ("Loop/HiddenLoopStart", 0), ("Loop/HiddenLoopEnd", 4), ("Name", name), ("Annotation", ""),
                    ("Disabled", c.tag == "AudioClip"), ("ScrollerTimePreserver/LeftTime", 0), ("ScrollerTimePreserver/RightTime", 4),
                    ("TimeSelection/AnchorTime", 0), ("TimeSelection/OtherTime", 0), ("GrooveSettings/GrooveId", -1), ("IsWarped", True),
                    ("PitchCoarse", 0), ("PitchFine", 0), ("SampleVolume", 1), ("TakeId", 1), ("ScaleInformation/Root", 0), ("ScaleInformation/Name", 0),
                    ("IsSongTempoLeader", False), ("FollowAction/FollowActionEnabled", False)):
        sb.val(c, path, v)
    for path in ("Envelopes/Envelopes", "SavedWarpMarkersForStretched", "Onsets/UserOnsets", "WarpMarkers", "Notes/KeyTracks", "Notes/PerNoteEventStore/EventLists"):
        for box in c.findall(path):
            for el in list(box):
                box.remove(el)
    for box in c.findall("WarpMarkers"):
        for i, (sec, beat) in enumerate(((0, 0), (2, 4))):
            ET.SubElement(box, "WarpMarker", Id=str(i), SecTime=str(sec), BeatTime=str(beat))
    return c


def opened(path):
    """A set as XML."""
    try:
        root = ET.fromstring(gzip.decompress(Path(path).read_bytes()))
    except (OSError, EOFError, ET.ParseError):
        raise sb.BuildError(f"'{Path(path).name}' isn't a Live set I can read.")
    live = root.find("LiveSet")
    if live is None or live.find("Tracks") is None or (live.find("MainTrack") is None and live.find("MasterTrack") is None):
        raise sb.BuildError(f"'{Path(path).name}' isn't a Live set I can read.")
    return root


class Own(Template):
    """A copy of somebody's set, on its way to being the template. The set itself isn't touched."""

    def __init__(self, source, starter=STARTER / "template.als"):
        super().__init__(source, opened(source))
        self.starter, self.adds = starter, []        # and what I had to add, in words
        self.version = self.root.get("Creator", "an unknown version of Live")
        audio = self.tracks.findall("AudioTrack")
        self.stem = next((t for t in audio if sb.words(self.name(t)) == ["stem"]), None)
        self.clip = next((c for t in ([self.stem] if self.stem is not None else []) + audio for c in t.iter("AudioClip") if c.find("SampleRef/FileRef") is not None), None)
        self.midi = next(self.tracks.iter("MidiClip"), None)
        self.finished = any(self.is_tool(t) for t in self.tracks)      # it's a template of this app already

    def loops(self, track):
        """Whether its clips are pads and loops to play with, not parts of a song."""
        return on_lane(self, track)

    def clips(self):
        """[(where it is, clip)] of everything that songs left in it."""
        out = []
        for t in self.tracks:
            if t is self.stem or self.loops(t) or self.is_tool(t):
                continue
            for box in [*t.iterfind("DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events"), *t.iterfind("DeviceChain/MainSequencer/ClipTimeable/ArrangerAutomation/Events"),
                        *t.iterfind("DeviceChain/MainSequencer/ClipSlotList/ClipSlot/ClipSlot/Value")]:
                out += [(box, c) for c in box if c.tag in ("AudioClip", "MidiClip") and value(c, "Name") != SPARE]
        return out

    def markers(self):
        return list(self.live.iterfind("Locators/Locators/Locator"))

    def empty(self):
        """Take out what songs left: clips, takes, markers, fader moves and scenes. Loops stay."""
        for box, clip in self.clips():
            box.remove(clip)
        for t in self.tracks:
            if t is not self.stem and not self.loops(t):
                for box in [*t.iterfind("TakeLanes/TakeLanes"), *t.iterfind("AutomationEnvelopes/Envelopes")]:
                    for el in list(box):
                        box.remove(el)
        for box in self.live.iterfind("Locators/Locators"):
            for el in list(box):
                box.remove(el)
        scenes = self.live.find("Scenes")
        if scenes is None:
            return
        lists = list(self.slot_lists(len(scenes)))
        used = [any(slots[k].find("ClipSlot/Value/*") is not None for _, slots in lists) for k in range(len(scenes))]
        spare = [k for k, x in enumerate(used) if not x]
        for k in reversed(spare[max(0, 8 - sum(used)):]):      # a few empty rows are nice to have, and Live needs one
            scenes.remove(scenes[k])
            for _, slots in lists:
                slots.remove(slots[k])
        for k, scene in enumerate(scenes):
            if not any(slots[k].find("ClipSlot/Value/*") is not None for _, slots in lists):
                for path, v in (("Name", ""), ("Annotation", ""), ("Color", -1), ("IsTempoEnabled", False), ("IsTimeSignatureEnabled", False), ("FollowAction/FollowActionEnabled", False)):
                    sb.val(scene, path, v)
        for _, slots in lists:
            for k, slot in enumerate(slots):
                slot.set("Id", str(k))

    def output(self, track, target, upper, lower=""):
        for path, v in (("Target", target), ("UpperDisplayString", upper), ("LowerDisplayString", lower)):
            sb.val(track, f"DeviceChain/AudioOutputRouting/{path}", v)

    def simplest(self, tag):
        """The track with the least on it, to copy."""
        devices = lambda t: sum(len(x) for x in t.iterfind("DeviceChain/DeviceChain/Devices"))
        fit = [t for t in self.tracks.findall(tag) if value(t, "Freeze", "false") != "true" and not self.is_tool(t)]
        return min(fit, key=lambda t: (devices(t), sb.kind(self.name(t)) != "stem", value(t, "TrackGroupId", "-1") != "-1"), default=None)

    def last(self):
        return [t for t in self.tracks if t.tag != "ReturnTrack"][-1]

    def needs(self):
        """Add what a build copies, and hasn't got."""
        clip = self.clip
        if clip is None and self.lent() is not None:
            clip = self.borrowed(next(self.lent().iter("AudioClip")))
        if self.stem is None:
            like = self.simplest("AudioTrack")
            if like is None:
                raise sb.BuildError("There's no audio track in that set. Add one in Ableton, save the set, then choose it again.")
            self.stem = self.clone(like, "STEM", self.last())
            self.quiet(self.stem)
            self.output(self.stem, "AudioOut/Main", "Master")
            self.adds.append("a STEM track, which I copy whenever a song needs a new track")
        if clip is None:
            raise sb.BuildError("There's no audio clip in that set, and I need one to copy. Drag any audio file onto a track in Ableton, save the set, then choose it again.")
        if self.events(self.stem).find("AudioClip") is None:
            self.events(self.stem).append(plain_clip(clip))
        if not any(sb.words(self.name(t)) == ["tempo"] for t in self.tracks.findall("AudioTrack")):
            t = self.clone(self.stem, "TEMPO", self.last())
            self.quiet(t)
            self.output(t, "AudioOut/None", "Sends Only")
            self.adds.append("a TEMPO track, which leads the tempo and makes no sound")
        self.section_track()
        for kind, flag, why in (("click", "+CLICK", "the click"), ("cues", "+GUIDE", "the guide")):
            t = self.audio(kind)
            if t is not None and not any(flag in self.name(x) for x in self.tracks):
                was = self.name(t)
                for path in ("Name/UserName", "Name/EffectiveName"):
                    sb.val(t, path, f"{was} {flag}")
                self.adds.append(f"{flag} on the end of “{was}”, so AbleSet knows it’s {why}")

    def section_track(self):
        track, lent = self.find_sections(), self.lent()
        clip = self.midi if self.midi is not None else next(lent.iter("MidiClip")) if lent is not None else None
        if clip is None:
            return                                   # the Template page says what to do about it
        if track is None:
            like = self.simplest("MidiTrack")
            if like is not None:
                track = self.clone(like, "SECTIONS", self.last())
            elif lent is not None:                   # a set with only audio tracks
                track = self.taken_over(next(t for t in lent.find("LiveSet/Tracks") if self.name(t) == "SECTIONS"), sb.LiveSet)
                self.tracks.insert(list(self.tracks).index(self.last()) + 1, track)
            else:
                return
            self.quiet(track)
            for path, v in (("Target", "MidiOut/None"), ("UpperDisplayString", "None"), ("LowerDisplayString", "")):
                sb.val(track, f"DeviceChain/MidiOutputRouting/{path}", v)
            self.adds.append("a SECTIONS track, with a clip for each section")
        box = track.find("DeviceChain/MainSequencer/ClipTimeable/ArrangerAutomation/Events")
        if box is not None and box.find("MidiClip") is None:
            box.append(plain_clip(clip))

    def borrowed(self, clip):
        """The starter's silent clip. Its sound comes along when it's saved."""
        c = copy.deepcopy(clip)
        sb.val(c, "SampleRef/FileRef/Path", "")
        return c

    def own_paths(self, base, same=False):
        """Its samples are found by their full path, since the copy is somewhere else, unless it's the `same` one."""
        home = next((p for p in self.path.resolve().parents if (p / "Ableton Project Info").is_dir()), self.path.resolve().parent)
        for ref in self.root.iter("FileRef"):
            kind, near, full = value(ref, "RelativePathType"), value(ref, "RelativePath", ""), value(ref, "Path", "")
            if near == "Samples/Stem.wav" and not full:
                here = base / "Samples" / "Stem.wav"
                here.parent.mkdir(parents=True, exist_ok=True)
                if not here.exists():
                    shutil.copyfile(Path(self.starter).parent / "Samples" / "Stem.wav", here)
                sb.val(ref, "Path", here.resolve().as_posix())
                continue
            if same or kind not in ("1", "3"):
                continue
            moved = home / near if kind == "3" and near else None
            if moved is not None and moved.exists():
                sb.val(ref, "Path", moved.resolve().as_posix())
            elif not re.match(r"/|[A-Za-z]:", full):
                continue
            sb.val(ref, "RelativePathType", 0)
            sb.val(ref, "RelativePath", "")


def look_over(path):
    """What's in somebody's set, and what I'd add to a copy of it to build from: {name, version, tracks, groups, clips, markers, adds, finished}."""
    job = Own(Path(path))
    found = {"name": Path(path).stem, "version": job.version, "tracks": sum(t.tag in ("AudioTrack", "MidiTrack") for t in job.tracks),
             "groups": sum(t.tag == "GroupTrack" and not job.is_tool(t) for t in job.tracks), "clips": 0 if job.finished else len(job.clips()),
             "markers": 0 if job.finished else len(job.markers()), "finished": job.finished}
    job.needs()
    return {**found, "adds": job.adds}


def bring(base, source=None, empty=False):
    """Make a copy of this set the template, or of the one that comes with the app. Returns where the one before went, or ''."""
    base, own = Path(base), Path(source) if source else STARTER / "template.als"
    to = base / "template.als"
    same = to.exists() and own.exists() and os.path.samefile(own, to)
    job = Own(own)
    if empty and not job.finished:
        job.empty()
    job.needs()
    base.mkdir(parents=True, exist_ok=True)
    job.own_paths(base, same)
    job.path = to
    kept = job.save()
    return str(kept.relative_to(base)) if kept else ""


def progress(part):
    """How far it is with the cues, 0 to 1. They're what takes time. The Mac app puts its own here, to show it."""


def set_up(base, voice=""):
    """A folder to work from, for somebody who's new: places for songs and setlists, and the template that comes with the app,
    with its cues and looping clicks. `voice` says the cues, or the computer's usual one. What's there already stays."""
    base = Path(base)
    for name in ("Songs", "Setlists"):
        (base / name).mkdir(parents=True, exist_ok=True)
    if (base / "template.als").exists():
        return
    sb.use_sounds(base)
    if voice and not sb.sounds["voice"] and not sb.sounds["pack"]:
        (base / "Sounds").mkdir(exist_ok=True)
        (base / "Sounds" / "sounds.json").write_text(json.dumps({**{k: sb.sounds[k] for k in sb.PLAIN}, "voice": voice}), encoding="utf-8")
    start(base)


def choices(want=None):
    """What goes in a new template: {clicks, cues, lanes: [...], groups: [...], busses}. Unless `want` says so, that's all but the
    groups for a set you play from loops."""
    want = want if isinstance(want, dict) else {}
    every = starter_groups()
    some = lambda key, all_of, usual=None: [x for x in all_of if x in want[key]] if isinstance(want.get(key), list) else usual or all_of
    kind = want.get("busses")
    return {"clicks": want.get("clicks") is not False, "cues": want.get("cues") is not False, "lanes": some("lanes", ALL_LANES, FEW_LANES),
            "groups": some("groups", every), "busses": kind if kind in session_busses.KINDS else "group"}


def starter_groups():
    """The groups for instruments in the template that comes with the app."""
    return [value(g, "Name/EffectiveName") for g in opened(STARTER / "template.als").iterfind("LiveSet/Tracks/GroupTrack")]


def start(base, want=None, name=""):
    """The template that comes with the app, with what you `want` in it: cues and counts, BPM clicks in both views, groups for what you play
    live and for your instruments, and busses. The cues are in the voice you picked, or a guide pack's if there's one in the folder and you
    didn't. The template you had goes on your list. Returns what `prepare` does."""
    base, want = Path(base), choices(want)
    def finish(job):
        job.drop_groups(want["groups"])
        if want["busses"] != "group" and session_busses.Busses(job).groups():
            session_busses.Busses(job).change(want["busses"])
    put_away(base)
    called(base, "")                                 # until it's done, this one has no name yet
    kept = bring(base)
    guide = pick_guide(base) if want["cues"] else ""
    how = {"flows": want["clicks"], "keep": False, "lanes": want["lanes"], "fresh": True, "then": finish}
    try:
        got = prepare(base, cues=want["cues"], **how)
    except sb.BuildError as e:                       # this computer has no voice. The Template page offers the cues again
        print(e)
        got = prepare(base, cues=False, **how)
        got["notes"].append(str(e))
    return {**got, "backup": kept, "guide": guide, "name": called(base, free(base, name or "Starter"), want)}


def bussed(path, kind):
    """This template with its groups on other busses, for one set. It's kept with the versions sets were built from."""
    job = Template(path)
    if session_busses.Busses(job).kind() == kind:
        return path
    session_busses.Busses(job).change(kind)
    return sb.keep_version(path, job.packed())


# ------------------------------------------------------------ the templates you switch between

SHELF = "My Templates"


def noted(base):
    """{name: what the template you use now is called, want: what you last put in a new one}"""
    try:
        got = json.loads((Path(base) / SHELF / "list.json").read_text(encoding="utf-8"))
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def called(base, name, want=None):
    """Write down what the template you use now is called."""
    folder, kept = Path(base) / SHELF, noted(base)
    kept = {**kept, "name": name, **({"want": want} if want else {})}
    folder.mkdir(parents=True, exist_ok=True)
    spare = folder / ".list.part.json"
    spare.write_text(json.dumps(kept, indent=1), encoding="utf-8")
    os.replace(spare, folder / "list.json")
    return name


def fit_name(name):
    """A name that can be a file's."""
    return re.sub(r"\s+", " ", re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", str(name))).strip(" .")[:60].strip(" .")


def free(base, name):
    """This name, or with a number behind it when you have one called that."""
    name = fit_name(name) or "My template"
    taken = {p.stem.lower() for p in (Path(base) / SHELF).glob("*.als")} | {str(noted(base).get("name") or "").lower()}
    return next(x for n in itertools.count(1) for x in [name if n == 1 else f"{name} {n}"] if x.lower() not in taken)


def put_away(base):
    """Put the template you use now on your list, with what you changed in it. Returns its name, or '' when there's none."""
    base = Path(base)
    now = base / "template.als"
    if not now.exists():
        return ""
    name = fit_name(noted(base).get("name") or "") or called(base, free(base, "My template"))
    to = base / SHELF / f"{name}.als"
    if to.exists() and to.read_bytes() != now.read_bytes():      # how it was before stays in Backup
        (base / "Backup").mkdir(exist_ok=True)
        shutil.copy2(to, base / "Backup" / f"{name} [{datetime.datetime.now().strftime('%Y-%m-%d %H%M%S')}].als")
    if not to.exists() or to.read_bytes() != now.read_bytes():
        lay(now, to)
    return name


def lay(file, to):
    """Copy a file so that nobody sees half of it."""
    to.parent.mkdir(parents=True, exist_ok=True)
    spare = to.with_name(f".{to.stem}.part.als")
    try:
        shutil.copy2(file, spare)
        os.replace(spare, to)
    finally:
        if spare.exists():
            spare.unlink()


def mine(base):
    """The templates you can pick from: [{name, file, now, when}]. `file` is where it is in your folder, and the first one is in use."""
    base = Path(base)
    now, found = base / "template.als", []
    name = fit_name(noted(base).get("name") or "")
    if now.exists():
        found.append({"name": name, "file": now.name, "now": True, "when": now.stat().st_mtime})
    for folder in (SHELF, ".", "Templates"):         # the last two have what you put there yourself
        for p in sorted((base / folder).glob("*.als"), key=lambda p: p.name.lower()):
            kept = folder == "Templates" and re.search(r" \[[^\]]*\] [0-9a-f]{12}$", p.stem)
            if p.name.startswith(".") or kept or p == now or sb.is_song_template(p) or any(p.stem.lower() == x["name"].lower() for x in found):
                continue
            found.append({"name": p.stem, "file": p.relative_to(base).as_posix(), "now": False, "when": p.stat().st_mtime})
    return found[:1] + sorted(found[1:], key=lambda x: x["name"].lower()) if found and found[0]["now"] else sorted(found, key=lambda x: x["name"].lower())


def pick(base, file):
    """The path of one on your list."""
    if not any(x["file"] == file and not x["now"] for x in mine(base)):
        raise sb.BuildError("That template isn't there anymore.")
    return Path(base) / file


def switch(base, file):
    """Use another one from your list. The one you had goes back on it."""
    base, path = Path(base), pick(base, file)
    sb.LiveSet(path)                                 # it has what a build needs
    put_away(base)
    called(base, "")
    if path.parent.name == SHELF:
        lay(path, base / "template.als")
        return called(base, path.stem)
    bring(base, path)                                # a copy, so your own file stays as it is
    return called(base, free(base, path.stem))


def save_as(base, name):
    """Go on with a copy of the template you use now, under another name. The first time, that only names it."""
    base = Path(base)
    if not fit_name(name):
        raise sb.BuildError("Give it a name first.")
    if noted(base).get("name"):
        put_away(base)
    name = called(base, free(base, name))
    put_away(base)
    return name


def adopt(base, source, empty=False):
    """Make a copy of any set the template you use, called what the set is called. Returns where the one before went."""
    base, now = Path(base), Path(base) / "template.als"
    if now.exists() and os.path.samefile(source, now):       # the one you have, with what it needs
        return bring(base, source, empty)
    job, _ = Own(Path(source)), put_away(base)               # it can be read, before anything changes
    name = called(base, "")
    kept = bring(base, source, empty)
    called(base, name or free(base, Path(source).stem))
    return kept


def take_off(base, file):
    """Take one off your list. It goes to Backup."""
    base, path = Path(base), pick(base, file)
    if path.parent.name != SHELF:
        raise sb.BuildError("You put that one in your folder yourself, so take it out in Finder.")
    (base / "Backup").mkdir(exist_ok=True)
    os.replace(path, base / "Backup" / f"{path.stem} [{datetime.datetime.now().strftime('%Y-%m-%d %H%M%S')}].als")


def set_busses(base, kind, want=None):
    """Change how the groups of your template get to your outputs. Returns where the old one went."""
    base = Path(base)
    job = Template(base / "template.als")
    session_busses.Busses(job).change(kind, want)
    kept = job.save()
    return str(kept.relative_to(base)) if kept else ""


def pick_guide(base, sure=False, want="", click=False):
    """The name of the guide pack that speaks your cues, like MultiTracks' English one. It picks one when you haven't picked any voice.

    `sure` is for when you just pointed at a pack: then it speaks, unless another one already does. `want` is the voice
    you pointed at. With `click` its click plays too, if you still have the one the app comes with."""
    sb.use_sounds(base)
    found, clicks, picks = sb.packs()["voices"], sb.packs()["clicks"], {}
    if found and (want in found or (sb.sounds["pack"] not in found if sure else not sb.sounds["pack"] and not sb.sounds["voice"])):
        picks["pack"] = want if want in found else min(found, key=lambda k: ("english" not in k.lower(), -len(found[k][1]), k))
    if click and clicks and sb.sounds["click"] == sb.PLAIN["click"]:
        picks["click"] = min(clicks, key=lambda k: (clicks[k][0].lower() != "classic", clicks[k][0].lower(), k))
    if picks:
        (base / "Sounds").mkdir(exist_ok=True)
        path = base / "Sounds" / "sounds.json"
        try:
            was = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            was = {}
        spare = path.with_name(".sounds.part.json")
        spare.write_text(json.dumps({**(was if isinstance(was, dict) else {}), **picks}, indent=1), encoding="utf-8")
        os.replace(spare, path)
        sb.use_sounds(base)
        found = sb.packs()["voices"]
    if "click" in picks:
        new_clicks(base)
    return found.get(sb.sounds["pack"], ("",))[0]


def spare_group(live, group):
    """Whether a group for stems can go: nothing is on it or in it."""
    inside = [t for t in live.tracks if live.parent(t) == group.get("Id")]
    return not lane_in(live.name(group)) and all(session_folders.Folders.bare(t) for t in inside) \
        and not any(t.findall("DeviceChain/DeviceChain/Devices/*") for t in [group, *inside])


def send_stems(kept, group, stem="", family=""):
    """Note in `kept`, from groups.json, the group for one stem or for a kind of instrument. '' lets the app choose."""
    if stem:
        others = {k: v for k, v in kept.get("stems", {}).items() if sb.track_key(k) != sb.track_key(stem)}
        kept["stems"] = {**others, **({stem: group} if group else {})}
    else:
        kept[family] = group


def edit_routing(base, asks):
    """Change the busses and the groups of your template, all at once. Returns where the old one went.

    Each ask is one of these, and they happen in this order:
    {"kind": one of session_busses.KINDS}, {"of": {group: bus}},
    {"bus": name, ...} or {"group": name, ...}, with one of "rename": new name, "add": True, "remove": True, "out" or "level" in dB
    (a new group can have a "to": the bus it plays into), {"stem": name, "to": group} and {"family": name, "to": group}."""
    asks = asks if isinstance(asks, list) else [asks]
    base, path = Path(base), Path(base) / "template.als"
    job, homes = Template(path), lambda live: {f: live.name(g) for f, _ in sb.FAMILIES for g in [live.home_group(f)] if g is not None}
    busses, before, kept = session_busses.Busses(job), homes(job.pattern), sb.kept_groups(path)
    was, called, touched = json.dumps(kept, sort_keys=True), {}, False
    for ask in asks:
        if "stem" in ask or "family" in ask:
            send_stems(kept, str(ask.get("to") or ""), ask.get("stem", ""), ask.get("family", ""))
            continue
        touched = True
        if "kind" in ask:
            busses.change(ask["kind"])
        elif "of" in ask:
            if busses.kind() not in ("returns", "audio"):
                raise sb.BuildError("Pick return tracks or audio tracks first, so there's a bus to send it to.")
            busses.change(busses.kind(), ask["of"])
        elif "bus" in ask:
            name = str(ask["bus"])
            if ask.get("rename") is not None:
                busses.rename(name, ask["rename"])
            elif ask.get("add"):
                busses.add(name)
            elif ask.get("remove"):
                busses.remove(name)
            elif "level" in ask:
                busses.set_level(busses.find(name), ask["level"])
            else:
                busses.send_out(busses.find(name), ask.get("out"))
        elif ask.get("add"):
            job.add_group(ask["group"], str(ask.get("to") or ""))
        else:
            group = busses.group(ask["group"])
            if ask.get("remove"):
                job.remove_group(group)
            elif "level" in ask:
                busses.set_level(group, ask["level"])
            elif "out" in ask:
                if busses.kind() != "group":
                    raise sb.BuildError("This group plays through a bus. Change where the bus plays.")
                busses.send_out(group, ask["out"])
            else:
                job.rename_group(group, ask.get("rename") or "")
                old, new = ask["group"].strip(), job.name(group)
                others = {k: v for k, v in kept.get("renamed", {}).items() if k.lower() != new.lower()}
                kept["renamed"] = {**others, **({old: new} if old.lower() != new.lower() else {})}
                called = {**{k: new if v == ask["group"] else v for k, v in called.items()}, **({} if ask["group"] in called.values() else {ask["group"]: new})}
    saved = job.save() if touched else None
    if called:
        after = homes(sb.LiveSet(path))              # what it was for stays its job, whatever it's called now
        kept.update({f: called[g] for f, g in before.items() if g in called and after.get(f) != called[g] and f not in kept})
    if json.dumps(kept, sort_keys=True) != was:
        spare = base / ".groups.part.json"
        spare.write_text(json.dumps({k: v for k, v in kept.items() if v}, indent=1), encoding="utf-8")
        os.replace(spare, base / "groups.json")
    return str(saved.relative_to(base)) if saved else ""


def tempo_scenes(live):
    """How many scenes in Session View are for a tempo, like '62 BPM'."""
    return sum(re.fullmatch(r"\s*\d+(\.\d+)?\s*bpm\s*", value(s, "Name"), re.I) is not None for s in live.live.iterfind("Scenes/Scene"))


def missing_lanes(live, of=FEW_LANES):
    """The groups for what you play live that a template doesn't have."""
    there = {lane_in(live.name(g)) for g in live.tracks.findall("GroupTrack")}
    return [lane for lane in of if lane not in there]


def new_clicks(base):
    """Write the BPM clicks your sets play again, with the click you use now. The clips stay as they are."""
    for path in sorted((base / "Samples" / "BPM Clicks").glob("*.wav")):
        m = re.fullmatch(r"([\d.]+) BPM (\d+)-(\d+)", path.stem)
        if m:
            sig = (int(m[2]), int(m[3]))
            spare = path.with_name(f".{path.stem}.part.wav")
            sb.write_click(spare, SimpleNamespace(count_in=0, sections=[sb.Section("", LEAD + BARS, sig)]),
                           sb.tempo_markers([(0.0, float(m[1]))], (LEAD + BARS) * sb.bar_beats(sig)))
            os.replace(spare, path)


def prepare(base, cues=True, flows=True, keep=True, lanes=False, fresh=False, then=None):
    """{'cues': how many, 'flows': how many, 'scenes': how many of those are new in Session View, 'lanes': the groups it added,
    'backup': the old template, 'notes': [...]}. `lanes` can name the groups you want. `fresh` leaves out Session View's
    empty rows, and `then` gets the template before it's saved."""
    sb.use_sounds(base)
    job = Template(base / "template.als")
    names, meters = [], []
    for path in sorted((base / "Songs").glob("*/song.txt")) if (base / "Songs").is_dir() else []:
        try:
            sections = sb.read_song(path.parent, alone=True).sections
            names += [s.name for s in sections]
            meters += [s.sig for s in sections]
        except (sb.BuildError, OSError, UnicodeDecodeError):
            pass
    clicks = base / "Samples" / "BPM Clicks"
    out = {"lanes": job.add_lanes(None if lanes is True else lanes) if lanes else [], "flows": job.add_flows(clicks) if flows else 0, "scenes": job.add_flow_scenes(clicks) if flows else 0}
    if flows and not out["flows"] and not out["scenes"]:
        job.notes.append("the BPM clicks were already there, so I left them as they are.")
    out["cues"] = job.add_cues(base / "Cues", base / "Samples" / "Live Cues", names, meters) if cues else 0
    if fresh:
        job.clear_scenes()
    if then:
        then(job)
    if not any(out.values()) and not then:
        return {**out, "backup": "", "notes": job.notes}
    kept = job.save(keep)
    return {**out, "backup": str(kept.relative_to(base)) if kept else "", "notes": job.notes}
