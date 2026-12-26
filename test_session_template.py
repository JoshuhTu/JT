"""Run with: python3 -m unittest

The template here is a stand-in, so these check what's added to it, not that Live opens it.
"""
import gzip
import json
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

    def test_grouping_a_stem_in_a_set_from_before(self):
        als = self.make("Ant | tracks: Keys > no group\n")
        path = sync.record_path(als)
        old = json.loads(path.read_text())           # what the app wrote before stems had names and groups
        old["text"] = old["seen"] = "Ant\n"
        for song in old["songs"]:
            song.pop("routes")
            song["changes"].pop("tracks")
            for clip in song["clips"]:
                clip.pop("stem")
        path.write_text(json.dumps(old))
        where = lambda: {sb.LiveSet.name(t): value(t, "TrackGroupId") for t in self.root(als).find("Tracks") if t.tag == "AudioTrack"
                         and any(value(c, "Name") == "Ant - Keys" for c in sb.LiveSet.events(t))}
        self.assertEqual(where(), {"Keys": "-1"})
        got = sync.sync(als, "Ant | tracks: Keys > BAND\n", "Set", self.dir / "Songs", self.template, self.dir / "Cues")
        self.assertEqual(got.get("losses", []), [])
        self.assertEqual(where(), {"Keys": "40"})
        self.assertTrue(any("nothing plays on Keys" in n for n in got["notes"]))

    def test_every_time_signature(self):
        names = {sig: [n for n, _ in tools.counts(sig)] for sig in tools.METERS}
        self.assertEqual(names[4, 4], ["1 2 3 4 (4/4)", "2 3 4 (4/4)", "3 4 (4/4)"])
        self.assertEqual(names[3, 4], ["1 2 3 (3/4)", "2 3 (3/4)"])
        self.assertEqual(names[6, 8], ["1 2 (6/8 big beats)", "1 2 3 4 5 6 (6/8)", "4 5 6 (6/8)"])
        for sig, rows in ((sig, tools.counts(sig)) for sig in [*tools.METERS, (15, 8), (11, 8), (2, 2)]):
            self.assertTrue(rows)
            for _, beats in rows:                    # every number is inside the bar
                self.assertTrue(all(0 <= at < sb.bar_beats(sig) for at, _ in beats), sig)

    def test_numbers_land_on_their_beats(self):
        cues = self.dir / "Cues"
        cues.mkdir()
        for n in range(1, 13):                       # half a second of nothing, then the number
            quiet = [0] * 24000
            sb.write_wav(cues / f"{n}.wav", sb.array.array("h", quiet + [9000] * 4800))
        got = tools.prepare(self.dir, flows=False)
        live = self.root()
        names = [value(s, "Name") for s in live.find("Scenes")]
        self.assertIn("2 3 4 (4/4)", names)
        self.assertNotIn("1", names)                 # the numbers aren't cues of their own
        self.assertEqual(len(names), 3 + got["cues"])
        clip = next(c for c in live.iter("AudioClip") if value(c, "Name") == "2 3 4 (4/4)")
        self.assertEqual((value(clip, "IsWarped"), float(value(clip, "CurrentEnd"))), ("true", 4))
        sound = sb.read_sound(self.dir / "Samples" / "Live Cues" / "Count 2 3 4 4-4.wav")
        beat = 60 / 84 * sb.RATE
        loud = [i for i, v in enumerate(sound) if abs(v) > 3000]
        starts = [i for k, i in enumerate(loud) if k == 0 or i - loud[k - 1] > 2000]
        self.assertEqual([round(i / beat, 2) for i in starts], [1, 2, 3])

    def test_a_new_click_goes_into_the_clicks_you_have(self):
        folder = self.dir / "Samples" / "BPM Clicks"
        folder.mkdir(parents=True)
        path = folder / "62 BPM 6-8.wav"
        sb.write_click(path, tools.SimpleNamespace(count_in=0, sections=[sb.Section("", 5, (6, 8))]), sb.tempo_markers([(0.0, 62)], 15))
        was = path.read_bytes()
        (self.dir / "Sounds").mkdir()
        (self.dir / "Sounds" / "sounds.json").write_text('{"click": "wood", "turn": 1}')
        sb.use_sounds(self.dir)
        self.addCleanup(sb.sounds.update, {**sb.PLAIN})
        tools.new_clicks(self.dir)
        self.assertEqual(len(was), len(path.read_bytes()))
        self.assertNotEqual(was, path.read_bytes())

    def test_syncing_puts_the_new_click_in(self):
        als = self.make("Ant\n")
        self.assertEqual(sync.compare(self.read(als), "Ant\n", self.dir / "Songs")[0], "same")
        (self.dir / "Sounds").mkdir()
        (self.dir / "Sounds" / "sounds.json").write_text('{"click": "cowbell", "turn": 1}')
        sb.use_sounds(self.dir)
        self.addCleanup(sb.sounds.update, {**sb.PLAIN})
        self.assertNotEqual(sync.compare(self.read(als), "Ant\n", self.dir / "Songs")[0], "same")
        self.assertIn("notes", sync.sync(als, "Ant\n", "Set", self.dir / "Songs", self.template, self.dir / "Cues"))
        self.assert_same_set(als, self.make("Ant\n"))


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
