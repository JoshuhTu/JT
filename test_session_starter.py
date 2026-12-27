"""Run with: python3 -m unittest

What somebody new needs: a folder that's set up, a template to start with or their own, where each kind of instrument goes, and a practice song.
"""
import contextlib
import gzip
import io
import json
import plistlib
import re
import shutil
import tempfile
import unittest
import wave
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

import session_app as app
import session_builder as sb
import session_busses
import session_practice as made_up
import session_template as tools
from session_sync import value

STARTER = Path(__file__).resolve().parent / "app" / "starter"
NAMES = {"Click +CLICK", "Guide +GUIDE", "TEMPO", "SECTIONS", "DRUMS", "Drums", "Aux Drums", "Perc", "Loop", "BASS", "Bass", "Synth Bass", "ACOUSTIC", "AG 1", "AG 2",
         "ELECTRIC", "EG 1", "EG 2", "EG 3", "EG 4", "KEYS", "Piano", "Organ", "Keys 1", "Keys 2", "SYNTH", "Synth Pad", "Synth Lead", "Arp", "Strings", "FX",
         "Synth Loop", "VOCALS", "BGVS", "Vox FX", "CHOIR", "Choir", "STEM", "CLICK", "GUIDE", "A-CLICK", "B-GUIDE", "0-Main", "Main"}


class Starter(unittest.TestCase):
    def setUp(self):
        self.root = ET.fromstring(gzip.decompress((STARTER / "template.als").read_bytes()))

    def test_only_what_live_puts_in_a_set(self):
        """No sounds, devices, paths or names of anybody's."""
        said = {(el.tag, v) for el in self.root.iter() for v in el.attrib.values() if re.search(r"[A-Za-z]", v) and v not in ("true", "false")
                and not re.fullmatch(r"-?[\d.]+e[-+]?\d+", v)}
        routes = {v for tag, v in said if tag in ("Target", "UpperDisplayString")}
        self.assertEqual({v for tag, v in said if tag in ("EffectiveName", "UserName")} - NAMES, set())
        self.assertEqual({v for v in routes if not re.match(r"(Audio|Midi)(In|Out)/(Main|None|GroupTrack|External[./](S0|All/-1))$|Ext\. (In|Out)$|Ext: All Ins$|"
                                                            r"Group$|Master$|None$|Sends Only$", v)}, set())
        self.assertEqual({(t, v) for t, v in said if t not in ("Target", "UpperDisplayString", "EffectiveName", "UserName", "Ableton", "MidiTrack", "NamedRemoteableKeyMidi")},
                         {("Name", "Leave this clip here"), ("RelativePath", "Samples/Stem.wav")})
        self.assertFalse([d for d in self.root.iter("Devices") if len(d)])
        self.assertFalse(any((STARTER / "Samples" / "Stem.wav").read_bytes()[44:]))

    def test_it_has_what_a_build_needs(self):
        live = sb.LiveSet(STARTER / "template.als")
        self.assertIsNotNone(live.tempo)
        self.assertFalse(live.tempo_is_heard())
        self.assertIsNotNone(live.sections)
        self.assertIsNotNone(live.midi_pattern)
        homes = {f: live.name(live.home_group(f)) for f, _ in sb.FAMILIES}
        self.assertEqual({k: homes[k] for k in ("drums", "bass", "acoustic", "electric", "keys", "synth", "vocals", "choir", "fx")},
                         {"drums": "DRUMS", "bass": "BASS", "acoustic": "ACOUSTIC", "electric": "ELECTRIC", "keys": "KEYS", "synth": "SYNTH",
                          "vocals": "VOCALS", "choir": "CHOIR", "fx": "FX"})


class Picked(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        shutil.copyfile(STARTER / "template.als", self.dir / "template.als")

    def live(self, **picks):
        (self.dir / "groups.json").write_text(json.dumps(picks))
        return sb.LiveSet(self.dir / "template.als")

    def home(self, live, stem, group=""):
        t = live.track(stem, "", (), group)
        return next((live.name(g) for g in live.groups() if g.get("Id") == live.parent(t)), "")

    def test_your_pick_beats_the_names(self):
        self.assertEqual(self.home(self.live(), "Strings"), "SYNTH")
        live = self.live(strings="KEYS", bass="no group", drums="Not there", nonsense="KEYS")
        self.assertEqual(self.home(live, "Strings"), "KEYS")        # though SYNTH has a track with that name
        self.assertEqual(self.home(live, "Cello 2"), "KEYS")
        self.assertEqual(self.home(live, "Bass"), "")
        self.assertEqual(self.home(live, "Drums"), "DRUMS")         # a group that this version hasn't got
        self.assertEqual(self.home(live, "Violin", "FX"), "FX")     # what you say for one song comes first

    def test_an_older_version_follows_too(self):
        self.live(strings="KEYS")
        kept = self.dir / "Templates" / "template [x].als"
        kept.parent.mkdir()
        shutil.copyfile(STARTER / "template.als", kept)
        self.assertEqual(self.home(sb.LiveSet(kept), "Strings"), "KEYS")

    def test_a_file_that_makes_no_sense(self):
        for text in ("[]", "{", '{"bass": 3}'):
            (self.dir / "groups.json").write_text(text)
            self.assertEqual(sb.LiveSet(self.dir / "template.als").picks, {})


def theirs(path, without=(), change=None):
    """A set like somebody else's: the starter, without what this app needs."""
    root = tools.opened(STARTER / "template.als")
    tracks = root.find("LiveSet/Tracks")
    for t in list(tracks):
        if t.tag in without or sb.LiveSet.name(t) in without:
            tracks.remove(t)
    if change:
        change(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(ET.tostring(root)))
    return path


class SetUp(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.dir)
        self.base = self.dir / "Stage Session"
        for what in (mock.patch.object(app, "HOME", self.dir / "home"), contextlib.redirect_stdout(io.StringIO())):
            what.__enter__()
            self.addCleanup(what.__exit__, None, None, None)

    def names(self):
        return [sb.LiveSet.name(t) for t in sb.LiveSet(self.base / "template.als").tracks]

    def test_a_folder_for_somebody_new(self):
        tools.set_up(self.base)
        self.assertEqual({p.name for p in self.base.iterdir()} - {"Cues"}, {"Songs", "Setlists", "Samples", "My Templates", "template.als"})      # and no Backup of nothing
        self.assertIn("4/4 BPMs", " ".join(self.names()))
        for ref in tools.opened(self.base / "template.als").iter("FileRef"):
            full = ref.find("Path").get("Value")
            self.assertTrue(not full or Path(full).is_file(), full)

    def test_cues_in_english_on_a_mac_that_is_not(self):
        said = lambda *languages: mock.patch.object(app.subprocess, "run", return_value=mock.Mock(stdout="(\n    " + ",\n    ".join(f'"{x}"' for x in languages) + "\n)\n"))
        with mock.patch.object(app, "MAC", True), mock.patch.object(app, "voices", return_value=[["Daniel", "en_GB"], ["Moira", "en_IE"], ["Anna", "de_DE"]]):
            for languages, voice in ((("en-US", "de-DE"), ""), (("de-DE", "en-US"), "Daniel"), (("zh-Hans-US",), "Daniel"), ((), "")):
                with said(*languages):
                    self.assertEqual(app.english_voice(), voice, languages)
        tools.set_up(self.base, "Daniel")
        self.addCleanup(sb.sounds.update, {**sb.sounds, "voice": ""})
        sb.use_sounds(self.base)
        self.assertEqual((sb.sounds["voice"], sb.sounds["click"]), ("Daniel", "beep"))

    def test_what_is_there_already_stays(self):
        mine = self.base / "Songs/One/song.txt"
        mine.parent.mkdir(parents=True)
        mine.write_text("title: One")
        (self.base / "template.als").write_bytes(b"mine")
        tools.set_up(self.base)
        self.assertEqual((mine.read_text(), (self.base / "template.als").read_bytes()), ("title: One", b"mine"))

    def test_a_song_from_the_practice_audio(self):
        tools.set_up(self.base)
        song = made_up.write(self.base / "Songs")
        self.assertEqual((song.name, len(list(song.glob("*.wav")))), ("Practice Song", 5))
        lengths = set()
        for p in song.glob("*.wav"):
            with wave.open(str(p)) as w:
                lengths.add(w.getnframes())
        self.assertEqual(len(lengths), 1)
        got = sb.read_song(song)
        self.assertEqual((got.bpm, got.key, sum(s.bars for s in got.sections)), (72, "D", 32))
        (song / "song.txt").write_text("title: Mine now")
        again = made_up.write(self.base / "Songs")
        self.assertEqual((song / "song.txt").read_text(), "title: Mine now")
        self.assertEqual(again, song)                # the second time it's there already, with what you changed

    def test_your_own_set_gets_what_is_missing(self):
        for name, without in (("Mine", ("STEM", "TEMPO", "SECTIONS")), ("Only audio", ("STEM", "TEMPO", "MidiTrack"))):
            own = theirs(self.dir / f"Sets/{name}.als", without)
            was = own.read_bytes()
            found = tools.look_over(own)
            self.assertEqual((found["name"], found["groups"], found["finished"], [x.split()[1] for x in found["adds"]]), (name, 9, False, ["STEM", "TEMPO", "SECTIONS"]))
            tools.bring(self.base, own)
            self.assertLessEqual({"STEM", "TEMPO", "SECTIONS", "DRUMS", "CHOIR"}, set(self.names()))
            live = sb.LiveSet(self.base / "template.als")
            self.assertTrue(live.sections is not None and live.midi_pattern is not None and live.tempo is not None)
            self.assertEqual(own.read_bytes(), was)

    def test_clear_out_the_songs(self):
        def used(root):
            track = next(t for t in root.iter("AudioTrack") if sb.LiveSet.name(t) == "Bass")
            clip = next(tools.opened(STARTER / "template.als").iter("AudioClip"))
            for box in track.iterfind("DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events"):
                box.append(tools.plain_clip(clip, "An old song"))
        own = theirs(self.dir / "Mine.als", ("STEM", "TEMPO"), used)
        self.assertEqual(tools.look_over(own)["clips"], 1)
        for empty, left in ((False, 1), (True, 0)):
            tools.bring(self.base, own, empty)
            self.assertEqual(sum(c.find("Name").get("Value") == "An old song" for c in tools.opened(self.base / "template.als").iter("AudioClip")), left)
        self.assertEqual(len(list((self.base / "Backup").glob("*.als"))), 1)

    def test_sets_it_can_not_use(self):
        for own, why in ((theirs(self.dir / "a.als", ("AudioTrack",)), "no audio track"), (self.dir / "b.als", "isn't a Live set")):
            if not own.exists():
                own.write_bytes(b"hello")
            with self.assertRaisesRegex(sb.BuildError, why):
                tools.look_over(own)

    def test_fixing_the_one_you_have(self):
        """Somebody put their own set in the folder as template.als."""
        mine = theirs(self.base / "template.als", ("STEM", "TEMPO", "SECTIONS"))
        with self.assertRaisesRegex(sb.BuildError, "Template page can add it"):
            sb.LiveSet(mine)
        was, desk = mine.read_bytes(), app.Desk(self.base)
        self.assertIn("STEM", desk.template()["error"])
        self.assertEqual(len(desk.swap({"mine": True})["found"]["adds"]), 3)
        got = desk.swap({"use": True})
        self.assertNotIn("error", got["template"])
        self.assertEqual((self.base / got["backup"]).read_bytes(), was)

    def test_choosing_in_the_app(self):
        tools.bring(self.base)
        desk, own = app.Desk(self.base), theirs(self.dir / "Mine.als", ("STEM", "SYNTH"))
        with self.assertRaisesRegex(app.Refused, "Choose the set again"):
            desk.swap({"use": True})
        was = (self.base / "template.als").read_bytes()
        with mock.patch.object(app, "pick_set", return_value=own):
            self.assertEqual(desk.swap({})["found"]["name"], "Mine")
        self.assertEqual((self.base / "template.als").read_bytes(), was)      # it only looked
        got = desk.swap({"use": True, "empty": True})
        self.assertEqual((self.base / got["backup"]).read_bytes(), was)
        self.assertNotIn("SYNTH", [g for g in got["template"]["homes"].values()])
        self.assertIsNone(got["template"]["news"])
        self.assertIn("SYNTH", desk.swap({"starter": True})["template"]["homes"].values())
        with mock.patch.object(app, "pick_set", return_value=None):
            self.assertEqual(desk.swap({}), {})

    def test_saying_where_things_go(self):
        tools.bring(self.base)
        desk = app.Desk(self.base)
        got = desk.groups({"family": "strings", "group": "KEYS"})["template"]
        self.assertEqual((got["homes"]["strings"], got["auto"]["strings"], got["picks"]), ("KEYS", "SYNTH", {"strings": "KEYS"}))
        got = desk.groups({"family": "bass", "group": sb.NO_GROUP})["template"]
        self.assertNotIn("bass", got["homes"])
        got = desk.groups({"family": "strings", "group": ""})["template"]
        self.assertEqual((got["homes"]["strings"], got["picks"]), ("SYNTH", {"bass": sb.NO_GROUP}))
        for ask in ({"family": "kazoo", "group": "KEYS"}, {"family": "bass", "group": "KEYS\nx"}):
            with self.assertRaises(app.Refused):
                desk.groups(ask)

    def test_an_older_live(self):
        live = sb.LiveSet(STARTER / "template.als")
        for have, says in ((None, []), ([], ["Note"]), ([((11, 3), "Ableton Live 11 Suite")], ["Fix"]), ([((11, 3), "11"), ((12, 4), "12")], []), ([((12, 10), "12")], [])):
            with mock.patch.object(app, "lives", return_value=have):
                self.assertEqual([x[0] for x in app.fits(live)], says, have)

    def test_finds_live(self):
        for name, version in (("Ableton Live 12 Suite", "12.4.17 (2026-01-01_abc)"), ("Ableton Live 11 Intro", "11.3.4"), ("Ableton Live 9 Lite", None)):
            about = self.dir / "Applications" / f"{name}.app" / "Contents" / "Info.plist"
            about.parent.mkdir(parents=True)
            about.write_bytes(plistlib.dumps({"CFBundleShortVersionString": version} if version else {}))
        app.lives.cache_clear()
        self.addCleanup(app.lives.cache_clear)
        with mock.patch.object(app, "MAC", True), mock.patch.object(app, "APPS", [self.dir / "Applications", self.dir / "Nowhere"]):
            self.assertEqual(app.lives(), [((11, 3), "Ableton Live 11 Intro"), ((12, 4), "Ableton Live 12 Suite")])


class Whole(unittest.TestCase):
    """A new template with everything in it, and the list you switch between."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp()).resolve() / "Stage Session"
        self.addCleanup(shutil.rmtree, self.base.parent)
        self.addCleanup(sb.sounds.update, dict(sb.sounds))
        self.base.mkdir()
        for name in ("Intro", "Verse", "Verse 1", "Verse 2", "Chorus", "Bridge", "Ending", "Tag", *"1234"):
            self.wav(self.base / "Click and Guide" / "English Guides" / "Song Sections" / f"English - {name}.wav")
        out = contextlib.redirect_stdout(io.StringIO())
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)

    @staticmethod
    def wav(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as w:
            w.setparams((1, 2, 8000, 0, "NONE", ""))
            w.writeframes(b"\x00\x20\x00\xe0" * 1500)

    def job(self, file="template.als"):
        return tools.Template(self.base / file)

    def groups(self, file="template.als"):
        job = self.job(file)
        return [job.name(g) for g in job.tracks.findall("GroupTrack")]

    def list(self):
        return {x["name"]: x["now"] for x in tools.mine(self.base)}

    def test_everything(self):
        got = tools.start(self.base)
        self.assertEqual((got["guide"], got["lanes"], got["name"], got["backup"]), ("English", ["drones", "textures", "loops", "perc"], "Starter", ""))
        self.assertGreater(got["cues"], 10)
        self.assertLessEqual({"4/4 FLOWS", "6/8 FLOWS", "drones", "textures", "loops", "perc", "DRUMS", "CHOIR"}, set(self.groups()))
        root = tools.opened(self.base / "template.als")
        scenes = [value(s, "Name") for s in root.iterfind("LiveSet/Scenes/Scene")]
        self.assertEqual(got["scenes"], len([s for s in scenes if "BPM" in s]))
        self.assertGreater(got["scenes"], 10)
        self.assertEqual(sum(s.endswith(" PAD") for s in scenes), 12)       # a row for every key
        self.assertEqual({len(t.findall("DeviceChain/MainSequencer/ClipSlotList/ClipSlot")) for t in root.iterfind("LiveSet/Tracks/*") if t.tag in ("AudioTrack", "MidiTrack")},
                         {len(scenes)})              # Live counts on every track having a slot for every scene
        for ref in root.iter("FileRef"):
            path = value(ref, "Path")
            self.assertTrue(not path or Path(path).is_file(), path)
        report = app.Desk(self.base).template()
        self.assertEqual((report["missing"], report["busses"]["kind"], [c for c in report["checks"] if c[0] == "Optional"]), ([], "group", []))

    def test_twice_adds_nothing(self):
        tools.start(self.base)
        was = tools.opened(self.base / "template.als")
        got = tools.prepare(self.base, lanes=True)
        now = tools.opened(self.base / "template.als")
        self.assertEqual((got["lanes"], got["flows"], got["scenes"]), ([], 0, 0))
        count = lambda root: (len(root.findall("LiveSet/Tracks/*")), len(root.findall("LiveSet/Scenes/Scene")), sum(1 for _ in root.iter("AudioClip")))
        self.assertEqual(count(now), count(was))

    def test_stems_go_where_they_went(self):
        """The groups for what you play live have names like stems do, and stems never land in them."""
        shutil.copyfile(STARTER / "template.als", self.base / "plain.als")
        tools.start(self.base)
        homes = []
        for file in ("plain.als", "template.als"):
            live = sb.LiveSet(self.base / file)
            ids = {g.get("Id"): live.name(g) for g in live.tracks.findall("GroupTrack")}
            homes.append({stem: ids.get(live.parent(live.track(stem)), "") for stem in ("Perc", "Percussion", "Loop", "Loops", "Drone", "Pad", "Texture", "Shaker", "Drums", "Synth Loop", "Strings")})
        self.assertEqual(*homes)

    def test_only_what_you_want(self):
        want = {"clicks": False, "cues": False, "lanes": ["loops"], "groups": ["DRUMS", "KEYS"], "busses": "audio"}
        got = tools.start(self.base, want, "Small: band/night")
        self.assertEqual((got["cues"], got["flows"], got["scenes"], got["lanes"], got["name"], got["guide"]), (0, 0, 0, ["loops"], "Small band night", ""))
        self.assertEqual(sorted(self.groups()), sorted(["DRUMS", "KEYS", "loops", sb.BUSSES]))
        self.assertEqual(session_busses.Busses(self.job()).kind(), "audio")
        self.assertEqual(tools.choices(tools.noted(self.base)["want"]), {**tools.choices(), **want})      # what the page starts with next time
        got = tools.start(self.base, {**want, "lanes": [], "groups": [], "busses": "returns"})
        self.assertEqual((self.groups(), got["name"]), ([], "Starter"))
        self.assertEqual(self.list(), {"Starter": True, "Small band night": False})

    def test_a_set_you_play_from_loops(self):
        """No groups for stems, and more kinds of loops. Songs with stems still build, and none of those land among the loops."""
        got = tools.start(self.base, {"lanes": tools.ALL_LANES, "groups": []}, "Loops")
        self.assertEqual(got["lanes"], ["drones", "textures", "loops", "perc", "arps", "strings", "vox", "fx"])
        self.assertEqual([g for g in self.groups() if "FLOWS" not in g], got["lanes"])
        self.assertEqual({session_busses.usual(x) for x in ("vox", "arps", "strings")}, {"VOX", "KEYS"})
        song = self.base / "Songs" / "Ant"
        for name in ("Vox 1", "Strings 1", "FX 1", "Arp 1", "Drums"):
            self.wav(song / f"{name}.wav")
        self.wav(self.base / "Loops" / "Slow choir chop 120 C.wav")
        (song / "song.txt").write_text("bpm: 120\nkey: C\nloops: Loops/Slow choir chop 120 C.wav @ Chorus\nSections:\nVerse 4\nChorus 4\n")
        for layout in ("", "songs"):
            als, notes = sb.build([sb.read_song(song)], "Set " + layout, self.base / "template.als", self.base / "Cues", self.base / "Out", layout=layout)
            tracks, name = tools.opened(als).find("LiveSet/Tracks"), lambda t: value(t, "Name/EffectiveName")
            names = {g.get("Id"): name(g) for g in tracks.findall("GroupTrack")}
            where = {(name(t), names.get(value(t, "TrackGroupId"), "")) for t in tracks.findall("AudioTrack")
                     for c in t.iterfind("DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events/AudioClip")}
            home = "Ant" if layout else ""
            self.assertLessEqual({*((x, home) for x in ("Vocals 1", "Strings 1", "Fx 1", "Arp 1", "Drums")), ("Slow choir chop C", "vox")}, where)
            self.assertFalse([n for n in notes if "which group" in n])

    def test_more_groups_later(self):
        tools.start(self.base)
        desk = app.Desk(self.base)
        self.assertEqual((desk.template()["missing"], desk.template()["more"]), ([], ["arps", "strings", "vox", "fx"]))
        self.assertEqual(list(desk.lanes()), ["perc", "loops", "drones", "textures"])
        got = desk.prepare({"lanes": ["arps", "fx", "kazoo"]})
        self.assertEqual((got["lanes"], got["template"]["more"]), (["arps", "fx"], ["strings", "vox"]))
        self.assertEqual([g for g in self.groups() if "FLOWS" not in g][:7], ["drones", "textures", "loops", "perc", "arps", "fx", "DRUMS"])
        self.assertEqual(list(desk.lanes()), ["perc", "loops", "drones", "textures", "arps", "fx"])
        self.assertEqual((got["template"]["homes"]["fx"], got["template"]["homes"]["synth"]), ("FX", "SYNTH"))      # stems go where they did
        self.wav(self.base / "Loops" / "Slow arp 90.wav")
        self.wav(self.base / "Loops" / "Choir chop 90.wav")
        self.assertEqual({x["name"]: x["lane"] for x in desk.loops({})["files"]}, {"Slow arp": "arps", "Choir chop": "loops"})
        self.assertEqual(desk.prepare({"lanes": ["arps"]})["lanes"], [])

    def test_nonsense_you_want(self):
        for odd in (None, 3, [], {"lanes": "all", "groups": {"DRUMS": 1}, "busses": "bus", "clicks": "x"}, {"lanes": None}):
            self.assertEqual(tools.choices(odd), tools.choices())
        self.assertEqual(tools.choices({"lanes": ["perc", "kazoo", 3], "groups": ["CHOIR", "BASS"]})["lanes"], ["perc"])

    def test_switching_loses_nothing(self):
        own = theirs(self.base / "template(old).als", ("SYNTH",))
        was = own.read_bytes()
        tools.start(self.base, {"cues": False, "clicks": False}, "Sunday")
        sunday = (self.base / "template.als").read_bytes()
        self.assertEqual(tools.switch(self.base, "template(old).als"), "template(old)")
        self.assertNotIn("SYNTH", self.groups())
        self.assertEqual(own.read_bytes(), was)      # a file of yours is only copied
        self.assertEqual((self.base / "My Templates/Sunday.als").read_bytes(), sunday)
        tools.set_busses(self.base, "returns")       # what you change stays with the one you changed
        mine = (self.base / "template.als").read_bytes()
        name = tools.noted(self.base)["name"]
        self.assertEqual(tools.switch(self.base, "My Templates/Sunday.als"), "Sunday")
        self.assertEqual((self.base / "template.als").read_bytes(), sunday)
        self.assertEqual((self.base / f"My Templates/{name}.als").read_bytes(), mine)
        tools.set_busses(self.base, "audio")
        tools.switch(self.base, f"My Templates/{name}.als")
        self.assertEqual((self.base / "template.als").read_bytes(), mine)
        old = [p for p in (self.base / "Backup").glob("Sunday *.als") if p.read_bytes() == sunday]
        self.assertEqual(len(old), 1)                # and how Sunday was before that is in Backup

    def test_the_first_time_with_your_own(self):
        """Somebody who had a template before there was a list."""
        theirs(self.base / "template.als", ("SYNTH",))
        was = (self.base / "template.als").read_bytes()
        self.assertEqual(self.list(), {"": True})
        got = tools.start(self.base, {"cues": False, "clicks": False})
        self.assertEqual(self.list(), {"Starter": True, "My template": False})
        self.assertEqual(((self.base / "My Templates/My template.als").read_bytes(), (self.base / got["backup"]).read_bytes()), (was, was))

    def test_naming(self):
        tools.start(self.base, {"cues": False, "clicks": False})
        self.assertEqual(tools.save_as(self.base, " Acoustic / night "), "Acoustic night")
        self.assertEqual(tools.save_as(self.base, "acoustic night"), "acoustic night 2")
        self.assertEqual(self.list(), {"acoustic night 2": True, "Acoustic night": False, "Starter": False})
        with self.assertRaisesRegex(sb.BuildError, "a name first"):
            tools.save_as(self.base, " / ")
        tools.take_off(self.base, "My Templates/Starter.als")
        self.assertEqual(set(self.list()), {"acoustic night 2", "Acoustic night"})
        self.assertEqual(len(list((self.base / "Backup").glob("Starter *.als"))), 1)
        for wrong in ("My Templates/Starter.als", "../x.als", "template.als", "My Templates/../template.als"):
            for do in (tools.switch, tools.take_off):
                with self.assertRaises(sb.BuildError):
                    do(self.base, wrong)

    def test_what_is_not_on_the_list(self):
        tools.start(self.base, {"cues": False, "clicks": False})
        tools.bussed(self.base / "template.als", "returns")      # a version for one set
        shutil.copyfile(self.base / "template.als", self.base / "template(song).als")
        shutil.copyfile(self.base / "template.als", self.base / "Templates" / "Choir night.als")
        self.assertEqual(self.list(), {"Starter": True, "Choir night": False})
        with self.assertRaisesRegex(sb.BuildError, "in Finder"):
            tools.take_off(self.base, "Templates/Choir night.als")

    def test_in_the_app(self):
        desk = app.Desk(self.base)
        got = desk.swap({"starter": True, "name": "Sunday", "want": {"cues": False, "clicks": False, "lanes": []}})
        self.assertEqual(got["template"]["mine"][0]["name"], "Sunday")
        self.assertEqual(got["template"]["missing"], ["drones", "textures", "loops", "perc"])
        self.assertEqual(got["template"]["want"]["lanes"], [])
        got = desk.templates({"do": "busses", "kind": "returns", "of": {"BASS": "KEYS"}})
        self.assertEqual((got["template"]["busses"]["kind"], got["template"]["busses"]["of"]["BASS"]), ("returns", "KEYS"))
        self.assertTrue((self.base / got["backup"]).is_file())
        self.assertEqual(desk.templates({"do": "save", "name": "Choir"})["template"]["mine"][0]["name"], "Choir")
        got = desk.templates({"do": "use", "file": "My Templates/Sunday.als"})
        self.assertEqual([(x["name"], x["now"]) for x in got["template"]["mine"]], [("Sunday", True), ("Choir", False)])
        self.assertEqual(len(desk.templates({"do": "remove", "file": "My Templates/Choir.als"})["template"]["mine"]), 1)
        for wrong in ({}, {"do": "busses", "kind": "bus"}, {"do": "dance"}):
            with self.assertRaises(app.Refused):
                desk.templates(wrong)


if __name__ == "__main__":
    unittest.main()
