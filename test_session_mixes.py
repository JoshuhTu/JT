"""Practice mixes: writing them down, putting them in their folder and stopping halfway."""
import array
import json
import shutil
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import session_mixes as mixes


def sound(seconds, level=1000):
    return array.array("h", [level, -level] * int(48000 * seconds)).tobytes()


class Practice(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.mixes = mixes.Mixes()
        self.addCleanup(self.mixes.stop)
        patch = mock.patch.object(mixes, "squeeze", lambda wav: wav)      # they stay WAV files, which I can look into
        patch.start()
        self.addCleanup(patch.stop)

    def make(self, goal, *songs, seconds=.1):
        n = self.mixes.begin(goal)
        for names in songs:
            self.mixes.open(n, 48000, list(names))
            for k in range(len(names)):
                self.mixes.pour(n, k, sound(seconds, 1000 + k))
                self.mixes.pour(n, k, sound(seconds, 2000 + k))
            self.mixes.close(n)
        return self.mixes.finish(n)

    def files(self, folder):
        return sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file() and p.name != mixes.LIST)

    def test_a_folder_for_every_player(self):
        goal = self.dir / "Practice Mixes/Sunday"
        made = self.make(goal, ["Drums/1 Way Maker - Drums louder", "Keys/1 Way Maker - Keys louder"], ["Drums/2 Praise - Drums louder"])
        self.assertEqual(self.files(goal), ["Drums/1 Way Maker - Drums louder.wav", "Drums/2 Praise - Drums louder.wav", "Keys/1 Way Maker - Keys louder.wav"])
        self.assertEqual({str(p.relative_to(goal)) for p in made}, set(self.files(goal)))
        with wave.open(str(goal / "Keys/1 Way Maker - Keys louder.wav")) as w:
            self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()), (2, 2, 48000, 9600))
            got = array.array("h", w.readframes(9600))
        self.assertEqual((got[0], got[1], got[9599], got[-2]), (1001, -1001, -1001, 2001))

    def test_a_new_batch_takes_the_place_of_the_last_one(self):
        goal = self.dir / "Practice Mixes/Sunday"
        self.make(goal, ["Drums/1 A", "Bass/1 A"], ["Drums/2 B"])
        (goal / "Drums/My notes.txt").write_text("mine")
        (goal / "Drums/2 B.wav").write_bytes(b"I changed this one")
        self.make(goal, ["Drums/1 B"])
        self.assertEqual(self.files(goal), ["Drums/1 B.wav", "Drums/2 B.wav", "Drums/My notes.txt"])
        self.assertFalse((goal / "Bass").exists())
        self.assertEqual((goal / "Drums/2 B.wav").read_bytes(), b"I changed this one")

    def test_songs_share_a_folder(self):
        goal = self.dir / "Practice Mixes"
        self.make(goal, ["A - Drums louder", "A - no Drums"])
        self.make(goal, ["B - Drums louder"])
        first = (goal / "A - Drums louder.wav").stat().st_size
        self.make(goal, ["A - Drums louder"], seconds=.2)
        self.assertEqual(self.files(goal), ["A - Drums louder.wav", "A - no Drums.wav", "B - Drums louder.wav"])
        self.assertGreater((goal / "A - Drums louder.wav").stat().st_size, first)
        (goal / "A - Drums louder.wav").write_bytes(b"mine now")
        self.make(goal, ["A - Drums louder"])
        self.assertEqual((goal / "A - Drums louder.wav").read_bytes(), b"mine now")
        self.assertIn("A - Drums louder 2.wav", self.files(goal))

    def test_stopping_leaves_nothing(self):
        goal = self.dir / "Practice Mixes"
        n = self.mixes.begin(goal)
        self.mixes.open(n, 48000, ["A"])
        self.mixes.pour(n, 0, sound(.1))
        spare = Path(self.mixes.spare.name)
        self.mixes.stop()
        self.assertFalse(goal.exists() or spare.exists())
        with self.assertRaises(mixes.Trouble):
            self.mixes.pour(n, 0, sound(.1))
        n = self.mixes.begin(goal)
        self.mixes.begin(goal)                       # another window starts over
        with self.assertRaises(mixes.Trouble):
            self.mixes.open(n, 48000, ["A"])

    def test_names_stay_inside_the_folder(self):
        goal = self.dir / "Practice Mixes/Sunday"
        self.make(goal, ["../../../out", "..", "AC/DC/x: y", "Same/a", "same/A"])
        self.assertEqual(sorted(f.lower() for f in self.files(goal)),      # on a Mac, Same and same are one folder
                         ["ac/dc x y.wav", "same/a 2.wav", "same/a.wav", "untitled.wav", "untitled/out.wav"])
        self.assertTrue(all(goal.resolve() in p.resolve().parents for p in goal.rglob("*")))      # a Mac's temporary folder is a link
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["Practice Mixes"])
        (goal / mixes.LIST).write_text(json.dumps({"../../keep.txt": [4, 0], "/etc/hosts": [1, 1]}))
        (self.dir / "keep.txt").write_text("keep")
        self.make(goal, ["a"])
        self.assertTrue((self.dir / "keep.txt").exists())

    def test_what_it_refuses(self):
        n = self.mixes.begin(self.dir / "x")
        for rate, names in ((48000, []), ("48000", ["a"]), (10, ["a"]), (48000, "a"), (48000, ["a"] * 999)):
            with self.assertRaises(mixes.Trouble):
                self.mixes.open(n, rate, names)
        self.mixes.open(n, 48000, ["a"])
        for k, data in ((1, b"1234"), (-1, b"1234"), (0, b"123")):
            with self.assertRaises(mixes.Trouble):
                self.mixes.pour(n, k, data)


class Squeezing(unittest.TestCase):
    def test_it_gets_smaller_where_it_can(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "a.b.wav"
            with wave.open(str(path), "wb") as w:
                w.setnchannels(2), w.setsampwidth(2), w.setframerate(44100)
                w.writeframes(sound(2))
            was, out = path.stat().st_size, mixes.squeeze(path)
            self.assertEqual([p.name for p in Path(d).iterdir()], [out.name])
            if mixes.sys.platform == "darwin" or shutil.which("ffmpeg"):
                self.assertEqual(out.name, "a.b.m4a")
                self.assertLess(out.stat().st_size, was / 3)
                self.assertIn(b"ftyp", out.read_bytes()[:12])


if __name__ == "__main__":
    unittest.main()
