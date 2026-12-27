"""Where a section was cut, what still rang rings on over the next one.

The builder asks for a short file for every cut: what a group of stems leaves in the air. It isn't what comes next
in the recording, because that has the next section's first hit in it. It's the last moment before the cut, played
into a small room (`room`). Only where the recording itself was dying away, that goes on as it was (`dying`).
"""
import array
import contextlib
import hashlib
import re
import shutil
import subprocess
import tempfile
import wave
from itertools import accumulate
from pathlib import Path

import session_builder as sb

NAME = sb.RING_OUT
CUT = 0.1                       # beats: the stem fades out this fast before the cut, while the ring fades in
LONG, BEFORE = 3.0, 1.5         # seconds: how long it rings, and how much of the stem goes into the room
LEVEL = 0.4                     # how loud the room is next to what went in
COMBS = (0.0297, 0.0371, 0.0411, 0.0437, 0.0476, 0.0533, 0.0591, 0.0619)     # seconds: the echoes that make up the room
SPREAD = ((0.0051, 0.0017), (0.0057, 0.0013))                                # and the ones that blur them, left and right
DECAY, DULL = 2.4, 0.06         # seconds until it's gone, and how much faster the high sounds go
LOW = 200                       # Hz: a room full of bass is mud, so that stays out
GAIN = 0.35                    # makes the room as loud as what goes in
version = 1                     # goes up when it should sound different, so old files are made again


def low(x, rate):
    k = min(1.0, 6.2832 * LOW / rate)
    return accumulate(x, lambda y, v: y + k * (v - y))


def comb(x, size, gain):
    """An echo that comes back every `size` samples, each time softer and a bit duller."""
    out, a, b = [0.0] * size, gain * (1 - DULL), gain * DULL
    for i in range(0, len(x), size):
        before = out[i - 1:i + size - 1] if i else [0.0] + out[:size - 1]
        out += [v + a * p + b * q for v, p, q in zip(x[i:i + size], out[i:i + size], before)]
    return out[size:]


def blur(x, size, gain=0.6):
    """Every sound as a little cloud of itself, no louder or softer."""
    late, out = [0.0] * size + x, [0.0] * size
    for i in range(0, len(x), size):
        out += [p + gain * (q - v) for v, p, q in zip(x[i:i + size], late[i:i + size], out[i:i + size])]
    return out[size:]


def room(x, rate, skip):
    """(left, right) of what a room does with `x`, from sample `skip` on."""
    for _ in range(2):
        x = [v - y for v, y in zip(x, low(x, rate))]
    lines = [comb(x, round(sec * rate), 10 ** (-3 * sec / DECAY)) for sec in COMBS]
    left = [GAIN * (a + b + c + d + e + f + g + h) for a, b, c, d, e, f, g, h in zip(*lines)]
    right = [GAIN * (a - b + c - d + e - f + g - h) for a, b, c, d, e, f, g, h in zip(*lines)]
    for size, other in zip(*SPREAD):
        left, right = blur(left, round(size * rate)), blur(right, round(other * rate))
    return left[skip:], right[skip:]


def dying(x, rate, cut):
    """How many samples after `cut` the recording itself only gets softer. Not when it's just for a moment: then something new came in."""
    size = rate // 50
    loud = lambda a: (sum(v * v for v in x[a:a + size]) / size) ** .5
    was = max(loud(cut - k * size) for k in range(1, 6))
    n = 0
    while cut + (n + 1) * size <= len(x) and loud(cut + n * size) <= max(5e-4, was * 10 ** ((2 - 5 * n / 50) / 20)):
        n += 1
    return n * size if n >= 30 else 0


# ------------------------------------------------------------ files

spare, plain, ready = None, {}, {}     # a folder for what's made on the way, the MP3s and the like as WAV files, and the rings


def here():
    global spare
    spare = spare or tempfile.TemporaryDirectory()
    return Path(spare.name)


def sound(path):
    """The audio of this file, or None when nothing here can read it."""
    from session_scenes import Sound
    with contextlib.suppress(Exception):
        return Sound(path)
    key = (str(path), path.stat().st_mtime)
    if key not in plain:
        target, plain[key] = here() / f"plain {len(plain)}.wav", None
        for tool in (["afconvert", "-f", "WAVE", "-d", "LEI16", str(path), str(target)],
                     ["ffmpeg", "-v", "error", "-y", "-i", str(path), "-c:a", "pcm_s16le", "-bitexact", str(target)]):
            if shutil.which(tool[0]):
                with contextlib.suppress(Exception):
                    subprocess.run(tool, check=True, capture_output=True, timeout=120)
                    plain[key] = Sound(target)
                    break
    return plain[key]


def part(file, start, count, rate):
    """[left, right] of a file: `count` samples at `rate`, from second `start`."""
    first, size = round(start * file.rate), count if file.rate == rate else round(count * file.rate / rate) + 2
    raw = file.read(first, first + size)
    full = 1.0 if raw.typecode == "f" else float(1 << (8 * raw.itemsize - 1))
    sides = [[v / full for v in raw[c::file.channels]] for c in range(min(2, file.channels))]
    if file.rate != rate:
        step = file.rate / rate
        sides = [[d[int(i * step)] * (1 - i * step % 1) + d[int(i * step) + 1] * (i * step % 1) for i in range(count)] for d in sides]
    return sides if len(sides) == 2 else sides * 2


def tail(parts, cut):
    """(rate, left, right) of what these leave behind, from `cut` seconds before the cut on, or None when it was silent.

    `parts` is [(audio, the second it's cut at, how loud)].
    """
    rate = parts[0][0].rate
    before, fade, after = round(BEFORE * rate) // 2 * 2, max(2, round(cut * rate)) // 2 * 2, round(LONG * rate) // 2 * 2
    into, sides = [0.0] * ((before + after) // 2), [[0.0] * (fade + after) for _ in range(2)]
    heard = 0.0
    for file, at, gain in parts:
        left, right = part(file, at - before / rate, before + after, rate)
        mono = [gain * (a + b) / 2 for a, b in zip(left, right)]
        level = max(map(abs, mono[before // 2:before]), default=0.0)
        if level < 1e-3:                             # it had stopped already
            continue
        heard = max(heard, level)
        n = dying(mono, rate, before)
        if n:                                        # it goes on as it was recorded
            out, first = min(n, rate // 5 if n < after else rate), before - fade
            shape = [k / fade for k in range(fade)] + [1.0] * (n - out) + [1 - k / out for k in range(out)]
            for side, d in zip(sides, (left, right)):
                side[:len(shape)] = [v + gain * s * w for v, s, w in zip(side, d[first:], shape)]
            continue
        rise, fall = round(.05 * rate), round(.06 * rate)      # players are early sometimes, and that's the next section's first hit
        shape = [k / rise for k in range(rise)] + [1.0] * (before - rise - fall) + [1 - k / fall for k in range(fall)]
        mono = [v * w for v, w in zip(mono, shape)] + [0.0] * after
        into = [v + (a + b) / 2 for v, a, b in zip(into, mono[::2], mono[1::2])]
    if not heard:
        return None
    wet, close = room(into, rate // 2, (before - fade) // 2), rate
    for side, d in zip(sides, wet):
        d.append(0.0)
        full = [v for a, b in zip(d, d[1:]) for v in (a, (a + b) / 2)]
        size = len(side)
        shape = [min(1.0, k / fade) * LEVEL for k in range(fade)] + [LEVEL] * (size - fade - close) + [LEVEL * (1 - k / close) for k in range(close)]
        side[:] = [v + w * s for v, w, s in zip(side, full, shape)]
    return rate, *sides


def write(path, parts, cut):
    """Make the file. False when there's nothing to hear."""
    got = tail(parts, cut)
    if got is None:
        return False
    rate, left, right = got
    most = max(1.0, max(map(abs, left)), max(map(abs, right))) / 32000
    both = array.array("h", bytes(4 * len(left)))
    both[::2], both[1::2] = (array.array("h", [int(v / most) for v in d]) for d in (left, right))
    if both.itemsize != 2:
        raise ValueError("no 16-bit numbers here")
    with wave.open(str(path), "wb") as w:
        w.setparams((2, 2, rate, 0, "NONE", ""))
        w.writeframes(both.tobytes())
    return True


def called(group, parts, cut):
    """A name that's only the same for the same sound, so nothing is made twice."""
    each = []
    for file, at, gain in parts:
        first = round(at * file.rate)
        one = hashlib.sha1(repr((file.format, round(gain, 4))).encode())
        one.update(file.read(first - round(BEFORE * file.rate), first + round(LONG * file.rate)).tobytes())
        each.append(one.hexdigest())
    said = hashlib.sha1(repr((version, round(cut, 3), sorted(each))).encode())      # a sync may list the stems in another order
    return re.sub(r'[<>:"/\\|?*]', "_", f"{NAME} - {group}".rstrip(" -")) + f" {said.hexdigest()[:8]}.wav"


def made(shelf, group, parts, cut):
    """(audio, its name in the project) for what these leave behind, or None when that's nothing."""
    name = called(group, parts, cut)
    target, rel, _ = shelf.spot(name)
    if target.exists():
        return sb.audio_info(target), rel
    if name not in ready:                            # a sync tries things out before it does them
        path = here() / name
        ready[name] = path if write(path, parts, cut) else None
        while len(ready) > 200:
            old = ready.pop(next(iter(ready)))
            if old:
                old.unlink()
    path = ready[name]
    return shelf.make(name, lambda new: shutil.copyfile(path, new)) if path else None


# ------------------------------------------------------------ in a set

def track_for(live, home, group, label, taken, like):
    """The group's own track for this, at its end. It plays where `like` plays."""
    track = live.homes.get(label)
    if track is not None and not any(track is t for t in taken):
        return track
    had = len(live.added)
    if live.folders:                                 # each song has one for every bus its tracks play into
        track = live.folders.track(" ".join([NAME, live.folders.bus(like)]).strip(), taken)
        if len(live.added) > had:
            live.folders.along(track, like)
            sb.val(track, "DeviceChain/Mixer/Volume/Manual", 1)
        return track
    track = live.track(NAME, "", taken, group)
    if len(live.added) > had:
        sb.val(track, "DeviceChain/Mixer/Volume/Manual", 1)
        inside = [t for t in live.tracks if t is not track and live.parent(t) == home != "-1"]
        if inside and live.parent(track) == home:
            live.tracks.remove(track)
            live.tracks.insert(list(live.tracks).index(inside[-1]) + 1, track)
    return track


def lay(live, title, rings, shelf, tempos, limit):
    """Put in what rings on. `rings` is [(beat, the stem's track, pitch, audio, the second it's cut at, how loud)]."""
    from session_sync import value
    groups, sets = {g.get("Id"): live.name(g) for g in live.tracks.findall("GroupTrack")}, {}
    for beat, track, pitch, audio, at, gain in rings:
        fader, on = (value(track, f"DeviceChain/Mixer/{x}/Manual", y) for x, y in (("Volume", "1"), ("Speaker", "true")))
        file = sound(audio.path) if beat < limit - 1 and on == "true" else None
        if file:
            bus = live.folders.bus(track) if live.folders else ""
            sets.setdefault((live.parent(track), bus), (track, {}))[1].setdefault(pitch, {}).setdefault(round(beat, 6), []).append((file, at, gain * float(fader)))
    for (home, bus), (like, pitches) in sets.items():
        taken = []                                   # what's in another key can't share a clip, so it gets a track of its own
        for n, (pitch, spots) in enumerate(sorted(pitches.items(), key=lambda x: (-len(x[1]), x[0]))):
            group, found = " ".join([groups.get(home, ""), bus]).strip(), []
            for beat, parts in sorted(spots.items()):
                bpm = [b for t, b in tempos if t <= beat + 1e-6][-1]
                got = made(shelf, group, parts, CUT * 60 / bpm)
                if got:
                    found.append((beat - CUT, bpm, *got))
            if not found:
                continue
            label = f"{NAME} {group}".strip() + (f" {n + 1}" if n else "")
            track = track_for(live, home, group or sb.NO_GROUP, label, taken, like)
            taken.append(track)
            for (at, bpm, audio, rel), then in zip(found, [x[0] for x in found[1:]] + [limit]):
                whole = audio.seconds * bpm / 60
                long = min(whole, then - at)
                live.add_clip(track, f"{title} - {NAME}", audio, rel, at, 0.0, long, [(0.0, 0.0), (audio.seconds, whole)], pitch,
                              fades=(0.0, 0.0 if long == whole else min(1.0, long / 2)), label=label, loop={"warp": sb.COMPLEX})
            live.in_order(track)
