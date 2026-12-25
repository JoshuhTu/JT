"""Run with: python3 -m unittest

The template here is a stand-in, so these check what's added to it, not that Live opens it.
"""
import gzip
import unittest
import xml.etree.ElementTree as ET

import session_builder as sb
import session_scenes as scenes
import session_sync as sync
import session_template as tools
from session_sync import value
from test_session_builder import CLIP, track
from test_session_scenes import SCENE, SLOTS
from test_session_sync import Base

ROUTE = '<AudioOutputRouting><Target Value="{}"/></AudioOutputRouting>'
SENDS = '<Mixer><Sends><TrackSendHolder Id="0"><Send><Manual Value="{}"/><AutomationTarget Id="{}7"/></Send></TrackSendHolder></Sends>'


def full(id, name, out="AudioOut/None", send=1):
    return track(id, name).replace("<Mixer>", ROUTE.format(out) + SENDS.format(send, id))


class Tools(Base):
    def setUp(self):
        super().setUp()
        group = full(40, "BAND").replace("AudioTrack", "GroupTrack").replace("<MainSequencer>", "<Off>").replace("</MainSequencer>", "</Off>")
        inner = full(41, "Aux", "AudioOut/GroupTrack", 0).replace('<TrackGroupId Value="-1"/>', '<TrackGroupId Value="40"/>')
        text = gzip.decompress(self.template.read_bytes()).decode()
        text = text.replace("<ReturnTrack", full(31, "Click Track") + full(32, "Guide") + group + inner + "<ReturnTrack", 1)
        text = text.replace("<MainSequencer>", "<MainSequencer>" + SLOTS).replace(
            "<Transport>", "<Scenes>" + SCENE.format(3, "62 BPM") + SCENE.format(4, "Song") + "</Scenes><Transport>")
        root = ET.fromstring(text)
        click = next(t for t in root.iter("AudioTrack") if sb.LiveSet.name(t) == "Click Track")
        for slot in click.find("DeviceChain/MainSequencer/ClipSlotList"):      # one is a flow, the other a song's
            mine = ET.fromstring(CLIP)
            sb.val(mine, "IsWarped", True)
            slot.find("ClipSlot/Value").append(mine)
        self.template.write_bytes(gzip.compress(ET.tostring(root)))

    def root(self, path=None):
        return ET.fromstring(gzip.decompress((path or self.template).read_bytes())).find("LiveSet")

    def places(self, live, name):
        t = next(t for t in live.find("Tracks") if sb.LiveSet.name(t) == name)
        return [(float(value(c, "CurrentStart")), float(value(c, "CurrentEnd"))) for c in sb.LiveSet.events(t)]

    def test_what_it_adds(self):
        got = tools.prepare(self.dir)
        self.assertEqual(got["flows"], 1)            # only the scene that's called 62 BPM
        self.assertTrue((self.dir / got["backup"]).is_file())
        live = self.root()
        names = [sb.LiveSet.name(t) for t in live.find("Tracks")]
        self.assertEqual(names[names.index("Guide"):][:5], ["Guide", "LIVE CUES", "4/4 FLOWS", "4/4 BPMs", "BAND"])
        every = {sb.LiveSet.name(t): t for t in live.find("Tracks")}
        self.assertEqual(value(every["4/4 BPMs"], "TrackGroupId"), every["4/4 FLOWS"].get("Id"))
        self.assertEqual(value(every["4/4 BPMs"], "DeviceChain/AudioOutputRouting/Target"), "AudioOut/GroupTrack")
        self.assertEqual(value(every["4/4 FLOWS"], "DeviceChain/Mixer/Sends/TrackSendHolder/Send/Manual"), "1")
        ids = [e.get("Id") for e in live.iter() if sb.is_pointee(e)] + [t.get("Id") for t in live.find("Tracks")]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertGreater(int(value(live, "NextPointeeId")), max(map(int, ids)))
        self.assertEqual(self.places(live, "4/4 BPMs"), [(12, 32)])  # after what the template has
        self.assertEqual([m.find("Name").get("Value") for m in live.iter("Locator")],
                         ["62 BPM 4/4 [nosong] [0:00] #flow", "> 62 BPM +LOOP", "STOP"])
        # Each cue has a scene in which nothing else plays or stops.
        count = 2 + 1 + got["cues"]
        self.assertEqual(len(live.find("Scenes")), count)
        for t in live.find("Tracks"):
            for slots in t.iter("ClipSlotList"):
                self.assertEqual(len(slots), count)
                clips = [s.find("ClipSlot/Value/*") for s in slots][2:]
                self.assertEqual(sum(c is not None for c in clips), got["cues"] if t is every["LIVE CUES"] else 0)
                self.assertEqual({value(s, "HasStop") for s in list(slots)[2:]}, {"true" if t is every["LIVE CUES"] else "false"})

    def test_adding_again_only_refreshes_the_cues(self):
        first = tools.prepare(self.dir)
        (self.dir / "Cues").mkdir()
        (self.dir / "Cues" / "Selah.wav").write_bytes((self.dir / "Samples/Live Cues/Intro.wav").read_bytes())
        again = tools.prepare(self.dir)
        self.assertEqual((again["cues"], again["flows"]), (first["cues"] + 1, 0))
        live = self.root()
        self.assertEqual(len(live.find("Scenes")), 3 + again["cues"])
        self.assertEqual(sum(sb.LiveSet.name(t) == "LIVE CUES" for t in live.find("Tracks")), 1)
        self.assertEqual(len(list(live.iter("Locator"))), 3)

    def test_the_clicks_stay_behind_the_last_song(self):
        tools.prepare(self.dir)
        als = self.make("Ant\nBee | after: continue\n")
        live = self.root(als)
        marks = [(float(value(m, "Time")), value(m, "Name")) for m in live.iter("Locator")]
        self.assertEqual([n for _, n in marks][-4:], ["STOP", "62 BPM 4/4 [nosong] [0:00] #flow", "> 62 BPM +LOOP", "STOP"])
        self.assertEqual(self.places(live, "4/4 BPMs"), [(marks[-3][0], marks[-1][0])])
        now = self.read(als)
        self.assertEqual(sync.compare(now, "Ant\nBee | after: continue\n", self.dir / "Songs")[0], "same")
        self.assertEqual([s["name"] for s in now.summary()], ["Ant", "Bee"])

        text = "Bee\nAnt\nCat\n"                     # a new last song goes in front of them
        self.assertIn("notes", sync.sync(als, text, "Set", self.dir / "Songs", self.template, self.dir / "Cues"))
        now = self.read(als)
        self.assertEqual([s.name for s in now.songs][:3], ["Bee", "Ant", "Cat"])
        self.assertTrue(now.songs[3].flows)
        points = sync.points_of(sync.envelope(now.live, "Tempo"))
        self.assertEqual(sync.value_at(points, now.songs[3].begin, True), 62)

        got, _ = scenes.build(als, self.template, True)
        self.assertFalse([1 for s in list(self.root(got).find("Scenes"))[:-3 - len(tools.SAY)] if "#flow" in value(s, "Name")])
        self.assertEqual(len(list(self.root(got).iter("Locator"))), len(now.marks))

    def test_usual_tempos_without_flow_scenes(self):
        root = ET.fromstring(gzip.decompress(self.template.read_bytes()))
        sb.val(root.find("LiveSet/Scenes")[0], "Name", "Other")
        self.template.write_bytes(gzip.compress(ET.tostring(root)))
        self.assertEqual(tools.prepare(self.dir, cues=False)["flows"], len(tools.USUAL))
        live = self.root()
        self.assertEqual(len(self.places(live, "6/8 BPMs")), len(tools.USUAL) // 2)
        self.assertEqual(self.places(live, "6/8 BPMs"), self.places(live, "TEMPO")[-(len(tools.USUAL) // 2):])


class Guests(Base):
    def test_two_songs_added_in_live(self):
        als = self.make("Ant\n")

        def add(root):
            box = root.find("LiveSet/Locators/Locators")
            for k, name in enumerate(("Mine", "Also mine")):
                loc = ET.SubElement(box, "Locator", Id=str(90 + k))
                ET.SubElement(loc, "Time", Value=str(400 + 40 * k))
                ET.SubElement(loc, "Name", Value=name)
        self.edit(als, add)
        self.assertEqual([s.name for s in self.read(als).songs], ["Ant", "Mine", "Also mine"])


del Base        # its tests run in their own file

if __name__ == "__main__":
    unittest.main()
