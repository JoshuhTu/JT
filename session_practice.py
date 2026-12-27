"""A practice song, for somebody who has no multitracks yet. Used by session_app.py.

Every sound in it is worked out here, so it belongs to nobody and can go anywhere. It's 32 bars in D at 72 BPM.
"""
import array
import functools
import math
import os
import random
import wave
from concurrent.futures import ThreadPoolExecutor
from itertools import accumulate, repeat
from operator import add, mul

NAME, BPM, RATE = "Practice Song", 72, 44100
SECTIONS = [("Intro", 4), ("Verse 1", 8), ("Chorus", 8), ("Bridge", 8), ("Ending", 4)]
BEAT = round(RATE * 60 / BPM)
BAR = 4 * BEAT
CHORDS = {"D": (50, 57, 62, 66), "G": (43, 59, 62, 67), "Bm": (47, 59, 62, 66), "A": (45, 57, 61, 64)}      # the bass note first
ROUND = {"Intro": ("D", "G"), "Verse 1": ("D", "Bm", "G", "A"), "Chorus": ("G", "D", "A", "Bm"), "Bridge": ("Bm", "G"), "Ending": ("G", "D")}


@functools.lru_cache(None)
def shape(size, attack, fall):
    """How loud a note is at each sample, from start to end."""
    rise, end = max(1, round(attack * RATE)), round(0.02 * RATE)
    out = list(accumulate(repeat(math.exp(-1 / (fall * RATE)), size - 1), mul, initial=1.0)) if fall else [1.0] * size
    for i in range(min(rise, size)):
        out[i] *= i / rise
    for i in range(min(end, size)):
        out[-1 - i] *= i / end
    return out


@functools.lru_cache(None)
def note(pitch, beats, tones, attack=0.01, fall=0.0):
    """One note. `tones` are the loudness of each overtone, `fall` is how many seconds until it has mostly died away."""
    size, wave_long = round(beats * BEAT), RATE / (440 * 2 ** ((pitch - 69) / 12))
    # Working out every sample is slow. A few dozen waves come out at almost a whole number of samples, so those repeat.
    many = min(range(20, 61), key=lambda n: abs(n * wave_long - round(n * wave_long)) / n)
    long = round(many * wave_long)
    turn = 2 * math.pi * many / long
    loop = [sum(v * math.sin(turn * k * i) for k, v in enumerate(tones, 1)) for i in range(min(long, size))]
    return list(map(mul, loop * (size // len(loop) + 1), shape(size, attack, fall)))


@functools.lru_cache(None)
def hit(kind):
    """One drum."""
    dice = random.Random(kind)                       # the same every time
    if kind == "kick":
        size, turn, out = round(0.35 * RATE), 0.0, []
        for i in range(size):
            turn += (45 + 110 * math.exp(-i / (0.03 * RATE))) / RATE
            out.append(math.sin(2 * math.pi * turn) * math.exp(-i / (0.11 * RATE)))
        return out
    size, slow = (round(0.22 * RATE), 0.05) if kind == "snare" else (round(0.06 * RATE), 0.012)
    out, last = [], 0.0
    for i in range(size):
        now = dice.uniform(-1, 1)
        body = 0.5 * math.sin(2 * math.pi * 185 * i / RATE) if kind == "snare" else 0
        out.append(((now if kind == "snare" else now - last) * 0.6 + body) * math.exp(-i / (slow * RATE)))
        last = now
    return out


def mixed(parts):
    """A bar from [(beat, sound, how loud)]."""
    bar = [0.0] * BAR
    for beat, sound, loud in parts:
        at = round(beat * BEAT)
        sound = sound[:BAR - at]
        bar[at:at + len(sound)] = map(add, bar[at:at + len(sound)], map(mul, sound, repeat(loud)))
    return array.array("h", map(int, map(mul, bar, repeat(32767 / max(1, max(bar), -min(bar))))))


def drums(section, chord, n):
    if section in ("Intro", "Ending"):
        return []
    full = section == "Chorus"
    out = [(b / 2, hit("hat"), 0.16 if b % 2 else 0.22) for b in range(8)] if section != "Bridge" else []
    out += [(b, hit("kick"), 0.8) for b in ((0, 2, 2.5) if full else (0, 2) if section != "Bridge" else (0, 1, 2, 3))]
    return out + ([(b, hit("snare"), 0.45) for b in (1, 3)] if section != "Bridge" else [])


def bass(section, chord, n):
    if section in ("Intro", "Bridge"):
        return []
    deep, tones = CHORDS[chord][0] - 12, (1, 0.5, 0.18)
    return [(b / 2, note(deep, 0.5, tones, 0.006, 0.5), 0.32) for b in range(8)] if section == "Chorus" else [(0, note(deep, 4, tones, 0.01, 2.2), 0.34)]


def pad(section, chord, n):
    return [(0, note(p, 4, (1, 0.35, 0.2, 0.1), 0.35), 0.075 if section == "Chorus" else 0.095) for p in CHORDS[chord][1:]]


def piano(section, chord, n):
    low, a, b, c = CHORDS[chord]
    tones = (1, 0.45, 0.25, 0.12, 0.06)
    if section in ("Intro", "Verse 1"):
        return [(i / 2, note(p + 12, 1, tones, 0.004, 0.55), 0.13) for i, p in enumerate((a, b, c, b, a, b, c, b)) if i < 7]
    return [(0, note(p, 4, tones, 0.004, 1.6), 0.11) for p in (low, a, b, c)] + [(2, note(p + 12, 2, tones, 0.004, 0.9), 0.07) for p in (a, b, c)]


def guitar(section, chord, n):
    if section not in ("Chorus", "Bridge"):
        return []
    top = CHORDS[chord][1:]
    return [(i * 0.75, note(top[i % 3] + 12, 0.75, (1, 0.7, 0.5, 0.3, 0.2, 0.1), 0.004, 0.35), 0.1) for i in range(5)]


STEMS = {"Drums": drums, "Bass": bass, "Synth Pad": pad, "Piano": piano, "Electric Guitar": guitar}


def stem(path, play):
    made, spare = {}, path.with_name(f".{path.stem}.part.wav")
    with wave.open(str(spare), "wb") as w:
        w.setparams((1, 2, RATE, 0, "NONE", ""))
        for name, bars in SECTIONS:
            for n in range(bars):
                chord = ROUND[name][n % len(ROUND[name])]
                parts = play(name, chord, n)
                same = tuple((beat, id(sound), loud) for beat, sound, loud in parts)      # many bars are the same as one before
                if same not in made:
                    made[same] = mixed(parts).tobytes()
                w.writeframes(made[same])
    os.replace(spare, path)


def write(songs):
    """Put it in the Songs folder, once. Returns its folder."""
    folder = songs / NAME
    if (folder / "song.txt").exists():
        return folder
    folder.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda x: stem(folder / f"{x[0]}.wav", x[1]), STEMS.items()))
    text = f"title: {NAME}\nbpm: {BPM}\ntime: 4/4\nkey: D\n\nSections:\n" + "".join(f"{name} {bars}\n" for name, bars in SECTIONS)
    (folder / "song.txt").write_text(text, encoding="utf-8")
    return folder
