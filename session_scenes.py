"""Turn a built setlist's Arrangement into Session View scenes. Used by session_app.py.

Every section becomes a scene that goes on to the next one by itself, and the
click that loops after a song becomes a scene that repeats. The result is a new
Ableton set in the same project; the arrangement set is only read.
"""
import array
import copy
import re
import struct
import sys
from pathlib import Path

import session_builder as sb
import session_sync as sync
from session_sync import EPS, value

AGAIN, NEXT, STOP = 2, 4, 1      # Live's numbers for follow actions
MADE = "Samples/Processed/Consolidate"


# ------------------------------------------------------------ audio

class Sound:
    """Where a WAV or AIFF file keeps its samples."""

    def __init__(self, path):
        self.path = path
        with open(path, "rb") as f:
            head = f.read(12)
            wav = head[:4] in (b"RIFF", b"RF64") and head[8:] == b"WAVE"
            if not wav and head[:4] != b"FORM":
                raise ValueError("not WAV or AIFF")
            self.little, self.float, self.channels, big = wav, False, 0, None
            while len(h := f.read(8)) == 8:
                size = struct.unpack("<I" if wav else ">I", h[4:])[0]
                here = f.tell()
                if h[:4] == b"fmt ":
                    b = f.read(size)
                    tag, self.channels, self.rate = struct.unpack("<HHI", b[:8])
                    self.bits = struct.unpack("<H", b[14:16])[0]
                    tag = struct.unpack("<H", b[24:26])[0] if tag == 0xFFFE else tag
                    self.float = tag == 3
                    if tag not in (1, 3):
                        raise ValueError("compressed")
                elif h[:4] == b"ds64":
                    big = struct.unpack("<Q", f.read(16)[8:])[0]
                elif h[:4] == b"COMM":
                    b = f.read(size)
                    self.channels, _, self.bits, exp, mantissa = struct.unpack(">hIhHQ", b[:18])
                    self.rate = round(mantissa * 2.0 ** (exp - 16383 - 63))
                    kind = b[18:22] if head[8:] == b"AIFC" else b"NONE"
                    if kind not in (b"NONE", b"twos", b"sowt", b"fl32", b"FL32"):
                        raise ValueError("compressed")
                    self.little, self.float = kind == b"sowt", kind.lower() == b"fl32"
                elif h[:4] in (b"data", b"SSND"):
                    skip = 0 if wav else 8 + struct.unpack(">I", f.read(4))[0]
                    self.start, self.size = here + skip, (big if size == 0xFFFFFFFF and big else size) - skip
                f.seek(here + size + size % 2)
                if self.channels and hasattr(self, "start"):
                    break
        if (self.bits, self.float) not in ((16, False), (24, False), (32, False), (32, True)):
            raise ValueError("an unusual format")
        self.frame = self.bits // 8 * self.channels
        self.frames = self.size // self.frame

    @property
    def format(self):
        return self.rate, self.channels, self.bits, self.float

    def read(self, first, last):
        """Samples as numbers, from one frame up to another. Silence outside the file."""
        lo, hi = max(0, min(first, self.frames)), max(0, min(last, self.frames))
        with open(self.path, "rb") as f:
            f.seek(self.start + lo * self.frame)
            raw = f.read((hi - lo) * self.frame)
        raw = raw[:len(raw) - len(raw) % self.frame]
        swap = self.little != (sys.byteorder == "little")
        if self.bits == 24:
            wide, order = bytearray(len(raw) // 3 * 4), (0, 1, 2) if self.little else (2, 1, 0)
            for k, i in enumerate(order, 1):
                wide[(k if sys.byteorder == "little" else 3 - k)::4] = raw[i::3]
            raw, swap = bytes(wide), False
        samples = array.array("f" if self.float else "h" if self.bits == 16 else "i", raw)
        if swap:
            samples.byteswap()
        empty = array.array(samples.typecode, bytes(max(0, min(lo, last) - first) * self.channels * samples.itemsize))
        samples = empty + samples
        short = (last - first) * self.channels - len(samples)
        return samples + array.array(samples.typecode, bytes(max(0, short) * samples.itemsize))


def write_wav(path, format, samples):
    rate, channels, bits, is_float = format
    if sys.byteorder == "big":
        samples = samples[:]
        samples.byteswap()
    raw = samples.tobytes()
    if bits == 24:
        slim = bytearray(len(raw) // 4 * 3)
        for k in range(3):
            slim[k::3] = raw[k + 1::4]
        raw = bytes(slim)
    frame = bits // 8 * channels
    with open(path, "wb") as f:
        f.write(struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(raw) + len(raw) % 2, b"WAVE", b"fmt ", 16,
                            3 if is_float else 1, channels, rate, rate * frame, frame, bits, b"data", len(raw)))
        f.write(raw + b"\0" * (len(raw) % 2))


def ramp(samples, channels, first, last, start, end):
    """Fade between two levels over some frames."""
    size = max(1, last - first)
    for c in range(channels):
        part = slice(first * channels + c, last * channels + c, channels)
        step = (end - start) / size
        if samples.typecode == "f":
            samples[part] = array.array("f", [v * (start + step * i) for i, v in enumerate(samples[part])])
        else:
            samples[part] = array.array(samples.typecode, [int(v * (start + step * i)) for i, v in enumerate(samples[part])])


# ------------------------------------------------------------ scenes

class Scene:
    def __init__(self, song, name, at, until, flow=False):
        self.song, self.name, self.at, self.until, self.flow = song, name, at, until, flow
        self.after = NEXT


def scenes_in(marks, last):
    """The count-in, sections and looping click of every song, from the markers AbleSet uses."""
    out, song, number = [], None, -1
    for (t, name, _), until in zip(marks, [m[0] for m in marks[1:]] + [last]):
        if sync.is_end(name):
            if out:
                out[-1].after = STOP if name.strip().upper().startswith("STOP") else NEXT
            song = None
            continue
        section = name.lstrip().startswith(">")
        if not section:
            song, number = re.sub(r"\s*\{[^{}]*\}\s*$", "", name).strip(), number + 1
        if until - t < EPS or song is None and section:
            continue
        flow = section and sync.is_flow(name)
        title = song if not section else f"{song} FLOW" if flow else re.sub(r"\s*(\+[A-Z]+(:\d+)?\s*)+$", "", name.strip().lstrip("> "))
        out.append(Scene(number, title, t, until, flow))
    if out and out[-1].after == NEXT:                # nothing to go on to
        out[-1].after = STOP
    for scene in out:
        if scene.flow:
            scene.after = AGAIN
    return out


class Session:
    def __init__(self, als, template):
        self.als, self.notes = als, []
        self.live = sb.LiveSet(als, template)
        self.live_set = self.live.live
        here, there = (sb.loop_tools().VIEWS[v] for v in ("session", "arrangement"))
        self.pieces = [p for p in sync.pieces_in(self.live) if not p.lane and value(p.el, "Annotation") != there
                       and (value(p.el, "Disabled") != "true" or value(p.el, "Annotation") == here)]
        for track in self.live.tracks:
            if value(track, "Freeze") == "true" and any(p.track is track for p in self.pieces):
                raise sb.BuildError(f"The track '{self.live.name(track)}' is frozen. Unfreeze it in Ableton, save, then try again.")
        # A scene doesn't know which one you played before it, so nothing rings on into it.
        self.pieces = [p for p in self.pieces if not Path(p.rel or "").name.startswith(f"{sb.RING_OUT} ")]
        marks = sorted(((float(value(el, "Time", "0")), value(el, "Name"), el)
                        for el in self.live_set.iterfind("Locators/Locators/Locator")), key=lambda m: m[0])
        spans = sb.flow_spans(marks)                 # these loop in the arrangement, and have scenes in the template
        within = lambda t: any(a - EPS <= t <= b + EPS for a, b in spans)
        marks = [m for m in marks if not within(m[0])]
        self.pieces = [p for p in self.pieces if not within(p.at)]
        self.scenes = scenes_in(marks, max([p.until for p in self.pieces], default=0.0))
        if not self.scenes:
            raise sb.BuildError("There are no songs in that Ableton set to make scenes from.")
        self.shelf = sb.Shelf(als.parent, als.parent)
        self.shelf.here = MADE
        self.kept, self.unmixed, self.drifts = {}, set(), []

    def tempo(self, at, until):
        """The scene's tempo: an even one, as long as what it replaces."""
        bends, seconds = {round(at, 6)}, 0.0
        lead = [p for p in self.pieces if p.leader and p.at < until - EPS and p.until > at + EPS and len(p.markers) > 1]
        env = sync.envelope(self.live, "Tempo")
        points = sync.points_of(env) if env is not None else []
        for p in lead:
            bends |= {round(b - p.start + p.at, 6) for _, b in p.markers} | {round(p.at, 6), round(p.until, 6)}
        bends |= {round(p[0], 6) for p in points}
        spots = sorted(b for b in bends if at - 1e-6 <= b < until - EPS)
        found = []
        for a, b in zip(spots, spots[1:] + [until]):
            p = next((p for p in lead if p.at <= a + EPS and p.until > a + EPS), None)
            bpm = sync.slope(p.markers, p.start + a - p.at) if p else sync.value_at(points, a, True) if points else \
                float(value(next(e for e in self.live.main.iter("Tempo") if e.find("Manual") is not None), "Manual", "120"))
            found.append(bpm)
            seconds += (b - a) * 60 / bpm
        even = (until - at) * 60 / seconds
        return even, max(found) / min(found) > 1.005

    def meter(self, at):
        env = sync.envelope(self.live, "TimeSignature")
        if env is not None and len(env):
            return int(sync.value_at(sync.points_of(env), at, True, True))
        el = next((e for e in self.live.main.iter("TimeSignature") if e.find("Manual") is not None), None)
        return int(float(value(el, "Manual", "201"))) if el is not None else 201

    # ---- one clip for each track and scene

    def clip(self, scene, pieces):
        """The Session clip that plays what these clips play during the scene."""
        a, b = scene.at, scene.until
        parts = [(max(p.at, a), min(p.until, b), p) for p in pieces]
        lo, hi, p = parts[0]
        # One of your loops plays the whole section here, also where you cut it short in the arrangement.
        around = {"from": float(value(p.el, "Loop/LoopStart", "0")), "to": float(value(p.el, "Loop/LoopEnd", "0"))}
        whole = all(x.looped for x in pieces) and around["to"] > around["from"] and sb.loop_tools().on_lane(self.live, p.track)
        if whole:
            parts, lo = parts[:1], a
        elif len(parts) > 1 and all(p.el.tag == "MidiClip" for p in pieces):
            return self.midi(parts, a)
        faded = any(f > 1 + EPS and (lo < p.at + f - EPS if side == 0 else hi > p.until - f + EPS)
                    for lo, hi, p in parts for side, f in enumerate(p.fades))
        early = lo - a > EPS and p.el.tag == "AudioClip" and (
            value(p.el, "IsWarped", "true") != "true" or p.looped or sb.seconds_at(p.markers, p.start + lo - p.at) > 0.001)
        if len(parts) > 1 or faded or early:
            made = self.render(scene, parts) if all(p.el.tag == "AudioClip" for p in pieces) else None
            if made is not None:
                return made
            self.unmixed.add(f"{self.live.name(p.track)} in {scene.name}")
            lo, hi, p = max(parts, key=lambda x: x[1] - x[0])
        el = copy.deepcopy(p.el)
        copied = sync.Piece(p.track, None, el)
        if p.looped:                                 # it keeps looping what it loops
            around = {"from": float(value(el, "Loop/LoopStart", "0")), "to": float(value(el, "Loop/LoopEnd", "0"))}
            start = p.start + lo - p.at
            if whole and start < around["from"] - EPS <= p.start and abs(start) > EPS:       # it had gone round by then
                start = around["from"] + (start - around["from"]) % (around["to"] - around["from"])
            start = sb.round_to(start, around)
            for path, v in (("Loop/StartRelative", start - around["from"]), ("CurrentStart", 0.0), ("CurrentEnd", around["to"] - start)):
                sb.val(el, path, float(v))
            if value(el, "Annotation") in sb.loop_tools().VIEWS.values():
                sb.val(el, "Annotation", "")
                sb.val(el, "Disabled", False)
            return el
        copied.crop(lo, hi, 0.0)
        copied = sync.Piece(p.track, None, el)
        before = lo - a if not early else 0.0        # quiet until the clip comes in
        self.span(el, copied.start - before, float(value(el, "Loop/LoopEnd")), scene.flow)
        return el

    @staticmethod
    def span(el, start, end, loop):
        for path, v in (("CurrentStart", start), ("CurrentEnd", end), ("Loop/LoopStart", start), ("Loop/LoopEnd", end),
                        ("Loop/StartRelative", 0), ("Loop/LoopOn", loop), ("Loop/OutMarker", end),
                        ("Loop/HiddenLoopStart", start), ("Loop/HiddenLoopEnd", end)):
            sb.val(el, path, float(v) if not isinstance(v, bool) and v != 0 else v)

    def midi(self, parts, a):
        """Several MIDI clips as one, with the notes where they were."""
        el = copy.deepcopy(parts[0][2].el)
        keys, number = {}, 1
        for track in el.iterfind("Notes/KeyTracks/KeyTrack"):
            for n in list(track.find("Notes") if track.find("Notes") is not None else []):
                track.find("Notes").remove(n)
            keys[value(track, "MidiKey")] = track
        box = el.find("Notes/KeyTracks")
        for lo, hi, p in parts:
            shift = p.at - a - p.start
            for track in p.el.iterfind("Notes/KeyTracks/KeyTrack"):
                key = value(track, "MidiKey")
                if key not in keys:
                    keys[key] = copy.deepcopy(track)
                    for n in list(keys[key].find("Notes")):
                        keys[key].find("Notes").remove(n)
                    keys[key].set("Id", str(1 + max(int(k.get("Id")) for k in box) if len(box) else 0))
                    box.append(keys[key])
                for n in track.iterfind("Notes/MidiNoteEvent"):
                    t = float(n.get("Time")) + shift
                    if lo - a - EPS <= t < hi - a - EPS:
                        n = copy.deepcopy(n)
                        n.set("Time", f"{t:.10g}")
                        n.set("NoteId", str(number))
                        number += 1
                        keys[key].find("Notes").append(n)
        if el.find("Notes/NoteIdGenerator/NextId") is not None:
            sb.val(el, "Notes/NoteIdGenerator/NextId", number)
        self.span(el, 0.0, parts[-1][1] - a, False)
        return el

    def render(self, scene, parts):
        """One new audio file with all the parts and their fades, or None if they can't be joined."""
        a, first = scene.at, parts[0][2]
        try:
            sounds = [Sound(self.als.parent / p.rel if (self.als.parent / p.rel).is_file()
                            else value(p.el, "SampleRef/FileRef/Path")) for _, _, p in parts]
        except (OSError, ValueError, struct.error, AttributeError):
            return None
        if len({s.format for s in sounds}) > 1 or any(p.looped or value(p.el, "IsWarped", "true") != "true"
                                                      for _, _, p in parts) or len({p.pitch for _, _, p in parts}) > 1:
            return None
        rate, channels = sounds[0].rate, sounds[0].channels
        level = float(value(first.el, "SampleVolume", "1")) or 1.0
        out, markers, edge = None, [], a
        for (lo, hi, p), sound in zip(parts, sounds):
            sec = lambda beat: sb.seconds_at(p.markers, p.start + beat - p.at)
            f0, f1 = round(sec(lo) * rate), round(sec(hi) * rate)
            part = sound.read(f0, f1)
            if out is None:
                out = array.array(part.typecode)
            if lo - edge > EPS:                      # nothing plays here
                pace = sync.slope(p.markers, p.start + lo - p.at)
                markers.append((len(out) // channels / rate, edge - a))
                out.extend(array.array(part.typecode, bytes(round((lo - edge) * 60 / pace * rate) * channels * part.itemsize)))
            base, soft = len(out) // channels, min(round(.003 * rate), (f1 - f0) // 2)
            markers.append((base / rate, lo - a))
            markers += [(base / rate + s - f0 / rate, b - p.start + p.at - a) for s, b in p.markers
                        if lo + EPS < b - p.start + p.at < hi - EPS]
            gain = float(value(p.el, "SampleVolume", "1")) / level
            fade_in, fade_out = p.fades
            if gain != 1:
                ramp(part, channels, 0, f1 - f0, gain, gain)
            if fade_in > 0.01 and lo < p.at + fade_in - EPS:
                ramp(part, channels, 0, round(sec(min(hi, p.at + fade_in)) * rate) - f0, (lo - p.at) / fade_in,
                     min(1.0, (hi - p.at) / fade_in))
            elif lo > a + EPS or p.at > a - EPS and sec(lo) > .001:
                ramp(part, channels, 0, soft, 0.0, 1.0)
            if fade_out > 0.01 and hi > p.until - fade_out + EPS:
                begin = max(lo, p.until - fade_out)
                ramp(part, channels, round(sec(begin) * rate) - f0, f1 - f0, (p.until - begin) / fade_out,
                     (p.until - hi) / fade_out)
            elif hi < scene.until - EPS or hi > p.until - EPS:
                ramp(part, channels, f1 - f0 - soft, f1 - f0, 1.0, 0.0)
            out.extend(part)
            edge = hi
        markers.append((len(out) // channels / rate, edge - a))
        name = re.sub(r'[<>:"/\\|?*]', "_", f"{first.name or self.live.name(first.track)} - {scene.name}")[:120].strip(" .")
        audio, rel = self.shelf.make(f"{name}.wav", lambda path: write_wav(path, sounds[0].format, out))
        el = copy.deepcopy(first.el)
        box = el.find("WarpMarkers")
        for m in list(box):
            box.remove(m)
        for i, (s, beat) in enumerate(markers):
            box.append(box.makeelement("WarpMarker", {"Id": str(i), "SecTime": f"{s:.12g}", "BeatTime": f"{beat:.12g}"}))
        for ref in el.iterfind("SampleRef/FileRef"):
            for path, v in {"RelativePathType": 3, "RelativePath": rel, "Path": audio.path.resolve().as_posix(),
                            "OriginalFileSize": audio.path.stat().st_size, "OriginalCrc": 0}.items():
                sb.val(ref, path, v)
        sb.val(el, "SampleRef/DefaultDuration", audio.frames)
        sb.val(el, "SampleRef/DefaultSampleRate", audio.rate)
        sb.val(el, "SampleRef/LastModDate", int(audio.path.stat().st_mtime))
        self.span(el, 0.0, edge - a, scene.flow)
        return el

    # ---- the set

    def work(self, both=False):
        """Add the scenes. With `both`, the arrangement stays in the same set, ready for AbleSet."""
        box = self.live_set.find("Scenes")
        if box is None or not len(box):
            raise sb.BuildError("That Ableton set has no scenes to copy. Save it once from Live 12, then try again.")
        old, count = list(box), len(box)
        mine = {id(p.track) for p in self.pieces}
        rows = []
        for scene in self.scenes:
            row = {}
            for p in self.pieces:
                if p.at < scene.until - EPS and p.until > scene.at + EPS and p.track is not self.live.tempo:
                    row.setdefault(id(p.track), []).append(p)
            rows.append({k: self.clip(scene, sorted(v, key=lambda p: p.at)) for k, v in row.items()})
        meters = [self.meter(s.at) for s in self.scenes]
        tempos = []
        for scene in self.scenes:
            bpm, bends = self.tempo(scene.at, scene.until)
            tempos.append(bpm)
            if bends:
                self.drifts.append(scene)

        # New rows go above the ones the set already has, which all stay.
        for track in list(self.live.tracks) + [self.live.main]:
            for slots in list(track.iter("ClipSlotList")) + list(track.iter("Slots")):
                if len(slots) != count:
                    continue
                main = track.find("DeviceChain/MainSequencer/ClipSlotList") is slots
                blank = copy.deepcopy(slots[0])
                for v in blank.iterfind("ClipSlot/Value"):
                    for clip in list(v):
                        v.remove(clip)
                # Tracks the setlist doesn't use, like pads, play on when a scene starts.
                stops = id(track) in mine or sb.kind(self.live.name(track)) == "click"
                if blank.find("HasStop") is not None:
                    sb.val(blank, "HasStop", stops)
                for k, (scene, row) in enumerate(zip(self.scenes, rows)):
                    slot = copy.deepcopy(blank)
                    if main and id(track) in row:
                        slot.find("ClipSlot/Value").append(self.finish(row[id(track)], meters[k]))
                    slots.insert(k, slot)
                for k, slot in enumerate(slots):
                    slot.set("Id", str(k))
        free = 1 + max(int(s.get("Id")) for s in old)
        for k, scene in enumerate(self.scenes):
            el = copy.deepcopy(old[0])
            el.set("Id", str(free + k))
            for path, v in {"Name": scene.name, "Annotation": "", "Color": 13 if scene.flow else (9, 22, 25, 56)[scene.song % 4],
                            "Tempo": float(f"{tempos[k]:.6g}"), "IsTempoEnabled": True, "TimeSignatureId": meters[k],
                            "IsTimeSignatureEnabled": True, "FollowAction/FollowTime": float(scene.until - scene.at),
                            "FollowAction/IsLinked": False, "FollowAction/LoopIterations": 1,
                            "FollowAction/FollowActionA": scene.after, "FollowAction/FollowActionB": 0,
                            "FollowAction/FollowChanceA": 100, "FollowAction/FollowChanceB": 0,
                            "FollowAction/FollowActionEnabled": True}.items():
                sb.val(el, path, v)
            box.insert(k, el)

        if not both:                                 # the arrangement stays in its own set
            for p in list(sync.pieces_in(self.live)):
                p.box.remove(p.el)
            self.live.set_locators([])
        lost = set()
        for owner in list(self.live.tracks) + [self.live.main]:
            for events in owner.iterfind("AutomationEnvelopes/Envelopes/AutomationEnvelope/Automation/Events"):
                points = sync.points_of(events)
                if points and events[0].tag != "EnumEvent" and any(v != points[0][1] for _, v, _ in points) \
                        and owner is not self.live.main:
                    lost.add(self.live.name(owner))
                if not both:
                    sync.retime(events, [(0.0, sync.FOREVER, None, sync.HOLD)])
        for param, v in () if both else (("Tempo", float(f"{tempos[0]:.6g}")), ("TimeSignature", meters[0])):
            self.live.set_automation(param, "FloatEvent" if param == "Tempo" else "EnumEvent", [(0.0, v)])
        for path, v in (("ShouldSceneTempoAndTimeSignatureBeVisible", True), ("Transport/CurrentTime", 0), ("Transport/LoopOn", False)):
            if self.live_set.find(path) is not None:
                sb.val(self.live_set, path, v)
        if self.drifts:
            self.notes.append("each scene keeps one tempo, so these no longer speed up or slow down inside: "
                              + ", ".join(sorted({s.name for s in self.drifts})) + ".")
        if self.unmixed:
            self.notes.append("I couldn't join the clips on these, so only the longest one is there: " + ", ".join(sorted(self.unmixed)) + ".")
        if lost:
            self.notes.append("automation you drew only plays in the arrangement: " + ", ".join(sorted(lost)) + ".")

    def finish(self, el, meter):
        el.set("Id", "0")
        el.set("Time", "0")
        sb.val(el, "IsSongTempoLeader", False) if el.tag == "AudioClip" else None
        for side in ("In", "Out"):
            if el.find(f"Fades/Fade{side}Length") is not None:
                sb.val(el, f"Fades/Fade{side}Length", 0)
                sb.val(el, f"Fades/IsDefaultFade{side}", True)
        if el.find("Fade") is not None:
            sb.val(el, "Fade", True)
        if el.find("FollowAction/FollowActionEnabled") is not None:      # the scene does it
            sb.val(el, "FollowAction/FollowActionEnabled", False)
        for sig in el.iterfind("TimeSignature/TimeSignatures/RemoteableTimeSignature"):
            sb.val(sig, "Numerator", meter % 99 + 1)
            sb.val(sig, "Denominator", 2 ** (meter // 99))
        return el


def label(als, both):
    return f"{als.stem} - {'Both' if both else 'Session'}"


def build(als, template, both=False, over=None):
    """(the Session View set, or one with both views, notes). It goes next to the arrangement set and shares its audio.
    It takes the place of the one `over`, or gets a free name."""
    job = Session(als, template)
    try:
        job.work(both)
        name = over.stem if over else sb.free_set(als.parent, label(als, both))
        spare = als.parent / f".{name}.part.als"
        job.shelf.made.append(spare)
        job.live.save(spare)
        sb.replace_set(spare, als.parent / f"{name}.als")
    except BaseException:
        for path in job.shelf.made:
            if path.exists():
                path.unlink()
        raise
    return als.parent / f"{name}.als", job.notes
