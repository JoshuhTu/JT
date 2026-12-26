"""Run with: python3 -m unittest

The LTC here is read back by a small decoder. It was also checked once with
libltc, which other timecode programs use.
"""
import array
import gzip
import json
import re
import tempfile
import unittest
import wave
import xml.etree.ElementTree as ET
from pathlib import Path

import session_builder as sb
import session_scenes as scenes
import session_sync as sync
import session_timecode as tc
import test_session_scenes as views
import test_session_sync as sets


def read_ltc(path):
    """[(hours, minutes, seconds, frames)], from where the level flips."""
    with wave.open(str(path), "rb") as w:
        samples = array.array("h", w.readframes(w.getnframes()))
    flips = [i for i in range(1, len(samples)) if (samples[i] > 0) != (samples[i - 1] > 0)]
    gaps = [b - a for a, b in zip(flips, flips[1:])]
    whole = sorted(gaps)[-len(gaps) // 10]           # how long a 0 lasts
    bits, k = [], 0
    while k < len(gaps):
        half = gaps[k] < whole * .75
        bits.append(int(half))
        k += 2 if half else 1
    text, out = "".join(map(str, bits)), []
    at = text.find("0011111111111101")
    while at >= 0:
        if at >= 64:
            n = lambda a, b: int(text[at - 64 + a:at - 64 + b][::-1], 2)
            out.append((n(48, 52) + 10 * n(56, 58), n(32, 36) + 10 * n(40, 43), n(16, 20) + 10 * n(24, 27), n(0, 4) + 10 * n(8, 10)))
        at = text.find("0011111111111101", at + 16)
    return out


class Sound(unittest.TestCase):
    def test_every_rate_can_be_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.wav"
            for rate, (count, real, _) in tc.RATES.items():
                tc.write_ltc(path, "05:08:58:00", rate, 6.5)
                first = tc.frame_at("05:08:58:00", rate)
                got = read_ltc(path)
                self.assertGreaterEqual(len(got), int(6.5 * real))
                self.assertEqual(got, [tc.time_of(first + k, rate) for k in range(len(got))], rate)
                with wave.open(str(path), "rb") as w:
                    samples = array.array("h", w.readframes(w.getnframes()))
                    self.assertAlmostEqual(w.getnframes(), (int(6.5 * real) + 2) * sb.RATE / real, delta=1)
                self.assertEqual((max(samples), min(samples)), (16383, -16383))

    def test_dropped_numbers(self):
        after = lambda t: tc.time_of(tc.frame_at(t, "29.97") + 1, "29.97")
        self.assertEqual(after("01:00:59:29"), (1, 1, 0, 2))
        self.assertEqual(after("01:09:59:29"), (1, 10, 0, 0))
        self.assertEqual(after("23:59:59:29"), (0, 0, 0, 0))
        self.assertEqual(tc.frame_at("01:00:00:00", "29.97"), 107892)
        for rate in tc.RATES:
            for n in list(range(0, 40000, 7)) + [107891, 107892, 1078919]:
                self.assertEqual(tc.frame_at("{:02d}:{:02d}:{:02d}:{:02d}".format(*tc.time_of(n, rate)), rate), n)

    def test_what_you_can_write(self):
        for text, want in (("5", "05:00:00:00"), ("05:30:00", "05:30:00:00"), ("1:02:03;04", "01:02:03:04"), ("None", "none"), ("", "")):
            self.assertEqual(tc.parse(text), want)
        for text in ("24", "1:60:00:00", "five", "1:2:3", "-1", "01:00:00:24"):
            with self.assertRaises(sb.BuildError):
                tc.parse(text)

    def test_hours(self):
        self.assertEqual([x[:2] for x in tc.starts(["", "", ""])], ["01", "02", "03"])
        self.assertEqual(tc.starts(["", "none", "01:00:00:00", ""]), ["05:00:00:00", "", "01:00:00:00", "04:00:00:00"])
        self.assertEqual([x[:2] for x in tc.starts([""] * 25)][-3:], ["23", "00", "01"])


HOLDER = """<TrackSendHolder Id="{}"><Send><Manual Value="{}"/><KeyMidi/><AutomationTarget Id="{}"/></Send>
<EnabledByUser Value="true"/></TrackSendHolder>"""


def routing(id, out="AudioOut/Main", level="0.0003162277571"):
    return f"""<AudioOutputRouting><Target Value="{out}"/><UpperDisplayString Value="Main"/><LowerDisplayString Value=""/>
    </AudioOutputRouting><Mixer><Sends>{HOLDER.format(0, level, f"{id}7")}{HOLDER.format(3, level, f"{id}8")}</Sends>"""


def bus(id, letter, name):
    return f"""<ReturnTrack Id="{id}"><Name><EffectiveName Value="{letter}-{name}"/><UserName Value="{name}"/></Name><Color Value="1"/>
    <TrackGroupId Value="-1"/><DeviceChain>{routing(id)}<Volume><AutomationTarget Id="{id}1"/></Volume></Mixer>
    <DeviceChain><Devices><Reverb Id="0"/></Devices></DeviceChain></DeviceChain><AutomationEnvelopes><Envelopes/></AutomationEnvelopes></ReturnTrack>"""


class Timed(sets.Base):
    def setUp(self):
        super().setUp()
        text = gzip.decompress(self.template.read_bytes()).decode()
        root = ET.fromstring(re.sub(r'<ReturnTrack Id="12"/>', bus(12, "A", "KEYS") + bus(15, "B", "CLICK") + "</Tracks><SendsPre>"
                                    '<SendPreBool Id="0" Value="true"/><SendPreBool Id="3" Value="false"/></SendsPre><Tracks>', text, count=1)
                             .replace("<Tracks></Tracks>", ""))
        for t in root.find("LiveSet/Tracks"):
            chain = t.find("DeviceChain")
            if chain.find("AudioOutputRouting") is None:
                wanted = ET.fromstring(f"<x>{routing(t.get('Id'))}</Mixer></x>")
                if chain.find("Mixer") is not None:
                    chain.find("Mixer").insert(0, wanted.find("Mixer/Sends"))
                else:
                    chain.insert(0, wanted.find("Mixer"))
                chain.insert(0, wanted.find("AudioOutputRouting"))
        self.template.write_bytes(gzip.compress(ET.tostring(root)))
        self.pick(timecode="25")

    def pick(self, **what):
        (self.dir / "Sounds").mkdir(exist_ok=True)
        (self.dir / "Sounds" / "sounds.json").write_text(json.dumps(what))
        sb.use_sounds(self.dir)
        self.addCleanup(sb.sounds.update, sb.PLAIN)

    def root(self, als):
        return ET.fromstring(gzip.decompress(als.read_bytes()))

    def lane(self, als):
        """(its track, [(from, to, name, file)])"""
        live = sb.LiveSet(als, self.template)
        return live.timecode, sorted((p.at, p.until, p.name, als.parent / p.rel) for p in sync.pieces_in(live) if p.track is live.timecode)


class TimedUntouched(Timed, sets.Untouched):
    test_sync_equals_a_fresh_build = lambda self: sets.Untouched.test_sync_equals_a_fresh_build(self, seed=5)


class Builds(Timed):
    two = "Ant | after: crossover\nBee | after: stop\n"

    def test_it_follows_the_song_and_stops_with_it(self):
        als = self.make("Ant | after: crossover\nBee | bpm: 100 | after: stop\nCat | timecode: 9 | after: stop\n")
        track, clips = self.lane(als)
        marks = {n.split(" {")[0]: t for t, n in self.marks(als)}
        self.assertEqual([(at, name) for at, _, name, _ in clips], [
            (marks["Ant"], "Ant - Timecode 01:00:00:00"), (marks["Bee"], "Bee - Timecode 02:00:00:00"),
            (marks["Cat"], "Cat - Timecode 09:00:00:00")])
        self.assertEqual(clips[0][1], clips[1][0])           # the next song takes over at its count-in
        self.assertEqual(clips[2][1], marks["STOP"])
        for (_, _, name, file), hour in zip(clips, (1, 2, 9)):
            self.assertEqual(read_ltc(file)[0], (hour, 0, 0, 0))
        el = track.find(".//ArrangerAutomation/Events/AudioClip")
        self.assertEqual([el.find(x).get("Value") for x in ("IsWarped", "WarpMode", "IsSongTempoLeader", "PitchCoarse")], ["true", "3", "false", "0"])
        # Bee plays faster than it was recorded: its timecode still counts real seconds from bar to bar.
        clip = track.findall(".//ArrangerAutomation/Events/AudioClip")[1]
        (s0, b0), (s1, b1) = [(float(m.get("SecTime")), float(m.get("BeatTime"))) for m in clip.iterfind("WarpMarkers/WarpMarker")][:2]
        self.assertAlmostEqual((b1 - b0) / (s1 - s0) * 60, 100)

    def buses(self, root):
        """{bus: (its output, the tracks that send to it)}, once the sends of every track line up."""
        tracks, out = root.find("LiveSet/Tracks"), {}
        returns = tracks.findall("ReturnTrack")
        for t in tracks:
            self.assertEqual(len(t.find("DeviceChain/Mixer/Sends")), len(returns))
        for box in [t.find("DeviceChain/Mixer/Sends") for t in tracks] + [root.find("LiveSet/SendsPre")]:
            self.assertEqual(len({x.get("Id") for x in box}), len(returns))
        for k, r in enumerate(returns):
            out[sb.LiveSet.name(r)] = (r.find("DeviceChain/AudioOutputRouting/Target").get("Value"), [
                sb.LiveSet.name(t) for t in tracks if float(t.findall("DeviceChain/Mixer/Sends/TrackSendHolder/Send/Manual")[k].get("Value")) > .001])
        return out

    def built(self, name, template=None):
        als, notes = sb.build(sb.read_setlist(None, self.dir / "Songs", "Ant\nBee\n"), name, template or self.template,
                              self.dir / "Cues", self.dir / name)
        root = self.root(als)
        self.check_valid(root, als.parent)
        track = next(t for t in root.iter("AudioTrack") if sb.is_timecode(sb.LiveSet.name(t)))
        return root, track.find("DeviceChain/AudioOutputRouting/Target").get("Value"), [n for n in notes if "timecode" in n]

    def test_it_has_a_bus_of_its_own(self):
        root, out, notes = self.built("A")
        self.assertEqual(out, "AudioOut/None")
        self.assertEqual(self.buses(root), {"A-KEYS": ("AudioOut/Main", []), "B-CLICK": ("AudioOut/Main", []),
                                            "C-TIMECODE": ("AudioOut/None", ["TIMECODE +NEVERMUTE"])})
        self.assertIsNone(root.findall("LiveSet/Tracks/ReturnTrack")[2].find(".//Reverb"))
        self.assertEqual(len(notes), 1)
        self.assertIn("C-TIMECODE bus", notes[0])
        self.assertNotIn("Main", notes[0])
        self.pick(timecode="30", output=8)
        root, out, notes = self.built("B")
        self.assertEqual((out, self.buses(root)["C-TIMECODE"][0], notes), ("AudioOut/None", "AudioOut/External/M7", []))

    def test_your_own_track_and_bus(self):
        def mine(out="AudioOut/Main", level="0.0003162277571", bus_out=None):
            root = ET.fromstring(gzip.decompress(self.template.read_bytes()))
            t = ET.fromstring(sets.track(77, "TIMECODE").replace("<Mixer>", routing(77, out, level)))
            tracks = root.find("LiveSet/Tracks")
            tracks.insert(0, t)
            if bus_out:
                r = tracks.findall("ReturnTrack")[1]
                r.find("Name/UserName").set("Value", "LTC")
                r.find("Name/EffectiveName").set("Value", "B-LTC")
                r.find("DeviceChain/AudioOutputRouting/Target").set("Value", bus_out)
            path = self.dir / "mine.als"
            path.write_bytes(gzip.compress(ET.tostring(root)))
            return path
        root, out, notes = self.built("A", mine())           # to Main, like a new track: it moves to the bus
        self.assertEqual((out, self.buses(root)["C-TIMECODE"]), ("AudioOut/None", ("AudioOut/None", ["TIMECODE"])))
        self.assertIn("went to Main", notes[0])
        for more in (dict(out="AudioOut/External/M4"), dict(out="AudioOut/None", level="1")):     # you've sent it somewhere
            root, out, notes = self.built(f"B{len(more)}", mine(**more))
            self.assertEqual((out, len(self.buses(root)), notes), (more["out"], 2, []))
        root, out, notes = self.built("C", mine(bus_out="AudioOut/External/M5"))
        self.assertEqual((out, self.buses(root)["B-LTC"], notes), ("AudioOut/None", ("AudioOut/External/M5", ["TIMECODE"]), []))
        root, out, notes = self.built("D", mine(bus_out="AudioOut/Main"))
        self.assertEqual(self.buses(root)["B-LTC"][0], "AudioOut/None")

    def test_without_returns(self):
        super(Timed, self).setUp()
        self.pick(timecode="25")
        text = gzip.decompress(self.template.read_bytes()).decode().replace("<DeviceChain><Mixer>", "<DeviceChain>" + routing(9).split("<Mixer>")[0] + "<Mixer>")
        self.template.write_bytes(gzip.compress(text.encode()))
        self.assertEqual(self.built("A")[1], "AudioOut/None")
        self.pick(timecode="25", output=2)
        self.assertEqual(self.built("B")[1:], ("AudioOut/External/M1", []))

    def test_off_and_none(self):
        als = self.make("Ant | timecode: none | after: stop\nBee | after: stop\n")
        self.assertEqual([c[2] for c in self.lane(als)[1]], ["Bee - Timecode 02:00:00:00"])
        self.pick()
        self.assertIsNone(self.lane(self.make(self.two))[0])
        with self.assertRaisesRegex(sb.BuildError, "05:00:00:00"):
            self.make("Ant | timecode: soon\n")

    def test_songs_with_the_same_time(self):
        for text, said in (("Ant | timecode: 5\nBee | timecode: 05:00:10\n", "runs into Ant's"), ("Ant | timecode: 5\nAnt | timecode: 5\n", "twice"),
                           ("Ant | timecode: 5\nBee | timecode: 6\nCat\n", None)):
            _, notes = sb.build(sb.read_setlist(None, self.dir / "Songs", text), "A", self.template, self.dir / "Cues", self.dir / "Out")
            self.assertEqual([said in n for n in notes if "timecode" in n and "output" not in n], [True] if said else [])

class Syncs(Timed):
    two = "Ant | after: stop\nBee | after: stop\n"

    def state(self, als, text):
        return sync.compare(self.read(als), text, self.dir / "Songs")

    def test_another_rate_order_or_output(self):
        als = self.make(self.two)
        self.pick(timecode="30", output=3, turn=1)
        self.assertEqual(self.state(als, self.two)[::2], ("mine", ["Ant", "Bee"]))
        self.assertEqual(self.sync(als, self.two)["notes"], [])
        self.assert_same_set(als, self.make(self.two))
        def bus():
            r = self.root(als).findall("LiveSet/Tracks/ReturnTrack")
            return len(r), r[2].find("DeviceChain/AudioOutputRouting/Target").get("Value")
        self.assertEqual(bus(), (3, "AudioOut/External/M2"))
        self.pick(timecode="30", output=5, turn=2)           # it was the app's choice, so it can change
        self.sync(als, self.two)
        self.assertEqual(bus(), (3, "AudioOut/External/M4"))

        def mine(root):
            root.findall("LiveSet/Tracks/ReturnTrack")[2].find("DeviceChain/AudioOutputRouting/Target").set("Value", "AudioOut/External/M11")
        self.edit(als, mine)
        self.pick(timecode="30", output=6, turn=3)           # and now it's yours
        self.sync(als, self.two)
        self.assertEqual(bus(), (3, "AudioOut/External/M11"))
        self.pick(turn=4)
        self.sync(als, self.two)
        self.assertEqual(self.lane(als)[1], [])

    def test_songs_moved_in_live(self):
        als = self.make(self.two)
        bee = next(t for t, n in self.marks(als) if n.startswith("Bee"))
        end = max(t for t, _ in self.marks(als)) + 8
        self.edit(als, lambda root: sets.shift(root, [0, bee, end], [end - bee, 0, end]))
        who, theirs, stale, _ = self.state(als, self.two)
        self.assertEqual((who, theirs, stale), ("theirs", "Bee | after: stop\nAnt | after: stop\n", ["Bee", "Ant"]))
        self.sync(als, theirs, sure=True)
        self.assertEqual([c[2] for c in self.lane(als)[1]], ["Bee - Timecode 01:00:00:00", "Ant - Timecode 02:00:00:00"])
        self.assertEqual(self.state(als, theirs)[::2], ("same", []))

    def test_sections_moved_in_live_and_new_sounds(self):
        als = self.make(self.two)
        self.edit(als, lambda root: sets.shift(root, [0, 12, 28, 44], [0, 28, 12, 44]))      # Ant's verse and chorus
        self.assertEqual(len(self.lane(als)[1]), 5)
        self.pick(timecode="30", turn=1, output=4)
        _, theirs, _, _ = self.state(als, self.two)
        self.assertIn("arrangement: Intro; Chorus; Verse; Outro", theirs)
        self.assertEqual(self.sync(als, theirs)["notes"], [])
        lanes = [[(*c[:3], c[3].name) for c in self.lane(x)[1]] for x in (als, self.make(theirs))]
        self.assertEqual(*lanes)
        self.assertEqual([c[2] for c in lanes[0]], ["Ant - Timecode 01:00:00:00", "Bee - Timecode 02:00:00:00"])


class Scenes(Timed, views.SessionView):
    two = Builds.two
    test_sections_become_scenes_that_flow = None              # it counts the tracks

    def test_scenes(self):
        als = self.make("Ant | after: stop\nBee | after: stop\n")
        path, _ = scenes.build(als, self.template)
        root = self.root(path)
        track = next(t for t in root.iter("AudioTrack") if sb.is_timecode(sb.LiveSet.name(t)))
        names = [s.find("Name").get("Value") for s in root.find("LiveSet/Scenes")]
        slots = track.findall("DeviceChain/MainSequencer/ClipSlotList/ClipSlot")
        have = {names[k]: s.find("ClipSlot/Value/AudioClip") for k, s in enumerate(slots)}
        self.assertIsNone(have["Ant FLOW"])                  # only the click loops
        self.assertEqual(have["Chorus"].find("WarpMode").get("Value"), "3")
        self.assertIsNotNone(have["Ant"])


if __name__ == "__main__":
    unittest.main()
