"""Reads the clips in Session View of a song's own Ableton set. Used by session_builder.py.

Each scene is a section with one audio file per track. They are joined into one
file per track, with the volume each clip has in Ableton, so the builder can use
them like any other stems. The joined files are a cache: nothing in the song's
folder changes, and they are made again whenever they are missing.
"""
import array
import functools
import gzip
import hashlib
import json
import os
import re
import shutil
import sys
import time
import warnings
import xml.etree.ElementTree as ET
from pathlib import Path

import session_builder as sb
from session_scenes import Sound, write_wav

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    try:
        import audioop                       # not in Python 3.13 and later
    except ImportError:
        audioop = None

CACHE = Path.home() / ("Library/Caches" if sys.platform == "darwin" else ".cache") / "Session Builder"
KEEP = 14 * 86400                            # seconds a joined song stays after its last use
SILENT = 10 ** (-69.9 / 20)                  # Live's lowest clip volume is -70 dB, which means off
COUNT = re.compile(r"count|click", re.I)


def value(el, path, default=""):
    found = el.find(path)
    return default if found is None else found.get("Value", default)


class Clip:
    def __init__(self, el):
        self.el, self.name = el, value(el, "Name")
        self.on = value(el, "Disabled") != "true"
        self.first, self.last = float(value(el, "Loop/LoopStart", "0")), float(value(el, "Loop/LoopEnd", "0"))
        self.offset = float(value(el, "Loop/StartRelative", "0"))
        self.loops = value(el, "Loop/LoopOn") == "true"
        self.markers = sorted((float(m.get("BeatTime")), float(m.get("SecTime"))) for m in el.iter("WarpMarker"))
        self.warped = value(el, "IsWarped") == "true" and len(self.markers) > 1
        sig = el.find("TimeSignature/TimeSignatures/RemoteableTimeSignature")
        self.sig = (int(value(sig, "Numerator", "4")), int(value(sig, "Denominator", "4"))) if sig is not None else (4, 4)

    @property
    def beats(self):
        return self.last - self.first

    def seconds(self, beat):
        """Where a beat of the clip is in its file."""
        if not self.warped:
            return beat
        m = self.markers
        i = max(0, min(len(m) - 2, sum(b <= beat for b, _ in m) - 1))
        (b0, s0), (b1, s1) = m[i], m[i + 1]
        return s0 + (beat - b0) * (s1 - s0) / (b1 - b0)

    def file(self, als, folder):
        rel, full = value(self.el, "SampleRef/FileRef/RelativePath"), value(self.el, "SampleRef/FileRef/Path")
        spots = [als.parent / rel] if rel else []
        for path in spots + ([Path(full)] if full else []):
            if path.is_file():
                return path
        name = re.split(r"[/\\]", full or rel)[-1]
        found = [p for p in folder.rglob("*") if p.name == name] if name else []
        if not found:
            raise sb.BuildError(f"{folder.name}: I can't find '{name}', which is used in Session View. "
                                "Open the set in Ableton and use File, Manage Files to find it.")
        return found[0]


class Scenes:
    """The scenes of one set that have clips in them."""

    def __init__(self, als):
        root = ET.fromstring(gzip.decompress(als.read_bytes()))
        live = root.find("LiveSet")
        self.als, self.audio, midi = als, [], []
        main = live.find("MainTrack")
        main = live.find("MasterTrack") if main is None else main
        manual = main.find(".//Tempo/Manual") if main is not None else None
        self.bpm = float(manual.get("Value")) if manual is not None else 0.0
        for track in live.find("Tracks"):
            slots = {}
            for i, slot in enumerate(track.iterfind("DeviceChain/MainSequencer/ClipSlotList/ClipSlot")):
                for el in slot.iterfind("ClipSlot/Value/*"):
                    slots[i] = Clip(el)
            if slots:
                name = value(track, "Name/EffectiveName") or "Track"
                (self.audio if track.tag == "AudioTrack" else midi).append((name, slots))
        used = {i for _, slots in self.audio for i, c in slots.items() if c.on}
        scenes = live.findall("Scenes/Scene")
        self.names = next((s for n, s in midi if re.match(r"sections?\b", n.strip(), re.I)), None) or \
            max((s for _, s in midi), key=len, default={})
        if self.names:
            used = {i for i in used if i in self.names} or used
        self.rows = []
        lead = next((s for n, s in self.audio if sb.kind(n) == "click"), None)
        for i in sorted(used):
            here = [s[i] for _, s in ([("", lead)] if lead else []) + self.audio if i in s and s[i].on]
            clock = next((c for c in here if c.warped), None)         # the click if there is one
            label = self.names.get(i)
            beats = label.beats if label else max([c.beats for c in here if c.warped], default=0)
            if clock is None or beats < 0.5:
                continue
            title = value(scenes[i], "Name") if i < len(scenes) else ""
            title = (label.name if label else "") or re.sub(r"\b\d+(\.\d+)?\s*bpm\b|\b\d+/\d+\b", "", title, flags=re.I)
            title = re.sub(r"[#|;@:]", " ", title.strip().lstrip(">")).strip()
            self.rows.append((i, " ".join(title.split()) or "Section", beats, clock, (label or clock).sig))

    @property
    def good(self):
        return len(self.rows) > 1

    def text(self):
        """The same as session_builder.read_pack, for the scenes in order."""
        steps, names, sigs, at = {}, [], [], 0.0
        for _, name, beats, clock, sig in self.rows:
            names.append((at, name))
            sigs.append((at, sig))
            start = clock.first + clock.offset
            cuts = [start] + [b for b, _ in clock.markers[:-1] if start < b < min(clock.last, start + beats)]
            for b in cuts:
                steps[at + b - start] = 60 / ((clock.seconds(b + 0.01) - clock.seconds(b)) / 0.01)
            at += beats
        return sb.pack_text(names, sigs, {t: round(v, 4) for t, v in steps.items()}, at)


@functools.lru_cache(64)
def read(als, _):
    """The scenes in a set. The second argument changes when the set does."""
    return Scenes(als)


def find(folder):
    """The song's set with clips in Session View, or None."""
    for als in sorted(sb.song_files(folder, "*.als")):
        if "Backup" in als.parts or als.name.startswith("."):
            continue
        try:
            scenes = read(als, als.stat().st_mtime_ns)
        except (OSError, EOFError, ET.ParseError, ValueError, TypeError, AttributeError):
            continue
        if scenes.good:
            return scenes
    return None


def louder(samples, by):
    if by == 1:
        return samples
    if by <= SILENT:
        return array.array(samples.typecode, bytes(len(samples) * samples.itemsize))
    if audioop and samples.typecode != "f":
        return array.array(samples.typecode, audioop.mul(samples.tobytes(), samples.itemsize, by))
    if samples.typecode == "f":
        return array.array("f", [v * by for v in samples])
    top = 2 ** (samples.itemsize * 8 - 1) - 1
    return array.array(samples.typecode, [max(-top, min(top, int(v * by))) for v in samples])


def section(sound, clip, start, count, beats, clock, where):
    """`count` frames of one clip, going round its loop if that is shorter than the section."""
    channels, out, left = sound.channels, None, beats
    begin, end = clip.first + clip.offset, clip.last
    pace = (clock.seconds(clock.last) - clock.seconds(clock.first)) / clock.beats
    if not clip.warped:                      # beats of an unwarped clip are seconds already
        left = count / sound.rate
    mine = (clip.seconds(end) - clip.seconds(clip.first)) / max(end - clip.first, 1e-9)
    if clip.warped and abs(mine / pace - 1) > 0.002:
        raise sb.BuildError(f"{where}: this clip was stretched to another tempo. In Ableton, select it, "
                            "choose Consolidate, save, then try again.")
    if value(clip.el, "PitchCoarse", "0") not in ("0", "") or float(value(clip.el, "PitchFine", "0") or 0):
        raise sb.BuildError(f"{where}: this clip has its pitch changed in Ableton, and I can't copy that. "
                            "Consolidate it there, save, then try again.")
    done = 0.0
    while left > 1e-6 and end - begin > 1e-6:
        size = min(left, end - begin)
        lo, a, b = round(clip.seconds(begin) * sound.rate), round(done * count / (done + left)), 0
        done += size
        left -= size
        b = count if left <= 1e-6 else round(done * count / (done + left))
        part = sound.read(lo, lo + b - a)
        real = sound.frames - lo
        if 0 < b - a - real <= 3 and real > 0:              # a file cut a sample short: hold the last one
            for c in range(channels):
                part[real * channels + c::channels] = array.array(part.typecode, [part[(real - 1) * channels + c]] * (b - a - real))
        out = part if out is None else out + part
        if not clip.loops:
            break
        begin = clip.first
    kind = "f" if sound.float else "h" if sound.bits == 16 else "i"
    out = array.array(kind) if out is None else out
    return out + array.array(kind, bytes((count * channels - len(out)) * array.array(kind).itemsize))


def fit(samples, sound, format):
    """The same sound with another file's channels and bits."""
    _, channels, bits, is_float = format
    kind = "f" if is_float else "h" if bits == 16 else "i"
    if samples.typecode != kind:
        full = {"f": 1.0, "h": 32768.0, "i": 2147483648.0}
        by = full[kind] / full[samples.typecode]
        samples = array.array(kind, [v * by for v in samples] if is_float
                              else [int(max(-1.0, min(1 - 1e-9, v / full[samples.typecode])) * full[kind]) for v in samples])
    if sound.channels != channels:
        out = array.array(kind, bytes(len(samples) // sound.channels * channels * samples.itemsize))
        for c in range(channels):
            out[c::channels] = samples[min(c, sound.channels - 1)::sound.channels]
        samples = out
    return samples


def join(scenes, folder, out):
    """Write one file per track into `out`."""
    seen = set()
    for name, slots in scenes.audio:
        clips, sounds = {}, {}
        for row in scenes.rows:
            clip = slots.get(row[0])
            if clip and clip.on:
                path = clip.file(scenes.als, folder)
                try:
                    clips[row[0]], sounds[row[0]] = clip, Sound(path)
                except (ValueError, AttributeError) as e:
                    raise sb.BuildError(f"{folder.name}: '{path.name}' in Session View has to be a WAV or AIFF file.") from e
        if not clips:
            continue
        format = max((s.format for s in sounds.values()), key=lambda f: (f[1], f[2]))
        rate, channels, bits, is_float = format
        if any(s.rate != rate for s in sounds.values()):
            raise sb.BuildError(f"{folder.name}: the clips on '{name}' in Session View have different sample rates.")
        made, at = array.array("f" if is_float else "h" if bits == 16 else "i"), 0.0
        for i, title, beats, clock, _ in scenes.rows:
            start = round(at * rate)
            for b0, b1 in loop_parts(clock, beats):
                at += clock.seconds(b1) - clock.seconds(b0)
            count = round(at * rate) - start
            if i in clips:
                where = f"{folder.name}, '{name}' in the scene '{title}'"
                part = fit(section(sounds[i], clips[i], start, count, beats, clock, where), sounds[i], format)
                made.extend(louder(part, float(value(clips[i].el, "SampleVolume", "1"))))
            else:
                made.frombytes(bytes(count * channels * made.itemsize))
        base = label = re.sub(r'[<>:"/\\|?*]', "_", name).strip(" .") or "Track"
        n = 2
        while label.lower() in seen:
            label, n = f"{base} {n}", n + 1
        seen.add(label.lower())
        write_wav(out / f"{label}.wav", format, made)


def loop_parts(clip, beats):
    """The stretches of a clip that play during a section."""
    out, begin = [], clip.first + clip.offset
    while beats > 1e-6:
        size = min(beats, clip.last - begin) if clip.loops and clip.last - begin > 1e-6 else beats
        out.append((begin, begin + size))
        beats, begin = beats - size, clip.first
    return out


def look(folder):
    """(the scenes, the files they use, a text that changes when their sound does). Reads no audio."""
    scenes = find(folder)
    if scenes is None:
        raise sb.BuildError(f"{folder.name} says 'audio from: session', but its Ableton set has no clips in Session View.")
    files, clips = {}, []
    for name, slots in scenes.audio:
        for i, *_ in scenes.rows:
            if i in slots and slots[i].on:
                clip = slots[i]
                path = clip.file(scenes.als, folder)
                files[path] = path.stat()
                clips.append([name, i, str(path), files[path].st_size, int(files[path].st_mtime), clip.first, clip.last, clip.offset,
                              clip.loops, clip.markers if clip.warped else 0] +
                             [value(clip.el, k) for k in ("SampleVolume", "PitchCoarse", "PitchFine")])
    rows = [[i, beats, clock.first, clock.last, clock.offset, clock.markers] for i, _, beats, clock, _ in scenes.rows]
    return scenes, files, json.dumps([1, rows, clips])


def audio(folder):
    """The folder with one joined file per track. Makes it if it isn't there."""
    folder = Path(os.path.abspath(folder))
    scenes, files, now = look(folder)
    home = CACHE / "Session audio"
    out = home / (hashlib.sha1(str(folder).encode()).hexdigest()[:12] + "-" + hashlib.sha1(now.encode()).hexdigest()[:12])
    if not (out / "done").exists():
        home.mkdir(parents=True, exist_ok=True)
        tidy(home, out)
        need = sum(x.st_size for x in files.values())
        if shutil.disk_usage(home).free < need * 1.2 + 5e8:
            raise sb.BuildError(f"{folder.name}: joining the Session View clips needs about {need / 1e9:.1f} GB free on your Mac.")
        part = home / f"{out.name}.{os.getpid()}.part"
        shutil.rmtree(part, ignore_errors=True)
        part.mkdir()
        try:
            join(scenes, folder, part)
            when = max(int(x.st_mtime) for x in files.values())      # the same files get the same date every time
            for path in part.glob("*.wav"):
                os.utime(path, (when, when))
            (part / "done").write_text("")
            if not out.exists():
                part.rename(out)
        finally:
            shutil.rmtree(part, ignore_errors=True)
    os.utime(out / "done")
    return out


def tidy(home, new):
    """Drop joined files that are out of date, or that nothing has used for a while."""
    for old in home.iterdir():
        mark = old / "done"
        used = mark.stat().st_mtime if mark.exists() else old.stat().st_mtime
        same = old.name[:13] == new.name[:13] and mark.exists()
        if re.fullmatch(r"[0-9a-f]{12}-[0-9a-f]{12}(\.\d+\.part)?", old.name) and (same or time.time() - used > KEEP):
            shutil.rmtree(old, ignore_errors=True)
