"""Add tools to the template: a track of spoken cues, and a click that loops at any tempo. Used by session_app.py.

LIVE CUES has one Session View clip for each cue, in scenes that play nothing else.
The 4/4 FLOWS and 6/8 FLOWS folders have a click for each tempo in Arrangement View,
with markers that make AbleSet loop it. session_builder.py puts those after the last song.
"""
import array
import copy
import datetime
import gzip
import os
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import session_builder as sb
from session_sync import envelope, points_of, value, value_at

CUES = "LIVE CUES"
LEAD, BARS, GAP = 1, 4, 1        # bars to count in, to loop, and before the next tempo
USUAL = [(bpm, sig) for sig in ((4, 4), (6, 8)) for bpm in range(60, 101, 4)]
SAY, NUMBERS = sb.SAY, sb.NUMBERS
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
        self.next_id = self.pattern.next_id if root is None else self.first_free_id()
        self.notes = []

    name = staticmethod(sb.LiveSet.name)
    events = staticmethod(sb.LiveSet.events)
    new_id = sb.LiveSet.new_id
    first_free_id = sb.LiveSet.first_free_id
    is_tool = sb.LiveSet.is_tool
    find_sections = sb.LiveSet.find_sections
    set_automation = sb.LiveSet.set_automation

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
        if cues_dir.is_dir():
            more = [p.stem for p in sorted(cues_dir.iterdir()) if p.suffix.lower() in sb.AUDIO and not p.name.startswith(".")] + list(more)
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
            sounds = [(n, a) for n, a in zip(names, pool.map(sound, names)) if a]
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

        scenes = self.live.find("Scenes")
        count, free = len(scenes), 1 + max(int(s.get("Id")) for s in scenes)
        for k, name in enumerate([CUES] + [n for n, *_ in counted + sounds]):
            el = copy.deepcopy(scenes[0])
            el.set("Id", str(free + k))
            for path, v in (("Name", name if k else f"{CUES}:"), ("Annotation", ""), ("Color", 13 if k else 14), ("IsTempoEnabled", False),
                            ("IsTimeSignatureEnabled", False), ("FollowAction/FollowActionEnabled", False)):
                sb.val(el, path, v)
            scenes.append(el)
        for owner, slots in self.slot_lists(count):
            blank = copy.deepcopy(slots[0])
            for v in blank.iterfind("ClipSlot/Value"):
                for el in list(v):
                    v.remove(el)
            sb.val(blank, "HasStop", owner is track) # everything else plays on
            for k, (name, audio, *bar) in enumerate([("", None)] + counted + sounds):
                slot = copy.deepcopy(blank)
                slot.set("Id", str(count + k))
                if owner is track and audio and slot.find("ClipSlot/Value") is not None:
                    if bar:                          # a count follows the tempo
                        el = self.clip(track, name, audio, 0.0, bar[0], [(0.0, 0.0), (audio.seconds, bar[0])])
                    else:
                        el = self.clip(track, name, audio, 0.0, audio.seconds, [(0.0, 0.0), (0.5, 1.0)])
                        sb.val(el, "IsWarped", False)    # it sounds the same at every tempo
                    el.set("Id", "0")
                    slot.find("ClipSlot/Value").append(el)
                slots.append(slot)
        return len(counted) + len(sounds)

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
            self.notes.append("the BPM clicks were already there, so I left them as they are.")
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
                path = samples / f"{label} {sig[0]}-{sig[1]}.wav"
                markers = sb.tempo_markers([(0.0, bpm)], beats)
                if not path.exists():
                    sb.write_click(path, SimpleNamespace(count_in=0, sections=[sb.Section("", LEAD + BARS, sig)]), markers)
                made = (sb.audio_info(path), 0.0, beats, markers, at)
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

    def save(self):
        """Keep the old template in Backup, then replace it."""
        sb.val(self.live, "NextPointeeId", self.next_id)
        spare = self.path.with_name(f".{self.path.stem}.part.als")
        try:
            body = ET.tostring(self.root, encoding="unicode")
            spare.write_bytes(gzip.compress(f'<?xml version="1.0" encoding="UTF-8"?>\n{body}\n'.encode("utf-8")))
            sb.LiveSet(spare)                        # it still has everything a build needs
            backup = self.path.parent / "Backup"
            backup.mkdir(exist_ok=True)
            kept = backup / f"{self.path.stem} [{datetime.datetime.now().strftime('%Y-%m-%d %H%M%S')}].als"
            shutil.copy2(self.path, kept)
            os.replace(spare, self.path)
        finally:
            if spare.exists():
                spare.unlink()
        return kept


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


def prepare(base, cues=True, flows=True):
    """{'cues': how many, 'flows': how many, 'backup': the old template, 'notes': [...]}"""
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
    out = {"cues": job.add_cues(base / "Cues", base / "Samples" / "Live Cues", names, meters) if cues else 0,
           "flows": job.add_flows(base / "Samples" / "BPM Clicks") if flows else 0}
    if not out["cues"] and not out["flows"]:
        return {**out, "backup": "", "notes": job.notes}
    return {**out, "backup": str(job.save().relative_to(base)), "notes": job.notes}
