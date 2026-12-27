"""Run with: python3 -m unittest

What rings on after a cut: measured in the sound itself, and where it goes in a set.
"""
import array
import gzip
import json
import math
import random
import unittest
import wave
from unittest import mock

import session_builder as sb
import session_rings as rings
from session_rings import CUT
from test_session_builder import TEMPLATE, Case, track

RATE = 8000
GROUP = '<GroupTrack Id="{0}"><Name><EffectiveName Value="{1}"/></Name><Color Value="3"/><TrackGroupId Value="-1"/></GroupTrack>'


def play(path, seconds, tone, rate=RATE):
    """A recording of tone(second)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, rate, 0, "NONE", ""))
        w.writeframes(array.array("h", [int(20000 * tone(i / rate)) for i in range(int(seconds * rate))]).tobytes())
    return path


def loud(d, a, b, rate=RATE):
    part = d[int(a * rate):int(b * rate)]
    return (sum(v * v for v in part) / len(part)) ** .5


def pitch(d, hz, rate=RATE):
    """How much of this tone is in it."""
    n = len(d)
    return math.hypot(sum(v * math.cos(6.2832 * hz * i / rate) for i, v in enumerate(d)), sum(v * math.sin(6.2832 * hz * i / rate) for i, v in enumerate(d))) * 2 / n


class Sound(Case):
    def tail(self, tone, at=4.0, cut=0.05, gain=1.0):
        file = rings.sound(play(self.dir / "x.wav", 9, tone))
        return rings.tail([(file, at, gain)], cut)

    def test_it_rings_with_what_was_there_and_not_with_what_comes_next(self):
        rate, left, right = self.tail(lambda t: .5 * math.sin(6.2832 * (440 if t < 4 else 700) * t))
        self.assertEqual((rate, len(left), len(right)), (RATE, int(3.05 * RATE), int(3.05 * RATE)))
        early = left[400:4400]
        self.assertGreater(pitch(early, 440), 20 * pitch(early, 700))        # the next section's note never gets in
        falls = [loud(left, a, a + .2) for a in (.1, .6, 1.1, 1.6, 2.1, 2.6)]
        self.assertEqual(falls, sorted(falls, reverse=True))
        self.assertGreater(falls[0], .02)
        self.assertLess(falls[0], .35)                                       # softer than the note was
        self.assertLess(max(map(abs, left[-20:])), 1e-4)                     # it ends in silence, so nothing ticks
        self.assertLess(abs(left[0]), 1e-3)

    def test_a_hit_just_before_the_cut_stays_out(self):
        hit = lambda t: .9 * math.sin(6.2832 * 900 * t) if t > 3.985 else .2 * math.sin(6.2832 * 440 * t)
        _, left, _ = self.tail(hit)
        self.assertGreater(pitch(left[400:4400], 440), 3 * pitch(left[400:4400], 900))

    def test_a_sound_that_dies_away_goes_on_as_it_was_recorded(self):
        crash = lambda t: .8 * math.sin(6.2832 * 500 * t) * math.exp(-1.5 * max(0, t - 3)) if t > 3 else 0
        _, left, _ = self.tail(crash)
        for a in (.1, .8, 1.5):
            got = loud(left, a, a + .1) * 2 ** .5 / (20000 / 32768)
            self.assertAlmostEqual(got / (.8 * math.exp(-1.5 * (1 + a))), 1, delta=.03)
        x = [crash(i / RATE) for i in range(7 * RATE)]
        self.assertEqual(rings.dying(x, RATE, 4 * RATE), 3 * RATE)
        held = [.5 * math.sin(6.2832 * (440 if i < 4 * RATE else 660) * i / RATE) for i in range(7 * RATE)]
        self.assertEqual(rings.dying(held, RATE, 4 * RATE), 0)               # as loud as before, so it's a new note

    def test_silence_and_level(self):
        self.assertIsNone(self.tail(lambda t: 0 if t < 4 else .5))
        note = lambda t: .4 * math.sin(6.2832 * 440 * t)
        whole, half = self.tail(note)[1], self.tail(note, gain=.5)[1]
        self.assertAlmostEqual(loud(half, .1, .6) / loud(whole, .1, .6), .5, places=3)
        self.assertFalse(rings.write(self.dir / "y.wav", [(rings.sound(play(self.dir / "z.wav", 9, lambda t: 0)), 4, 1)], .05))

    def test_noise_stays_in_step_with_its_level(self):
        random.seed(3)
        _, left, right = self.tail(lambda t: random.uniform(-.5, .5))
        was = 20000 / 32768 * .5 / 3 ** .5
        for side in (left, right):
            self.assertAlmostEqual(20 * math.log10(loud(side, .05, .25) / was), -18, delta=4)     # much of white noise is too high for the room
        alike = sum(a * b for a, b in zip(left, right)) / (loud(left, 0, 3) * loud(right, 0, 3) * 3 * RATE)
        self.assertLess(abs(alike), .3)                                      # it's wide


class InASet(Case):
    def setUp(self):
        super().setUp()
        inside = lambda id, name, group: track(id, name).replace('<TrackGroupId Value="-1"/>', f'<TrackGroupId Value="{group}"/>')
        rows = GROUP.format(30, "DRUMS") + inside(10, "Drums", 30) + inside(15, "Kick", 30) + GROUP.format(31, "KEYS") + inside(16, "Keys", 31)
        (self.dir / "template.als").write_bytes(gzip.compress(TEMPLATE.replace(track(10, "Drums"), rows).encode()))
        self.text = "bpm: 120\nkey: E\nclick: none\ncues: none\ncount-in: 0\nSections:\nA 4\nB 4\nC 4\nD 4\n"

    def make(self, name, extra, silent=(), first=""):
        folder = self.dir / "Songs" / name
        for stem, hz in (("Drums", 500), ("Kick", 300), ("Keys", 440)):
            play(folder / f"{stem}.wav", 32, (lambda t: 0) if stem in silent else lambda t, hz=hz: .3 * math.sin(6.2832 * hz * t))
        (folder / "song.txt").write_text(first + self.text + extra, encoding="utf-8")
        return self.build(folder, name)

    def rows(self, root):
        """{(group, track): [(at, to, fade out, pitch)]}"""
        names = {t.get("Id"): t.find("Name/EffectiveName").get("Value") for t in root.find("LiveSet/Tracks") if t.tag != "ReturnTrack"}
        out = {}
        for t in root.find("LiveSet/Tracks"):
            home = t.find("TrackGroupId")
            clips = [(float(c.get("Time")), float(c.find("CurrentEnd").get("Value")), float(c.find("Fades/FadeOutLength").get("Value")),
                      int(c.find("PitchCoarse").get("Value"))) for c in t.iter("AudioClip")]
            if clips:
                out[names.get(home.get("Value") if home is not None else "", ""), names[t.get("Id")]] = clips
        return out


    def test_one_track_for_each_group(self):
        root = self.make("Cut", "Arrangement:\nA\nC\nB fade out 1 bar\nA\n", first="play in: G\n")
        rows = self.rows(root)
        self.assertEqual([x for x in rows if x[1] == "Ring out"], [("DRUMS", "Ring out"), ("KEYS", "Ring out")])
        names = [t.find("Name/EffectiveName").get("Value") for t in root.find("LiveSet/Tracks") if t.tag != "ReturnTrack"]
        self.assertEqual(names[:7], ["DRUMS", "Drums", "Kick", "Ring out", "KEYS", "Keys", "Ring out"])
        # Three seconds are six beats here. B has a fade of its own, so nothing rings after that.
        spots = [(16 - CUT, 22, 0), (32 - CUT, 38, 0), (64 - CUT, 70, 0)]
        self.assertEqual([tuple(round(v, 3) for v in x[:3]) for x in rows["DRUMS", "Ring out"]], spots)
        self.assertEqual({x[3] for x in rows["DRUMS", "Ring out"]}, {0})
        self.assertEqual({x[3] for x in rows["KEYS", "Ring out"]}, {3})      # it goes up with its stems
        self.assertEqual([x[2] for x in rows["DRUMS", "Drums"]], [CUT, CUT, 4, CUT])
        made = sorted(p.name for p in (self.dir / "Builds/Cut Project/Samples/Imported/Cut").glob("Ring out*"))
        self.assertEqual(len(made), 4, made)         # A is cut twice, and that's the same sound
        self.assertTrue(made[0].startswith("Ring out - DRUMS ") and made[-1].startswith("Ring out - KEYS "))

    def test_a_ring_makes_way_for_the_next(self):
        rows = self.rows(self.make("Short", "Arrangement:\nA play 1 bars\nC play 1 bars\nD\n"))
        self.assertEqual([tuple(round(v, 3) for v in x[:3]) for x in rows["DRUMS", "Ring out"]], [(4 - CUT, 8 - CUT, 1), (8 - CUT, 14, 0)])

    def test_what_stays_out_rings_too(self):
        rows = self.rows(self.make("Out", "Arrangement:\nA\nB without Keys\nC\nD\n"))
        self.assertNotIn(("DRUMS", "Ring out"), rows)
        self.assertEqual([round(x[0], 3) for x in rows["KEYS", "Ring out"]], [16 - CUT])

    def test_when_nothing_rings(self):
        self.assertEqual([x for x in self.rows(self.make("Quiet", "Arrangement:\nA\nC\nD\n", silent=("Keys",))) if x[1] == "Ring out"], [("DRUMS", "Ring out")])
        self.assertEqual([x for x in self.rows(self.make("Whole", "")) if x[1] == "Ring out"], [])
        (self.dir / "Sounds").mkdir()
        (self.dir / "Sounds/sounds.json").write_text(json.dumps({"rings": False}))
        rows = self.rows(self.make("Off", "Arrangement:\nA\nC\nD\n"))
        (self.dir / "Sounds/sounds.json").unlink()
        self.assertEqual(([x for x in rows if x[1] == "Ring out"], [x[2] for x in rows["DRUMS", "Drums"]]), ([], [1, 0]))
        with mock.patch.object(rings, "sound", lambda path: None):           # audio that can't be read here fades like before
            rows = self.rows(self.make("Closed", "Arrangement:\nA\nC\nD\n"))
        self.assertEqual(([x for x in rows if x[1] == "Ring out"], [x[2] for x in rows["DRUMS", "Drums"]]), ([], [1, 0]))

    def test_the_faders_count(self):
        def level(name, fader, on="true"):
            text = gzip.decompress((self.dir / "template.als").read_bytes()).decode()
            text = text.replace('<Volume><AutomationTarget Id="161"/>', f'<Speaker><Manual Value="{on}"/></Speaker><Volume><Manual Value="{fader}"/><AutomationTarget Id="161"/>')
            old = (self.dir / "template.als").read_bytes()
            (self.dir / "template.als").write_bytes(gzip.compress(text.encode()))
            self.make(name, "Arrangement:\nA\nC\nD\n")
            (self.dir / "template.als").write_bytes(old)
            found = list((self.dir / f"Builds/{name} Project/Samples/Imported/{name}").glob("Ring out - KEYS*"))
            if not found:
                return 0
            x = rings.sound(found[0])
            return loud(rings.part(x, 0, x.frames, x.rate)[0], .1, 1)
        self.assertAlmostEqual(level("Half", .5) / level("Full", 1), .5, places=2)
        self.assertEqual(level("Muted", 1, "false"), 0)


if __name__ == "__main__":
    unittest.main()
