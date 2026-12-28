"""Run with: python3 -m unittest

The template here is a small stand-in for a Live set, written by hand. These
tests check the builder's own logic, not that Live opens the result.
"""
import copy
import contextlib
import gzip
import io
import tempfile
import unittest
import wave
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

import session_builder as sb
from session_rings import CUT


def track(id, name, clip=""):
    return f"""<AudioTrack Id="{id}"><Name><EffectiveName Value="{name}"/><UserName Value="{name}"/></Name>
    <Color Value="5"/><TrackGroupId Value="-1"/><DeviceChain><Mixer><Volume><AutomationTarget Id="{id}1"/>
    <ModulationTarget Id="{id}2"/></Volume></Mixer><MainSequencer><Sample><ArrangerAutomation>
    <Events>{clip}</Events></ArrangerAutomation></Sample></MainSequencer></DeviceChain>
    <AutomationEnvelopes><Envelopes><AutomationEnvelope Id="0"><EnvelopeTarget><PointeeId Value="{id}1"/>
    </EnvelopeTarget></AutomationEnvelope></Envelopes></AutomationEnvelopes></AudioTrack>"""


CLIP = """<AudioClip Id="0" Time="0"><CurrentStart Value="0"/><CurrentEnd Value="4"/><Loop><LoopStart Value="0"/>
<LoopEnd Value="4"/><StartRelative Value="0"/><LoopOn Value="true"/><OutMarker Value="4"/></Loop><Name Value="x"/>
<Color Value="1"/><SampleRef><FileRef><RelativePathType Value="0"/><RelativePath Value=""/><Path Value="/x.wav"/><Type Value="2"/>
</FileRef><DefaultDuration Value="1"/><DefaultSampleRate Value="1"/></SampleRef><IsWarped Value="false"/>
<WarpMode Value="0"/><IsSongTempoLeader Value="false"/><WarpMarkers><WarpMarker Id="9" SecTime="0" BeatTime="0"/></WarpMarkers>
<Fade Value="false"/><Fades><FadeInLength Value="9"/><FadeOutLength Value="9"/><CrossfadeInState Value="0"/>
<IsDefaultFadeIn Value="true"/><IsDefaultFadeOut Value="true"/></Fades><PitchCoarse Value="0"/><SampleVolume Value="0.5"/></AudioClip>"""

def midi_track(id, name, session="", clip=""):
    return f"""<MidiTrack Id="{id}"><Name><EffectiveName Value="{name}"/></Name><Color Value="56"/><DeviceChain>
    <MainSequencer>{session}<ClipTimeable><ArrangerAutomation><Events>{clip}</Events></ArrangerAutomation>
    </ClipTimeable></MainSequencer></DeviceChain></MidiTrack>"""


MIDI_CLIP = """<MidiClip Id="4" Time="0"><CurrentStart Value="0"/><CurrentEnd Value="3"/><Loop><LoopStart Value="0"/>
<LoopEnd Value="3"/><LoopOn Value="true"/></Loop><Name Value="old"/><Color Value="1"/><TimeSignature><TimeSignatures>
<RemoteableTimeSignature Id="0"><Numerator Value="3"/><Denominator Value="4"/></RemoteableTimeSignature>
</TimeSignatures></TimeSignature><Notes><KeyTracks><KeyTrack Id="0"/></KeyTracks><NoteIdGenerator>
<NextId Value="21"/></NoteIdGenerator></Notes></MidiClip>"""

TEMPLATE = f"""<Ableton Creator="Test Live"><LiveSet><NextPointeeId Value="900"/><Tracks>
{track(10, "Drums")}{track(13, "loop")}{track(14, "Loop")}{track(11, "Stem", CLIP)}{midi_track(20, "SECTIONS", clip=MIDI_CLIP)}{midi_track(21, "Pads", f"<Slot>{MIDI_CLIP}</Slot>")}<ReturnTrack Id="12"/></Tracks>
<MainTrack><AutomationEnvelopes><Envelopes><AutomationEnvelope Id="1"><EnvelopeTarget><PointeeId Value="8"/>
</EnvelopeTarget></AutomationEnvelope></Envelopes></AutomationEnvelopes><DeviceChain><Mixer>
<Tempo><Manual Value="120"/><AutomationTarget Id="8"/></Tempo>
<TimeSignature><Manual Value="201"/><AutomationTarget Id="9"/></TimeSignature></Mixer></DeviceChain></MainTrack>
<Transport><LoopOn Value="true"/><CurrentTime Value="99"/></Transport>
<Locators><Locators/></Locators></LiveSet></Ableton>"""


def write_wav(path, seconds, rate=8000):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, rate, 0, "NONE", ""))
        w.writeframes(bytes(int(seconds * rate) * 2))


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "template.als").write_bytes(gzip.compress(TEMPLATE.encode()))

        def speak(text, path):
            write_wav(path, 0.5)
            return True
        for what, value in (("speak", speak), ("LOOP_BARS", "none")):     # most tests are about the song itself
            patch = mock.patch.object(sb, what, value)
            patch.start()
            self.addCleanup(patch.stop)

    def song(self, name, text, stems=(), seconds=16):
        folder = self.dir / "Songs" / name
        folder.mkdir(parents=True)
        (folder / "song.txt").write_text(text)
        for s in stems:
            write_wav(folder / s, seconds)
        return folder

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        d = self.dir
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = sb.main(["--template", str(d / "template.als"), "--songs", str(d / "Songs"),
                            "--cues", str(d / "Cues"), "--out", str(d / "Builds"), *map(str, args)])
        return code, out.getvalue() + err.getvalue()

    def build(self, path, name):
        code, self.output = self.run_cli("build", path)
        self.assertEqual(code, 0, self.output)
        als = self.dir / "Builds" / f"{name} Project" / f"{name}.als"
        root = ET.fromstring(gzip.decompress(als.read_bytes()))
        self.check_valid(root, als.parent)
        return root

    def check_valid(self, root, project):
        ids = [e.get("Id") for e in root.iter() if sb.is_pointee(e)]
        ids += [t.get("Id") for t in root.find("LiveSet/Tracks")]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertGreater(int(root.find("LiveSet/NextPointeeId").get("Value")), max(map(int, ids)))
        for ref in root.iter("FileRef"):
            self.assertTrue((project / ref.find("RelativePath").get("Value")).is_file())
            self.assertTrue(Path(ref.find("Path").get("Value")).is_file())
        for t in root.iter("AudioTrack"):
            spans = sorted((float(c.find("CurrentStart").get("Value")), float(c.find("CurrentEnd").get("Value")))
                           for c in t.iter("AudioClip"))
            for a, b in zip(spans, spans[1:]):
                self.assertLessEqual(a[1], b[0])
            for a, b in spans:
                self.assertLess(a, b)
        times = [x.find("Time").get("Value") for x in root.iter("Locator")]
        self.assertEqual(len(times), len(set(times)))

    def tracks(self, root):
        return {sb.LiveSet.name(t): t for t in root.iter("AudioTrack")}

    def leaders(self, root):
        return [c.find("Name").get("Value") for c in root.iter("AudioClip")
                if c.find("IsSongTempoLeader").get("Value") == "true"]

    def locators(self, root):
        return [(float(x.find("Time").get("Value")), x.find("Name").get("Value")) for x in root.iter("Locator")]

    def events(self, root, target, tag):
        for env in root.find("LiveSet/MainTrack").iter("AutomationEnvelope"):
            if env.find("EnvelopeTarget/PointeeId").get("Value") == target:
                return [(float(e.get("Time")), float(e.get("Value"))) for e in env.iter(tag)][1:]


SIMPLE = "bpm: 120\nkey: E\nplay in: D\nSections:\nVerse 1  4\nChorus 4 bars\n"


class BuildTests(Case):
    def test_single_song(self):
        folder = self.song("One", SIMPLE, ["One-E-120bpm-Drums.wav", "One-E-120bpm-Bass.wav",
                                           "One-E-120bpm-Click.wav"])
        root = self.build(folder, "One")
        tracks = self.tracks(root)
        self.assertEqual(set(tracks), {"Drums", "loop", "Loop", "Bass", "Click +CLICK", "Cues +GUIDE"})
        self.assertEqual(self.locators(root),
                         [(0, "One {D, 120 BPM}"), (4, "> Verse 1"), (20, "> Chorus"), (36, "STOP")])
        bass, drums = tracks["Bass"].find(".//AudioClip"), tracks["Drums"].find(".//AudioClip")
        self.assertEqual(bass.get("Time"), "4")
        self.assertEqual(bass.find("CurrentEnd").get("Value"), "36")
        self.assertEqual((bass.find("PitchCoarse").get("Value"), bass.find("WarpMode").get("Value")), ("-2", "4"))
        self.assertEqual((drums.find("PitchCoarse").get("Value"), drums.find("WarpMode").get("Value")), ("0", "4"))
        self.assertEqual(self.leaders(root), ["One - Click"])
        self.assertEqual(self.said(root), [(0, "Verse 1"), (2, "3"), (3, "4"), (16, "Chorus")])
        click = self.dir / "Builds/One Project/Samples/Imported/One/Click.wav"
        self.assertAlmostEqual(sb.audio_info(click).seconds, 18, places=3)
        self.assertIn("so I added: Bass.", self.output)
        self.assertEqual(root.find("LiveSet/Transport/LoopOn").get("Value"), "false")

    def test_setlist_overrides_tempo_and_meter(self):
        self.song("One", SIMPLE, ["Bass.wav", "Keys.wav"])
        self.song("Two", "bpm: 90\ntime: 6/8\nafter: continue\nSections:\nIntro 2\nEnd 2 @80 4/4\n")
        (self.dir / "Sunday.txt").write_text("One | bpm: 60\nTwo\n")
        root = self.build(self.dir / "Sunday.txt", "Sunday")
        # One: 4 in + 32 + 8 gap = 44. Two: 3 in, 6 of 6/8, then 8 of 4/4.
        self.assertEqual(self.locators(root)[4:],
                         [(44, "Two {90 BPM}"), (47, "> Intro"), (53, "> End"), (61, "SONG END")])
        self.assertEqual(self.events(root, "8", "FloatEvent"),
                         [(0, 60), (44, 60), (44, 90)])   # one step per song; the clicks lead the rest
        self.assertEqual(self.leaders(root), ["One - Click", "Two - Click"])
        self.assertEqual(self.events(root, "9", "EnumEvent"), [(0, 201), (44, 302), (53, 201)])
        markers = [(float(m.get("SecTime")), float(m.get("BeatTime")))
                   for m in self.tracks(root)["Bass"].find(".//AudioClip").iter("WarpMarker")]
        self.assertEqual(markers, [(0, 0), (16, 32)])  # still warped as a 120 bpm file

    def test_lead_in_plays_under_count_in(self):
        folder = self.song("One", SIMPLE + "", ["Bass.wav", "Keys.wav"], seconds=20)
        text = (folder / "song.txt").read_text()
        (folder / "song.txt").write_text("stem lead-in: 2 bars\n" + text)
        clip = self.tracks(self.build(folder, "One"))["Bass"].find(".//AudioClip")
        # Two bars of lead-in but one of count-in: start one bar into the file.
        self.assertEqual((clip.get("Time"), clip.find("Loop/LoopStart").get("Value"),
                          clip.find("Loop/LoopEnd").get("Value")), ("0", "4", "40"))

    def test_rebuild_keeps_the_old_set(self):
        folder = self.song("One", SIMPLE)
        self.build(folder, "One")
        self.run_cli("build", folder)
        self.assertEqual(sorted(p.name for p in (self.dir / "Builds").iterdir()), ["One 2 Project", "One Project"])

    def test_length_mismatch_is_reported(self):
        folder = self.song("One", SIMPLE, ["Bass.wav", "Keys.wav"], seconds=24)
        self.build(folder, "One")
        self.assertIn("4 bar(s) longer", self.output)

    def test_same_song_twice(self):
        self.song("One", SIMPLE, ["Bass.wav", "Keys.wav"])
        (self.dir / "S.txt").write_text("One\nOne | play in: F#\n")
        clips = list(self.tracks(self.build(self.dir / "S.txt", "S"))["Bass"].iter("AudioClip"))
        self.assertEqual([c.find("PitchCoarse").get("Value") for c in clips], ["-2", "2"])

    def test_similar_names_share_tracks_but_never_overlap(self):
        self.song("One", SIMPLE, ["Drums 1.wav", "Drums.wav", "AG.wav"])
        self.song("Two", SIMPLE, ["Drums.wav", "AG 1.wav"])
        (self.dir / "S.txt").write_text("One\nTwo\n")
        tracks = self.tracks(self.build(self.dir / "S.txt", "S"))
        self.assertEqual(set(tracks), {"Drums", "loop", "Loop", "Drums 1", "Acoustic Guitar", "Click +CLICK", "Cues +GUIDE"})
        self.assertEqual(len(list(tracks["Acoustic Guitar"].iter("AudioClip"))), 2)

    def test_loop_goes_to_the_capitalised_track(self):
        tracks = self.tracks(self.build(self.song("One", SIMPLE, ["loops.wav", "Bass.wav"]), "One"))
        self.assertIsNotNone(tracks["Loop"].find(".//AudioClip"))
        self.assertIsNone(tracks["loop"].find(".//AudioClip"))

    def test_new_reads_the_pack_and_stays_in_time(self):
        marks = [(0, "Count Off"), (8, "Intro"), (24, "Verse"), (42, "Verse"), (58, " ")]
        locs = "".join(f'<Locator><Time Value="{t}"/><Name Value="{n}"/></Locator>' for t, n in reversed(marks))
        events = [(-63072000, 60), (30, 60), (30, 50), (32.5, 50), (32.5, 60), (44, 60), (48, 90), (58, 90)]
        ev = "".join(f'<FloatEvent Time="{t}" Value="{v}"/>' for t, v in events)
        folder = self.dir / "Songs/Pack"
        inner = folder / "Pack-Band-E-60.00bpm"
        # 0-30 @60, 2.5 beats @50, to 44 @60, a ramp from 60 to 90 over 4 beats, 10 beats @90
        seconds = 30 + 3 + 11.5 + 4 * 60 * sb.math.log(1.5) / 30 + 10 * 60 / 90
        for n in ("Bass", "Keys", "Click Track", "Guide", "Drums (Live)"):
            write_wav(inner / "MultiTracks" / f"{n}.wav", seconds)
        (inner / "MultiTrack.als").write_bytes(gzip.compress(
            f"<Ableton><LiveSet><MasterTrack><Tempo><ArrangerAutomation><Events>{ev}</Events></ArrangerAutomation>"
            f"</Tempo></MasterTrack><Locators><Locators>{locs}</Locators></Locators></LiveSet></Ableton>".encode()))
        code, output = self.run_cli("new", folder)
        self.assertEqual(code, 0, output)
        text = (folder / "song.txt").read_text()
        for line in ("bpm: 60", "key: E", "count-in: 2", "stem lead-in: 2 bars", "click: pack", "cues: pack",
                     "Intro 4", "Verse 4", "Verse 1 2/4", "Verse 4 4/4", "bar 6 beat 3 @50", "bar 7 beat 1.5 @60"):
            self.assertIn(line + "\n", text)
        root = self.build(folder, "Pack")
        self.assertNotIn("longer", self.output)
        self.assertNotIn("shorter", self.output)
        clip = self.tracks(root)["Drums"].find(".//AudioClip")
        marks = [(float(m.get("SecTime")), float(m.get("BeatTime"))) for m in clip.iter("WarpMarker")]
        self.assertAlmostEqual(marks[-1][0], seconds, places=4)
        self.assertEqual((marks[0], marks[-1][1], clip.get("Time")), ((0, 0), 58, "0"))
        # The click leads the tempo with the same warp markers, so nothing is stretched.
        self.assertEqual(self.leaders(root), ["Pack - Click Track"])
        self.assertEqual(self.events(root, "8", "FloatEvent"), [(0, 60)])
        lead = self.tracks(root)["Click +CLICK"].find(".//AudioClip")
        self.assertEqual([(float(m.get("SecTime")), float(m.get("BeatTime"))) for m in lead.iter("WarpMarker")], marks)

    def test_tempo_is_automated_when_no_click_can_lead(self):
        text = "bpm: 120\nclick: none\nSections:\nA 4\nB 4 @100\n"
        root = self.build(self.song("One", text, ["Bass.wav", "Click.wav"]), "One")
        self.assertEqual(self.leaders(root), [])
        self.assertEqual(self.events(root, "8", "FloatEvent"), [(0, 120), (20, 120), (20, 100)])
        self.assertIn("automation", self.output)
        # A pack click plays at its own speed, so it can't lead a song at a new bpm.
        text = "bpm: 100\noriginal bpm: 120\nclick: pack\nSections:\nA 4\n"
        self.assertEqual(self.leaders(self.build(self.song("Two", text, ["Click.wav"]), "Two")), [])

    def test_tempo_track_leads_with_a_copy_of_the_click(self):
        root = ET.fromstring(gzip.decompress((self.dir / "template.als").read_bytes()))
        tracks = root.find("LiveSet/Tracks")
        tempo = ET.fromstring(track(90, "TEMPO", CLIP))
        ET.SubElement(ET.SubElement(tempo.find("DeviceChain/Mixer"), "Send"), "Manual", Value="1")
        tracks.insert(0, tempo)
        (self.dir / "template.als").write_bytes(gzip.compress(ET.tostring(root)))
        body = "\nSections:\nA 4\nB 4 @100\n"
        self.song("Pack", "bpm: 120\nclick: pack" + body, ["Bass.wav", "Click.wav"], seconds=40)
        self.song("Slow", "bpm: 90\noriginal bpm: 120\nclick: pack" + body, ["Bass.wav", "Click.wav"], seconds=40)
        self.song("Off", "bpm: 80\nclick: none" + body, ["Bass.wav"])
        self.song("Made", "bpm: 70" + body)
        (self.dir / "S.txt").write_text("Pack\nSlow\nOff\nMade\n")
        built = self.build(self.dir / "S.txt", "S")
        self.assertEqual(self.leaders(built), [f"{n} - Tempo" for n in ("Pack", "Slow", "Off", "Made")])
        self.assertEqual(self.tracks(built)["TEMPO"].find(".//Send/Manual").get("Value"), sb.SEND_OFF)
        lead = list(self.tracks(built)["TEMPO"].iter("AudioClip"))
        files = [c.find("SampleRef/FileRef/RelativePath").get("Value").split("/")[-1] for c in lead]
        self.assertEqual(files, ["Click.wav", "Tempo.wav", "Tempo.wav", "Click.wav"])
        # It matches the click clip, except where that plays at another speed.
        clicks = list(self.tracks(built)["Click +CLICK"].iter("AudioClip"))
        same = lambda c: (c.get("Time"), c.find("CurrentEnd").get("Value"),
                          [(m.get("SecTime"), m.get("BeatTime")) for m in c.iter("WarpMarker")])
        self.assertEqual((same(lead[0]), same(lead[3])), (same(clicks[0]), same(clicks[2])))
        self.assertEqual([v for _, v in self.events(built, "8", "FloatEvent")], [120, 120, 90, 90, 80, 80, 70])

    def said(self, root, name="Cues +GUIDE"):
        return sorted((float(c.get("Time")), c.find("Name").get("Value")) for c in self.tracks(root)[name].iter("AudioClip"))

    def test_the_cues_count_in(self):
        text = "bpm: 90\ncount-in: 3\ncues: {}\nSections:\nIntro 1\nPre Chorus 2 2 3/4\nTag 1\n"
        song = lambda name, cues, more="": self.said(self.build(self.song(name, more + text.format(cues)), name))
        names = [(8, "Intro"), (12, "Pre Chorus 2"), (19, "Tag")]
        into = [(4, "1"), (6, "2"), (9, "2"), (10, "3"), (11, "4")]              # like a multitrack: 1, 2, Intro, 2, 3, 4
        self.assertEqual(song("Usual", "make"), sorted(names + into))
        self.assertEqual(song("Names", "names"), names)
        self.assertEqual(song("Every", "count"), sorted(names + into + [(14, "3"), (15, "4"), (20, "2"), (21, "3")]))
        with self.assertRaises(AssertionError):
            song("Wrong", "often")
        # Your own go on the track for that, a number on each beat.
        folder = self.song("Mine", "my cues: 3 4 @ Intro beat 3; 1, 2, 3 @ Tag; 12 @ Pre Chorus 2\n" + text.format("none"))
        self.assertEqual(self.said(self.build(folder, "Mine"), "MY CUES +GUIDE"),
                         [(14, "3"), (15, "4"), (16, "12"), (22, "1"), (23, "2"), (24, "3")])

    def test_each_song_can_have_its_own_click_sound(self):
        body = "\nloop: 1 bar\nSections:\nA 2\n"
        for name, text in {"Usual": "bpm: 120", "Named": "bpm: 90\nclick: Sticks", "Lost": "bpm: 80\nclick: Kazoo",
                           "Empty": "bpm: 70\nclick: pack"}.items():
            self.song(name, text + body)
        (self.dir / "S.txt").write_text("Usual\nNamed\nUsual | click: cowbell\nNamed | click: make\nLost\nEmpty\n")
        root = self.build(self.dir / "S.txt", "S")
        sound = {k: sb.ticks(k)[0][:400].tobytes() for k in (None, "stick", "cowbell")}
        got = {}
        for clip in self.tracks(root)["Click +CLICK"].iter("AudioClip"):
            path = self.dir / "Builds/S Project" / clip.find("SampleRef/FileRef/RelativePath").get("Value")
            with wave.open(str(path)) as w:
                start = w.readframes(400)
            got.setdefault(clip.find("Name").get("Value"), []).append(next(k for k, v in sound.items() if v == start))
        self.assertEqual(got, {"Usual - Click": [None, "cowbell"], "Usual - Loop click": [None, "cowbell"],
                               "Named - Click": ["stick", None], "Named - Loop click": ["stick", None],
                               "Lost - Click": [None], "Lost - Loop click": [None], "Empty - Click": [None], "Empty - Loop click": [None]})
        self.assertIn("Lost: I have no click sound called Kazoo, so it gets the one in Settings.", self.output)
        self.assertIn("Empty: I found no click among its stems, so it gets the one in Settings.", self.output)

    def clips(self, root, name):
        """[(at, to, from, fade in, fade out)] for a track's clips."""
        get = lambda c, path: float(c.find(path).get("Value"))
        return [(float(c.get("Time")), get(c, "CurrentEnd"), get(c, "Loop/LoopStart"),
                 get(c, "Fades/FadeInLength"), get(c, "Fades/FadeOutLength"))
                for c in self.tracks(root)[name].iter("AudioClip")]

    def test_arrangement_moves_and_fades_sections(self):
        # 120 bpm, a 1-bar count-off, then A A B C of 2 bars each: 36 beats, 18 s.
        text = ("bpm: 120\nkey: E\nstem lead-in: 1 bar\nclick: pack\ncues: pack\nSections:\nA 2\nA 2\n"
                "B 2\nC 2\nTempo changes:\nbar 5 @60\nArrangement:\n")
        stems = ("Drums.wav", "Click.wav", "Guide.wav")
        folder = self.song("Moved", text + "B fade in 2 beats\nC\nA #2 fade out 1 bar\nA\nA #2\n", stems, 30)
        root = self.build(folder, "Moved")
        jump = sb.JUMP_IN
        # B C ran together on the recording, and so did A A, so each pair is one clip.
        self.assertEqual(self.clips(root, "Drums"), [
            (4, 20, 20, 2, CUT), (20, 28, 12, jump, 4), (28, 44, 4, jump, CUT)])
        self.assertEqual(self.clips(root, "Click +CLICK"), [
            (0, 4, 0, 0, 0), (4, 20, 20, 0, 0), (20, 28, 12, 0, 0), (28, 44, 4, 0, 0)])
        # The guide is cut a bar early, so it calls the section that really comes next.
        self.assertEqual([c[:3] for c in self.clips(root, "Cues +GUIDE")], [
            (0, 16, 16), (16, 24, 8), (24, 44, 0)])
        self.assertEqual([n for _, n in self.locators(root)][1:], ["> B", "> C", "> A", "> A", "> A", "STOP"])
        self.assertEqual(len(self.leaders(root)), 4)

        # A new click follows the new order: 60 bpm for B and C, then 120.
        folder = self.song("Made", text.replace("click: pack", "click: make") + "B\nA\n", stems, 30)
        root = self.build(folder, "Made")
        warp = next(self.tracks(root)["Click +CLICK"].iter("AudioClip")).iter("WarpMarker")
        self.assertEqual([(float(w.get("SecTime")), float(w.get("BeatTime"))) for w in warp],
                         [(0, 0), (12, 12), (16, 20)])

    def lengths(self, name, order, more="click: pack\ncues: pack", tempo="", stems=("Drums.wav", "Click.wav", "Guide.wav")):
        """120 bpm, a 1-bar count-off, then A 2 bars, B 4 and C 2: beats 4, 12, 28 to 36 of the recording. It ends at 40 s."""
        return self.build(self.song(name, f"bpm: 120\nkey: E\nstem lead-in: 1 bar\n{more}\nSections:\nA 2\nB 4\nC 2\n{tempo}Arrangement:\n"
                                    + order.replace("; ", "\n") + "\n", stems, 40), name)

    def test_longer_sections_repeat_their_last_bars(self):
        jump, seam = sb.JUMP_IN, sb.SEAM
        for name, order, drums, end in (
                ("All", "A; B play 8 bars; C", [(0, 28, 0, 0, seam), (28, 52, 12, jump, 0)], 52),
                ("Two", "A; B play 6 bars; C", [(0, 28, 0, 0, seam), (28, 44, 20, jump, 0)], 44),          # its last 2, and on to C
                ("Own", "A; B play 10 bars repeat 2; C", [(0, 28, 0, 0, seam), (28, 36, 20, jump, seam), (36, 44, 20, jump, seam), (44, 60, 20, jump, 0)], 60),
                ("Odd", "A; B play 7 bars repeat 2; C", [(0, 28, 0, 0, seam), (28, 32, 24, jump, seam), (32, 36, 24, jump, seam), (36, 48, 24, jump, 0)], 48),
                ("Fade", "A play 4 bars fade out 1 bar; C fade in 1 bar", [(0, 12, 0, 0, seam), (12, 20, 4, jump, 4), (20, 28, 28, 4, 0)], 28)):
            root = self.lengths(name, order)
            got = self.clips(root, "Drums")
            self.assertEqual(got, drums, name)
            self.assertEqual(self.locators(root)[-1], (end, "STOP"), name)
            # the click follows, and the guide calls what comes next once, a bar ahead of it
            self.assertEqual([c[:3] for c in self.clips(root, "Click +CLICK")], [c[:3] for c in got], name)
        self.assertEqual([c[:3] for c in self.clips(root, "Cues +GUIDE")], [(0, 8, 0), (16, 28, 24)])
        root = self.lengths("Short", "A play 1 bar; B play 3 bars; C")
        self.assertEqual(self.clips(root, "Drums"), [(0, 8, 0, 0, CUT), (8, 20, 12, jump, CUT), (20, 28, 28, jump, 0)])
        self.assertEqual([n for _, n in self.locators(root)][1:], ["> A", "> B", "> C", "STOP"])

    def test_what_fills_the_extra_bars(self):
        jump = sb.JUMP_IN
        root = self.lengths("Ring", "A; B play 6 bars ring out; C play 4 bars ring out")
        # B rings on for a bar. After C the recording just goes on.
        self.assertEqual(self.clips(root, "Drums"), [(0, 32, 0, 0, 4), (36, 52, 28, jump, CUT)])
        self.assertEqual([c[:3] for c in self.clips(root, "Click +CLICK")], [(0, 28, 0), (28, 44, 20), (44, 52, 28)])
        root = self.lengths("Long", "A; B play 6 bars ring out fade out 2 bars; C")
        self.assertEqual(self.clips(root, "Drums")[0], (0, 36, 0, 0, 8))
        root = self.lengths("Bare", "A; B play 6 bars then empty; C")
        self.assertEqual(self.clips(root, "Drums"), [(0, 28, 0, 0, CUT), (36, 44, 28, jump, 0)])

    def test_empty_sections(self):
        root = self.lengths("Break", "A; Break empty 2 bars; B; Break empty 2 bars; C; End empty 1 bar", "click: pack\ncues: pack\nmy cues: Go @ Break bar 2")
        self.assertEqual([x for x in self.locators(root)][1:],
                         [(4, "> A"), (12, "> Break"), (20, "> B"), (36, "> Break"), (44, "> C"), (52, "> End"), (56, "STOP")])
        self.assertEqual(self.clips(root, "Drums"), [(0, 12, 0, 0, CUT), (20, 36, 12, sb.JUMP_IN, CUT), (44, 56, 28, sb.JUMP_IN, CUT)])     # the last one rings into End
        clicks = self.clips(root, "Click +CLICK")
        self.assertEqual((clicks[0][0], clicks[-1][1], all(a[1] == b[0] for a, b in zip(clicks, clicks[1:]))), (0, 56, True))
        # the guide can't call these, so the voice does. It doesn't call what isn't there either.
        self.assertEqual([c[:3] for c in self.clips(root, "Cues +GUIDE")], [(0, 8, 0), (16, 32, 8), (40, 48, 24)])
        self.assertEqual(self.said(root, "MY CUES +GUIDE"), [(8, "Break"), (16, "Go"), (32, "Break"), (40, "Go"), (48, "End")])
        root = self.lengths("Voice", "Start empty 1 bar 6/8; A", "click: make\ncues: make")
        self.assertEqual(self.said(root, "Cues +GUIDE")[0], (0, "Start"))
        self.assertEqual(self.locators(root)[1:3], [(3, "> Start"), (6, "> A")])
        root = self.lengths("Only", "Vamp empty 4 bars")
        self.assertEqual((self.locators(root)[-1], self.clips(root, "Click +CLICK")[0][:2]), ((20, "STOP"), (0, 20)))
        self.assertEqual(self.clips(root, "Drums"), [])

    def test_bars_nobody_recorded_in_another_tempo(self):
        # C is at 60 from its second bar on, so an empty section after it is too, and A's click won't do there.
        root = self.lengths("Slow", "A; C; Break empty 2 bars; B", tempo="Tempo changes:\nbar 8 @60\n")
        self.assertEqual([c[:3] for c in self.clips(root, "Click +CLICK")], [(0, 12, 0), (12, 20, 28), (20, 24, 32), (24, 28, 32), (28, 44, 12)])
        # Nothing on the recording is in 3/4, so those bars get a click of their own.
        root = self.lengths("Waltz", "A; Break empty 2 bars 3/4; B")
        files = [c.find("SampleRef/FileRef/RelativePath").get("Value") for c in self.tracks(root)["Click +CLICK"].iter("AudioClip")]
        self.assertEqual(sorted((c[:2], f == files[0]) for c, f in zip(self.clips(root, "Click +CLICK"), files)),
                         [((0, 12), True), ((12, 18), False), ((18, 34), True)])

    def test_reading_lengths(self):
        read = lambda text, more="": sb.read_song(self.song(f"R{len(list((self.dir / 'Songs').glob('*')))}",
                                                            f"bpm: 120\n{more}Sections:\nVerse 4\nVamp play 2 4\nVerse 6 6/8\nArrangement:\n{text}\n"))
        T = sb.Turn
        self.assertEqual(read("Verse #2 play 12 bars repeat 3 bars fade out 2 beats\nVamp play 2\nVamp play 2 play 1 bar\nverse PLAY 5 then  empty\nVerse play 4 bars ring out").order,
                         [T(2, None, 1.0, 12, "", 3), T(1), T(1, bars=1), T(0, bars=5, fill="then empty"), T(0, fill="ring out")])
        song = read("Break empty 4 bars\nVerse\nbreak empty 2 bars 3/4\nOut empty 1 fade in 1 bar", "my cues: Go @ Break bar 2\n")
        self.assertEqual(([t.i for t in song.order], song.empty, song.placed), ([3, 0, 3, 4], [sb.Section("break", 2, (3, 4)), sb.Section("Out", 1, (4, 4))], [(3, 3, "Go")]))
        # Its name alone is as long as the time before.
        self.assertEqual([(t.i, t.bars) for t in read("Break empty 4 bars\nVerse\nBreak\nBREAK empty 2 bars\nbreak fade in 1 bar").order], [(3, 4), (0, 0), (3, 4), (3, 2), (3, 2)])
        self.assertEqual(read("Verse play 9 bars\nVerse", "my cues: Go @ Verse bar 9; No @ Verse bar 10\n").misplaced, ["No @ Verse bar 10"])
        for text, says in (("Nope play 4 bars", "no section 'Nope'"), ("Verse play 0 bars", "bar count"), ("Break empty 4 bars 4/5", "time"), ("Verse play lots", "no section")):
            with self.assertRaisesRegex(sb.BuildError, says):
                read(text)

    def test_stems_that_stay_out_of_a_section(self):
        jump, both = sb.JUMP_IN, ("Drums.wav", "Bass (Live).wav", "Click.wav", "Guide.wav")
        # A is 4-12, B 12-28 and C 28-36
        root = self.lengths("Out", "A; B without Drums; C without Bass (live) bar 2", stems=both)
        self.assertEqual(self.clips(root, "Drums"), [(0, 12, 0, 0, CUT), (28, 36, 28, jump, 0)])
        self.assertEqual(self.clips(root, "Bass (Live)"), [(0, 32, 0, 0, CUT)])
        self.assertEqual([c[:3] for c in self.clips(root, "Click +CLICK")], [(0, 36, 0)])
        # Each time a section plays has its own, the bars count as it plays, and what's out of two in a row is one gap.
        root = self.lengths("Turns", "B without drums.wav bars 1-2, Bass bars 1.2-1.3, Bass bar 4; A without bass; B play 6 bars without Drums bars 4-6 fade out 1 bar", stems=("Drums.wav", "Bass.wav"), more="")
        self.assertEqual(self.clips(root, "Drums"), [(12, 20, 20, jump, CUT), (20, 40, 4, jump, CUT)])
        self.assertEqual(self.clips(root, "Bass"), [(4, 5, 12, jump, CUT), (7, 16, 15, jump, CUT), (28, 44, 12, jump, sb.SEAM), (44, 52, 20, jump, 4)])
        # A song's end rings on into an empty section, but not from a stem that's out by then.
        root = self.lengths("Rings", "B; C without Bass bar 2; Gap empty 2 bars; A", stems=("Drums.wav", "Bass.wav"), more="")
        self.assertEqual(self.clips(root, "Drums"), [(4, 36, 12, jump, CUT), (36, 44, 4, jump, CUT)])
        self.assertEqual(self.clips(root, "Bass"), [(4, 24, 12, jump, CUT), (36, 44, 4, jump, CUT)])
        # One that never plays isn't in the set, and one that isn't there is only mentioned.
        root = self.lengths("Never", "A without Drums, Organ; C without Drums", stems=both)
        self.assertEqual((self.clips(root, "Drums"), len(self.clips(root, "Bass (Live)"))), ([], 2))
        self.assertIn("no track called Organ", self.output)

    def test_reading_what_stays_out(self):
        self.song("Read", "bpm: 120\ntracks: Bass = Low\nleave out: Pad\nSections:\nVerse 4\nSolo without drums 4 6/8\nBreak 2\n", ("Drums.wav", "Bass.wav", "Pad.wav", "Click.wav"))
        def read(line):
            (self.dir / "set.txt").write_text(f"Read | arrangement: {line}\n")
            return sb.read_setlist(self.dir / "set.txt", self.dir / "Songs")[0]
        T, drums = sb.Turn, ("Drums", None)
        for line, turn in (("Verse without Drums", T(0, out=(drums,))), ("Solo without drums", T(1)), ("solo without drums play 3 bars", T(1, bars=3)),
                           ("Solo without drums without Drums", T(1, out=(drums,))), ("Verse without Low without Drums", T(0, out=(("Low", None), drums))),
                           ("Verse play 6 bars ring out fade in 1 bar without Drums bars 2.3-5.1, pad", T(0, 4, None, 6, "ring out", out=(("Drums", (2, 3, 5, 1)), ("pad", None)))),
                           ("Gap without sound empty 2 bars", T(3, bars=2))):
            song = read(line)
            self.assertEqual((song.order, song.absent), ([turn], []), line)
        self.assertEqual(read("Verse without Clicks, Click; Break without Clicks").absent, ["Clicks", "Click"])
        for name in ("Without you", "Bar 4", "Bars 1-4", "Swell fade out 2 bars", "50%, #1; or | so", "Play 4 bars", "Mix empty 4", "F# lead"):
            for cut in (None, (1, 1, 1, 0), (2, 1, 5, 0), (2, 3, 2, 0), (1, 1, 3, 2)):
                self.assertEqual(read("Verse play 6 bars" + sb.outs_said([(name, cut), drums])).order, [T(0, bars=6, out=((name, cut), drums))])
        with self.assertRaisesRegex(sb.BuildError, "Drums bars 4-2"):
            read("Verse without Drums bars 4-2")

    def lender(self):
        """Another song: in A at 100 BPM, with a bar of count-in in its stems and a tempo change in its Bridge."""
        return self.song("Way Maker (Live)", "bpm: 100\nkey: A\nplay in: C\nstem lead-in: 1 bar\nloop: none\ntracks: Pad = Warm pad\nSections:\nIntro 2\nChorus 4\nBridge 2 @120\nChorus 4 @100\nEnd 2\n"
                         "Arrangement:\nIntro without Bass\n", ("Drums.wav", "Bass.wav", "Pad.wav", "Click.wav"), seconds=40)

    def test_sections_from_another_song(self):
        self.lender()
        folder = self.song("Mine", "bpm: 80\nkey: D\nSections:\nVerse 2\nChorus 2\nArrangement:\nVerse\n"
                           "Chorus from Way Maker (Live) fade in 2 beats\nBridge from Way Maker (Live) without Bass bar 2\nChorus #2 from Way Maker (Live) play 6 bars\nChorus\n",
                           ("Drums.wav", "Bass.wav"), seconds=12)
        song = sb.read_song(folder)
        self.assertEqual([(s.name, s.bars, s.called) for s in song.empty],
                         [("Chorus", 4, "Chorus from Way Maker (Live)"), ("Bridge", 2, "Bridge from Way Maker (Live)"), ("Chorus", 4, "Chorus #2 from Way Maker (Live)")])
        self.assertEqual([t.bars for t in song.order], [0, 0, 0, 6, 0])
        root = self.build(folder, "Mine")
        self.assertNotIn("couldn't", self.output)
        self.assertEqual([n for _, n in self.locators(root)], ["Mine {D, 80 BPM}", "> Verse", "> Chorus", "> Bridge", "> Chorus", "> Chorus", "STOP"])
        get = lambda c, p: c.find(p).get("Value")
        clips = lambda name: [(float(c.get("Time")), float(get(c, "CurrentEnd")), float(get(c, "Loop/LoopStart")), get(c, "Name"), get(c, "PitchCoarse"))
                              for t, el in self.tracks(root).items() if t == name for c in el.iter("AudioClip")]
        lent = "Way Maker (Live) - "
        # Its own Verse, then the other song from its bar 4 on (after a bar of count-in and a 2 bar Intro). The Chorus and the Bridge
        # were recorded together, and so was the next Chorus. What makes that one longer is its last 2 bars again.
        self.assertEqual(clips("Drums"), [(4, 12, 0, "Mine - Drums", "0"), (12, 52, 12, lent + "Drums", "0"), (52, 60, 44, lent + "Drums", "0"), (60, 68, 8, "Mine - Drums", "0")])
        self.assertEqual(clips("Bass"), [(4, 12, 0, "Mine - Bass", "0"), (12, 32, 12, lent + "Bass", "5"), (36, 52, 36, lent + "Bass", "5"), (52, 60, 44, lent + "Bass", "5"), (60, 68, 8, "Mine - Bass", "0")])
        self.assertEqual([x[3:] for x in clips("Warm pad")], [(lent + "Warm pad", "5")] * 2)
        second = [c for c in self.tracks(root)["Bass"].iter("AudioClip")][1]
        marks = [(round(float(m.get("SecTime")), 4), float(m.get("BeatTime"))) for m in second.iter("WarpMarker")]
        self.assertEqual(marks, [(0, 0), (2.4, 4), (16.8, 28), (20.8, 36), (35.2, 60)])      # each beat where that song has it
        files = {p.relative_to(self.dir / "Builds/Mine Project").as_posix() for p in (self.dir / "Builds/Mine Project").rglob("Drums.wav")}
        self.assertEqual(files, {"Samples/Imported/Mine/Drums.wav", "Samples/Imported/Way Maker (Live)/Drums.wav"})
        self.assertFalse((self.dir / "Builds/Mine Project/Samples/Imported/Way Maker (Live)/Click.wav").exists())    # this song's click goes on
        # In a setlist it follows the key and tempo you pick there.
        (self.dir / "S.txt").write_text("Mine | play in: E | bpm: 100\nMine | arrangement: Verse; End from Way Maker (Live) | transpose: -2\n")
        root = self.build(self.dir / "S.txt", "S")
        self.assertEqual([x[4] for x in clips("Bass")], ["2", "-5", "-5", "-5", "2", "-2", "3"])

    def test_sections_from_another_song_that_go_wrong(self):
        self.lender()
        text = "bpm: 80\nkey: D\nSections:\nVerse 2\nLight from Heaven 2\nArrangement:\n"
        folder = self.song("Mine", text + "Light from Heaven\nVerse from Nowhere\n")
        self.assertIn("line 8: I can't find the song 'Nowhere'", self.run_cli("build", folder)[1])
        (folder / "song.txt").write_text(text + "Light from Heaven\nVerse from Way Maker (Live)\n")
        self.assertIn("line 8: Way Maker (Live) has no section called 'Verse'", self.run_cli("build", folder)[1])
        (folder / "song.txt").write_text(text + "Light from Heaven\nTag\n")
        self.assertIn("line 8: there's no section 'Tag'", self.run_cli("build", folder)[1])
        (folder / "song.txt").write_text(text.replace("key: D\n", "") + "Light from Heaven\nChorus from Way Maker (Live) without Tuba\n")
        self.build(folder, "Mine")
        for says in ("no track called Tuba", "I don't know the key of Mine", "recorded at 100 BPM, a long way"):
            self.assertIn(says, self.output)
        # A song's own order doesn't matter for the one that borrows from it, so two songs can borrow from each other.
        (self.dir / "Songs/Way Maker (Live)/song.txt").write_text("bpm: 80\nkey: D\nSections:\nChorus 2\nArrangement:\nChorus\nVerse from Mine\n")
        self.build(folder, "Mine")

    def test_an_empty_section_called_like_one_from_another_song(self):
        self.lender()
        song = sb.read_song(self.song("Mine", "bpm: 80\nkey: D\nSections:\nVerse 2\nArrangement:\nChorus from Way Maker (Live)\nVerse\nChorus empty 4 bars\n"
                                              "Chorus from Way Maker (Live)\nChorus empty 1 bar\n"))
        self.assertEqual([(s.called, s.bars, bool(s.song)) for s in song.empty], [("Chorus from Way Maker (Live)", 4, True), ("Chorus", 1, False)])
        self.assertEqual([t.i for t in song.order], [1, 0, 2, 1, 2])

    def test_sections_from_another_song_at_the_edges(self):
        self.lender()
        # The end of a song doesn't ring on into another one, and nothing of the other song plays before its first section does.
        folder = self.song("Mine", "bpm: 100\nkey: C\nstem lead-in: 1 bar\nSections:\nVerse 2\nArrangement:\nIntro from Way Maker (Live)\nVerse\nEnd from Way Maker (Live)\nBreak empty 2\n",
                           ("Drums.wav",), seconds=30)
        root = self.build(folder, "Mine")
        times = lambda t: [(float(c.get("Time")), float(c.find("CurrentEnd").get("Value"))) for c in self.tracks(root)[t].iter("AudioClip")]
        fades = lambda: [float(c.find("Fades/FadeOutLength").get("Value")) for c in self.tracks(root)["Drums"].iter("AudioClip")]
        self.assertEqual((times("Drums"), fades()), ([(4, 12), (12, 20), (20, 28)], [CUT] * 3))
        # As the last thing in the song, its own ending isn't faded.
        path = folder / "song.txt"
        path.write_text(path.read_text().replace("Break empty 2\n", ""))
        root = self.build(folder, "Mine 2")
        self.assertEqual((times("Drums"), fades()), ([(4, 12), (12, 20), (20, 28)], [CUT, CUT, 0]))
        path.write_text("bpm: 100\nkey: C\nstem lead-in: 1 bar\nSections:\nVerse 2\nArrangement:\nIntro from Way Maker (Live)\nVerse\nEnd from Way Maker (Live)\nBreak empty 2\n")
        # Over a crossover it plays under the next song's count-in like its own ending would.
        (self.dir / "S.txt").write_text("Mine | arrangement: Verse; End from Way Maker (Live) | after: crossover\nMine\n")
        root = self.build(self.dir / "S.txt", "S")
        ends = [float(c.find("Fades/FadeOutLength").get("Value")) for c in self.tracks(root)["Drums"].iter("AudioClip")]
        self.assertEqual((times("Drums")[:2], ends[:2]), ([(0, 12), (12, 20)], [CUT, 4]))
        # Cues of yours and loops can go in it.
        self.assertEqual(sb.read_song(folder, {"my cues": "Drums in @ End from Way Maker (Live) bar 2; Hey @ End"}).placed, [(2, 4.0, "Drums in")])

    def test_how_loud_a_track_is(self):
        folder = self.song("One", SIMPLE + "Arrangement:\nVerse 1 with Drums -6 dB, bass +6 dB\nChorus with Drums -6.0 dB without Bass fade out 1 beat\nVerse 1\n", ("Drums.wav", "Bass.wav"), seconds=40)
        song = sb.read_song(folder)
        self.assertEqual([t.levels for t in song.order], [(("Drums", -6.0), ("bass", 6.0)), (("Drums", -6.0),), ()])
        self.assertEqual([t.out for t in song.order], [(), (("Bass", None),), ()])
        root = self.build(folder, "One")
        loud = lambda t: [(float(c.get("Time")), float(c.find("CurrentEnd").get("Value")), round(float(c.find("SampleVolume").get("Value")), 3)) for c in self.tracks(root)[t].iter("AudioClip")]
        self.assertEqual(loud("Drums"), [(4, 36, 0.501), (36, 52, 1)])
        self.assertEqual(loud("Bass"), [(4, 20, 1.995), (36, 52, 1)])
        # What was recorded in one go stays in time where only one of them changes, and Live smooths that edge itself.
        root = self.build(self.song("Two", SIMPLE + "Arrangement:\nVerse 1\nChorus with Drums -6 dB\n", ("Drums.wav",), seconds=40), "Two")
        clips = list(self.tracks(root)["Drums"].iter("AudioClip"))
        get = lambda c, *p: [float(c.find(x).get("Value")) for x in p]
        self.assertEqual([get(c, "Loop/LoopStart", "Loop/LoopEnd", "Fades/FadeInLength", "Fades/FadeOutLength") for c in clips], [[0, 16, 0, 0], [16, 32, 0, 0]])
        read = lambda line: sb.read_order("x", [(1, line)], [*song.sections, sb.Section("Tag with Choir", 2, (4, 4))], [])[0]
        for line, i, out, levels in (("Chorus without Drums with Bass -3 dB", 1, (("Drums", None),), (("Bass", -3.0),)),
                                     ("Chorus with Drums 2 dB, Kit with%20rock +1dB", 1, (), (("Drums", 2.0), ("Kit with rock", 1.0))),
                                     ("Tag with Choir", 2, (), ()), ("Tag with Choir with Choir -4.5 dB", 2, (), (("Choir", -4.5),))):
            self.assertEqual((read(line).i, read(line).out, read(line).levels), (i, out, levels), line)
        for bad in ("Chorus with Drums", "Chorus with Drums -6 dB, Bass", "Chorus with Drums +40 dB"):
            with self.assertRaises(sb.BuildError):
                read(bad)
        self.assertEqual(sb.levels_in(sb.levels_said((("Kit with sticks, 2", -4.5), ("Bass", 3.0)))[6:], ""), (("Kit with sticks, 2", -4.5), ("Bass", 3.0)))

    def test_a_stem_from_another_section(self):
        folder = self.song("One", SIMPLE + "Arrangement:\nVerse 1 with Drums from Chorus, bass +6 dB\nChorus\nBreak empty 2 bars with Bass from Verse 1, Bass -6 dB, Drums -3 dB without Drums, Bass bar 1\nChorus with Bass from Chorus without Drums\n",
                           ("Drums.wav", "Bass.wav"), seconds=40)
        song = sb.read_song(folder)
        self.assertEqual([t.swaps for t in song.order], [(("Drums", 1),), (), (("Bass", 0),), ()])     # its own section is no change
        self.assertEqual((song.order[2].levels, song.order[2].out, song.absent), ((("Bass", -6.0),), (("Bass", (1, 1, 1, 0)),), []))     # Drums has nothing there
        where = lambda t: [(float(c.get("Time")), float(c.find("CurrentEnd").get("Value")), float(c.find("Loop/LoopStart").get("Value")), round(float(c.find("SampleVolume").get("Value")), 3))
                           for c in self.tracks(self.root)[t].iter("AudioClip")]
        self.root = self.build(folder, "One")
        # Verse 1 is 4 bars at 0, the Chorus 4 more at 16. Drums plays the Chorus twice, and Bass its second bar of the Verse in the Break.
        self.assertEqual(where("Drums"), [(4, 20, 16, 1), (20, 44, 16, 1)])     # the end of the song rings on into the Break
        self.assertEqual(where("Bass"), [(4, 20, 0, 1.995), (20, 36, 16, 1), (40, 44, 4, 0.501), (44, 60, 16, 1)])
        read = lambda line: sb.read_order("x", [(1, line)], [*song.sections, sb.Section("Chorus", 2, (4, 4)), sb.Section("Tag with Love from Verse 1", 1, (4, 4))], [])[0]
        for line, i, swaps in (("Chorus #2 play 5 with Drums from Verse 1", 2, (("Drums", 0),)), ("Verse 1 with Kit from%20home from Chorus #2, Bass from Chorus", 0, (("Kit from home", 2), ("Bass", 1))),
                               ("Tag with Love from Verse 1", 3, ())):
            self.assertEqual((read(line).i, read(line).swaps), (i, swaps), line)
        for bad in ("Chorus with Drums from Bridge", "Chorus with Drums from Verse 1, Bass"):
            with self.assertRaises(sb.BuildError):
                read(bad)
        self.assertEqual(sb.changes_in(sb.levels_said((("Bass", 3.0),), (("Kit from, 2", "Chorus #2"),))[6:], ""), ((("Bass", 3.0),), [("Kit from, 2", "Chorus #2")]))
        # A shorter section goes round until the other one is full, and one from another song has its own.
        other = self.song("Two", "bpm: 120\nstem lead-in: 1 bar\nSections:\nIntro 1\nVerse 3\nArrangement:\nVerse with Drums from Intro\nVerse 1 from One with Bass from Chorus\n", ("Drums.wav",), seconds=40)
        self.root = self.build(other, "Two")
        self.assertEqual(where("Drums")[:3], [(0, 8, 0, 1), (8, 12, 4, 1), (12, 16, 4, 1)])     # after a bar of lead-in
        self.assertEqual(where("Bass"), [(16, 32, 16, 1)])

    def test_a_setlist_can_change_the_lengths(self):
        folder = self.song("Own", "bpm: 120\nmy cues: Go @ Break\nSections:\nA 2\nB 2\nArrangement:\nA\nBreak empty 3 bars\nB\n")
        (self.dir / "set.txt").write_text("Own | arrangement: A play 4 bars; Out empty 2 bars\nOwn | arrangement: B; Break empty 1 bar\n")
        one, two = sb.read_setlist(self.dir / "set.txt", self.dir / "Songs")
        self.assertEqual([(s.name, s.bars) for s in sb.rearrange(one)[0].sections], [("A", 4), ("Out", 2)])
        self.assertEqual((one.placed, one.misplaced), ([(2, 0, "Go")], []))     # it's still in the song, just not in this set
        self.assertEqual([(s.name, s.bars) for s in sb.rearrange(two)[0].sections], [("B", 2), ("Break", 1)])
        (self.dir / "set.txt").write_text("Own | arrangement: Break; A\n")                      # as long as the song has it
        self.assertEqual([(s.name, s.bars) for s in sb.rearrange(sb.read_setlist(self.dir / "set.txt", self.dir / "Songs")[0])[0].sections], [("Break", 3), ("A", 2)])

    def test_crossover_after_a_longer_ending(self):
        stems, body = ("Drums.wav",), "bpm: 120\nstem lead-in: 1 bar\nSections:\nA 4\nB 4\n"
        self.song("Next", body, stems, 40)
        for name, order, drums in (("Longer", "A\nB play 8 bars", [(0, 36, 0, 0, sb.SEAM), (36, 52, 20, sb.JUMP_IN, 8)]),
                                   ("Emptier", "A\nB\nOut empty 4 bars", [(0, 52, 0, 0, 8)])):
            self.song(name, body + "Arrangement:\n" + order + "\n", stems, 40)
            (self.dir / f"To {name}.txt").write_text(f"{name} | after: crossover\nNext | count-in: 2\n")
            root = self.build(self.dir / f"To {name}.txt", f"To {name}")
            self.assertEqual(self.clips(root, "Drums"), drums + [(52, 84, 4, 0, 0)], name)
            self.assertIn((44, "Next {120 BPM}"), self.locators(root))

    def crossover(self, first="", second="count-in: 2"):
        stems = ("Drums.wav", "Click.wav", "Guide.wav")
        body = "\nkey: E\nstem lead-in: 1 bar\nclick: pack\ncues: pack\nSections:\n"
        self.song("One", "bpm: 120" + body + "A 4\nB 4\nTempo changes:\nbar 8 @100\n", stems, 40)
        self.song("Two", "bpm: 60" + body + "Intro 2\nVerse 2\nChorus 2\n", stems, 40)
        sets = self.dir / "Setlists"
        sets.mkdir(exist_ok=True)
        (sets / "Joined.txt").write_text(f"One | after: crossover {first}\nTwo | start at: Chorus | {second}\n")
        return self.build(sets / "Joined.txt", "Joined")

    def test_crossover_counts_in_over_the_ending(self):
        # One: count-in 0-4, A 4-20, B 20-36. Two counts in for 2 bars over the end of B, 28-36.
        root = self.crossover()
        self.assertEqual([(t, n) for t, n in self.locators(root)], [
            (0, "One {E, 120 BPM}"), (4, "> A"), (20, "> B"), (28, "Two {E, 60 BPM}"), (36, "> Chorus"),
            (44, "STOP")])
        self.assertEqual([c[:2] + c[3:] for c in self.clips(root, "Drums")], [
            (0, 36, 0, 8), (36, 44, sb.JUMP_IN, 0)])
        clicks = self.clips(root, "Click +CLICK")
        self.assertEqual([c[:2] for c in clicks if c[0] < 28], [(0, 28)])
        self.assertTrue(all(c[1] <= d[0] for c, d in zip(clicks, clicks[1:])))
        # Tempo change at bar 8 of One falls after the handover, so it's Two's 60 bpm by then.
        self.assertEqual(self.events(root, "8", "FloatEvent")[-1], (28, 60))

    def test_crossover_edges(self):
        root = self.crossover(second="count-in: 0")
        self.assertIn("> B", [n for _, n in self.locators(root)])
        with self.assertRaisesRegex(sb.BuildError, "leaves it out"):
            folder = self.song("Gone", "bpm: 120\nstart at: B\nSections:\nA 2\nB 2\nArrangement:\nA\n")
            sb.read_song(folder)
        root = self.build(self.song("Last", "bpm: 120\nafter: crossover\nSections:\nA 2\n"), "Last")
        self.assertEqual(self.locators(root)[-1][1], "STOP")

    def test_tracks_can_be_left_out(self):
        folder = self.song("S", SIMPLE.replace("Sections", "leave out: bass; EG 2.wav\nSections"), ["Bass.wav", "EG 1.wav", "EG 2.wav"])
        names = [c.find("Name").get("Value") for c in self.build(folder, "S").iter("AudioClip")]
        self.assertIn("S - Electric Guitar 1", names)
        self.assertFalse([n for n in names if "Bass" in n or "Guitar 2" in n])
        self.assertTrue((folder / "Bass.wav").is_file())
        (folder / "song.txt").write_text(SIMPLE.replace("Sections", "leave out: Tuba\nSections"))
        code, out = self.run_cli("build", folder)
        self.assertEqual(code, 1)
        self.assertIn("'tuba'", out)

    def test_same_order_makes_one_clip(self):
        text = "bpm: 120\nSections:\nA 2\nB 2\n"
        plain = self.build(self.song("Plain", text, ("Drums.wav",)), "Plain")
        same = self.build(self.song("Same", text + "Arrangement:\nA\nB\n", ("Drums.wav",)), "Same")
        self.assertEqual(self.clips(plain, "Drums"), self.clips(same, "Drums"))
        self.assertEqual(len(self.clips(same, "Drums")), 1)

    def test_long_fades_share_the_clip(self):
        text = "bpm: 120\nSections:\nA 1\nB 1\nArrangement:\nB fade in 2 bars fade out 2 bars\nA\n"
        root = self.build(self.song("Short", text, ("Drums.wav",)), "Short")
        self.assertEqual(self.clips(root, "Drums")[0][3:], (2, 2))

    def test_arrangement_errors(self):
        for line, says in (("Z", "no section 'Z'"), ("A #2", "only 1 'A'")):
            folder = self.song("Bad" + line[-1], f"bpm: 120\nSections:\nA 2\nArrangement:\n{line}\n")
            with self.assertRaisesRegex(sb.BuildError, says):
                sb.read_song(folder)

    def test_new_track_joins_a_related_group(self):
        live = self.grouped()
        where = lambda label, **more: live.parent(live.track(label, **more))
        self.assertEqual(where("Snare"), "77")
        self.assertEqual(where("Shaker"), "77")          # no percussion group, so it goes with the drums
        self.assertEqual(where("Wurli"), "88")
        self.assertEqual(where("Tenor"), "-1")
        self.assertEqual(where("Tenor", group="keys"), "88")
        self.assertEqual(where("Piano", group="no group"), "-1")
        self.assertEqual(where("Mystery"), "-1")

    def grouped(self):
        """The template with its Drums in a DRUMS group, and an empty KEYS group."""
        live = sb.LiveSet(self.dir / "template.als")
        live.originals[0].find("TrackGroupId").set("Value", "77")
        for i, name in ((77, "DRUMS"), (88, "KEYS")):
            group = copy.deepcopy(live.originals[0])
            group.tag = "GroupTrack"
            group.set("Id", str(i))
            group.find("TrackGroupId").set("Value", "-1")
            group.find("Name/EffectiveName").set("Value", name)
            live.tracks.insert(0, group)
        return live

    def test_families(self):
        for name, wanted in {"Wurli": "keys", "Oohs": "vocals", "Lead Guitar": "electric", "Lead Vocal": "vocals", "AG 2": "acoustic",
                             "Alto Sax": "brass", "Bass Drum": "drums", "Synth Bass": "bass", "Electric Piano": "keys", "FXs": "fx",
                             "EGS": "electric", "Loop 2": "percussion", "Cello": "strings", "Tag": ""}.items():
            self.assertEqual(sb.family(name), wanted, name)

    def test_tracks_setting(self):
        text = "bpm: 120\nkey: C\nplay in: D\ntracks: Wurli = Rhodes; Stem 4 = Congas > Drums; Loop.wav > nowhere\nSections:\nA 4\n"
        folder = self.song("Named", text, ("Wurli.wav", "Stem 4.wav", "Loop.wav", "Bass.wav"))
        root = self.build(folder, "Named")
        self.assertEqual({t for t in map(sb.LiveSet.name, root.iter("AudioTrack")) if t in ("Rhodes", "Congas", "Wurli", "Stem 4")}, {"Rhodes", "Congas"})
        pitch = {c.find("Name").get("Value"): c.find("PitchCoarse").get("Value") for c in root.iter("AudioClip")}
        self.assertEqual((pitch["Named - Rhodes"], pitch["Named - Congas"]), ("2", "0"))
        for bad, says in (("Tuba > KEYS", "no such stem"), ("Wurli", "can't read"), ("Wurli = Click", "click or guide"),
                          ("Wurli = Bass", "both be called")):
            with self.assertRaisesRegex(sb.BuildError, says):
                sb.read_song(folder, {"tracks": bad})

    def test_sections_track_mirrors_the_markers(self):
        self.song("One", SIMPLE)
        self.song("Two", "bpm: 90\ntime: 6/8\nSections:\nIntro 2\nEnd 2 4/4\n")
        (self.dir / "S.txt").write_text("One\nTwo\n")
        root = self.build(self.dir / "S.txt", "S")
        track = next(t for t in root.iter("MidiTrack") if sb.LiveSet.name(t) == "SECTIONS")
        clips = list(track.iter("MidiClip"))
        get = lambda c, p: c.find(p).get("Value")
        self.assertEqual([(float(c.get("Time")), "> " + get(c, "Name")) for c in clips],
                         [x for x in self.locators(root) if x[1].startswith(">")])
        self.assertEqual([(get(c, "CurrentStart"), get(c, "CurrentEnd"), get(c, "Loop/LoopEnd")) for c in clips],
                         [("4", "20", "16"), ("20", "36", "16"), ("47", "53", "6"), ("53", "61", "8")])
        self.assertEqual(get(clips[2], ".//Numerator") + get(clips[2], ".//Denominator"), "68")
        self.assertEqual(len(list(track.iter("KeyTrack"))), 0)
        self.assertEqual(len(list(root.iter("KeyTrack"))), 1)      # other clips keep their notes

    def test_the_click_loops_after_the_song(self):
        text = "bpm: 120\ntime: 6/8\nSections:\nVerse 2\nEnd 2 @90\n"
        self.song("Plain", "loop: 2 bars\n" + text, ["Bass.wav"], seconds=30)
        self.song("Usual", "loop: 4 bars\n" + text, ["Bass.wav"], seconds=30)
        (self.dir / "Setlists").mkdir()
        (self.dir / "Setlists/Two.txt").write_text("Plain | after: continue\nUsual | after: crossover\nPlain\nPlain | click: none\n")
        root = self.build(self.dir / "Setlists/Two.txt", "Two")
        marks = self.locators(root)
        self.assertEqual(marks[2:5], [(9.0, "> End"), (15.0, "> Plain +LOOP"), (21.0, "SONG END")])
        self.assertEqual([n for _, n in marks].count("> Usual +LOOP"), 0)     # it goes straight on
        self.assertEqual([n for _, n in marks].count("> Plain +LOOP"), 2)     # and one has no click to loop
        clips = [(t, c) for t, el in self.tracks(root).items() for c in el.iter("AudioClip")
                 if 15 <= float(c.find("CurrentStart").get("Value")) < 21]
        self.assertEqual([t for t, _ in clips], ["Click +CLICK"])
        first, last = [(float(m.get("SecTime")), float(m.get("BeatTime"))) for m in clips[0][1].iter("WarpMarker")]
        self.assertAlmostEqual((last[1] - first[1]) / (last[0] - first[0]) * 60, 90)
        (self.dir / "Setlists/Two.txt").write_text("Plain | loop: always\n")
        self.assertIn("'loop' should be", self.run_cli("build", self.dir / "Setlists/Two.txt")[1])

    def test_no_count_in(self):
        self.build(self.song("One", "count-in: 0\n" + SIMPLE), "One")

    def test_errors_are_plain_and_leave_nothing(self):
        for text, expected in (("bpm:\nSections:\nA 4", "fill in the bpm"), ("bpm: 120\nSections:\nA", "line 3"),
                               ("tempo: 3", "tempo"), ("bpm: 120\nplay in: D\nSections:\nA 4", "needs 'key'")):
            folder = self.song(f"Bad {expected[:4]}", text)
            code, output = self.run_cli("build", folder)
            self.assertEqual(code, 1)
            self.assertIn(expected, output)
        self.assertFalse((self.dir / "Builds").exists())

    def test_new_drafts_and_never_overwrites(self):
        write_wav(self.dir / "Songs/New/New 74bpm Bass.wav", 1)
        write_wav(self.dir / "Songs/New/New 74bpm Keys.wav", 1)
        code, output = self.run_cli("new", self.dir / "Songs/New")
        self.assertEqual(code, 0)
        self.assertIn("Bass, Keys", output)
        self.assertEqual(sb.read_song(self.dir / "Songs/New").bpm, 74)
        self.assertEqual(self.run_cli("new", self.dir / "Songs/New")[0], 1)


class SmallTests(unittest.TestCase):
    def test_keys(self):
        self.assertEqual([sb.key_shift(*k) for k in (("E", "D"), ("C", "F#"), ("C", "G"), ("Bb", "A#"), ("Am", "Bm"))],
                         [-2, 6, -5, 0, 2])
        with self.assertRaises(sb.BuildError):
            sb.key_shift("Am", "C")

    def test_counting_fits_the_time_signature(self):
        said = lambda sig, bpm, *name: " ".join(f"{n}@{beat:g}" for beat, n in sb.counted_in(sig, bpm, *name))
        for sig, bpm, before, after in (((4, 4), 72, "1@0 2@2", "2@1 3@2 4@3"), ((4, 4), 130, "1@0 2@2", "3@2 4@3"),
                                        ((3, 4), 90, "1@0 2@1 3@2", "2@1 3@2"), ((2, 4), 90, "1@0 2@1", "2@1"),
                                        ((6, 8), 80, "1@0 2@1.5", "4@1.5 5@2 6@2.5"), ((6, 8), 120, "1@0 2@1.5", "2@1.5"),
                                        ((12, 8), 90, "1@0 2@3", "2@1.5 3@3 4@4.5"), ((9, 8), 90, "1@0 2@1.5 3@3", "2@1.5 3@3"),
                                        ((7, 8), 80, "1@0 2@0.5 3@1 4@1.5 5@2 6@2.5 7@3", "5@2 6@2.5 7@3"), ((13, 4), 90, "", "")):
            self.assertEqual((said(sig, bpm), said(sig, bpm, "Intro")), (before, after), (sig, bpm))
        self.assertEqual(said((4, 4), 72, "Pre Chorus 3"), "3@2 4@3")
        self.assertEqual(sb.counted_in((4, 4), 72, "Intro", 1.9), [(3, 4)])       # this recording takes longer
        self.assertEqual(sb.count_run("1 2", (6, 8)), [(0, "1"), (1.5, "2")])
        self.assertEqual(sb.count_run("4, 5, 6", (6, 8)), [(0, "4"), (.5, "5"), (1, "6")])
        for whole in ("Verse 1", "12", "1 99", "Bridge 1 2"):
            self.assertEqual(sb.count_run(whole, (4, 4)), [(0, whole)])

    def test_names(self):
        self.assertEqual(sb.words("AG 01"), sb.words("Acoustic Gtr 1"))
        self.assertEqual(sb.words("EG2 +SOMETHING"), sb.words("Electric Guitar 2"))
        self.assertEqual(sb.kind("Custom Synth"), "stem")
        self.assertEqual(sb.track_key("Drums (Live)"), sb.track_key("Drums"))
        self.assertTrue(sb.is_unpitched("Loop 2"))
        self.assertFalse(sb.is_unpitched("Synth Loop"))
        self.assertNotEqual(sb.track_key("Aux Drums"), sb.track_key("Drums"))


if __name__ == "__main__":
    unittest.main()
