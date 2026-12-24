"""Run with: python3 -m unittest"""
import array
import gzip
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import session_app as app
import session_builder as sb
import session_import as pieces
import session_scenes as scenes
import session_sync as sync

RATE = 8000


def clip(name, beats, file="", gain=1, length=None, pitch=0, loops=True):
    """A clip at 60 BPM. `length` is its own loop, if that's shorter than the scene."""
    sample = f"""<SampleRef><FileRef><RelativePath Value="{file}"/><Path Value="/gone/{file}"/></FileRef></SampleRef>
    <IsWarped Value="true"/><SampleVolume Value="{gain}"/><PitchCoarse Value="{pitch}"/><PitchFine Value="0"/><WarpMarkers>
    <WarpMarker SecTime="0" BeatTime="0"/><WarpMarker SecTime="0.03125" BeatTime="0.03125"/></WarpMarkers>""" if file else ""
    return f"""<{'AudioClip' if file else 'MidiClip'}><Loop><LoopStart Value="0"/><LoopEnd Value="{length or beats}"/>
    <StartRelative Value="0"/><LoopOn Value="{str(loops).lower()}"/></Loop><Name Value="{name}"/><Disabled Value="false"/>
    {sample}</{'AudioClip' if file else 'MidiClip'}>"""


def track(tag, name, clips):
    slots = "".join(f"<ClipSlot><ClipSlot><Value>{c}</Value></ClipSlot></ClipSlot>" for c in clips)
    return f"""<{tag}><Name><EffectiveName Value="{name}"/></Name><DeviceChain><MainSequencer><ClipSlotList>{slots}
    </ClipSlotList></MainSequencer></DeviceChain></{tag}>"""


class Import(unittest.TestCase):
    """A pack with long stems for the Arrangement and one file per scene for Session View."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        for owner, name, spot in ((pieces, "CACHE", "cache"), (app, "HOME", "home")):
            patch = mock.patch.object(owner, name, self.dir / spot)
            patch.start()
            self.addCleanup(patch.stop)
        self.song = self.dir / "Songs/Way Maker-Better Word-E-60.00bpm"
        self.names = ["Count Off", "Verse 1", "Chorus"]
        self.lengths = [4, 8, 8]
        self.pack()

    def wav(self, rel, value, beats):
        path = self.song / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        scenes.write_wav(path, (RATE, 1, 16, False), array.array("h", [value]) * int(beats * RATE))

    def pack(self, long=True, locators=True, **bass):
        """Each piece is a steady level: 1000 for the first scene, 2000 for the next, and so on."""
        made = "Samples/Processed/Consolidate"
        tracks = []
        for name in ("Click Track", "Bass"):
            clips = []
            for i, beats in enumerate(self.lengths):
                file = f"{made}/{name} [2026-11-17 20103{i}].wav"
                self.wav(file, 1000 * (i + 1), beats)
                clips.append(clip(name, beats, file, 0.5 if name == "Bass" else 1, **(bass if name == "Bass" and i == 2 else {})))
            tracks.append(track("AudioTrack", name, clips))
            if long:
                self.wav(f"MultiTracks/{name}.wav", 7, 22)
        tracks.append(track("MidiTrack", "SECTION", [clip(n, b) for n, b in zip(self.names, self.lengths)]))
        marks = "".join(f'<Locator><Time Value="{t}"/><Name Value="{n}"/></Locator>'
                        for t, n in ((0, "Count Off"), (4, "Verse 1"), (12, "Chorus"), (22, ""))) if locators else ""
        (self.song / "MultiTrack.als").write_bytes(gzip.compress(f"""<Ableton><LiveSet><Tracks>{''.join(tracks)}</Tracks>
        <MainTrack><DeviceChain><Mixer><Tempo><Manual Value="60"/><AutomationTarget Id="8"/><E><FloatEvent Time="-63072000" Value="60"/>
        </E></Tempo></Mixer></DeviceChain></MainTrack><Scenes><Scene/><Scene/><Scene/></Scenes>
        <Locators><Locators>{marks}</Locators></Locators></LiveSet></Ableton>""".encode()))

    def levels(self, name="Bass"):
        sound = scenes.Sound(pieces.audio(self.song) / f"{name}.wav")
        samples = sound.read(0, sound.frames)
        return [samples[int(t * RATE)] for t in (1, 5, 11, 13, 19)], sound.frames / RATE

    def test_arrangement_never_counts_the_pieces_as_stems(self):
        self.assertEqual([n for n, _ in sb.find_stems(self.song)], ["Bass", "Click Track"])
        self.assertTrue(all("MultiTracks" in str(p) for _, p in sb.find_stems(self.song)))
        text, guessed = app.draft(self.song)
        self.assertFalse(guessed)
        self.assertIn("title: Way Maker\nbpm: 60\n", text)
        self.assertNotIn("audio from", text)

    def test_scenes_are_joined_in_place_with_their_volume(self):
        self.assertEqual(self.levels(), ([500, 1000, 1000, 1500, 1500], 20.0))
        self.assertEqual(self.levels("Click Track"), ([1000, 2000, 2000, 3000, 3000], 20.0))

    def test_a_short_loop_repeats_and_a_one_shot_does_not(self):
        self.pack(length=4)
        self.assertEqual(self.levels()[0][-1], 1500)
        self.pack(length=4, loops=False)
        self.assertEqual(self.levels(), ([500, 1000, 1000, 1500, 0], 20.0))

    def test_joined_once_and_again_when_a_clip_changes(self):
        first = pieces.audio(self.song)
        with mock.patch.object(pieces, "join", side_effect=AssertionError):
            self.assertEqual(pieces.audio(self.song), first)
        self.wav("Samples/Processed/Consolidate/Bass [2026-11-17 201031].wav", 4000, 9)
        self.assertEqual(self.levels()[0][1], 2000)
        self.assertFalse(first.exists())

    def test_what_it_cannot_copy_is_said(self):
        self.pack(pitch=2)
        with self.assertRaisesRegex(sb.BuildError, "'Bass' in the scene 'Chorus'.*pitch"):
            pieces.audio(self.song)
        self.assertEqual(list((self.dir / "cache/Session audio").iterdir()), [])
        self.pack()
        (self.song / "Samples/Processed/Consolidate/Bass [2026-11-17 201031].wav").unlink()
        with self.assertRaisesRegex(sb.BuildError, "can't find"):
            pieces.audio(self.song)

    def test_a_pack_with_only_pieces_uses_them(self):
        for path in (self.song / "MultiTracks").iterdir():
            path.unlink()
        self.assertIn("audio from: session\n", app.draft(self.song)[0])

    def test_switching_keeps_both_versions(self):
        app.switch(self.song, "session")
        song = sb.read_song(self.song)
        self.assertEqual([(s.name, s.bars) for s in song.sections], [("Verse 1", 2), ("Chorus", 2)])
        self.assertEqual([n for n, _ in song.stems], ["Bass", "Click Track"])
        app.save_song(self.song, {"play in": "D", "leave out": "Bass"}, ["Chorus", "Verse 1"])
        app.switch(self.song, "arrangement")
        song = sb.read_song(self.song)
        self.assertEqual((song.transpose, song.left_out, song.order, song.stems[0][1].parent.name),
                         (-2, "Bass", sb.read_song(self.song).order, "MultiTracks"))
        self.assertNotIn("Arrangement:", (self.song / "song.txt").read_text())
        app.switch(self.song, "session")             # and the order made there is still there
        self.assertIn("Arrangement:\nChorus\nVerse 1", (self.song / "song.txt").read_text())

    def test_nothing_changes_when_it_fails(self):
        app.switch(self.song, "arrangement")
        before = (self.song / "song.txt").read_text()
        (self.song / "Samples/Processed/Consolidate/Bass [2026-11-17 201031].wav").unlink()
        with self.assertRaises(sb.BuildError):
            app.switch(self.song, "session")
        self.assertEqual((self.song / "song.txt").read_text(), before)
        self.assertFalse((self.song / "song from arrangement.txt").exists())

    def test_sync_sees_a_changed_clip_without_joining(self):
        app.switch(self.song, "session")
        was = sync.stamp(self.song)
        with mock.patch.object(pieces, "join", side_effect=AssertionError):
            self.assertEqual(sync.stamp(self.song), was)
            self.wav("Samples/Processed/Consolidate/Bass [2026-11-17 201032].wav", 9, 10)
            self.assertNotEqual(sync.stamp(self.song), was)

    def test_the_window_may_read_joined_files_only(self):
        desk = app.Desk(self.dir)
        got = desk.views({"folder": str(self.song), "joined": True})
        self.assertEqual((got["scenes"], got["arrangement"], [n for n, _ in got["files"]]), (3, True, ["Bass.wav", "Click Track.wav"]))
        self.assertTrue(desk.readable(got["root"] + "/Bass.wav").is_file())
        for path in (got["root"] + "/done", got["root"] + "/../../x.wav", str(self.dir / "home/x.wav")):
            with self.assertRaises(app.Refused):
                desk.readable(path)


if __name__ == "__main__":
    unittest.main()
