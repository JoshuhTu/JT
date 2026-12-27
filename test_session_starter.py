"""Run with: python3 -m unittest

The template that new people start with, and where you say each kind of instrument goes.
"""
import gzip
import json
import re
import shutil
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

import session_builder as sb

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


if __name__ == "__main__":
    unittest.main()
