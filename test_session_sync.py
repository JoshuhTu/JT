"""Run with: python3 -m unittest

The sets here are changed the way Live would save them, but Live itself isn't
involved. The main check: syncing an untouched set must give what building the
new setlist from scratch gives.
"""
import copy
import gzip
import json
import math
import random
import shutil
import unittest
import unittest.mock
import xml.etree.ElementTree as ET
from pathlib import Path

import session_app as app
import session_builder as sb
import session_sync as sync
from test_session_builder import CLIP, TEMPLATE, Case, track
from test_session_rings import play

SONGS = {
    "Ant": ("loop: 4 bars\nbpm: 120\nkey: C\nSections:\nIntro 2\nVerse 4\nChorus 4\nOutro 2\n", ("Bass.wav", "Keys.wav", "Drums.wav")),
    "Bee": ("loop: none\nbpm: 90\nkey: E\nclick: pack\nSections:\nVerse 4\nChorus 4 @96\nVerse 4\nEnd 2\n",
            ("Bass.wav", "Drums.wav", "Click.wav")),
    "Cat": ("loop: none\nbpm: 70\ntime: 6/8\nkey: Am\ncount-in: 2\ntranspose: 1\nSections:\nVerse 4\nBridge 2 4/4\nChorus 4\n",
            ("Bass.wav", "Loop.wav", "Guide.wav")),
}


class Base(Case):
    tempo = True

    def setUp(self):
        super().setUp()
        self.template = self.dir / "template.als"
        if self.tempo:
            extra = track(30, "TEMPO") + "<ReturnTrack"
            self.template.write_bytes(gzip.compress(TEMPLATE.replace("<ReturnTrack", extra, 1).encode()))
        for name, (text, stems) in SONGS.items():
            self.song(name, text, stems, seconds=40)
        self.count = 0

    def make(self, text, name="Set"):
        self.count += 1
        log, songs = {}, sb.read_setlist(None, self.dir / "Songs", text)
        als, _ = sb.build(songs, name, self.template, self.dir / "Cues", self.dir / f"Out{self.count}", log)
        sync.remember(als, name, text, songs, log)
        return als

    def sync(self, als, text, **more):
        got = sync.sync(als, text, "Set", self.dir / "Songs", self.template, self.dir / "Cues", **more)
        if "notes" in got:
            self.check_valid(ET.fromstring(gzip.decompress((more.get("to") or als).read_bytes())), als.parent)
        return got

    def edit(self, als, change):
        """Change the set the way Live would, then save it."""
        root = ET.fromstring(gzip.decompress(als.read_bytes()))
        change(root)
        als.write_bytes(gzip.compress(ET.tostring(root)))

    def read(self, als):
        return sync.read(als, self.template)

    def clips(self, als):
        """{track: what plays when}"""
        out, live = {}, sb.LiveSet(als, self.template)
        for p in sync.pieces_in(live):
            file = p.rel.rsplit("/", 1)[-1]
            data = (als.parent / p.rel).read_bytes() if p.rel and (p.name.endswith((" - Click", " - Tempo", " - Loop click", " - Loop tempo")) or " - Timecode " in p.name) else file
            out.setdefault(live.name(p.track), []).append(
                (round(p.at, 4), round(p.until, 4), round(p.start, 4), p.name, hash(data), p.pitch, p.leader,
                 *(round(f, 4) for f in p.fades), len(p.markers), round(float(sync.value(p.el, "SampleVolume", "1")), 4)))
        return {k: sorted(v) for k, v in out.items()}

    def heard(self, als):
        """What each track plays at every beat."""
        return {name: {beat: (round(c[2] + beat - c[0], 3), c[3]) for c in clips for beat in range(int(c[0]), int(c[1]))}
                for name, clips in self.clips(als).items()}

    def marks(self, als):
        root = ET.fromstring(gzip.decompress(als.read_bytes()))
        return sorted((round(float(m.find("Time").get("Value")), 4), m.find("Name").get("Value")) for m in root.iter("Locator"))

    def curve(self, als, param, beats):
        live = sb.LiveSet(als, self.template)
        points = sync.points_of(sync.envelope(live, param))
        return [round(sync.value_at(points, b, True, param != "Tempo"), 3) for b in beats]

    def assert_same_set(self, a, b):
        self.assertEqual(self.marks(a), self.marks(b))
        self.assertEqual(self.clips(a), self.clips(b))
        beats = [t + d for t, _ in self.marks(b) for d in (0, 1.5)]
        for param in ("Tempo", "TimeSignature"):
            self.assertEqual(self.curve(a, param, beats), self.curve(b, param, beats), param)


class Routes(Base):
    def test_new_name_and_group_after_building(self):
        als = self.make("Ant | after: stop\nBee | after: stop\n")

        def louder(root):                            # your own edit on the stem that moves
            clip = next(c for c in root.iter("AudioClip") if c.find("Name").get("Value") == "Ant - Keys")
            clip.set("Mine", "1")
        self.edit(als, louder)
        text = "Ant | tracks: Keys = Rhodes | after: stop\nBee | after: stop\n"
        got = self.sync(als, text)
        self.assertEqual(got.get("losses", []), [])
        clips = self.clips(als)
        self.assertEqual([c[3] for c in clips["Rhodes"]], ["Ant - Rhodes"])
        self.assertNotIn("Keys", clips)
        self.assertIn('Mine="1"', gzip.decompress(als.read_bytes()).decode())
        self.sync(als, "Ant | after: stop\nBee | after: stop\n")
        self.assertEqual([c[3] for c in self.clips(als)["Keys"]], ["Ant - Keys"])


LONGER = ["Verse play 6 bars; Chorus; Break empty 3 bars; Verse", "Break empty 2 bars; Chorus play 9 bars ring out; Verse play 3 bars",
          "Verse play 8 bars repeat 2; Break empty 4 bars; Chorus play 1 bar; Chorus play 7 bars then empty fade out 2 beats",
          "Chorus; Break empty 1 bar 3/4; Break empty 2 bars 3/4; Outro; Tail empty 2 bars",
          "Verse without Bass; Chorus; Verse without Bass bars 2-3", "Verse; Chorus without Drums, Bass bar 1; Verse",
          "Chorus without Bass bars 2.2-3.1; Verse play 6 bars without Drums bars 5-6, Loop, Bass"]
LENT = ["Verse; Chorus from {}; Chorus", "Chorus from {} play 6 bars without Drums; Verse from {}; Break empty 2 bars; Verse with Bass -6 dB",
        "Verse with Bass +3 dB; Chorus with Bass -3 dB, Drums -9 dB; Chorus from {} with Bass -12 dB fade in 2 beats; Break empty 1 bar",
        "Break empty 2 bars; Chorus from {}; Chorus; Chorus from {} play 2 bars; Verse from {} play 8 bars ring out"]


SWAPPED = ["Verse with Bass from Chorus; Chorus; Break empty 2 bars with Drums from Verse", "Chorus with Drums from Verse, Bass -3 dB; Verse with Bass from Chorus without Bass bar 2; Chorus",
           "Break empty 3 bars with Bass from Chorus, Bass +2 dB; Verse play 6 bars with Drums from Chorus; Chorus from {} with Bass from Verse; Verse"]


def random_line(rng):
    name = rng.choice(list(SONGS))
    parts = [name]
    if rng.random() < .3:
        parts.append("bpm: " + rng.choice(["80", "100", "132"]))
    if rng.random() < .3:
        parts.append("play in: " + ("Bm" if name == "Cat" else rng.choice(["D", "G"])))
    if name == "Cat" and "play in" in parts[-1]:
        parts.append("transpose: 2")
    if rng.random() < .3:
        parts.append("start at: Chorus")
    elif rng.random() < .4:
        other = rng.choice([x for x in SONGS if x != name])
        parts.append("arrangement: " + rng.choice(["Chorus; Verse; Chorus", "Verse; Chorus fade out 2 beats; Verse", "Chorus"] + LONGER + 2 * [x.replace("{}", other) for x in LENT + SWAPPED]))
    if rng.random() < .3:
        parts.append("count-in: " + rng.choice(["0", "1", "2"]))
    if rng.random() < .2:
        parts.append("leave out: Bass")
    if rng.random() < .3:
        parts.append("loop: " + rng.choice(["none", "2 bars"]))
    if rng.random() < .4:
        parts.append("my cues: " + "; ".join(rng.sample(["Selah @ Verse bar 2", "Go @ Chorus beat 3", "Up @ Chorus bar 4 beat 2", "Hi @ Verse", "Now @ Break", "Yes @ Verse bar 6"], 2)))
    if rng.random() < .3:
        parts.append("cues: " + rng.choice(["count", "names", "none", "make"]))
    if rng.random() < .3:
        parts.append("click: " + rng.choice(["make", "none", "Sticks", "cowbell", "pack"]))
    parts.append("after: " + rng.choice(["stop", "continue", "crossover"]))
    return " | ".join(parts)


class Untouched(Base):
    def test_sync_equals_a_fresh_build(self, rounds=12, seed=1):
        rng = random.Random(seed)
        lines = [random_line(rng) for _ in range(3)]
        als = self.make("\n".join(lines))
        for _ in range(rounds):
            for _ in range(rng.randint(1, 3)):       # move, add, remove or change a song
                what = rng.random()
                if what < .35 and len(lines) > 1:
                    lines.insert(rng.randrange(len(lines)), lines.pop(rng.randrange(len(lines))))
                elif what < .55 and len(lines) < 5:
                    lines.insert(rng.randint(0, len(lines)), random_line(rng))
                elif what < .7 and len(lines) > 1:
                    lines.pop(rng.randrange(len(lines)))
                else:
                    lines[rng.randrange(len(lines))] = random_line(rng)
            text = "\n".join(lines)
            with self.subTest(text=text):
                try:
                    fresh = self.make(text)
                except sb.BuildError:
                    with self.assertRaises(sb.BuildError):
                        self.sync(als, text)
                    continue
                self.assertIn("notes", self.sync(als, text))
                self.assert_same_set(als, fresh)
                self.assertEqual(sync.compare(self.read(als), text, self.dir / "Songs")[0], "same")


class UntouchedWithoutTempoTrack(Untouched):
    tempo = False

    def test_a_song_that_starts_at_another_tempo(self):
        als = self.make("Ant")
        for text in ("Bee | bpm: 100 | start at: Chorus", "Bee | bpm: 80 | start at: Chorus\nBee | start at: Chorus"):
            self.assertIn("notes", self.sync(als, text))
            self.assert_same_set(als, self.make(text))
    test_sync_equals_a_fresh_build = lambda self: Untouched.test_sync_equals_a_fresh_build(self, seed=2)


def named(root, name):
    return next(t for t in root.iter("AudioTrack") if t.find("Name/EffectiveName").get("Value") == name)


def shift(root, edges, moves):
    """Rearrange time like Live's Cut Time and Paste Time. Each block i of `edges` goes to moves[i]."""
    def new(t):
        i = max(i for i, e in enumerate(edges) if e <= t + 1e-6)
        return None if moves[i] is None else t - edges[i] + moves[i]
    for box in root.iter("Events"):
        for el in list(box):
            if el.find("CurrentStart") is None:
                continue
            at, until = (float(el.find(x).get("Value")) for x in ("CurrentStart", "CurrentEnd"))
            box.remove(el)
            cuts = [at] + [e for e in edges if at + 1e-6 < e < until - 1e-6] + [until]
            for a, b in zip(cuts, cuts[1:]):         # Live splits clips at the edges
                if new(a) is None:
                    continue
                part = ET.fromstring(ET.tostring(el))
                start = float(el.find("Loop/LoopStart").get("Value")) + a - at
                for path, value in (("CurrentStart", new(a)), ("CurrentEnd", new(a) + b - a),
                                    ("Loop/LoopStart", start), ("Loop/LoopEnd", start + b - a)):
                    sb.val(part, path, float(value))
                part.set("Time", str(new(a)))
                box.append(part)
        steps = sorted((el for el in box if el.tag.endswith("Event")), key=lambda e: float(e.get("Time")))
        if steps:                                    # automation, held at the edges
            ends = edges[1:] + [float("inf")]
            parts = sorted((m, m + b - a, a, None) for a, b, m in zip(edges, ends, moves) if m is not None)
            sync.retime(box, parts)
    marks = root.find("LiveSet/Locators/Locators")
    for m in list(marks):
        t = new(float(m.find("Time").get("Value")))
        if t is None:
            marks.remove(m)
        else:
            m.find("Time").set("Value", str(t))


class Edited(Base):
    two = "Ant | after: stop\nBee | after: stop\n"

    def begins(self, als):
        return {n.split(" {")[0]: t for t, n in self.marks(als) if "{" in n}

    def test_my_own_things_move_with_their_song(self):
        als = self.make(self.two)
        bee = self.begins(als)["Bee"]

        def change(root):
            events = ET.SubElement(ET.SubElement(named(root, "Drums").find(".//AutomationEnvelope"), "Automation"), "Events")
            for i, (t, v) in enumerate([(sb.BEFORE_START, 1), (bee + 8, 1), (bee + 12, .5), (bee + 16, 1)]):
                ET.SubElement(events, "FloatEvent", Id=str(i), Time=str(t), Value=str(v))
            named(root, "Bass").find(".//Volume/AutomationTarget").set("Mine", "yes")
            tracks = root.find("LiveSet/Tracks")
            mine = CLIP.replace('Value="0"/><CurrentEnd Value="4"', f'Value="{bee + 5}"/><CurrentEnd Value="{bee + 9}"')
            mine = mine.replace('RelativePath Value=""', 'RelativePath Value="mine.wav"')
            tracks.insert(0, ET.fromstring(track(700, "My FX", mine.replace('Name Value="x"', 'Name Value="Riser"'))))
            locator = ET.SubElement(root.find("LiveSet/Locators/Locators"), "Locator", Id="99")
            for tag, value in (("Time", bee + 6), ("Name", "lights"), ("Annotation", "blue")):
                ET.SubElement(locator, tag, Value=str(value))
        (als.parent / "mine.wav").write_bytes(b"x")
        self.edit(als, change)
        root = ET.fromstring(gzip.decompress(als.read_bytes()))
        sb.val(named(root, "My FX"), ".//Path", str(als.parent / "mine.wav"))
        als.write_bytes(gzip.compress(ET.tostring(root)))
        self.assertEqual(sync.compare(self.read(als), self.two, self.dir / "Songs")[0], "same")

        self.assertIn("notes", self.sync(als, "Bee | after: stop\nCat | after: stop\nAnt | after: stop\n"))
        self.assertEqual([x[:4] for x in self.clips(als)["My FX"]], [(5, 9, 0, "Riser")])
        self.assertIn((6, "lights"), self.marks(als))
        root = ET.fromstring(gzip.decompress(als.read_bytes()))
        self.assertEqual(next(m for m in root.iter("Locator") if m.find("Name").get("Value") == "lights")
                         .find("Annotation").get("Value"), "blue")
        self.assertEqual(named(root, "Bass").find(".//Volume/AutomationTarget").get("Mine"), "yes")
        points = sync.points_of(named(root, "Drums").find(".//AutomationEnvelope/Automation/Events"))
        self.assertEqual([round(sync.value_at(points, b, True), 3) for b in (0, 8, 10, 12, 16, 40, 60, 100)],
                         [1, 1, .75, .5, 1, 1, 1, 1])
        self.assertEqual(len(list((als.parent / "Backup").glob("Set [[]*].als"))), 1)

    def test_edits_to_the_apps_clips_stay(self):
        als = self.make(self.two)

        def change(root):
            clip = named(root, "Bass").findall(".//Events/AudioClip")[1]         # Bee's bass, split in two
            at, until, start = (float(clip.find(x).get("Value")) for x in ("CurrentStart", "CurrentEnd", "Loop/LoopStart"))
            half = ET.fromstring(ET.tostring(clip))
            sb.val(clip, "CurrentEnd", at + 10)
            sb.val(clip, "Loop/LoopEnd", start + 10)
            sb.val(clip, "PitchCoarse", 12)
            for path, value in (("CurrentStart", at + 14), ("Loop/LoopStart", start + 14)):
                sb.val(half, path, value)
            half.set("Time", str(at + 14))
            named(root, "Bass").find(".//Events").append(half)
            sb.val(named(root, "Drums"), "Name/EffectiveName", "Kit from the desk")
        self.edit(als, change)
        self.sync(als, "Bee | after: crossover\nAnt | after: stop\n")
        bass, start = [c for c in self.clips(als)["Bass"] if "Bee" in c[3]], 4
        self.assertEqual([(c[0], c[1], c[2], c[5]) for c in bass], [(start, start + 10, 0, 12), (start + 14, start + 56, 14, 0)])
        self.assertEqual(bass[1][8], 4)              # and the crossover still fades it
        self.assertEqual(len(self.clips(als)["Kit from the desk"]), 2)

    def test_a_new_key_keeps_the_edit_and_tells_what_it_drops(self):
        als = self.make(self.two)

        def change(root):
            for clip in named(root, "Bass").findall(".//Events/AudioClip"):
                sb.val(clip, "SampleVolume", 0.5)
        self.edit(als, change)
        self.sync(als, "Ant | play in: D | after: stop\nBee | after: stop\n")
        root = ET.fromstring(gzip.decompress(als.read_bytes()))
        self.assertEqual([(c.find("PitchCoarse").get("Value"), c.find("SampleVolume").get("Value"))
                          for c in named(root, "Bass").findall(".//Events/AudioClip")], [("2", "0.5"), ("0", "0.5")])
        before = als.read_bytes()
        text = "Ant | play in: D | after: stop\nBee | leave out: Bass | after: stop\n"
        self.assertIn("Bass", self.sync(als, text)["losses"][0])
        self.assertEqual(als.read_bytes(), before)   # nothing happens until you say so
        self.assertIn("notes", self.sync(als, text, sure=True))

    def test_what_rings_on_follows_the_cuts(self):
        """Its track is found again, and every sync makes its clips from scratch."""
        play(self.dir / "Songs" / "Ant" / "Drums.wav", 40, lambda t: .4 * math.sin(1200 * t))
        rings = lambda als: {k: v for k, v in self.clips(als).items() if k.startswith(sb.RING_OUT)}
        moved = "Ant | arrangement: Chorus; Intro; Verse | after: stop\nBee | after: stop\n"
        als = self.make("Ant | arrangement: Verse; Intro; Chorus | after: stop\nBee | after: stop\n")
        self.assertEqual([len(v) for v in rings(als).values()], [3])     # after each section, since none is followed by what came next
        self.sync(als, moved)
        self.assertEqual(rings(als), rings(self.make(moved)))
        self.sync(als, self.two)                     # nothing is cut, so nothing rings
        self.assertEqual([c for v in rings(als).values() for c in v], [])

    def test_songs_moved_in_live(self):
        als = self.make(self.two)
        bee, end = self.begins(als)["Bee"], 200
        self.edit(als, lambda root: shift(root, [0, bee, end], [80, 0, 300]))
        who, text, _, _ = sync.compare(self.read(als), self.two, self.dir / "Songs")
        self.assertEqual((who, text), ("theirs", "Bee | after: stop\nAnt | after: stop\n"))
        self.assertIn("notes", self.sync(als, text.replace("Ant", "Ant | play in: D")))
        self.assertEqual(self.begins(als), {"Bee": 0, "Ant": 80})
        self.assertEqual({c[5] for c in self.clips(als)["Bass"] if "Ant" in c[3]}, {2})

    def test_a_section_cut_in_live(self):
        als = self.make(self.two)                    # Ant: count-in 0-4, Intro 4, Verse 12, Chorus 28, Outro 44
        self.edit(als, lambda root: shift(root, [0, 12, 28], [0, None, 12]))
        text = sync.compare(self.read(als), self.two, self.dir / "Songs")[1]
        self.assertEqual(text, "Ant | after: stop | arrangement: Intro; Chorus; Outro\nBee | after: stop\n")
        self.assertIn("notes", self.sync(als, "\n".join(reversed(text.splitlines()))))
        self.assertEqual([n for _, n in self.marks(als)][-6:], ["Ant {C, 120 BPM}", "> Intro", "> Chorus", "> Outro", "> Ant +LOOP", "STOP"])

    def test_sections_of_one_length_swapped_in_live(self):
        als = self.make(self.two)
        self.edit(als, lambda root: shift(root, [0, 12, 28, 44], [0, 28, 12, 44]))
        who, text, _, _ = sync.compare(self.read(als), self.two, self.dir / "Songs")
        self.assertEqual((who, text), ("theirs", "Ant | after: stop | arrangement: Intro; Chorus; Verse; Outro\nBee | after: stop\n"))
        self.assertIn("notes", self.sync(als, text))
        self.assertEqual(self.marks(als), self.marks(self.make(text)))
        self.assertEqual([c[2] for c in self.clips(als)["Bass"] if "Ant" in c[3]], [0, 24, 8, 40])
        self.assertEqual(sync.compare(self.read(als), text, self.dir / "Songs")[0], "same")

    def test_longer_and_empty_sections_moved_in_live(self):
        line = "Ant | arrangement: {} | after: stop | my cues: Go @ Verse bar 5\n"
        # count-in 0-4, Intro 4-12, Break 12-20, Verse 20-44, Chorus 44-52, Outro 52-60, loop
        text = line.format("Intro; Break empty 2 bars; Verse play 6 bars; Chorus play 2 bars; Outro")
        edges = [0, 12, 20, 44, 52, 60]
        for moves, now in (([0, 28, 36, 12, 20, 60], "Intro; Chorus play 2 bars; Outro; Break empty 2 bars; Verse play 6 bars"),
                           ([0, 44, 12, 36, 52, 60], "Intro; Verse play 6 bars; Chorus play 2 bars; Break empty 2 bars; Outro"),
                           ([0, 12, None, 20, 28, 36], "Intro; Break empty 2 bars; Chorus play 2 bars; Outro")):
            als = self.make(text)
            self.edit(als, lambda root: shift(root, edges, moves))
            who, theirs, _, _ = sync.compare(self.read(als), text, self.dir / "Songs")
            self.assertEqual((who, theirs), ("theirs", line.format(now)))
            self.assertIn("notes", self.sync(als, theirs))
            fresh = self.make(theirs)
            self.assertEqual(self.marks(als), self.marks(fresh))
            self.assertEqual(self.clips(als)["SECTIONS"], self.clips(fresh)["SECTIONS"])
            was, want = self.heard(als)["Bass"], self.heard(fresh)["Bass"]
            self.assertEqual(was, {t: x for t, x in want.items() if t in was})
            self.assertTrue(all(t in was or x[0] >= 48 for t, x in want.items()))       # only the ring into Break is new
            self.assertEqual(sync.compare(self.read(als), theirs, self.dir / "Songs")[0], "same")

    def test_what_stays_out_goes_along_with_its_section(self):
        line = "Ant | arrangement: {} | after: stop\n"
        # count-in 0-4, Intro 4-12, Verse 12-28, Chorus 28-44, Outro 44-52, loop
        text = line.format("Intro; Verse without Bass, Keys bars 2-3; Chorus; Outro without Drums")
        als = self.make(text)
        self.edit(als, lambda root: shift(root, [0, 12, 28, 44, 52], [0, 28, 12, 44, 52]))
        who, theirs, _, _ = sync.compare(self.read(als), text, self.dir / "Songs")
        self.assertEqual((who, theirs), ("theirs", line.format("Intro; Chorus; Verse without Bass, Keys bars 2-3; Outro without Drums")))
        self.assertIn("notes", self.sync(als, theirs))
        stems = lambda als: {k: v for k, v in self.heard(als).items() if k in ("Bass", "Keys", "Drums")}
        self.assertEqual(stems(als), stems(self.make(theirs)))
        # Taking more out in the app, and putting it back
        for order in ("Intro; Chorus without Drums; Verse without Bass; Outro", "Intro; Chorus; Verse; Outro"):
            self.assertIn("notes", self.sync(als, line.format(order), sure=True))
            self.assertEqual(stems(als), stems(self.make(line.format(order))))
            self.assertEqual(sync.compare(self.read(als), line.format(order), self.dir / "Songs")[0], "same")

    def test_a_clip_from_another_section_goes_along_too(self):
        line = "Ant | arrangement: {} | after: stop\n"
        text = line.format("Intro; Verse with Bass from Chorus, Keys -6 dB; Chorus; Outro with Drums from Verse")
        als = self.make(text)
        self.assertEqual(sync.compare(self.read(als), text, self.dir / "Songs")[0], "same")
        self.edit(als, lambda root: shift(root, [0, 12, 28, 44, 52], [0, 28, 12, 44, 52]))
        who, theirs, _, _ = sync.compare(self.read(als), text, self.dir / "Songs")
        self.assertEqual((who, theirs), ("theirs", line.format("Intro; Chorus; Verse with Bass from Chorus, Keys -6 dB; Outro with Drums from Verse")))
        self.assertIn("notes", self.sync(als, theirs))
        stems = lambda als: {k: v for k, v in self.heard(als).items() if k in ("Bass", "Keys", "Drums")}
        self.assertEqual(stems(als), stems(self.make(theirs)))
        for order in ("Intro; Chorus with Keys from Verse; Verse; Outro", "Intro; Chorus; Verse with Bass from Chorus; Break empty 2 bars with Bass from Verse; Outro", "Intro; Chorus; Verse; Outro"):
            self.assertIn("notes", self.sync(als, line.format(order), sure=True))
            self.assertEqual(stems(als), stems(self.make(line.format(order))), order)
            self.assertEqual(sync.compare(self.read(als), line.format(order), self.dir / "Songs")[0], "same")

    def test_a_section_from_another_song_moved_in_live(self):
        line = "Ant | arrangement: {} | after: stop | my cues: Go @ Chorus from Bee bar 2\n"
        # count-in 0-4, Intro 4-12, Bee's Chorus 12-28, its own 28-44, Cat's Bridge (6/8 there, but 4/4 in the Bridge) 44-52, Outro 52-60, loop
        text = line.format("Intro; Chorus from Bee with Bass -6 dB without Drums bar 1; Chorus; Bridge from Cat; Outro")
        edges = [0, 12, 28, 44, 52, 60]
        for moves, now in (([0, 28, 12, 44, 52, 60], "Intro; Chorus; Chorus from Bee with Bass -6 dB without Drums bar 1; Bridge from Cat; Outro"),
                           ([0, 20, 36, 12, 52, 60], "Intro; Bridge from Cat; Chorus from Bee with Bass -6 dB without Drums bar 1; Chorus; Outro"),
                           ([0, 12, 28, None, 44, 52], "Intro; Chorus from Bee with Bass -6 dB without Drums bar 1; Chorus; Outro")):
            als = self.make(text)
            self.assertEqual(sync.compare(self.read(als), text, self.dir / "Songs")[0], "same")
            self.edit(als, lambda root: shift(root, edges, moves))
            who, theirs, _, _ = sync.compare(self.read(als), text, self.dir / "Songs")
            self.assertEqual((who, theirs), ("theirs", line.format(now)))
            self.assertIn("notes", self.sync(als, theirs))
            fresh = self.make(theirs)
            self.assertEqual(self.marks(als), self.marks(fresh))
            was, want = self.heard(als)["Bass"], self.heard(fresh)["Bass"]
            self.assertEqual(was, {t: x for t, x in want.items() if t in was})
            self.assertEqual(sync.compare(self.read(als), theirs, self.dir / "Songs")[0], "same")

    def test_your_edits_to_a_section_from_another_song(self):
        line = "Ant | arrangement: Intro; Chorus from Bee{}; Outro | after: stop\n"
        als = self.make(line.format(""))

        def change(root):
            clip = next(c for c in named(root, "Bass").iter("AudioClip") if c.find("Name").get("Value") == "Bee - Bass")
            clip.set("Mine", "1")                    # something of yours in one, the other one is gone, and its track has a new name
            drums = named(root, "Drums")
            drums.find(".//Events").remove(next(c for c in drums.iter("AudioClip") if c.find("Name").get("Value") == "Bee - Drums"))
            sb.val(drums, "Name/EffectiveName", "Kit")
        self.edit(als, change)
        self.assertEqual(sync.compare(self.read(als), line.format(""), self.dir / "Songs")[:2], ("same", line.format("")))
        text = line.format(" with Bass -6 dB")       # you turn it down in the app: that's the only thing that changes
        self.assertIn("notes", self.sync(als, text))
        root = ET.fromstring(gzip.decompress(als.read_bytes()))
        mine = next(c for c in root.iter("AudioClip") if c.get("Mine"))
        self.assertEqual((round(float(mine.find("SampleVolume").get("Value")), 3), mine.find("PitchCoarse").get("Value")), (.501, "-4"))
        self.assertEqual([c[3] for c in self.clips(als)["Kit"]], ["Ant - Drums"] * 2)
        self.assertEqual(sync.compare(self.read(als), text, self.dir / "Songs")[0], "same")
        # The other song changes: another key, and its Drums have another name there.
        path = self.dir / "Songs/Bee/song.txt"
        path.write_text(path.read_text().replace("key: E", "key: D\ntracks: Bass = Moog > no group"))
        self.assertEqual(sync.compare(self.read(als), text, self.dir / "Songs")[::2], ("mine", ["Ant"]))
        self.assertIn("notes", self.sync(als, text))
        self.assertEqual([(c[0], c[3], c[5], c[10]) for c in self.clips(als)["Moog"]], [(12, "Bee - Moog", -2, .5012)])
        self.assertEqual(sync.compare(self.read(als), text, self.dir / "Songs")[0], "same")

    def test_your_clips_stay_in_a_section_when_one_comes_before_it(self):
        def mine(root):
            clip = copy.deepcopy(named(root, "Bass").find(".//Events/AudioClip"))
            for path, value in (("Name", "mine"), ("CurrentStart", 13), ("CurrentEnd", 15)):
                sb.val(clip, path, value)
            clip.set("Time", "13")
            named(root, "Loop").find(".//Events").append(clip)
        als = self.make("Ant | arrangement: Intro; Chorus from Bee; Break empty 2 bars; Outro | after: stop\n")
        self.edit(als, mine)
        self.assertIn("notes", self.sync(als, "Ant | arrangement: Start empty 1 bar; Intro; Verse from Cat; Chorus from Bee; Break empty 2 bars; Outro | after: stop\n"))
        self.assertEqual([c[:2] for c in self.clips(als)["Loop"] if c[3] == "mine"], [(29, 31)])

    def test_a_stem_that_comes_in_under_the_next_song(self):
        ant = "Ant | arrangement: Intro; Verse without Bass bars 1-3 | after: {}\n"
        als = self.make(ant.format("crossover") + "Bee | count-in: 1 | after: stop\n")
        text = "Bee | count-in: 1 | after: stop\n" + ant.format("stop")
        self.assertIn("notes", self.sync(als, text))
        self.assertEqual(self.clips(als), self.clips(self.make(text)))

    def test_your_own_clips_stay_when_a_section_gets_longer(self):
        def mine(root):                              # a clip of your own in the Chorus, and one in the Outro
            for at in (30, 46):
                clip = copy.deepcopy(named(root, "Bass").find(".//Events/AudioClip"))
                clip.find("Name").set("Value", f"mine {at}")
                for path, value in (("CurrentStart", at), ("CurrentEnd", at + 2)):
                    clip.find(path).set("Value", str(value))
                clip.set("Time", str(at))
                named(root, "Loop").find(".//Events").append(clip)
        als = self.make("Ant | after: stop\n")       # Verse 12, Chorus 28, Outro 44
        self.edit(als, mine)
        self.assertIn("notes", self.sync(als, "Ant | arrangement: Intro; Verse play 6 bars; Break empty 1 bar; Chorus play 2 bars; Outro play 3 bars | after: stop\n"))
        own = [(c[0], c[1], c[3]) for c in self.clips(als)["Loop"] if c[3].startswith("mine")]
        self.assertEqual(own, [(42.0, 44.0, "mine 30"), (50.0, 52.0, "mine 46")])

    def test_cues_follow_sections_you_moved_in_live(self):
        cues = lambda als: next([(c[0], c[3]) for c in clips] for name, clips in self.clips(als).items() if name.startswith("Cues"))
        for edges, moves in (([0, 12, 28, 44], [0, 28, 12, 44]), ([0, 12, 28], [0, None, 12])):
            als = self.make(self.two)
            self.edit(als, lambda root: shift(root, edges, moves))
            text = sync.compare(self.read(als), self.two, self.dir / "Songs")[1]
            self.assertNotEqual(cues(als), cues(self.make(text)))
            sync.adopt(als, text, text)
            self.assertEqual(sync.compare(self.read(als), text, self.dir / "Songs")[::2], ("mine", ["Ant"]))    # there is something to sync
            self.assertEqual(self.sync(als, text)["notes"], [])
            self.assertEqual(cues(als), cues(self.make(text)))
            self.assertEqual(sync.compare(self.read(als), text, self.dir / "Songs")[0], "same")
        als = self.make(self.two)                    # a cue you took out yourself stays out
        def edit(root):
            shift(root, [0, 12, 28, 44], [0, 28, 12, 44])
            for box in root.iter("Events"):
                for el in [x for x in box if x.find("Name") is not None and x.find("Name").get("Value") == "Verse"
                           and float(x.get("Time")) == 8]:
                    box.remove(el)
        self.edit(als, edit)
        text = sync.compare(self.read(als), self.two, self.dir / "Songs")[1]
        self.sync(als, text)
        self.assertNotIn(8.0, [at for at, _ in cues(als)])

    def test_counts_follow_a_section_you_move(self):
        text = "Ant | cues: count | after: stop\n"
        (self.dir / "Songs/Ant/song.txt").write_text(SONGS["Ant"][0].replace("Verse 4", "Pre Chorus 2 4"))
        als = self.make(text)
        self.edit(als, lambda root: shift(root, [0, 12, 28, 44], [0, 28, 12, 44]))
        now = sync.compare(self.read(als), text, self.dir / "Songs")[1]
        self.assertIn("Intro; Chorus; Pre Chorus 2", now)
        said = lambda als: [(c[0], c[3]) for c in self.clips(als)["Cues +GUIDE"]]
        self.assertNotEqual(said(als), said(self.make(now)))
        self.sync(als, now)
        self.assertEqual(said(als), said(self.make(now)))

    def test_a_set_from_before_the_cues_counted(self):
        als = self.make("Ant | cues: names\nBee | cues: names | count-in: 0\n")
        path = sync.record_path(als)
        data = json.loads(path.read_text())
        text = data["text"] = data["seen"] = "Ant\nBee | count-in: 0\n"
        for song in data["songs"]:
            del song["counts"], song["changes"]["cues"]
        path.write_text(json.dumps(data))
        self.assertEqual(sync.compare(self.read(als), text, self.dir / "Songs")[::2], ("mine", ["Ant"]))
        self.sync(als, text)
        self.assertEqual(sync.compare(self.read(als), text, self.dir / "Songs")[0], "same")
        self.assertEqual(self.clips(als)["Cues +GUIDE"][0][3], self.clips(self.make(text))["Cues +GUIDE"][0][3])
        self.assertIn("4", [c[3] for c in self.clips(als)["Cues +GUIDE"]])

    def test_a_song_i_cannot_write_down_stays_whole(self):
        als = self.make(self.two)
        self.edit(als, lambda root: shift(root, [0, 14, 28], [0, None, 14]))       # two beats of the verse left
        now = self.read(als)
        self.assertTrue(now.songs[0].frozen)
        self.assertEqual(now.text(), self.two)
        was = [(c[1] - c[0], c[2]) for c in self.clips(als)["Bass"] if "Ant" in c[3]]
        self.assertIn("notes", self.sync(als, "Bee | after: stop\nAnt | after: continue\n"))
        self.assertEqual([(c[1] - c[0], c[2]) for c in self.clips(als)["Bass"] if "Ant" in c[3]], was)
        self.assertEqual(self.marks(als)[-1][1], "SONG END")
        self.assertIn("notes", self.sync(als, "Ant | after: continue\nBee | after: stop\n"))
        self.assertTrue(self.read(als).songs[0].frozen)
        text = "Ant | after: crossover\nBee | after: stop\n"
        self.assertIn("normal sections", self.sync(als, text)["losses"][0])
        self.assertIn("notes", self.sync(als, text, sure=True))
        self.assert_same_set(als, self.make(text))

    def test_key_tempo_stop_and_missing_tracks_are_read_back(self):
        als = self.make("Ant | after: stop\nCat | after: stop\n")

        def change(root):
            for name in ("Bass", "Keys"):
                for clip in named(root, name).findall(".//Events/AudioClip"):
                    if "Ant" in clip.find("Name").get("Value"):
                        sb.val(clip, "PitchCoarse", 3)
            lead = named(root, "TEMPO").find(".//Events/AudioClip")
            for m in lead.iter("WarpMarker"):
                m.set("SecTime", str(float(m.get("SecTime")) * 120 / 100))
            marks = root.find("LiveSet/Locators/Locators")
            marks.remove(next(m for m in marks if m.find("Name").get("Value") == "STOP"))
            box = named(root, "Loop").find(".//Events")
            for clip in list(box):
                box.remove(clip)
        self.edit(als, change)
        self.assertEqual(self.read(als).text(), "Ant | after: continue | bpm: 100 | play in: Eb\n"
                                                "Cat | after: stop | leave out: Loop\n")
        self.sync(als, self.read(als).text())
        self.assertEqual(self.marks(als)[0][1], "Ant {Eb, 100 BPM}")

    def test_another_tempo_after_one_from_live(self):
        als = self.make(self.two)

        def change(root):                            # faster, and no click in Ant's intro
            for m in named(root, "TEMPO").find(".//Events/AudioClip").iter("WarpMarker"):
                m.set("SecTime", str(float(m.get("SecTime")) * 120 / 132))
            click = named(root, "Click +CLICK").find(".//Events/AudioClip")
            for path, value in (("CurrentStart", 12), ("Loop/LoopStart", 12)):
                sb.val(click, path, value)
            click.set("Time", "12")
        self.edit(als, change)
        text = "Ant | after: stop | bpm: 132\nBee | after: stop\n"
        self.assertEqual(self.read(als).text(), text)
        for bpm in ("132", "140"):
            new = als.with_name(f"{bpm}.als")
            line = text.replace("132", bpm)
            self.assertIn("notes", self.sync(als, line, to=new, sure=True))
            want, got = self.clips(self.make(line)), self.clips(new)
            self.assertEqual(got["TEMPO"], want["TEMPO"])
            self.assertEqual(self.read(new).text(), line)
            self.assertEqual([c[:2] for c in got["Click +CLICK"]][0], (12, 52) if bpm == "132" else (0, 52))
        self.assertIn("Click", self.sync(als, text.replace("132", "140"))["losses"][0])     # it says so when that cut would go
        for more in ("loop: none", "bpm: 90"):       # and it goes on from there
            line = f"Ant | after: stop | {more}\nBee | after: stop\n"
            self.assertIn("notes", self.sync(new, line))
            self.assertEqual(self.clips(new)["TEMPO"], self.clips(self.make(line))["TEMPO"])

    def test_a_song_added_in_live_is_kept(self):
        als = self.make(self.two)
        bee = self.begins(als)["Bee"]

        def change(root):
            shift(root, [0, bee], [0, bee + 40])
            for t, n in ((bee, "Offering"), (bee + 4, "> Pad"), (bee + 36, "STOP")):
                m = ET.SubElement(root.find("LiveSet/Locators/Locators"), "Locator", Id=n)
                ET.SubElement(m, "Time", Value=str(t))
                ET.SubElement(m, "Name", Value=n)
        self.edit(als, change)
        now = self.read(als)
        self.assertEqual([(s["name"], s["guest"]) for s in now.summary()], [("Ant", False), ("Offering", True), ("Bee", False)])
        self.assertIn("notes", self.sync(als, "Bee | after: stop\nAnt | after: stop\n"))
        self.assertEqual([n for _, n in self.marks(als) if ">" not in n and n != "STOP"],
                         ["Bee {E, 90 BPM}", "Ant {C, 120 BPM}", "Offering"])

    def test_a_copy_of_an_app_clip_counts_as_mine(self):
        for name in ("My idea", "Bee - Bass"):
            als = self.make(self.two)
            def copy_bass(root):
                clip = ET.fromstring(ET.tostring(list(named(root, "Bass").iter("AudioClip"))[-1]))
                sb.val(clip, "Name", name)
                sb.LiveSet.events(named(root, "loop")).append(clip)
            self.edit(als, copy_bass)
            self.assertIn(name, self.sync(als, "Ant | after: stop\n")["losses"][0])

    def test_the_loop_changed_in_live(self):
        als = self.make(self.two)
        end = next(t for t, n in self.marks(als) if n == "> Ant +LOOP")
        def cut(root):                               # no loop after Ant: its marker is gone and the clicks too
            for box in root.iter("Events"):
                for el in list(box):
                    if el.tag.endswith("Clip") and "+LOOP" in el.find("Name").get("Value") or "Loop " in str(sync.value(el, "Name")):
                        box.remove(el)
            box = root.find("LiveSet/Locators/Locators")
            box.remove(next(m for m in box if m.find("Name").get("Value") == "> Ant +LOOP"))
        old = als.read_bytes()
        self.edit(als, cut)
        now = self.read(als)
        self.assertEqual((now.text(), now.songs[0].frozen), ("Ant | after: stop | loop: none\nBee | after: stop\n", ""))
        self.assertIn("notes", self.sync(als, now.text() + "Cat | after: stop\n"))
        self.assertEqual([n for _, n in self.marks(als)][:7], ["Ant {C, 120 BPM}", "> Intro", "> Verse", "> Chorus", "> Outro",
                                                               "STOP", "Bee {E, 90 BPM}"])
        als.write_bytes(old)
        self.count += 1
        als = self.make(self.two)
        def longer(root):
            stop = [m for m in root.iter("Locator") if m.find("Name").get("Value") == "STOP"][0]
            stop.find("Time").set("Value", str(end + 20))
        self.edit(als, longer)
        self.assertEqual(self.read(als).text(), "Ant | after: stop | loop: 5 bars\nBee | after: stop\n")

    def test_both_changed(self):
        als = self.make(self.two)
        mine = "Ant | after: crossover\nBee | after: stop\n"
        songs = self.dir / "Songs"
        self.assertEqual(sync.compare(self.read(als), mine, songs)[0], "mine")
        bee = self.begins(als)["Bee"]
        old = als.read_bytes()
        self.edit(als, lambda root: shift(root, [0, bee, 200], [80, 0, 300]))
        self.assertEqual(sync.compare(self.read(als), mine, songs)[0], "both")
        als.write_bytes(old)
        self.sync(als, mine)
        als.write_bytes(old)                         # Live saved its old version over the sync
        self.assertEqual(sync.compare(self.read(als), mine, songs)[::3], ("both", True))

    def test_song_edited_since(self):
        als = self.make(self.two)
        path = self.dir / "Songs/Ant/song.txt"
        path.write_text(path.read_text() + "Arrangement:\nChorus\nOutro\n")
        self.assertEqual(sync.compare(self.read(als), self.two, self.dir / "Songs")[::2], ("mine", ["Ant"]))
        self.sync(als, self.two)
        self.assert_same_set(als, self.make(self.two))

    def test_save_as_new_shares_the_audio(self):
        als = self.make(self.two)
        before, files = als.read_bytes(), sorted(als.parent.rglob("*.wav"))
        new = als.with_name("Easter.als")
        self.sync(als, "Bee | after: stop\n", to=new)
        self.assertEqual((als.read_bytes(), sorted(als.parent.rglob("*.wav"))), (before, files))
        self.assertEqual(self.read(new).text(), "Bee | after: stop\n")

    def test_trouble_leaves_everything_alone(self):
        als = self.make(self.two)
        before = {p: p.read_bytes() for p in als.parent.rglob("*") if p.is_file()}
        with unittest.mock.patch.object(sync.Ableton, "text", return_value="Cat\n"), self.assertRaises(sb.BuildError):
            self.sync(als, "Cat | bpm: 99\nAnt\n", sure=True)
        self.assertEqual({p: p.read_bytes() for p in als.parent.rglob("*") if p.is_file()}, before)


class Alone(Base):
    """A song by itself, and the Ableton set it was built into."""

    def setUp(self):
        super().setUp()
        patch = unittest.mock.patch.object(app, "HOME", self.dir / "home")
        patch.start()
        self.addCleanup(patch.stop)
        self.desk = app.Desk(self.dir)
        self.at = lambda song: str(self.dir / "Songs" / song)
        self.txt = self.dir / "Songs/Ant/song.txt"

    def built(self, song="Ant"):
        return Path(self.desk.build({"folder": self.at(song)})["path"])

    def state(self, song="Ant"):
        return self.desk.state({"folder": self.at(song)})

    def put(self, song="Ant", **more):
        """Sync, and check that Live could open the result."""
        got = self.desk.sync({"folder": self.at(song), "seen": self.state(song)["seen"], **more})
        if "path" in got:
            self.check_valid(ET.fromstring(gzip.decompress(Path(got["path"]).read_bytes())), Path(got["path"]).parent)
        return got

    def take(self, song="Ant"):
        self.desk.take_song({"folder": self.at(song), "seen": self.state(song)["seen"]})

    def write(self, **lines):
        """Change the song in the app."""
        app.save_song(self.txt.parent, {k.replace("_", " "): v for k, v in lines.items()})

    def fresh(self, song="Ant"):
        """The set the song would get now, somewhere else."""
        folder, self.count = self.dir / "Songs" / song, self.count + 1
        return sb.build([sb.read_song(folder)], song, self.template, self.dir / "Cues", self.dir / f"Out{self.count}")[0]

    def alike(self, als, tempo=True):
        """Like assert_same_set(), for a set with cuts from Live: those have no fades, and the end of a stem doesn't ring on there."""
        fresh, beats = self.fresh(), range(0, 60)
        self.assertEqual(self.marks(als), self.marks(fresh))
        was, want = self.heard(als), self.heard(fresh)
        for name in ("Bass", "Keys", "Drums", "SECTIONS"):
            self.assertEqual({t: x for t, x in was[name].items() if x[1]}, {t: x for t, x in want[name].items() if t in was[name]}, name)
        self.assertEqual({c[5] for c in self.clips(als)["Bass"]}, {c[5] for c in self.clips(fresh)["Bass"]})
        if tempo:
            self.assertEqual(self.curve(als, "Tempo", beats), self.curve(fresh, "Tempo", beats))
        cues = lambda als: [(c[0], c[3]) for c in self.clips(als)["Cues +GUIDE"]]
        self.assertEqual(cues(als), cues(fresh))

    def louder(self, root):
        sb.val(named(root, "Drums").find(".//Events/AudioClip"), "SampleVolume", 0.5)

    def test_your_changes_go_into_the_set_it_has(self):
        self.assertEqual(self.state(), {})           # nothing to be in step with yet
        als = self.built()
        self.assertEqual((self.state()["status"], self.state()["path"], self.state()["changed"]), ("same", str(als), []))
        self.edit(als, self.louder)
        self.assertEqual(self.state()["status"], "same")                  # your own work there is no difference
        self.write(play_in="D", click="none")
        self.assertEqual(self.state()["status"], "mine")
        self.assertEqual(self.put()["path"], str(als))
        self.assertEqual(self.state()["status"], "same")
        self.assertEqual(self.marks(als), self.marks(self.fresh()))
        self.assertEqual({c[5] for c in self.clips(als)["Bass"]}, {2})
        root = ET.fromstring(gzip.decompress(als.read_bytes()))
        self.assertEqual(named(root, "Drums").find(".//Events/AudioClip/SampleVolume").get("Value"), "0.5")
        self.assertEqual((len(list((als.parent / "Backup").iterdir())), len(list(als.parent.glob("*.als")))), (1, 1))
        with self.assertRaises(app.Refused):
            self.desk.sync({"folder": self.at("Ant"), "seen": "old"})

    def test_any_change_gives_what_a_new_build_gives(self):
        als = self.built()
        for lines, order in (({"loop": "none"}, None), ({"cues": "none", "my_cues": "Go @ Verse bar 2"}, None), ({"leave_out": "Keys"}, ["Chorus", "Verse play 2 bars", "Outro"]),
                             ({"leave_out": "", "transpose": "2", "loop": "2 bars", "tracks": "Bass = Low end"}, ["Verse", "Break empty 2 bars", "Chorus"]), ({"cues": "make", "after": "continue"}, [])):
            app.save_song(self.txt.parent, {k.replace("_", " "): v for k, v in lines.items()}, order)
            self.assertEqual(self.state()["status"], "mine", lines)
            self.assertIn("notes", self.put(sure=True))
            self.assertEqual(self.state()["status"], "same", lines)
            self.assert_same_set(als, self.fresh())

    def test_what_you_change_in_ableton_goes_into_the_song(self):
        self.txt.write_text("# my notes\nbpm: 120  # as recorded\nkey: C\nloop: 4 bars\n\nSections:\nIntro 2\nVerse 4 @90  # slower\nChorus 4 @120\nOutro 2\n")
        als = self.built()

        def change(root):                            # the verse and the chorus trade places, faster, and in D
            shift(root, [0, 12, 28, 44], [0, 28, 12, 44])
            for name in ("Bass", "Keys"):
                for clip in named(root, name).findall(".//Events/AudioClip"):
                    sb.val(clip, "PitchCoarse", 2)
            for clip in named(root, "TEMPO").findall(".//Events/AudioClip"):
                for m in clip.iter("WarpMarker"):
                    m.set("SecTime", str(float(m.get("SecTime")) * 120 / 132))
        self.edit(als, change)
        got = self.state()
        self.assertEqual((got["status"], got["changed"]), ("theirs", ["sections in another order", "132 BPM", "the key of D"]))
        self.assertIn("120", self.txt.read_text())   # nothing changes until you say so
        self.take()
        text = self.txt.read_text()
        for line in ("# my notes", "bpm: 132", "original bpm: 120", "play in: D", "Verse 4 @99  # slower", "Chorus 4 @132", "Arrangement:\nIntro\nChorus\nVerse\nOutro\n"):
            self.assertIn(line, text)
        got = self.state()
        self.assertEqual((got["status"], got["changed"], got["cues"]), ("mine", [], True))        # only the spoken cues still have to follow
        self.put()
        self.assertEqual((self.state()["status"], self.state()["cues"]), ("same", False))
        self.alike(als, tempo=False)                 # the TEMPO track leads, so the automation under it stays yours
        for lines in ({"loop": "none"}, {"play in": "E"}, {"play in": ""}):                       # and from there on the app changes it again
            app.save_song(self.txt.parent, lines)
            self.assertEqual(self.state()["status"], "mine")
            self.assertIn("notes", self.put())
            self.assertEqual(self.state()["status"], "same")
            self.alike(als)

    def test_a_track_or_the_stop_you_removed(self):
        als = self.built()

        def change(root):
            box = named(root, "Keys").find(".//Events")
            for clip in list(box):
                box.remove(clip)
            next(m for m in root.iter("Locator") if m.find("Name").get("Value") == "STOP").find("Name").set("Value", "SONG END")
        self.edit(als, change)
        self.assertEqual(self.state()["changed"], ["without Keys", "no stop at the end"])
        self.take()
        song = sb.read_song(self.txt.parent)
        self.assertEqual((song.after, song.left_out, self.state()["status"]), ("continue", "Keys", "same"))

    def test_both_changed(self):
        als = self.built()
        swap = lambda root: shift(root, [0, 12, 28, 44], [0, 28, 12, 44])
        self.edit(als, swap)
        self.write(play_in="D")
        self.assertEqual(self.state()["status"], "both")
        with self.assertRaises(app.Refused):
            self.desk.sync({"folder": self.at("Ant"), "seen": self.state()["seen"]})
        self.take()                                  # Ableton's order comes in, and your key stays
        self.assertIn("play in: D", self.txt.read_text())
        self.assertIn("Arrangement:\nIntro\nChorus\nVerse\nOutro\n", self.txt.read_text())
        self.assertEqual(self.state()["status"], "mine")
        self.put()
        self.assertEqual(self.state()["status"], "same")
        self.alike(als)
        self.edit(als, swap)                         # once more, and now the app's version wins
        self.write(play_in="E")
        self.assertEqual(self.state()["status"], "both")
        self.put(mine=True)
        self.assertEqual(self.state()["status"], "same")
        self.alike(als)

    def test_a_stem_you_recorded_again(self):
        for swapped in (False, True):                # also when you moved sections in Ableton since
            als = self.built() if not swapped else Path(self.desk.build({"folder": self.at("Ant"), "over": "rewrite"})["path"])
            if swapped:
                self.edit(als, lambda root: shift(root, [0, 12, 28, 44], [0, 28, 12, 44]))
            play(self.txt.parent / "Bass.wav", 41 + swapped, lambda t: .3 * math.sin(300 * t))
            self.assertEqual(self.state()["status"], "both" if swapped else "mine")
            if swapped:
                self.take()
                self.assertIn("Bass", self.put()["losses"][0])           # your cuts of the old recording go
            self.assertIn("notes", self.put(sure=True))
            self.assertEqual(self.state()["status"], "same")
            live, new = sb.LiveSet(als, self.template), (self.txt.parent / "Bass.wav").read_bytes()
            rels = {p.rel for p in sync.pieces_in(live) if live.name(p.track) == "Bass"}
            self.assertEqual([(als.parent / rel).read_bytes() == new for rel in rels], [True])
            self.assertEqual(self.heard(als)["Bass"], {t: (at, name) for t, (at, name) in self.heard(self.fresh())["Bass"].items() if t in self.heard(als)["Bass"]})

    def test_live_saves_an_older_version_over_a_sync(self):
        als = self.built()
        old = als.read_bytes()
        self.write(play_in="D")
        self.put()
        als.write_bytes(old)
        got = self.state()
        self.assertEqual((got["status"], got["undone"]), ("both", True))
        self.put(mine=True)
        self.assertEqual((self.state()["status"], {c[5] for c in self.clips(als)["Bass"]}), ("same", {2}))

    def test_keeping_both(self):
        als = self.built()
        before = als.read_bytes()
        self.write(play_in="D")
        self.assertEqual(self.state()["free"], "Ant 2")
        new = Path(self.put(new=True)["path"])
        self.assertEqual((new.name, new.parent, als.read_bytes()), ("Ant 2.als", als.parent, before))
        self.assertEqual((self.state()["path"], self.state()["status"]), (str(new), "same"))      # and this is the one it goes on with
        self.assertEqual(self.desk.build({"folder": self.at("Ant")})["ask"]["name"], "Ant 2")

    def test_sections_i_cannot_write_down(self):
        als = self.built()
        self.edit(als, lambda root: shift(root, [0, 14, 28], [0, None, 14]))       # two beats of the verse left
        self.assertEqual(self.state()["status"], "same")
        self.write(play_in="D")
        self.assertIn("normal sections", self.put()["losses"][0])
        self.assertIn("notes", self.put(sure=True))
        self.assertEqual(self.state()["status"], "same")
        self.assert_same_set(als, self.fresh())

    def test_nothing_is_half_written(self):
        als, text = self.built(), self.txt.read_text()
        self.edit(als, lambda root: shift(root, [0, 12, 28, 44], [0, 28, 12, 44]))
        with unittest.mock.patch.object(app, "save_song", side_effect=lambda folder, *_, **__: self.txt.write_text("bpm: 60\nSections:\nVerse 1\n")), self.assertRaises(app.Refused):
            self.take()
        self.assertEqual((self.txt.read_text(), self.state()["status"]), (text, "theirs"))

    def test_songs_in_other_folders(self):
        far = self.dir / "Songs/Album/Ant"           # the same name, somewhere else
        shutil.copytree(self.dir / "Songs/Ant", far)
        near, als = self.built(), self.built("Album/Ant")
        self.assertEqual([self.state(x)["path"] for x in ("Ant", "Album/Ant")], [str(near), str(als)])
        app.save_song(far, {"play in": "D"})
        self.assertEqual([self.state(x)["status"] for x in ("Ant", "Album/Ant")], ["same", "mine"])
        files = sorted(als.parent.rglob("*.wav"))
        self.put("Album/Ant")
        self.assertEqual(self.state("Album/Ant")["status"], "same")
        self.assertEqual(sorted(p for p in als.parent.rglob("*.wav") if "Click" not in p.name and "Cue" not in p.name), [p for p in files if "Click" not in p.name and "Cue" not in p.name])     # its stems are there once

    def test_a_song_whose_set_is_empty_now(self):
        als = self.built()

        def clear(root):
            for box in [*root.iter("Events"), root.find("LiveSet/Locators/Locators")]:
                for el in list(box):
                    box.remove(el)
        self.edit(als, clear)
        got = self.state()
        self.assertEqual(got["status"], "unreadable")
        self.assertIn("Build it again", got["why"])

    def test_a_key_you_pick_goes_before_the_songs_own(self):
        self.write(transpose="3")
        song = lambda line: sb.read_setlist(None, self.dir / "Songs", line)[0].transpose
        self.assertEqual((song("Ant"), song("Ant | play in: D"), song("Ant | transpose: 1")), (3, 2, 1))
