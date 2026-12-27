#!/usr/bin/env python3
"""Make a small Session Builder folder to test the Mac app with: python3 mac/practice.py <folder>"""
import gzip
import math
import sys
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from test_session_builder import TEMPLATE  # noqa: E402


def tone(path, pitch, seconds=24, rate=44100):
    path.parent.mkdir(parents=True, exist_ok=True)
    cycle = b"".join(int(6000 * math.sin(2 * math.pi * n * pitch / rate)).to_bytes(2, "little", signed=True) for n in range(rate))
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, rate, 0, "NONE", ""))
        w.writeframes(cycle * seconds)


def main(base):
    base.mkdir(parents=True, exist_ok=True)
    with gzip.open(base / "template.als", "wb") as f:
        f.write(TEMPLATE.encode())
    for name, key, bpm in (("Grace", "D", 80), ("Hope", "E", 100)):
        song = base / "Songs" / name
        for n, stem in enumerate(("Drums", "Bass", "Keys")):
            tone(song / f"{stem}.wav", (110, 147, 220)[n])
        (song / "song.txt").write_text(f"title: {name}\nbpm: {bpm}\ntime: 4/4\nkey: {key}\n\nSections:\nIntro 2\nVerse 1 2\nChorus 4\n")
    (base / "Setlists").mkdir(exist_ok=True)
    (base / "Setlists" / "Sunday.txt").write_text("Grace\nHope\n")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
