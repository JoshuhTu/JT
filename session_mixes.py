"""Practice mixes: one audio file for every player, with their own part louder or taken out.

The window does the mixing, because it already plays the songs in the key and tempo you picked (see `record` in
app/index.html). It sends the sound here in pieces. This file writes them down, squeezes them into M4A files, and
puts those in their folder once all of them are there, so a mix you stop halfway leaves nothing behind.

    mixes = Mixes()
    n = mixes.begin(Path("Setlist Builds/Practice Mixes/Sunday"))
    mixes.open(n, 48000, ["Drums/1 Way Maker - Drums louder"])
    mixes.pour(n, 0, b"...")        # 16-bit stereo, as often as it takes
    mixes.close(n)                  # once for every song
    mixes.finish(n)                 # the folder they're in
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

LIST = ".practice mixes.json"          # in the folder: what I put there, so I only ever replace files of my own
MOST = 200                             # files of one song


class Trouble(ValueError):
    """Something to tell the person who's making them."""


def tidy(name):
    """A name that's fine as a file or a folder."""
    return re.sub(r"\s+", " ", re.sub(r'[/:\\\x00-\x1f<>"|?*]', " ", name)).strip(" .")[:120].strip(" .") or "Untitled"


def squeeze(wav):
    """An M4A of it, a tenth of the size, or the WAV itself where nothing here can make one."""
    out = wav.with_suffix(".m4a")
    how = ["afconvert", "-f", "m4af", "-d", "aac", "-b", "192000", str(wav), str(out)] if sys.platform == "darwin" else \
          ["ffmpeg", "-v", "error", "-y", "-i", str(wav), "-c:a", "aac", "-b:a", "192k", str(out)]
    try:
        subprocess.run(how, capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        out.unlink(missing_ok=True)
        return wav
    wav.unlink()
    return out


def stamp(path):
    about = path.stat()
    return [about.st_size, int(about.st_mtime)]


class Mixes:
    """One batch at a time: a new one takes the place of one that was left halfway."""

    def __init__(self):
        self.n, self.spare, self.goal, self.files, self.names = 0, None, None, [], []

    def begin(self, goal):
        self.stop()
        self.n, self.goal, self.spare = self.n + 1, Path(goal), tempfile.TemporaryDirectory(prefix="practice-")
        return self.n

    def mine(self, n):
        if n != self.n or not self.spare:
            raise Trouble("Those mixes were stopped. Make them again.")
        return Path(self.spare.name)

    def open(self, n, rate, names):
        """The files of the next song. A name can have one folder in front of it."""
        base = self.mine(n)
        if self.files or not isinstance(rate, int) or not 8000 <= rate <= 192000 or not isinstance(names, list) or not 0 < len(names) <= MOST:
            raise Trouble("I can't make those mixes.")
        for name in names:
            path = base.joinpath(*[tidy(part) for part in str(name).split("/", 1)])
            called, k = path.name, 2
            path = path.with_name(called + ".wav")
            while str(path).lower() in self.names:           # two songs with one name
                path, k = path.with_name(f"{called} {k}.wav"), k + 1
            self.names.append(str(path).lower())
            path.parent.mkdir(exist_ok=True)
            out = wave.open(str(path), "wb")
            out.setnchannels(2)
            out.setsampwidth(2)
            out.setframerate(rate)
            self.files.append((path, out))
        return {"files": len(self.files)}

    def pour(self, n, k, data):
        self.mine(n)
        if not 0 <= k < len(self.files) or len(data) % 4:
            raise Trouble("That sound didn't come in whole. Make the mixes again.")
        self.files[k][1].writeframesraw(data if sys.byteorder == "little" else swapped(data))
        return {}

    def close(self, n):
        self.mine(n)
        for _, out in self.files:
            out.close()
        with ThreadPoolExecutor(4) as hands:
            list(hands.map(squeeze, [path for path, _ in self.files]))
        self.files = []
        return {}

    def finish(self, n):
        """Move them to their folder. The ones I put there before make way, unless you changed them."""
        base = self.mine(n)
        self.goal.mkdir(parents=True, exist_ok=True)
        try:
            had = json.loads((self.goal / LIST).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            had = {}
        new = {str(p.relative_to(base)): p for p in sorted(base.rglob("*")) if p.is_file()}
        batch = {name.rsplit(".", 1)[0] for name in new}
        keep = {}
        for name, was in (had.items() if isinstance(had, dict) else ()):
            old = self.goal / name
            if ".." in Path(name).parts or Path(name).is_absolute() or not old.is_file() or old.is_symlink():
                continue
            if self.goal.name == "Practice Mixes" and name.rsplit(".", 1)[0] not in batch:
                keep[name] = was                             # another song's, in the folder they share
            elif stamp(old) == was:
                old.unlink()
                if old.parent != self.goal and not any(old.parent.iterdir()):
                    old.parent.rmdir()
        made = []
        for name, path in new.items():
            goal, k = self.goal / name, 2
            goal.parent.mkdir(parents=True, exist_ok=True)
            while goal.exists():
                goal, k = goal.with_name(f"{Path(name).stem} {k}{path.suffix}"), k + 1
            shutil.move(str(path), str(goal))
            made.append(goal)
            keep[str(goal.relative_to(self.goal))] = stamp(goal)
        (self.goal / LIST).write_text(json.dumps(keep, indent=1, ensure_ascii=False), encoding="utf-8")
        self.stop()
        return made

    def stop(self):
        for _, out in self.files:
            try:
                out.close()
            except (OSError, wave.Error):
                pass
        self.files, self.names = [], []
        if self.spare:
            self.spare.cleanup()
            self.spare = None


def swapped(data):
    import array
    got = array.array("h", data)
    got.byteswap()
    return got.tobytes()
