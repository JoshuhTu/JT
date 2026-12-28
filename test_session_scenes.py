"""Run with: python3 -m unittest"""
import array
import gzip
import math
import struct
import unittest
import wave
import xml.etree.ElementTree as ET

import session_builder as sb
import session_scenes as scenes
from session_sync import value
from test_session_sync import Base

SLOTS = "<ClipSlotList>" + "".join(f'<ClipSlot Id="{i}"><ClipSlot><Value/></ClipSlot><HasStop Value="true"/></ClipSlot>' for i in (0, 1)) + "</ClipSlotList>"
SCENE = """<Scene Id="{}"><FollowAction><FollowTime Value="4"/><IsLinked Value="true"/><LoopIterations Value="1"/><FollowActionA Value="4"/>
<FollowActionB Value="0"/><FollowChanceA Value="100"/><FollowChanceB Value="0"/><FollowActionEnabled Value="false"/></FollowAction>
<Name Value="{}"/><Annotation Value=""/><Color Value="1"/><Tempo Value="120"/><IsTempoEnabled Value="false"/>
<TimeSignatureId Value="201"/><IsTimeSignatureEnabled Value="false"/></Scene>"""


def tone(path, seconds, rate=8000):
    """A steady half-level signal, so fades and gaps show."""
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, rate, 0, "NONE", ""))
        w.writeframes(array.array("h", [16000] * int(seconds * rate)).tobytes())


class SessionView(Base):
    def setUp(self):
        super().setUp()
        text = gzip.decompress(self.template.read_bytes()).decode()
        text = text.replace("<MainSequencer>", "<MainSequencer>" + SLOTS).replace(
            "<Transport>", "<Scenes>" + SCENE.format(3, "FLOW - CLICKS") + SCENE.format(4, "PADS") + "</Scenes><Transport>")
        self.template.write_bytes(gzip.compress(text.encode()))
        for name in ("Ant", "Bee", "Cat"):
            for path in (self.dir / "Songs" / name).glob("*.wav"):
                tone(path, 60)

    def scenes(self, als, both=False):
        got, self.notes = scenes.build(als, self.template, both)
        self.root = ET.fromstring(gzip.decompress(got.read_bytes()))
        for ref in self.root.iter("FileRef"):
            self.assertTrue((als.parent / value(ref, "RelativePath")).is_file())
        return got, [(value(s, "Name"), float(value(s, "Tempo")), int(value(s, "TimeSignatureId")),
                      int(value(s, "FollowAction/FollowActionA")), float(value(s, "FollowAction/FollowTime")))
                     for s in self.root.iter("Scene")]

    def row(self, k):
        out = {}
        for t in self.root.find("LiveSet/Tracks"):
            slots = t.find("DeviceChain/MainSequencer/ClipSlotList")
            if slots is not None and (el := slots[k].find("ClipSlot/Value/*")) is not None:
                out[sb.LiveSet.name(t)] = (float(value(el, "Loop/LoopStart")), float(value(el, "Loop/LoopEnd")),
                                           value(el, "Loop/LoopOn") == "true", el)
        return out

    def test_the_count_is_one_clip(self):
        self.scenes(self.make("Ant | count-in: 2 | after: stop\n"))
        start, end, _, el = self.row(0)["Cues +GUIDE"]
        self.assertEqual((start, end), (0, 8))
        self.assertEqual([float(m.get("BeatTime")) for m in el.iter("WarpMarker")][0], 0)
        self.assertNotIn("Cues", " ".join(self.notes))

    def test_sections_become_scenes_that_flow(self):
        als = self.make("Ant | after: stop\nCat | after: continue\n")
        before = als.read_bytes()
        got, rows = self.scenes(als)
        self.assertEqual((got.name, als.read_bytes()), ("Set - Session.als", before))
        self.assertEqual(rows[:6], [("Ant", 120, 201, 4, 4), ("Intro", 120, 201, 4, 8), ("Verse", 120, 201, 4, 16),
                                    ("Chorus", 120, 201, 4, 16), ("Outro", 120, 201, 4, 8), ("Ant FLOW", 120, 201, 2, 16)])
        self.assertEqual(rows[6:10], [("Cat", 70, 302, 4, 6), ("Verse", 70, 302, 4, 12), ("Bridge", 70, 201, 4, 8),
                                      ("Chorus", 70, 201, 1, 16)])
        self.assertEqual([r[0] for r in rows[10:]], ["FLOW - CLICKS", "PADS"])     # what was there stays
        flow = self.row(5)
        self.assertEqual({k: v[:3] for k, v in flow.items()}, {"Click +CLICK": (0, 16, True), "SECTIONS": (0, 16, True)})
        self.assertEqual({k for k in self.row(2)}, {"Bass", "Keys", "Drums", "Click +CLICK", "SECTIONS", "Cues +GUIDE"})
        self.assertEqual(self.row(2)["Bass"][:3], (8, 24, False))
        stops = {sb.LiveSet.name(t): value(t.find("DeviceChain/MainSequencer/ClipSlotList")[0], "HasStop")
                 for t in self.root.iter("AudioTrack")}
        self.assertEqual((stops["Bass"], stops["loop"]), ("true", "false"))         # pads play on under a song
        self.assertFalse([c for t in self.root.iter("ArrangerAutomation") for c in t.iter("AudioClip")])
        self.assertFalse(list(self.root.iter("Locator")))
        self.assertEqual(self.scenes(als)[0].name, "Set - Session 2.als")

    def test_both_views_in_one_set(self):
        als = self.make("Ant | after: stop\nCat | after: continue\n")
        root = ET.fromstring(gzip.decompress(als.read_bytes()))
        arranged = lambda root: [[ET.tostring(x) for x in box] for box in root.iter("ArrangerAutomation")]
        marks = lambda root: [(value(x, "Time"), value(x, "Name")) for x in root.iter("Locator")]
        main = lambda root: ET.tostring(root.find("LiveSet/MainTrack/AutomationEnvelopes"))
        alone = self.scenes(als)[1]
        clips = [{k: v[:3] for k, v in self.row(i).items()} for i in range(10)]
        got, rows = self.scenes(als, both=True)
        self.assertEqual((got.name, rows), ("Set - Both.als", alone))
        self.assertEqual([{k: v[:3] for k, v in self.row(i).items()} for i in range(10)], clips)
        for part in (arranged, marks, main):         # and the arrangement is as it was
            self.assertEqual(part(self.root), part(root))
        self.assertTrue(marks(root))
        tempo = [t for t in self.root.iter("AudioTrack") if sb.LiveSet.name(t) == "TEMPO"]
        for t in tempo:                              # a scene takes the tempo over from the arrangement
            self.assertEqual(value(t.find("DeviceChain/MainSequencer/ClipSlotList")[0], "HasStop"), "true")

    def test_a_cue_waits_for_its_bar(self):
        self.scenes(self.make("Ant\n"))
        start, end, _, el = self.row(2)["Cues +GUIDE"]                  # 'Chorus', on the last bar of the verse
        self.assertEqual((start, value(el, "Name")), (-12, "Chorus"))

    def test_a_crossover_fades_in_the_audio(self):
        als = self.make("Ant | after: crossover\nAnt | count-in: 2 | after: stop\n")
        _, rows = self.scenes(als)
        k = [r[0] for r in rows].index("Ant", 1)
        start, end, _, el = self.row(k)["Bass"]
        self.assertEqual((start, end), (0, 8))
        sound = scenes.Sound(als.parent / value(el, "SampleRef/FileRef/RelativePath"))
        samples = sound.read(0, sound.frames)
        self.assertEqual(len(samples), 4 * 8000)
        for at, level in ((0, 16000), (16000, 8000), (31990, 0)):
            self.assertAlmostEqual(samples[at], level, delta=40)

    def test_gaps_and_two_clips_are_joined(self):
        als = self.make("Ant | leave out: Keys\n")
        def edit(root):                              # split the bass and leave a beat out
            box = next(t for t in root.iter("AudioTrack") if sb.LiveSet.name(t) == "Bass").find(
                "DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events")
            a = box[0]
            b = ET.fromstring(ET.tostring(a))
            begin = float(value(a, "CurrentStart"))
            shift = float(value(a, "Loop/LoopStart")) - begin
            for el, path, v in ((a, "CurrentEnd", 16.0), (a, "Loop/LoopEnd", 16 + shift), (b, "CurrentStart", 17.0),
                                (b, "Loop/LoopStart", 17 + shift)):
                sb.val(el, path, v)
            box.append(b)
        self.edit(als, edit)
        self.scenes(als)                             # the verse is beats 12 to 28
        start, end, _, el = self.row(2)["Bass"]
        self.assertEqual((start, end), (0, 16))
        sound = scenes.Sound(als.parent / value(el, "SampleRef/FileRef/RelativePath"))
        samples = sound.read(0, sound.frames)
        self.assertEqual([samples[int(beat * 4000)] for beat in (1, 3.9, 4.5, 5.1, 15)], [16000, 16000, 0, 16000, 16000])
        self.assertEqual([m.get("BeatTime") for m in el.iter("WarpMarker")][0], "0")

    def test_longer_and_empty_sections(self):
        als = self.make("Ant | arrangement: Intro; Verse play 6 bars; Break empty 2 bars; Chorus play 6 bars ring out; Outro | click: pack\n")
        _, rows = self.scenes(als)
        self.assertEqual([(r[0], r[4]) for r in rows[:6]], [("Ant", 4), ("Intro", 8), ("Verse", 24), ("Break", 8), ("Chorus", 24), ("Outro", 8)])
        verse, chorus = self.row(2)["Bass"], self.row(4)["Bass"]         # each one clip, though the arrangement has two
        self.assertEqual((verse[:3], chorus[:3]), ((0, 24, False), (0, 20, False)))
        self.assertNotIn("Bass", self.row(3))
        self.assertEqual(self.row(3)["Click +CLICK"][1] - self.row(3)["Click +CLICK"][0], 8)
        sound = scenes.Sound(als.parent / value(chorus[3], "SampleRef/FileRef/RelativePath"))
        samples = sound.read(0, sound.frames)
        self.assertEqual(samples[int(15 * 4000)], 16000)
        self.assertAlmostEqual(samples[int(18 * 4000)], 8000, delta=60)  # halfway through the bar it rings out in

    def test_what_stays_out_of_a_section(self):
        als = self.make("Ant | arrangement: Intro; Verse without Bass, Keys bar 2; Chorus without Drums bars 1-2; Outro\n")
        self.scenes(als)
        self.assertEqual([[n in self.row(k) for n in ("Bass", "Keys", "Drums")] for k in (1, 2, 3, 4)], [[True] * 3, [False, True, True], [True] * 3, [True] * 3])
        for k, name, levels in ((2, "Keys", (16000, 0, 16000, 16000)), (3, "Drums", (0, 0, 16000, 16000))):
            start, end, _, el = self.row(k)[name]
            self.assertEqual((start, end), (0, 16), name)
            sound = scenes.Sound(als.parent / value(el, "SampleRef/FileRef/RelativePath"))
            samples = sound.read(0, sound.frames)
            self.assertEqual([samples[int((bar * 4 + 2) * 4000)] for bar in range(4)], [*levels], name)

    def test_sections_from_another_song_and_how_loud(self):
        als = self.make("Ant | arrangement: Intro; Chorus from Bee; Verse with Bass -6 dB, Keys +3 dB; Verse with Bass +2 dB without Bass bar 2; Verse | after: stop\n")
        _, rows = self.scenes(als)
        self.assertEqual([r[0] for r in rows[:6]], ["Ant", "Intro", "Chorus", "Verse", "Verse", "Verse"])
        self.assertNotIn("couldn't", " ".join(self.notes))
        self.assertNotIn("still", " ".join(self.notes))
        gain = lambda k, name="Bass": round(float(value(self.row(k)[name][3], "SampleVolume", "1")), 3)
        self.assertEqual([gain(k) for k in range(1, 6)], [1, 1, .501, 1.259, 1])
        self.assertEqual(gain(3, "Keys"), 1.413)
        lent = self.row(2)["Bass"][3]
        self.assertEqual((value(lent, "Name"), value(lent, "PitchCoarse"), value(self.row(1)["Bass"][3], "PitchCoarse")), ("Bee - Bass", "-4", "0"))
        # A bar is out of this one, so it's a new file. How loud it is stays on the clip.
        el = self.row(4)["Bass"][3]
        sound = scenes.Sound(als.parent / value(el, "SampleRef/FileRef/RelativePath"))
        samples = sound.read(0, sound.frames)
        self.assertEqual([samples[int((bar * 4 + 2) * 4000)] for bar in range(4)], [16000, 0, 16000, 16000])

    def test_a_clip_from_another_section(self):
        als = self.make("Ant | arrangement: Intro; Verse with Bass from Intro, Drums -6 dB without Keys; Break empty 2 bars with Bass from Verse | after: stop\n")
        self.scenes(als)
        self.assertEqual([[n in self.row(k) for n in ("Bass", "Keys", "Drums")] for k in (1, 2, 3)], [[True] * 3, [True, False, True], [True, False, False]])
        self.assertEqual([self.row(k)["Bass"][1] - self.row(k)["Bass"][0] for k in (1, 2, 3)], [8, 16, 8])

    def test_one_tempo_each(self):
        (self.dir / "Songs/Ant/song.txt").write_text("bpm: 120\nSections:\nVerse 2\nEnd 2\nTempo changes:\nbar 4 @60\n")
        _, rows = self.scenes(self.make("Ant\n"))
        self.assertEqual([r[1] for r in rows[:3]], [120, 120, 80])       # 4 beats at 120, 4 at 60
        self.assertIn("one tempo", " ".join(self.notes))


class Formats(unittest.TestCase):
    def test_reads_back_what_it_writes(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.wav"
            for bits, is_float, code, top in ((16, False, "h", 30000), (24, False, "i", 8000000 << 8), (32, False, "i", 2 ** 30), (32, True, "f", .5)):
                wave_ = [math.sin(i / 9) * top for i in range(300)]
                samples = array.array(code, wave_ if is_float else [int(v) >> 8 << 8 if bits == 24 else int(v) for v in wave_])
                scenes.write_wav(path, (48000, 2, bits, is_float), samples)
                sound = scenes.Sound(path)
                self.assertEqual((sound.format, sound.frames), ((48000, 2, bits, is_float), 150))
                self.assertEqual(sound.read(0, 150), samples)
                self.assertEqual(sound.read(-1, 151)[2:-2], samples)
                self.assertEqual(sb.audio_info(path).frames, 150)
            body = struct.pack(">3b", 0x12, 0x34, 0x56) * 4             # AIFF is the other way round
            comm = struct.pack(">hIhHQ", 1, 4, 24, 16383 + 15, 48000 << 48)
            path.write_bytes(b"FORM" + struct.pack(">I", 4 + 26 + 16 + 12) + b"AIFFCOMM" + struct.pack(">I", 18) + comm
                             + b"SSND" + struct.pack(">I", 20) + bytes(8) + body)
            sound = scenes.Sound(path)
            self.assertEqual((sound.rate, sound.frames, list(sound.read(0, 2))), (48000, 4, [0x12345600] * 2))


del Base
if __name__ == "__main__":
    unittest.main()
