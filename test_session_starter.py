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
import session_practice as made_up
import session_template as tools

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
        self.assertEqual({p.name for p in self.base.iterdir()} - {"Cues"}, {"Songs", "Setlists", "Samples", "template.als"})      # and no Backup of nothing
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


if __name__ == "__main__":
    unittest.main()
