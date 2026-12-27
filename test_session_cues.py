"""Your own cues and empty tracks, sounds from a pack, and cutting cues out of a guide."""
import array
import gzip
import json
import math
import random
import unittest
import xml.etree.ElementTree as ET
from types import SimpleNamespace

import session_app as app
import session_builder as sb
import session_cues as cues
from test_session_builder import Case
from test_session_scenes import SessionView
from test_session_sync import Base

RATE = 48000


def voice(seed, seconds=.5):
    """A made-up word: noise that gets louder and softer in its own way."""
    rng = random.Random(seed)
    steps = [rng.uniform(.25, 1) for _ in range(9)]
    tone = 180 + 37 * seed
    n = int(seconds * RATE)
    shape = lambda i: steps[i * 8 // n] + (steps[i * 8 // n + 1] - steps[i * 8 // n]) * (i * 8 / n % 1)
    return array.array("h", (int(9000 * shape(i) * (math.sin(2 * math.pi * tone * i / RATE) + .5 * rng.uniform(-1, 1))) for i in range(n)))


def save(path, sound):
    path.parent.mkdir(parents=True, exist_ok=True)
    sb.write_wav(path, sound)


def placed(root):
    t = next((t for t in root.iter("AudioTrack") if sb.is_my_cues(sb.LiveSet.name(t))), None)
    return [] if t is None else [(c.find("Name").get("Value"), float(c.get("Time"))) for c in t.iter("AudioClip")]


class Placed(Case):
    TEXT = "bpm: 120\nkey: C\n{}\nSections:\nVerse 4\nChorus 4 6/8\nVerse 4 4/4\n"

    def test_your_cues_land_on_their_beat(self):
        self.song("Own", self.TEXT.format("my cues: Drums in @ Verse bar 2 beat 3; Selah @ Verse #2; Lift @ chorus bar 2 beat 4"))
        self.assertEqual(placed(self.build(self.dir / "Songs/Own", "Own")), [("Drums in", 10), ("Lift", 24.5), ("Selah", 32)])
        self.assertIn("MY CUES", self.output + " ".join(sb.LiveSet.name(t) for t in self.build(self.dir / "Songs/Own", "Own 2").iter("AudioTrack")))

    def test_they_follow_their_section(self):
        text = self.TEXT.format("my cues: Selah @ Verse bar 2") + "\nArrangement:\nChorus\nVerse\nVerse\n"
        self.song("Own", text, ("Bass.wav",))
        self.assertEqual(placed(self.build(self.dir / "Songs/Own", "Own")), [("Selah", 19), ("Selah", 35)])
        (self.dir / "set.txt").write_text("Own | arrangement: Verse | my cues: Other @ Verse bar 3\nOwn | my cues:\n")
        self.assertEqual(placed(self.build(self.dir / "set.txt", "set")), [("Other", 12)])

    def test_a_cue_stops_where_the_next_begins_and_at_a_crossover(self):
        self.song("Own", self.TEXT.format("my cues: One @ Verse #2; Two @ Verse #2 beat 1.5; Late @ Verse #2 bar 4"))
        self.song("Next", "bpm: 120\ncount-in: 2\nSections:\nVerse 4\n")
        (self.dir / "set.txt").write_text("Own | after: crossover\nNext\n")
        root = self.build(self.dir / "set.txt", "set")
        self.assertEqual(placed(root), [("One", 32), ("Two", 32.5)])
        clip = next(c for c in root.iter("AudioClip") if c.find("Name").get("Value") == "One")
        self.assertEqual(float(clip.find("CurrentEnd").get("Value")), 32.5)

    def test_section_cues_stay_off_your_track(self):
        self.song("Mine", "bpm: 120\ncount-in: 0\nmy cues: Go @ Verse beat 3\nSections:\nVerse 2\n")
        self.song("Plain", "bpm: 120\nSections:\nVerse 2\n")
        (self.dir / "S.txt").write_text("Mine\nPlain\n")
        root = self.build(self.dir / "S.txt", "S")
        self.assertEqual([len(self.tracks(root)[n].findall(".//AudioClip")) for n in ("MY CUES +GUIDE", "Cues +GUIDE")], [1, 3])

    def test_a_place_that_is_gone(self):
        folder = self.song("Own", self.TEXT.format("my cues: Up @ Bridge; Selah @ Verse bar 9; Hi @ Verse"))
        song = sb.read_song(folder)
        self.assertEqual((song.placed, song.misplaced), ([(0, 0, "Hi")], ["Up @ Bridge", "Selah @ Verse bar 9"]))
        self.build(folder, "Own")
        self.assertIn("no place in the song any more: Up @ Bridge; Selah @ Verse bar 9", self.output)
        with self.assertRaisesRegex(sb.BuildError, "can't read 'Drums in'"):
            sb.read_song(folder, {"my cues": "Drums in"})

    def test_empty_tracks(self):
        self.song("Own", self.TEXT.format("new tracks: Warm Pad; Lead (MIDI); Drums"))
        root = self.build(self.dir / "Songs/Own", "Own")
        names = [(t.tag, sb.LiveSet.name(t)) for t in root.find("LiveSet/Tracks") if t.tag != "ReturnTrack"]
        self.assertEqual([names.count(x) for x in (("AudioTrack", "Warm Pad"), ("MidiTrack", "Lead"), ("AudioTrack", "Drums"))], [1, 1, 1])
        lead = next(t for t in root.iter("MidiTrack") if sb.LiveSet.name(t) == "Lead")
        self.assertEqual(list(lead.iter("MidiClip")), [])
        ids = [t.get("Id") for t in root.find("LiveSet/Tracks")]
        self.assertEqual(len(ids), len(set(ids)))

    def test_an_empty_track_for_one_section(self):
        self.song("Own", self.TEXT.format("new tracks: Lead (MIDI) @ Verse; Pad @ Verse") + "\nArrangement:\nVerse\nChorus\nVerse\nVerse #2\n")
        root = self.build(self.dir / "Songs/Own", "Own")
        on = lambda name: [(float(c.find("CurrentStart").get("Value")), float(c.find("CurrentEnd").get("Value")), c.find("Name").get("Value"), c.find("Loop/LoopOn").get("Value"))
                           for t in root.find("LiveSet/Tracks") if sb.LiveSet.name(t) == name for c in t.iter("MidiClip")]
        verses = [(a, b) for a, b, name, _ in on("SECTIONS") if name == "Verse"][:2]
        self.assertEqual(on("Lead"), [(a, b, "Own - Lead", "false") for a, b in verses])
        self.assertEqual(on("Pad"), [])                                          # Live has no empty audio clips

    def test_track_names(self):
        folder = self.song("Own", self.TEXT.format(""), ("Bass.wav",))
        read = lambda text: sb.read_song(folder, {"new tracks": text}).more
        self.assertEqual(read("Pad > KEYS; Lead synth (midi) > no group ;"), [("Pad", "KEYS", False), ("Lead synth", "no group", True)])
        self.assertEqual(read("Lead (MIDI) > KEYS @ chorus; Pad @ Verse; Harp > KEYS @ Tag"),
                         [("Lead", "KEYS", True, "Chorus"), ("Pad", "", False, "Verse"), ("Harp", "KEYS", False)])
        for bad, says in (("Bass", "already a track"), ("Pad; pad", "already a track"), ("Click 2", "another name"), ("> KEYS", "can't read")):
            with self.assertRaisesRegex(sb.BuildError, says):
                read(bad)

    def test_routed_like_the_guide(self):
        live = sb.LiveSet(self.dir / "template.als")
        guide = live.track("Guide")
        sb.val(guide, "Color", 44)
        mine = live.cue_track()
        self.assertEqual((mine.find("Color").get("Value"), sb.LiveSet.name(mine)), ("44", "MY CUES +GUIDE"))
        self.assertIs(live.cue_track(), mine)
        self.assertIsNot(live.track("Guide"), mine)


class InStep(Base):
    def test_sync_equals_a_fresh_build(self):
        rounds = ["Ant\n", "Ant | my cues: Selah @ Verse bar 2; Up @ Chorus\n", "Ant | my cues: Selah @ Verse bar 3; Go @ Chorus\nCat | my cues: Go @ Bridge beat 2\n",
                  "Cat | my cues: Go @ Bridge beat 2\nAnt | arrangement: Chorus; Verse | my cues: Selah @ Verse bar 3\n", "Ant\nCat\n"]
        als = self.make(rounds[0])
        for text in rounds[1:]:
            self.assertIn("notes", self.sync(als, text))
            self.assertEqual(placed_in(als), placed_in(self.make(text)), text)

    def test_empty_tracks_go_in_once(self):
        als = self.make("Ant | new tracks: Pad; Choir\n")
        names = lambda: sorted(n for t in sb.LiveSet(als, self.template).tracks for n in [sb.LiveSet.name(t)] if n in ("Pad", "Choir", "Mine", "Harp"))
        self.assertEqual(names(), ["Choir", "Pad"])

        def change(root):                            # rename one and delete the other
            tracks = root.find("LiveSet/Tracks")
            for t in list(tracks):
                if t.tag == "AudioTrack" and sb.LiveSet.name(t) == "Pad":
                    sb.val(t, "Name/EffectiveName", "Mine")
                elif t.tag == "AudioTrack" and sb.LiveSet.name(t) == "Choir":
                    tracks.remove(t)
        self.edit(als, change)
        self.sync(als, "Ant | new tracks: Pad; Choir; Harp | key: D\n")
        self.assertEqual(names(), ["Harp", "Mine"])
        got = self.sync(als, "Ant | new tracks: Pad; Choir\n")
        self.assertEqual(names(), ["Harp", "Mine"])                              # it might not be empty to you
        self.assertIn("don't use the empty track Harp any more", " ".join(got["notes"]))


    def test_what_you_play_into_an_empty_clip_stays(self):
        text = "Ant | new tracks: Lead (MIDI) @ {} | arrangement: {}\n"
        als = self.make(text.format("Verse", "Intro; Verse; Chorus"))

        def lead(path=als):
            live = sb.LiveSet(path, self.template)
            clips = lambda name: [(float(c.find("CurrentStart").get("Value")), float(c.find("CurrentEnd").get("Value")), len(list(c.iter("MidiNoteEvent"))), c.find("Name").get("Value"))
                                  for t in live.tracks if sb.LiveSet.name(t) == name for c in t.iter("MidiClip")]
            return [c[:3] for c in clips("Lead")], {n: (a, b) for a, b, _, n in clips("SECTIONS")}
        clips, where = lead()
        self.assertEqual(clips, [(*where["Verse"], 0)])

        def play(root):
            clip = next(c for t in root.iter("MidiTrack") if sb.LiveSet.name(t) == "Lead" for c in t.iter("MidiClip"))
            notes = clip.find("Notes/KeyTracks")
            key = ET.SubElement(notes, "KeyTrack", Id="0")
            ET.SubElement(ET.SubElement(key, "Notes"), "MidiNoteEvent", Time="1", Duration="1", Velocity="100", NoteId="1")
            ET.SubElement(key, "MidiKey", Value="60")
        self.edit(als, play)
        self.sync(als, text.format("Verse", "Intro; Chorus; Verse"))              # it goes where the section goes
        clips, where = lead()
        self.assertEqual(clips, [(*where["Verse"], 1)])
        self.sync(als, text.format("Chorus", "Intro; Chorus; Verse"))             # and another section gets its own
        clips, where = lead()
        self.assertEqual(sorted(clips), sorted([(*where["Verse"], 1), (*where["Chorus"], 0)]))
        got = self.sync(als, text.format("Chorus", "Intro; Verse"))              # one with nothing on it isn't a loss
        self.assertEqual(got.get("losses", []), [])
        got = self.sync(als, text.format("Chorus", "Intro; Chorus"))
        self.assertIn("Ant - Lead", " ".join(got["losses"]))


def placed_in(als):
    return placed(ET.fromstring(gzip.decompress(als.read_bytes())))


class InScenes(SessionView):
    def test_cues_in_both_views(self):
        als = self.make("Ant | my cues: Selah @ Verse bar 2; Up @ Verse bar 4; Go @ Chorus | new tracks: Warm Pad\n")
        for both in (False, True):
            self.scenes(als, both)
            verse, chorus, intro = self.row(2), self.row(3), self.row(1)
            start, end, _, el = verse["MY CUES +GUIDE"]
            self.assertEqual((start, end), (0, 13))                          # quiet up to the first, and one clip for both
            self.assertEqual(chorus["MY CUES +GUIDE"][3].find("Name").get("Value"), "Go")
            self.assertNotIn("MY CUES +GUIDE", intro)
            self.assertIn("Warm Pad", [sb.LiveSet.name(t) for t in self.root.iter("AudioTrack")])
        self.assertEqual(len(placed(self.root)), 3 + 2)                          # the arrangement's and the scenes'
        als = self.make("Ant | new tracks: Lead (MIDI) @ Verse\n")
        for both in (False, True):
            self.scenes(als, both)
            self.assertEqual(self.row(2)["Lead"][:2], (0, 16))                   # an empty clip to play into
            self.assertNotIn("Lead", self.row(3))


class Pack(Case):
    def setUp(self):
        super().setUp()
        self.addCleanup(sb.sounds.update, {**sb.PLAIN, "found": None, "ticks": {}})
        pack = self.dir / "Stuff/Click and Guide Samples"
        for n, (folder, name) in enumerate((("Song Sections", "Verse"), ("Song Sections", "Verse 1"), ("Song Sections", "Pre-Chorus"), ("Dynamic Cues", "Build"), ("Dynamic Cues", "1"))):
            save(pack / "English Guides" / folder / f"English - {name}.wav", voice(n))
        for n, name in enumerate(("Accent", "Quarter", "Eighth", "Sixteenth")):
            save(pack / "Click Tracks/Wood" / f"Wood - {name}.wav", array.array("h", [1000 * (n + 1)] * 900))
        self.pack = pack

    def pick(self, **what):
        (self.dir / "Sounds").mkdir(exist_ok=True)
        (self.dir / "Sounds/sounds.json").write_text(json.dumps(what))
        sb.use_sounds(self.dir)

    def test_finds_it_and_your_own_come_first(self):
        self.pick()
        found = sb.packs()
        (one, (name, files)), = found["voices"].items()
        self.assertEqual((name, len(files), [n for n, _ in found["clicks"].values()]), ("English", 5, ["Wood"]))
        self.assertEqual(sb.recording("Verse 1", self.dir / "Cues"), (None, False))
        self.pick(pack=one)
        self.assertEqual(sb.recording("PRE CHORUS", self.dir / "Cues")[0].stem, "English - Pre-Chorus")
        self.assertEqual(sb.recording("Verse 4", self.dir / "Cues")[0].stem, "English - Verse")
        save(self.dir / "Cues/Verse.wav", voice(9))
        self.assertEqual(sb.recording("Verse 1", self.dir / "Cues")[1], True)    # the pack says exactly this
        self.assertEqual(sb.recording("Verse 4", self.dir / "Cues")[1], False)
        folder = self.song("Own", "bpm: 120\nmy cues: Build @ Verse 1 bar 2\nSections:\nVerse 1 4\n")
        self.build(folder, "Own")
        there = {p.name for p in (self.dir / "Builds/Own Project").rglob("*.wav")}
        self.assertTrue({"Placed cue - Verse 1 (English).wav", "Placed cue - 4.wav", "Placed cue - Build (English).wav"} <= there, there)

    def test_the_click_plays_its_own_sounds(self):
        self.pick(click=next(iter(self.found()["clicks"])))
        level = lambda sig: [round(max(sound[i * sb.RATE // 2 * 4 // sig[1]:][:100]), -2) for i in range(sig[0])
                             for sound in [self.click(sig)]]
        self.assertEqual(level((4, 4)), [3000, 2000, 2000, 2000])                # the accent goes on top of the first beat
        self.assertEqual(level((6, 8)), [3000, 3000, 3000, 2000, 3000, 3000])

    def test_a_song_asks_for_a_click_by_name(self):
        twin = self.pack.with_name("Other Clicks")
        for name in ("Accent", "Quarter"):
            save(twin / "Click Tracks/Cowbell" / f"Cowbell - {name}.wav", array.array("h", [500] * 900))
        wood, bell = (next(k for k in self.found()["clicks"] if k.endswith(end)) for end in ("/Wood", "/Cowbell"))
        self.pick(click=wood)
        names = sb.click_names()
        self.assertEqual((names["stick"], names[wood], names[bell]), ("Sticks", "Wood", f"Cowbell ({bell.split('/')[0]})"))
        for asked, got in {"wood": wood, "WOOD": wood, "Wood block": "wood", "Cowbell": "cowbell", names[bell].lower(): bell,
                           "Wood (Elsewhere)": wood, "Your own sounds": None, "Kazoo": None}.items():
            self.assertEqual(sb.click_called(asked), got, asked)
        save(self.dir / "Sounds/Click 1.wav", voice(3, .05))
        self.assertEqual(sb.click_called("your own sounds"), "own")

    def found(self):
        self.pick()
        return sb.packs()

    def click(self, sig):
        path = self.dir / "click.wav"
        song = SimpleNamespace(count_in=0, sections=[sb.Section("", 1, sig)])
        sb.write_click(path, song, sb.tempo_markers([(0.0, 120)], sb.bar_beats(sig)))
        return sb.read_sound(path)

    def test_a_pack_that_went_away(self):
        self.pick(pack="Gone/English", click="Gone/Wood")
        self.assertIn("Gone", sb.missing_pack())
        self.assertEqual(len(sb.ticks()), 3)
        folder = self.song("Own", "bpm: 120\nSections:\nVerse 1 4\n")
        self.build(folder, "Own")
        self.assertIn("isn't in your Session Builder folder any more", self.output)


class Cutter(Case):
    """A guide with a count-in, sections said a bar early, and something extra on a half bar."""
    SAYS = [(0, "1"), (1, "2"), (2, "Intro"), (2.5, "2"), (3, "3"), (3.5, "4"), (5, "Verse"), (5.5, "Drums in"), (9, "Chorus"), (13, "Verse")]

    def setUp(self):
        super().setUp()
        self.words = {n: voice(k, .3) for k, n in enumerate(dict.fromkeys(n for _, n in self.SAYS))}
        guide = array.array("h", bytes(2 * 40 * RATE))
        for at, name in self.SAYS:                   # half bars at 120 BPM take a second
            at = {0: 0, 1: .5, 2: 1, 2.5: 1.25, 3: 1.5, 3.5: 1.75}.get(at, at - 2) * 2
            for i, v in enumerate(self.words[name]):
                guide[int(at * RATE) + i] = v
        self.folder = self.song("Known", "bpm: 120\nstem lead-in: 2 bars\ncount-in: 2\nSections:\nIntro 2\nVerse 4\nChorus 4\nVerse 4\n")
        save(self.folder / "Guide.wav", guide)
        save(self.folder / "Bass.wav", guide)

    def test_names_what_it_hears(self):
        takes, path = cues.look(self.folder)
        self.assertEqual([t.name for t in takes if t.name], ["1", "2", "Intro", "3", "4", "Verse", "Chorus"])
        self.assertEqual([t.place for t in takes if not t.name], ["before Verse"])
        save(self.dir / "mine/Drums in.wav", self.words["Drums in"])
        takes, path = cues.look(self.folder, [("Drums in", self.dir / "mine/Drums in.wav")])
        self.assertIn("Drums in", [t.name for t in takes])
        out = self.dir / "out.wav"
        cues.cut(path, next(t for t in takes if t.name == "Chorus"), out)
        heard, want = sb.read_sound(out), self.words["Chorus"]
        self.assertLess(abs(len(heard) - len(want)), .06 * RATE)
        self.assertGreater(cues.closest(cues.slowed(heard, RATE, 1), cues.slowed(want, RATE, 1), 60), .95)

    def test_through_the_app(self):
        desk = app.Desk(self.dir)
        desk.songs = self.dir / "Songs"
        got = desk.find_cues({"folder": str(self.folder)})
        names = [t["name"] for t in got["takes"]]
        keep = [[names.index("Chorus"), "Chorus"], [names.index(""), "Drums in"]]
        with self.assertRaisesRegex(app.Refused, "Two of these"):
            desk.sounds({"cut": {"folder": str(self.folder), "takes": [keep[0], [keep[1][0], "chorus"]]}})
        self.assertFalse(list((self.dir / "Cues").glob("*")))
        now = desk.sounds({"cut": {"folder": str(self.folder), "takes": keep}})
        self.assertEqual(sorted(p.name for p in (self.dir / "Cues").iterdir()), ["Chorus.wav", "Drums in.wav"])
        self.assertIn(["Drums in", "Drums in.wav", True, ""], now["cues"])
        self.assertEqual([t["have"] for t in desk.find_cues({"folder": str(self.folder)})["takes"] if t["name"] == "Drums in"], ["Your recording"])
        with self.assertRaises(app.Refused):
            desk.sounds({"cut": {"folder": "/else", "takes": keep}})

    def test_a_song_without_a_guide(self):
        with self.assertRaisesRegex(sb.BuildError, "no guide track"):
            cues.look(self.song("Bare", "bpm: 120\nSections:\nVerse 4\n", ("Bass.wav",)))


if __name__ == "__main__":
    unittest.main()
