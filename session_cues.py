"""Find the spoken cues in a song's guide track, and cut them out. Used by session_app.py.

A guide says each section's name in the bar before it, on the first beat, and may add
something like "Drums in" half a bar later. A count-in goes 1, 2, the first section, 2, 3, 4.
"""
import array
import collections
import operator
import re
import sys
import tempfile
import wave
from dataclasses import dataclass, field

import session_builder as sb

STEP = .005                      # seconds in each point of a sound's outline
SLOW = 4000                      # samples a second, for telling whether two sounds are the same
PAUSE, SHORT = .16, .15          # a new cue starts after this much quiet; anything shorter isn't one
MOST = 30 * 60                   # seconds of one recording to listen to
LONG = 1.15                      # seconds; longer than this is probably two cues that run together


@dataclass
class Take:
    """One cue in the guide."""
    start: float                 # seconds in the file
    end: float
    name: str = ""
    place: str = ""              # where the song has it
    on: float = None             # the beat it belongs on, in seconds, when that's known
    shape: list = field(default_factory=list)
    slow: list = field(default_factory=list)


# ------------------------------------------------------------ sound

def samples_of(raw, size):
    """Frames as 16-bit samples, every channel."""
    if size == 1:
        return array.array("h", ((v - 128) << 8 for v in raw))
    out = bytearray(len(raw) // size * 2)
    out[0::2], out[1::2] = raw[size - 2::size], raw[size - 1::size]
    out = array.array("h", bytes(out))
    if sys.byteorder == "big":
        out.byteswap()
    return out


def outline(samples, rate, channels):
    """How loud it is at every STEP."""
    spots = [round(k * STEP * rate) * channels for k in range(int(len(samples) / channels / rate / STEP) + 1)]
    return [max(max(x), -min(x)) for a, b in zip(spots, spots[1:]) for x in [samples[a:b]]]


def slowed(samples, rate, channels):
    """The same sound at SLOW, one channel."""
    spots = [round(k * rate / SLOW) * channels for k in range(int(len(samples) / channels / rate * SLOW) + 1)]
    return [sum(samples[a:b]) / (b - a) for a, b in zip(spots, spots[1:])]


def closest(a, b, reach):
    """How alike two rows of numbers are at their best fit, up to 1. The second may start `reach` points earlier or later."""
    best = 0
    for shift in range(-reach, reach + 1):
        x, y = a[max(0, shift):], b[max(0, -shift):]
        size = (sum(map(operator.mul, x[:len(y)], x)) * sum(map(operator.mul, y[:len(x)], y))) ** .5
        best = max(best, sum(map(operator.mul, x, y)) / size if size else 0)
    return best


def same(a, b):
    """Whether two takes are one recording. The outline rules most out, and the sound itself settles it."""
    loud = closest(a.shape, b.shape, 4) if abs(len(a.shape) - len(b.shape)) <= 12 else 0
    return loud > .95 and closest(a.slow, b.slow, SLOW // 100) > (.25 if loud > .99 else .7)


def known(path):
    """A recording of one cue, to compare with. None if it can't be read."""
    try:
        with tempfile.TemporaryDirectory() as tmp, wave.open(str(sb.as_wav(path, tmp)), "rb") as w:
            rate, channels = w.getframerate(), w.getnchannels()
            samples = samples_of(w.readframes(min(w.getnframes(), 4 * rate)), w.getsampwidth())
    except (sb.BuildError, OSError):
        return None
    shape = outline(samples, rate, channels)
    heard = [i for i, v in enumerate(shape) if v > max(shape) * .02]
    if not heard:
        return None
    a, b = heard[0], heard[-1] + 1
    cut = samples[round(a * STEP * rate) * channels:round(b * STEP * rate) * channels]
    return Take(0, 0, shape=shape[a:b], slow=slowed(cut, rate, channels))


# ------------------------------------------------------------ the guide

def guide_of(folder):
    """(the song, its guide track)"""
    song = sb.read_song(folder, alone=True)
    found = [p for stems in (song.stems, sb.find_stems(folder)) for n, p in stems if sb.kind(n) == "cues"]
    if not found:
        raise sb.BuildError(f"{song.title} has no guide track to cut.")
    return song, found[0]


def heard(path, what):
    """(its samples, rate, channels, outline, how loud it gets, [[from, to]] of what's between two quiet moments)"""
    with tempfile.TemporaryDirectory() as tmp, wave.open(str(sb.as_wav(path, tmp)), "rb") as w:
        rate, channels = w.getframerate(), w.getnchannels()
        if w.getnframes() > MOST * rate:
            raise sb.BuildError(f"{what} is longer than {MOST // 60} minutes. Cut it into shorter files first.")
        samples = samples_of(w.readframes(w.getnframes()), w.getsampwidth())
    shape = outline(samples, rate, channels)
    top = max(shape, default=0)
    if top < 30:
        raise sb.BuildError(f"{what} is silent.")
    spoken, last = [], -9999
    for i, v in enumerate(shape):
        if v > top * .02:
            if i - last > PAUSE / STEP:
                spoken.append([i, i])
            last = spoken[-1][1] = i
    return samples, rate, channels, shape, top, spoken


def named(names, takes):
    """Name the takes of a recording by its file: 'Selah.wav' is one cue, and 'Count 1-4.wav' or '1 2 3 4.wav' are numbers."""
    called = sb.cue_called(names)
    if len(takes) == 1:
        takes[0].name = called if sb.is_cue(called) else re.sub(r"\s+", " ", called.replace("_", " ")).strip()
        return
    numbers = [int(n) for n in re.findall(r"(?<![\d.])\d{1,2}(?![\d.])", names)]
    if len(numbers) != len(takes) or numbers != sorted(set(numbers)):
        numbers = range(1, len(takes) + 1) if re.search(r"(?i)count|number", names) else []
    for take, n in zip(takes, numbers):
        if 1 <= n <= len(sb.NUMBERS):
            take.name = str(n)


def look_in(path, mine=()):
    """The cues in any recording, each once: one you made yourself, or a guide without its song."""
    samples, rate, channels, shape, _, spoken = heard(path, path.name)
    takes = []
    for i, j in spoken:
        if (j + 1 - i) * STEP >= SHORT:
            x, y = (round(k * STEP * rate) * channels for k in (i, j + 1))
            takes.append(Take(i * STEP, (j + 1) * STEP, shape=shape[i:j + 1], slow=slowed(samples[x:y], rate, channels)))
    named(path.stem, takes)
    return sorted(once(takes, [(n, k) for n, p in mine for k in [known(p)] if k]), key=lambda t: t.start)


def look(folder, mine=()):
    """The cues in a song's guide, each once. `mine` is [(name, file)] of the ones you have."""
    song, path = guide_of(folder)
    samples, rate, channels, shape, top, spoken = heard(path, f"The guide of {song.title}")
    scale = song.original_bpm / song.bpm
    lead, first = sb.lead_in(song, scale)
    beats = sb.tempo_markers(song.tempos, sum(s.beats for s in song.sections), scale, lead, first)
    if lead > 0 and first > 0:
        beats.insert(0, (0.0, 0.0))
    at, before, spots, halves = first, song.sections[0], [], []
    for s in song.sections:
        bar = sb.bar_beats(before.sig)
        spots.append((at - bar, bar, s.name))        # the beat its cue is on, in the bar before it
        halves += [at + k * sb.bar_beats(s.sig) / 2 for k in range(round(s.beats / sb.bar_beats(s.sig) * 2))]
        at, before = at + s.beats, s
    clock = lambda beat: sb.seconds_at(beats, beat)
    joints = [clock(x) for x in halves]
    near = max(.4, .3 * song.original_bpm / 60)      # beats; a long name may start early

    takes = []
    for i, j in spoken:
        parts = split(shape, i, j + 1, joints)
        if len(parts) == 1 and (j + 1 - i) * STEP > LONG and abs(sb.content_beat(beats, i * STEP) - spots[0][0]) <= near:
            continue                                 # "Intro, 2, 3, 4" in one breath
        for i, j in parts:
            while i < j and shape[i] <= top * .02:
                i += 1
            while i < j and shape[j - 1] <= top * .02:
                j -= 1
            if (j - i) * STEP < SHORT:
                continue
            take, beat = Take(i * STEP, j * STEP), sb.content_beat(beats, i * STEP)
            spot = next((s for s in spots if abs(beat - s[0]) <= near), None)
            coming = next((s for s in spots if s[0] + s[1] > beat + near), None)
            take.place = f"before {coming[2]}" if coming else "at the end"
            if spot:
                take.name, take.on = spot[2], clock(spot[0])
            elif beat < first:
                counted(take, beat, spots[0], song.sections[0].sig, clock)
            x, y = (round(k * STEP * rate) * channels for k in (i, j))
            take.shape, take.slow = shape[i:j], slowed(samples[x:y], rate, channels)
            takes.append(take)
    return sorted(once(takes, [(n, k) for n, p in mine for k in [known(p)] if k]), key=lambda t: t.start), path


def split(shape, i, j, joints):
    """[(from, to)]: something long is two cues, the second of them on a half bar after a quiet moment."""
    if (j - i) * STEP <= LONG:
        return [(i, j)]
    top, edge = max(shape[i:j]), round(2 * SHORT / STEP)
    for joint in joints:
        x, y = (round(t / STEP) for t in (joint - .1, joint + .2))
        spots = range(max(x, i + edge), min(y, j - edge))
        after = lambda k: shape[k] / (max(shape[k:k + 8]) + 1)
        k = min(spots, key=after, default=None)
        if k is not None and after(k) < .2 and shape[k] < top * .1:
            return [(i, k)] + split(shape, k, j, joints)
    return [(i, j)]


def counted(take, beat, spot, sig, clock):
    """The number a count-in says on this beat: 1 and 2 in one bar, then the section's name, 2, 3, 4."""
    start, bar, _ = spot
    after, half = beat - start, bar / 2
    if after > 0 and sig[1] == 4:
        n = round(after)
        ok, take_on = 0 < n < sig[0] and abs(after - n) < .3, start + n
        n += 1
    else:
        n = round((after + bar) / half)
        ok, take_on = n in (0, 1) and abs(after + bar - n * half) < .3, start - bar + n * half
        n += 1
    if ok and take.end - take.start < .8:
        take.name, take.on = str(n), clock(take_on)


def once(takes, mine):
    """Each cue once, under one name. A sound you already have goes by the name it has there."""
    groups = []
    for t in takes:
        group = next((g for g in groups if same(g[0], t)), None)
        groups.append([t]) if group is None else group.append(t)
    named, rest = {}, []
    for g in groups:
        heard = next((n for n, k in mine if same(k, g[0])), "")
        votes = collections.Counter(t.name for t in g if t.name)
        name = heard or (votes.most_common(1)[0][0] if votes else "")
        # With a name that comes up in more than one form, the one that's used most is the cleanest, then the shortest.
        rank = (bool(heard), len(g), g[0].start - g[0].end)
        pick = next((t for t in g if t.name == name), g[0])
        pick.name = name
        if not name:
            rest.append(pick)
        elif sb.squash(name) not in named or rank > named[sb.squash(name)][0]:
            named[sb.squash(name)] = rank, pick
    return [t for _, t in named.values()] + rest


def cut(path, take, out):
    """Save one cue as a file of its own, starting on its beat so that it stays in time."""
    with tempfile.TemporaryDirectory() as tmp, wave.open(str(sb.as_wav(path, tmp)), "rb") as w:
        rate, channels = w.getframerate(), w.getnchannels()
        start = take.on if take.on is not None and 0 <= take.start - take.on < .05 else max(0, take.start - .01)
        first = round(start * rate)
        w.setpos(min(first, w.getnframes()))
        samples = samples_of(w.readframes(round((take.end + .03) * rate) - first), w.getsampwidth())
    frames = len(samples) // channels
    for long, at in ((.003, lambda i: i), (.03, lambda i: frames - 1 - i)):      # no clicks at the ends
        size = min(frames, round(long * rate))
        for i in range(size):
            for c in range(channels):
                k = at(i) * channels + c
                samples[k] = samples[k] * i // size
    if sys.byteorder == "big":
        samples.byteswap()
    with wave.open(str(out), "wb") as w:
        w.setparams((channels, 2, rate, 0, "NONE", ""))
        w.writeframes(samples.tobytes())
