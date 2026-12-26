"""Timecode for lights and video: where each song starts, and the LTC sound itself.

LTC is timecode as audio (SMPTE 12M). A frame is 80 bits. The level flips at the
start of every bit, and again in the middle of a 1, so it reads the same at any
volume, upside down, and a bit faster or slower.
"""
import dataclasses
import functools
import re
import wave
from fractions import Fraction

import session_builder as sb

# What the app calls it: (frames it counts to, frames in a real second, drops numbers)
RATES = {"24": (24, Fraction(24), False), "25": (25, Fraction(25), False),
         "29.97": (30, Fraction(30000, 1001), True), "30": (30, Fraction(30), False)}
LEVEL = 0.5                      # -6 dB: loud enough for any reader, without clipping
EDGE = 2.4                       # samples a flip takes, about the 40 microseconds SMPTE asks for
START = re.compile(r"(\d{1,2})(?:[:;.](\d{2})[:;.](\d{2})(?:[:;.](\d{2}))?)?")


def parse(text, where=""):
    """'5' or '05:00:00:00' as '05:00:00:00'. 'none' is a song without timecode, and '' gets the next hour."""
    text = text.strip()
    if text.lower() in ("", "none"):
        return text.lower()
    m = START.fullmatch(text)
    parts = [int(x or 0) for x in m.groups()] if m else [99]
    if parts[0] > 23 or parts[1] > 59 or parts[2] > 59 or parts[3] > 23:
        raise sb.BuildError(f"{where}: 'timecode' should be the time the song starts at, like 05:00:00:00, or none.")
    return ":".join(f"{x:02d}" for x in parts)


def frame_at(start, rate):
    """How many frames after midnight this time is."""
    count, _, drop = RATES[rate]
    h, m, s, f = map(int, start.split(":"))
    if drop and s == 0 and f < 2 and m % 10:         # those two numbers don't exist
        f = 2
    minutes = h * 60 + m
    return (minutes * 60 + s) * count + f - (2 * (minutes - minutes // 10) if drop else 0)


def time_of(frame, rate):
    """(hours, minutes, seconds, frames)"""
    count, _, drop = RATES[rate]
    if drop:                                         # numbers 0 and 1 are skipped each minute, but not each tenth
        tens, rest = divmod(frame, 17982)
        frame += 18 * tens + 2 * max(0, (rest - 2) // 1798)
    s, f = divmod(frame, count)
    return s // 3600 % 24, s // 60 % 60, s % 60, f


def nibbles(h, m, s, f, rate):
    """The 80 bits of one frame, four at a time, the first bit lowest."""
    count, _, drop = RATES[rate]
    out = [f % 10, 0, f // 10 | drop << 2, 0, s % 10, 0, s // 10, 0,
           m % 10, 0, m // 10, 0, h % 10, 0, h // 10, 0, 0b1100, 0b1111, 0b1111, 0b1011]
    if sum(bin(x).count("1") for x in out) % 2:      # so that every frame starts with the same flip
        out[14 if count == 25 else 6] |= 0b1000
    return out


@functools.lru_cache(maxsize=None)
def wave_of(value, high, late, num, den):
    """(four bits as 16-bit samples, whether they end high). They start `late`/`den` of a sample after a whole one."""
    begin, half = Fraction(late, den), Fraction(num, den) / 8
    flips, at = [], begin
    for bit in range(4):
        flips.append(float(at))
        if value >> bit & 1:
            flips.append(float(at + half))
        at += 2 * half
    out, k, level = bytearray(), 0, 1 if high else -1
    for n in range(-(-late // den), -(-(late + num) // den)):
        while k < len(flips) and flips[k] <= n:
            level, k = -level, k + 1
        done = min(1.0, (n - flips[k - 1]) / EDGE) if k else 1.0
        out += int(32767 * LEVEL * level * (2 * done - 1)).to_bytes(2, "little", signed=True)
    return bytes(out), level > 0


def write_ltc(path, start, rate, seconds):
    """A WAV with this much timecode."""
    step = Fraction(sb.RATE) / RATES[rate][1] / 20   # samples in four bits
    num, den = step.numerator, step.denominator
    first, high, spot = frame_at(start, rate), False, 0
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, sb.RATE, 0, "NONE", ""))
        parts = []
        for k in range(int(seconds * RATES[rate][1]) + 2):
            for value in nibbles(*time_of(first + k, rate), rate):
                sound, high = wave_of(value, high, spot % den, num, den)
                parts.append(sound)
                spot += num
            if len(parts) > 20000:
                w.writeframesraw(b"".join(parts))
                parts = []
        w.writeframes(b"".join(parts))


def starts(own):
    """The time each song starts at, from the ones you gave: 01:00:00:00 for the first, 02:00:00:00 for the second."""
    hours = {int(x[:2]) for x in own if x[:1].isdigit()}
    spare, out = [h for h in [*range(len(own) + 1, 24), 0] if h not in hours], []
    for n, x in enumerate(own, 1):
        if not x:
            hour = spare.pop(0) if n % 24 in hours and spare else n % 24     # another song asked for this one
            x = f"{hour:02d}:00:00:00"
        out.append("" if x == "none" else x)
    return out


def give_starts(songs, notes):
    """The songs with the time each one starts at."""
    songs = [dataclasses.replace(s, starts=x) for s, x in zip(songs, starts([s.timecode for s in songs]))]
    taken = []
    for song in songs:
        if not song.starts:
            continue
        begin = frame_at(song.starts, "25") / 25
        # A tempo change can only make it shorter than this.
        end = begin + sum(s.beats for s in sb.rearrange(song)[0].sections) * 60 / min(b for _, b in song.tempos)
        clash = next((other for a, b, other in taken if begin < b and a < end), None)
        if clash:
            notes.append(f"{song.title}: its timecode runs into {clash}'s, so your lights can't tell them apart."
                         if clash != song.title else f"{clash}: it's in the set twice with the same timecode.")
        taken.append((begin, end, song.title))
    return songs
