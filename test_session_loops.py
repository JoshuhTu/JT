"""Run with: python3 -m unittest"""
import gzip
import random
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

import session_builder as sb
import session_loops as loops
import session_scenes as scenes
import session_sync as sync
from session_sync import value
from test_session_builder import CLIP, MIDI_CLIP, TEMPLATE, midi_track, track, write_wav
from test_session_scenes import SCENE
from test_session_sync import Base

ROWS = ("C PAD", "E PAD", "A PAD")


def slots(*clips):
    return "<ClipSlotList>" + "".join(f'<ClipSlot Id="{k}"><ClipSlot><Value>{clip}</Value></ClipSlot><HasStop Value="true"/></ClipSlot>'
                                      for k, clip in enumerate(clips)) + "</ClipSlotList>"


def clip(name, file, pitch=0, beats=8, bpm=120, warp=6, start=0, volume=1):
    """A clip the way the template's loops are: round and round, with markers for its tempo."""
    text = CLIP.replace('<IsWarped Value="false"/>', '<IsWarped Value="true"/>').replace('<PitchCoarse Value="0"/>', f'<PitchCoarse Value="{pitch}"/>'
                                                                                  f'<PitchFine Value="0"/><SampleVolume Value="{volume}"/><Disabled Value="false"/><Annotation Value=""/>')
    for a, b in (('Name Value="x"', f'Name Value="{name}"'), ("/x.wav", file), ('WarpMode Value="0"', f'WarpMode Value="{warp}"'),
                 ('LoopEnd Value="4"', f'LoopEnd Value="{beats}"'), ('LoopStart Value="0"', f'LoopStart Value="{start}"'),
                 ('StartRelative Value="0"', f'StartRelative Value="{-start}"'),
                 ('BeatTime="0"/>', f'BeatTime="0"/><WarpMarker Id="10" SecTime="{60 / bpm}" BeatTime="1"/>')):
        assert a in text, a
        text = text.replace(a, b)
    return text


def group(id, name):
    return f"""<GroupTrack Id="{id}"><Name><EffectiveName Value="{name}"/><UserName Value="{name}"/></Name><Color Value="7"/>
    <TrackGroupId Value="-1"/><Slots><GroupTrackSlot Id="0"/><GroupTrackSlot Id="1"/><GroupTrackSlot Id="2"/></Slots><DeviceChain><Mixer/></DeviceChain></GroupTrack>"""


def inside(text, id):
    return text.replace('<TrackGroupId Value="-1"/>', f'<TrackGroupId Value="{id}"/>') if "TrackGroupId" in text else \
        text.replace("<DeviceChain>", f'<TrackGroupId Value="{id}"/><DeviceChain>', 1)


def playing(text, *clips):
    return text.replace("<MainSequencer>", "<MainSequencer>" + slots(*clips))


def tempo(els):
    return [round(loops.pace_of(el)) for el in els]


def with_loops(text):
    """A template with some loops in it."""
    note = MIDI_CLIP.replace('Name Value="old"', 'Name Value="{}"').replace('<Color Value="1"/>', '<Color Value="1"/><Annotation Value=""/><Disabled Value="false"/>') \
        .replace('<LoopOn Value="true"/>', '<LoopOn Value="true"/><StartRelative Value="0"/>')
    mine = [group(50, "drones"),
            playing(inside(track(51, "Altar"), 50), *(clip(f"KEY: {k}", f"/altar {k}.wav", beats=40, start=20, bpm=60) for k in "CEA")),
            playing(inside(midi_track(52, "sus"), 50), *(note.format(k) for k in ROWS)),
            playing(inside(track(53, "p2"), 50), *(clip(k, "/drone.wav", p, 32, 60) for k, p in (("c", -4), ("e", 0), ("a", 5)))),
            group(60, "loops"),
            playing(inside(track(61, "neroli"), 60), *(clip(k, "/neroli.wav", p) for k, p in (("c", -4), ("e", 0), ("a", 5)))),
            playing(inside(track(62, "p2"), 60), clip("one", "/one.wav"), "", ""),
            group(70, "perc"),
            playing(inside(track(71, "RIMS"), 70), *(clip("RIMS", "/rims.wav", bpm=60, volume=2) for _ in ROWS))]
    blank = "".join(slots("", "", ""))
    text = re.sub("<MainSequencer>", "<MainSequencer>" + blank, text)
    return text.replace("<ReturnTrack", "".join(mine) + "<ReturnTrack", 1).replace(
        "<Transport>", "<Scenes>" + "".join(SCENE.format(k, n) for k, n in enumerate(ROWS)) + "</Scenes><Transport>")


class Loops(Base):
    def setUp(self):
        super().setUp()
        self.template.write_bytes(gzip.compress(with_loops(gzip.decompress(self.template.read_bytes()).decode()).encode()))

    def check_valid(self, root, project):
        """The template's own loops stay where they are, and their Session View clips are all at the start."""
        root = ET.fromstring(ET.tostring(root))
        for t in root.find("LiveSet/Tracks"):
            for slots in list(t.iter("ClipSlotList")):
                for box in slots.iterfind("ClipSlot/ClipSlot/Value"):
                    for el in list(box):
                        box.remove(el)
        for t in root.iter("AudioTrack"):
            for ref in t.iter("SampleRef"):
                if value(ref, "FileRef/RelativePath") == "":
                    self.assertRegex(value(ref, "FileRef/Path"), "^/")
                    ref.remove(ref.find("FileRef"))
        super().check_valid(root, project)

    def set(self, line, name="Ant", **more):
        als = self.make(f"{name} | loops: {line} | after: stop\n", **more)
        return als, self.here(als)

    def here(self, als):
        """{track: [(from, to, clip)]} of the loops in the arrangement"""
        live, out = sb.LiveSet(als, self.template), {}
        groups = {g.get("Id"): live.name(g) for g in live.tracks.findall("GroupTrack")}
        for p in sync.pieces_in(live):
            if p.looped and live.parent(p.track) in groups:
                out.setdefault(f"{live.name(p.track)} > {groups[live.parent(p.track)]}", []).append((p.at, p.until, p.el))
        return out

    # 'Ant' has a bar of count-in, then Intro 2, Verse 4, Chorus 4 and Outro 2 at 120 BPM, in E.
    def test_a_loop_gets_its_own_track_and_the_songs_key(self):
        als, got = self.set("neroli > loops @ Verse, Outro; Altar > drones @ Verse; sus > drones @ Verse")
        self.assertEqual({k: [x[:2] for x in v] for k, v in got.items()},
                         {"neroli > loops": [(12, 28), (44, 52)], "Altar > drones": [(12, 28)], "sus > drones": [(12, 28)]})
        el = got["neroli > loops"][0][2]
        key = sb.key_number(sb.read_song(self.dir / "Songs/Ant").key)[0]
        self.assertEqual((value(el, "PitchCoarse"), value(el, "WarpMode"), value(el, "Name")), ({0: "-4", 4: "0", 9: "5"}[key], "6", "Ant - neroli"))
        self.assertEqual([value(got["Altar > drones"][0][2], p) for p in ("Loop/LoopStart", "Loop/LoopEnd", "Loop/StartRelative")], ["40", "80", "-40"])
        self.assertIn(value(got["Altar > drones"][0][2], "SampleRef/FileRef/Path"), [f"/altar {k}.wav" for k in "CEA"])

    def test_many_loops_in_one_section(self):
        _, got = self.set("neroli > loops @ Verse; RIMS > perc @ Verse; Altar > drones @ Verse; p2 > drones @ Verse; p2 > loops @ Verse")
        self.assertEqual(sorted(got), ["Altar > drones", "RIMS > perc", "neroli > loops", "p2 > drones", "p2 > loops"])
        self.assertEqual({value(v[0][2], "Name") for v in got.values()},
                         {"Ant - neroli", "Ant - RIMS", "Ant - Altar", "Ant - p2 (drones)", "Ant - p2 (loops)"})

    def test_the_same_loop_twice_in_one_place(self):
        _, got = self.set("RIMS > perc @ Verse; RIMS > perc @ Verse, Chorus")
        spans = sorted(x[:2] for x in got["RIMS > perc"])
        self.assertTrue(all(a[1] <= b[0] for a, b in zip(spans, spans[1:])), spans)

    def test_another_key_and_tempo(self):
        for change, pitch in (("play in: A", "5"), ("play in: C", "-4"), ("transpose: 1", None)):
            als = self.make(f"Ant | loops: neroli > loops @ Verse | {change} | after: stop\n")
            got = self.here(als)["neroli > loops"][0][2]
            if pitch:
                self.assertEqual(value(got, "PitchCoarse"), pitch, change)
        got = self.here(self.make("Ant | bpm: 62 | loops: neroli > loops @ Verse; RIMS > perc @ Verse | after: stop\n"))
        self.assertEqual(tempo(x[0][2] for x in (got["neroli > loops"], got["RIMS > perc"])), [60, 60])     # 120 plays at half time

    def test_no_key(self):
        path = self.dir / "Songs/Ant/song.txt"
        path.write_text(re.sub(r"(?m)^(key|play in|transpose):.*\n", "", path.read_text()))
        songs = sb.read_setlist(None, self.dir / "Songs", "Ant | loops: neroli > loops @ Verse; RIMS > perc @ Verse\n")
        als, notes = sb.build(songs, "Set", self.template, self.dir / "Cues", self.dir / "Out")
        self.assertEqual(list(self.here(als)), ["RIMS > perc"])
        self.assertTrue(any("left these out: neroli" in n for n in notes), notes)

    def test_files(self):
        write_wav(self.dir / "Loops/Perc/SO_AM_120_shaker_dust.wav", 8.2)
        write_wav(self.dir / "Loops/warm; pad Am 100bpm.wav", 9.6)
        write_wav(self.dir / "Loops/no name.wav", 7.5)
        pad = loops.written(self.dir / "Loops/warm; pad Am 100bpm.wav", self.dir)
        self.assertEqual(pad, "Loops/warm%3B pad Am 100bpm.wav")
        als, got = self.set(f"Loops/Perc/SO_AM_120_shaker_dust.wav > perc @ Verse; {pad} > drones @ Verse; Loops/no name.wav > loops @ Verse (beats)")
        self.assertEqual(sorted(got), ["no name > loops", "shaker dust > perc", "warm; pad Am > drones"])
        about = lambda name: (tempo([got[name][0][2]])[0], *(value(got[name][0][2], p) for p in ("Loop/LoopEnd", "WarpMode")))
        self.assertEqual(about("shaker dust > perc"), (120, "16", "0"))                 # it rings out for 0.2 s
        self.assertEqual(about("warm; pad Am > drones"), (100, "16", "4"))
        self.assertEqual(about("no name > loops"), (128, "16", "0"))                    # four bars, by its length
        for x in got.values():
            self.assertTrue((als.parent / value(x[0][2], "SampleRef/FileRef/RelativePath")).is_file())
        self.assertEqual(len(list(als.parent.rglob("*shaker*"))), 1)

    def test_what_isnt_there(self):
        songs = sb.read_setlist(None, self.dir / "Songs", "Ant | loops: nope > loops @ Verse; Loops/gone.wav > perc @ Verse; RIMS > perc @ Bridge\n")
        als, notes = sb.build(songs, "Set", self.template, self.dir / "Cues", self.dir / "Out")
        self.assertEqual(self.here(als), {})
        for part in ("no loop called nope in loops", "can't find gone.wav", "no place in the song any more: RIMS @ Bridge"):
            self.assertTrue(any(part in n for n in notes), (part, notes))

    def test_reading(self):
        parts = [sb.Section(n, 4, (4, 4)) for n in ("Verse", "Chorus", "Chorus", "Tag (soft)", "In, out")]
        uses, lost = loops.read("RIMS > perc @ Chorus #2, Verse (beats, 72 bpm); a @ Tag (soft) (session only, own key); b @ In, out; c @ all", parts, "x")
        self.assertEqual([(u.what, u.group, u.where, u.warp, u.bpm, u.stay, u.view) for u in uses],
                         [("RIMS", "perc", [0, 2], "beats", 72, False, ""), ("a", "", [3], "", 0, True, "session"),
                          ("b", "", [4], "", 0, False, ""), ("c", "", [0, 1, 2, 3, 4], "", 0, False, "")])
        self.assertEqual(lost, [])
        for bad in ("RIMS > perc", "@ Verse"):
            with self.assertRaises(sb.BuildError):
                loops.read(bad, parts, "x")

    def test_names(self):
        for name, bpm, key in (("4:4 arp loop (70BPM in D)", 70, "D"), ("BLOOM (Eb)77BPM", 77, "Eb"), ("sweep B 80bpm", 80, "B"), ("cw_170_Siberia1", 170, ""),
                               ("basil F# 90bpm", 90, "F#"), ("spark-Ab", 0, "Ab"), ("C-FLUTTER DRONE", 0, "C"), ("Freeze 15-Kontakt [2024-10-08 234632]", 0, ""),
                               ("TL_72_pad_loop_Emin", 72, "Em"), ("A New Day", 0, ""), ("Reawaken Worship Pads - Foundations - 05 Db", 0, "Db"),
                               ("37-Audio 0002 [2026-03-03 213930]", 0, ""), ("EXTENDED DRONE", 0, "")):
            self.assertEqual((loops.tempo_of(name), loops.key_of(name)), (bpm, key), name)
        self.assertEqual([loops.lane_of(n) for n in ("SO_120_shaker", "warm pad", "birds ambience", "arp loop")], ["perc", "drones", "textures", "loops"])
        self.assertEqual([loops.lane_of(n, more=loops.MORE) for n in ("SO_120_shaker", "warm pad", "arp loop", "vocal chop", "violin legato", "riser", "bloom")],
                         ["perc", "drones", "arps", "vox", "strings", "fx", "loops"])
        self.assertEqual([loops.lane_in(n) for n in ("Pads", "Arps", "arps", "vox", "VOX", "FX", "fx", "Strings", "DRUMS", "")],
                         ["drones", "loops", "arps", "vox", "", "", "fx", "", "", ""])
        self.assertEqual([loops.key_row(t) for t in ("KEY: Db (Bounce)", "C#/Db PAD", "eb", "F# - Plucky", "birds", "DNB", "DRONES", "one")],
                         [1, 1, 3, 6, None, None, None, None])

    def test_only_in_one_view(self):
        als, got = self.set("RIMS > perc @ Verse (session only); neroli > loops @ Verse (arrangement only); Altar > drones @ Verse")
        self.assertEqual({k: value(v[0][2], "Disabled") for k, v in got.items()},
                         {"RIMS > perc": "true", "neroli > loops": "false", "Altar > drones": "false"})
        done, _ = scenes.build(als, self.template, True)
        live = sb.LiveSet(done, self.template)
        row = [value(s, "Name") for s in live.live.iterfind("Scenes/Scene")].index("Verse")
        there = {}
        for t in live.tracks:
            slots = t.find("DeviceChain/MainSequencer/ClipSlotList")
            el = None if slots is None else slots[row].find("ClipSlot/Value/*")
            if el is not None and value(el, "Loop/LoopOn") == "true":
                there[live.name(t)] = (value(el, "Disabled"), value(el, "Annotation"))
        self.assertEqual(there, {"RIMS": ("false", ""), "Altar": ("false", "")})
        self.assertEqual(value(self.here(done)["RIMS > perc"][0][2], "Disabled"), "true")     # the arrangement stays as it was

    def test_a_scene_picks_up_where_the_loop_is(self):
        als, got = self.set("Altar > drones @ Intro, Verse, Chorus")
        self.assertEqual([x[:2] for x in got["Altar > drones"]], [(4, 44)])                 # one long clip, so it never starts over
        done, _ = scenes.build(als, self.template)
        live = sb.LiveSet(done, self.template)
        t = next(t for t in live.tracks if live.name(t) == "Altar")
        starts = [float(value(el, "Loop/LoopStart")) + float(value(el, "Loop/StartRelative"))
                  for s in t.find("DeviceChain/MainSequencer/ClipSlotList") if (el := s.find("ClipSlot/Value/*")) is not None and value(el, "Name").startswith("Ant")]
        self.assertEqual(starts, [0, 8, 24])

    def test_a_loop_is_heard(self):
        def quiet(root):
            for t in root.find("LiveSet/Tracks"):
                if sb.LiveSet.name(t) in ("neroli", "STEM", "Stem", "sus"):
                    mixer = t.find("DeviceChain/Mixer")
                    mixer = ET.SubElement(t.find("DeviceChain"), "Mixer") if mixer is None else mixer
                    for name, v in (("Volume", ".0003162277571"), ("Speaker", "false")):
                        part = mixer.find(name)
                        ET.SubElement(ET.SubElement(mixer, name) if part is None else part, "Manual", Value=v)
        root = ET.fromstring(gzip.decompress(self.template.read_bytes()))
        quiet(root)
        self.template.write_bytes(gzip.compress(ET.tostring(root)))
        write_wav(self.dir / "Loops/shaker 120.wav", 8)
        text = "Ant | loops: neroli > loops @ Verse; sus > drones @ Verse; Loops/shaker 120.wav > textures @ Verse | after: stop\n"
        songs = sb.read_setlist(None, self.dir / "Songs", text)
        log = {}
        als, notes = sb.build(songs, "Set", self.template, self.dir / "Cues", self.dir / "Out", log)
        self.assertTrue(any("-12 dB: neroli, sus" in n for n in notes), notes)

        def levels():
            live = sb.LiveSet(als, self.template)
            return {live.name(t): (value(t, "DeviceChain/Mixer/Speaker/Manual", "true"), round(float(value(t, loops.FADER, "1")), 2)) for t in live.tracks}
        self.assertEqual([levels()[n] for n in ("neroli", "sus", "shaker")], [("true", .25), ("true", .25), ("true", .25)])
        sync.remember(als, "Set", text, songs, log)

        def pull(root):
            for t in root.find("LiveSet/Tracks"):
                if sb.LiveSet.name(t) == "neroli":
                    sb.val(t, loops.FADER, .0003162277571)
        self.edit(als, pull)
        self.sync(als, text.replace("neroli > loops @ Verse", "neroli > loops @ Verse, Chorus"))
        self.assertEqual(levels()["neroli"][1], 0)   # that was you

    # ---- syncing

    def both(self, als):
        return {k: [(a, b, value(el, "Name"), value(el, "PitchCoarse"), value(el, "Loop/StartRelative"), value(el, "SampleVolume")) for a, b, el in sorted(v, key=lambda x: x[0])]
                for k, v in self.here(als).items()}

    def test_part_of_a_section(self):
        """'Verse bars 2-3' plays the loop's second bar first, where it was anyway, and a scene still has the whole section."""
        _, got = self.set("RIMS > perc @ Verse bars 2-3, Chorus; Altar > drones @ Verse bar 4, Chorus bars 1-2.2; neroli > loops @ Verse bar 1, Verse bars 3.2-4")
        at = lambda name: [(a, b, sb.round_to(p.start, {"from": 0, "to": 8}) if name[0] != "A" else p.start)
                           for a, b, el in got[name] for p in [sync.Piece(None, None, el)]]
        self.assertEqual(at("RIMS > perc"), [(16, 24, 4), (28, 44, 0)])
        self.assertEqual(at("Altar > drones"), [(24, 34, 12)])             # 'bar 4' goes on into the chorus
        self.assertEqual(at("neroli > loops"), [(12, 16, 0), (21, 28, 1)])

    def test_going_on_in_one_view(self):
        """What only the arrangement has is a clip of its own, and it takes over without a gap, a fade or a jump in the loop."""
        for one, two in ((" (arrangement only)", ""), ("", " (arrangement only)")):
            _, got = self.set(f"Altar > drones @ Verse bars 2-4{one}; Altar > drones @ Chorus bars 1-2{two}; RIMS > perc @ Verse{one}; RIMS > perc @ Chorus bars 2-3{two}")
            there = [(a, b, round(p.start - a, 3) % 32, tuple(p.fades)) for a, b, el in got["Altar > drones"] for p in [sync.Piece(None, None, el)]]
            self.assertEqual([x[:2] for x in there], [(16, 28), (28, 36)])
            self.assertEqual(there[0][2], there[1][2])
            self.assertEqual([x[3] for x in there], [(1, 0), (0, 1)])
            self.assertEqual([(a, b) for a, b, _ in got["RIMS > perc"]], [(12, 28), (32, 40)])
        _, got = self.set("Altar > drones @ Verse; Altar > drones @ Chorus (session only)")
        self.assertEqual([tuple(sync.Piece(None, None, el).fades) for *_, el in got["Altar > drones"]], [(1, 1), (1, 1)])

    def test_a_scene_has_the_whole_section(self):
        als, _ = self.set("RIMS > perc @ Verse bars 2-3; neroli > loops @ Verse bar 1, Verse bars 3-4, Chorus; p2 > drones @ Verse bar 1 (arrangement only); Altar > drones @ Verse bar 3")
        for both in ((), (True,)):
            live = sb.LiveSet(scenes.build(als, self.template, *both)[0], self.template)
            names = [value(x, "Name") for x in live.live.iterfind("Scenes/Scene")]
            row, clips = names.index("Verse"), {}
            for t in live.tracks:
                for slots_ in t.iterfind("DeviceChain/MainSequencer/ClipSlotList"):
                    clip = next(iter(slots_[row].iterfind("ClipSlot/Value/*")), None)
                    if clip is not None and value(clip, "Name").startswith("Ant - "):
                        clips[value(clip, "Name")] = [value(clip, p) for p in ("Loop/StartRelative", "Loop/LoopOn", "Disabled")]
            self.assertEqual({k: v for k, v in clips.items() if k in ("Ant - RIMS", "Ant - neroli", "Ant - p2 (drones)", "Ant - Altar")},
                             {"Ant - RIMS": ["0", "true", "false"], "Ant - neroli": ["0", "true", "false"], "Ant - Altar": ["-40", "true", "false"]})

    def test_reading_part_of_a_section(self):
        song = [sb.Section("Verse", 8, (4, 4)), sb.Section("Chorus", 4, (6, 8)), sb.Section("Verse", 8, (4, 4)), sb.Section("Tag bar 2", 2, (4, 4))]
        for text, spans in (("Verse bars 3-6", {0: [(8, 24)]}), ("Verse bar 1", {0: [(0, 4)]}), ("Verse #2 bars 2.3-4.1", {2: [(6, 13)]}),
                            ("Chorus bars 2-3.4", {1: [(3, 8)]}), ("Verse bar 1, Verse bars 6-8", {0: [(0, 4), (20, 32)]}),
                            ("Verse bars 7-99", {0: [(24, 32)]}), ("Verse, Verse bar 2", {0: [(0, 32)]}), ("Tag bar 2", {3: [(0, 8)]}),
                            ("Tag bar 2 bar 2", {3: [(4, 8)]}), ("Verse bars 1-2, Verse bars 2-4", {0: [(0, 16)]})):
            uses, lost = loops.read(f"RIMS > perc @ {text} (beats)", song, "x")
            self.assertEqual(({i: use.spans(i, song[i]) for use in uses for i in use.where}, lost, uses[0].warp), (spans, [], "beats"), text)
            again, _ = loops.read(loops.said(uses, song), song, "x")
            self.assertEqual({i: use.spans(i, song[i]) for use in again for i in use.where}, spans, loops.said(uses, song))
        for text in ("Verse bar 9", "Verse bar 0", "Verse bars 4-2", "Nope bar 1"):
            self.assertEqual(loops.read(f"RIMS > perc @ {text}", song, "x"), ([], [f"RIMS @ {text}"]), text)

    def test_longer_and_empty_sections(self):
        # count-in 0-4, Intro 4-12, Break 12-20, Verse 20-44, Chorus 44-52
        song = "Ant | arrangement: Intro; Break empty 2 bars; Verse play 6 bars; Chorus play 2 bars"
        _, got = self.set("RIMS > perc @ Break, Verse bars 5-6; neroli > loops @ all; Altar > drones @ Break bar 2, Chorus", song)
        at = lambda name: [(a, b) for a, b, _ in got[name]]
        self.assertEqual((at("RIMS > perc"), at("neroli > loops"), at("Altar > drones")), ([(12, 20), (36, 44)], [(4, 12), (20, 52)], [(16, 20), (44, 52)]))
        _, got = self.set("neroli > loops @ all, Break", song)      # an empty section stays empty until you name it
        self.assertEqual(at("neroli > loops"), [(4, 52)])
        heard = sb.read_setlist(None, self.dir / "Songs", f"{song} | loops: neroli > loops @ Break, all; Altar > drones @ all")[0]
        self.assertEqual(loops.said(heard.loops, heard.known, len(heard.sections)), "neroli > loops @ all, Break; Altar > drones @ all")
        self.assertEqual(sb.read_setlist(None, self.dir / "Songs", f"{song} | loops: RIMS > perc @ Break bar 3")[0].lost_loops, ["RIMS @ Break bar 3"])

    def test_moving_part_of_a_section(self):
        text = "RIMS > perc @ Verse bars 3-6, Chorus; neroli > loops @ Verse #2 bar 1"
        got, lost = loops.moved(text, ["Verse", "Chorus", "Verse"], ["Verse", "Verse", "Refrain"], [2, 0, 1])
        self.assertEqual((got, lost), ("RIMS > perc @ Verse #2 bars 3-6, Refrain; neroli > loops @ Verse bar 1", []))

    def test_syncing_a_new_length(self):
        """Another length in the app moves the end of the clip, and what you did to it in Live stays."""
        line = "Ant | loops: RIMS > perc @ {} | after: stop\n"
        als = self.make(line.format("Verse"))

        def louder(root):
            for t in root.iter("AudioTrack"):
                if sb.LiveSet.name(t) == "RIMS":
                    ET.SubElement(ET.SubElement(ET.SubElement(t.find("DeviceChain"), "Mixer"), "Volume"), "Manual", Value="0.5")
        self.edit(als, louder)
        for places, want in (("Verse bars 1-3", [(12, 24)]), ("Verse bars 2-3", [(16, 24)]), ("Verse bars 2-4, Chorus bars 1-2", [(16, 36)]),
                             ("Verse bar 1, Verse bar 4", [(12, 16), (24, 28)]), ("Verse", [(12, 28)])):
            self.sync(als, line.format(places))
            got = self.here(als)["RIMS > perc"]
            self.assertEqual([x[:2] for x in got], want, places)
            for at, _, el in got:                    # the beats stay on their bars
                self.assertEqual(sb.round_to(sync.Piece(None, None, el).start, {"from": 0, "to": 8}), (at - 12) % 8, places)
            track = next(t for t in sb.LiveSet(als, self.template).tracks if sb.LiveSet.name(t) == "RIMS")
            self.assertEqual(value(track, loops.FADER), "0.5", places)

    def test_syncing_loops(self):
        write_wav(self.dir / "Loops/shaker 120.wav", 8)
        lines = ["Ant | loops: neroli > loops @ Verse; Altar > drones @ all; sus > drones @ Chorus; Loops/shaker 120.wav > perc @ Chorus | after: stop",
                 "Bee | after: stop"]
        als = self.make("\n".join(lines) + "\n")
        now = self.read(als)
        self.assertEqual(sync.compare(now, "\n".join(lines) + "\n", self.dir / "Songs")[0], "same")
        for text in ("\n".join(lines[::-1]), lines[0].replace("neroli > loops @ Verse", "neroli > loops @ Verse, Outro; RIMS > perc @ Verse"),
                     lines[0].replace("| after", "| play in: A | after"), lines[0].replace("| after", "| arrangement: Chorus; Verse; Chorus | after"),
                     lines[0].replace("| after", "| bpm: 61 | after"), lines[0].replace("sus > drones @ Chorus", "sus > drones @ Chorus (session only)"),
                     "Ant | after: stop\n" + lines[1], "\n".join(lines)):
            got = self.sync(als, text + "\n")
            self.assertNotIn("losses", got, text)
            self.assertEqual(self.both(als), self.both(self.make(text + "\n")), text)
            self.assertEqual(self.read(als).text().strip(), text.strip())

    def test_syncing_keeps_what_you_did_to_a_loop(self):
        als = self.make("Ant | loops: neroli > loops @ Verse; RIMS > perc @ Verse | after: stop\nBee | after: stop\n")

        def change(root):
            for t in root.iter("AudioTrack"):
                box = sb.LiveSet.events(t)
                for el in list(box):
                    if value(el, "Name") == "Ant - neroli":
                        sb.val(el, "SampleVolume", .5)
                    if value(el, "Name") == "Ant - RIMS":
                        box.remove(el)
        self.edit(als, change)
        self.assertEqual(self.read(als).text(), "Ant | loops: neroli > loops @ Verse; RIMS > perc @ Verse | after: stop\nBee | after: stop\n")
        got = self.sync(als, "Bee | after: stop\nAnt | loops: neroli > loops @ Verse; RIMS > perc @ Verse | after: stop\n")
        self.assertNotIn("losses", got)
        now = self.both(als)
        self.assertEqual([x[5] for x in now["neroli > loops"]], ["0.5"])
        self.assertNotIn("RIMS > perc", now)         # you took it out
        got = self.sync(als, "Bee | after: stop\nAnt | after: stop\n")
        self.assertIn("neroli", " ".join(got["losses"]))

    # ---- your own audio, once

    def audio(self, line, name="Ant", **more):
        """(set, {track > group: [(from, to, where in the file, its tempo, pitch)]}) of what's marked 'once'"""
        als = self.make(f"{name} | loops: {line} | after: stop\n", **more)
        return als, self.mine(als)

    def mine(self, als):
        live, out = sb.LiveSet(als, self.template), {}
        groups = {g.get("Id"): live.name(g) for g in live.tracks.findall("GroupTrack")}
        for p in sync.pieces_in(live):
            if p.rel and (p.rel.rsplit("/", 1)[-1] in self.files):
                self.assertFalse(p.looped)
                self.assertEqual(value(p.el, "WarpMode"), "4")
                out.setdefault(f"{live.name(p.track)} > {groups.get(live.parent(p.track), '')}", []).append(
                    (p.at, p.until, p.start, round(loops.pace_of(p.el), 3), p.pitch))
        return {k: sorted(v) for k, v in out.items()}

    files = ("riser.wav", "crowd.wav", "Drum fill.wav", "vox 60bpm.wav", "Click mix.wav")

    def record(self):
        for name, seconds in zip(self.files, (2, 60, 3, 4, 2)):
            write_wav(self.dir / "Audio" / name, seconds)

    def test_your_own_audio_plays_once(self):
        self.record()
        # count-in 0-4, Intro 4-12, Verse 12-28, Chorus 28-44, Outro 44-52
        als, got = self.audio("Audio/riser.wav > loops @ Verse bar 4, Outro (once); Audio/crowd.wav @ Intro (once); Audio/Drum fill.wav > nope @ Verse bars 4-6 (once)")
        self.assertEqual(got, {"riser > loops": [(24, 28, 0, 120, 0), (44, 48, 0, 120, 0)],     # it stops when the file does
                               "crowd > drones": [(4, 12, 0, 120, 0)],                                # or at the end of the section
                               "Drum fill > perc": [(24, 30, 0, 120, 0)]})                          # unless you let it run on
        self.assertEqual(len(list(als.parent.rglob("crowd.wav"))), 1)
        _, got = self.audio("Audio/crowd.wav @ Intro bars 1-90, Chorus bar 1.3 (once)")
        self.assertEqual(got["crowd > drones"], [(4, 30, 0, 120, 0), (30, 32, 0, 120, 0)])            # it can't play twice at a time
        _, got = self.audio("Audio/crowd.wav @ Chorus bars 1-90 (once)")
        self.assertEqual(got["crowd > drones"], [(28, 52, 0, 120, 0)])                                # and stops with the song
        _, got = self.audio("Audio/Click mix.wav @ Verse (once)")
        self.assertEqual(got, {"Your audio > ": [(12, 16, 0, 120, 0)]})                         # never on the click's track

    def test_your_own_audio_moves_like_a_stem(self):
        self.record()
        line = "loops: Audio/crowd.wav @ Verse{} (once{}); Audio/Drum fill.wav @ Intro (once) | after: stop\n"
        for change, where, how, want in (("transpose: 2", "", "", (12, 28, 0, 120, 2)), ("transpose: 2", "", ", own key", (12, 28, 0, 120, 0)),
                                         ("bpm: 100", "", "", (12, 28, 0, 120, 0)), ("bpm: 100", " bars 3-4", ", 50 bpm", (20, 28, 0, 100, 0))):
            als = self.make(f"Ant | {change} | " + line.format(where, how))
            got = self.mine(als)
            self.assertEqual((got["crowd > drones"], got["Drum fill > perc"][0][-1]), ([want], 0), (change, how))
        _, got = self.audio("Audio/vox 60bpm.wav @ Verse (once)")
        self.assertEqual(got["vox 60bpm > "], [(12, 20, 0, 120, 0)])                            # half time fits better

    def test_your_own_audio_and_the_order(self):
        """It comes along with its section, and what runs on past the end still does when the section is shorter."""
        self.record()
        order = "arrangement: Chorus; Verse play 2 bars; Break empty 2 bars; Verse play 6 bars; Break"
        for where, want in (("Verse", [(20, 28), (36, 60)]), ("Verse bars 2-4", [(24, 28), (40, 52)]), ("Verse bars 2-5", [(24, 28), (40, 56)]), ("Verse bars 2-7", [(24, 40), (40, 64)]),
                            ("Verse bar 4", [(48, 52)]), ("Break", [(28, 36), (60, 68)]), ("Break bars 2-3", [(32, 40), (64, 68)])):
            got = self.mine(self.make(f"Ant | {order} | loops: Audio/crowd.wav @ {where} (once) | after: stop\n"))
            self.assertEqual([x[:2] for x in got["crowd > drones"]], want, where)
            self.assertEqual({x[2] for x in got["crowd > drones"]}, {0})

    def test_reading_your_own_audio(self):
        song = [sb.Section("Verse", 8, (4, 4)), sb.Section("Chorus", 4, (6, 8))]
        for text, spans in (("Verse", {0: [(0, 32)]}), ("Verse bars 7-10", {0: [(24, 40)]}), ("Chorus bars 4-5.2", {1: [(9, 13)]}),
                            ("Verse bars 1-2, Verse bars 2-4", {0: [(0, 8), (4, 16)]}), ("Verse bars 3.2-3.4, Chorus", {0: [(9, 12)], 1: [(0, 12)]})):
            uses, lost = loops.read(f"Audio/x.wav > SYNTH @ {text} (once, own key, 90 bpm)", song, "x")
            self.assertEqual(({i: use.spans(i, song[i]) for use in uses for i in use.where}, lost), (spans, []), text)
            self.assertEqual((uses[0].once, uses[0].stay, uses[0].bpm, uses[0].name), (True, True, 90, "x"))
            self.assertEqual(loops.said(uses, song), f"Audio/x.wav > SYNTH @ {text} (once, own key, 90 bpm)")
        self.assertEqual(loops.read("Audio/x.wav @ Verse bar 9 (once)", song, "x"), ([], ["x @ Verse bar 9"]))
        got, lost = loops.moved("Audio/x.wav @ Verse bars 7-10, Chorus bar 1 (once)", ["Verse", "Chorus"], ["Bridge", "Verse"], [1, 0])
        self.assertEqual((got, lost), ("Audio/x.wav @ Bridge bar 1, Verse bars 7-10 (once)", []))
        songs = sb.read_setlist(None, self.dir / "Songs", "Ant | loops: Audio/gone.wav @ Verse (once)\n")
        _, notes = sb.build(songs, "Set", self.template, self.dir / "Cues", self.dir / "Out")
        self.assertTrue(any("can't find gone.wav" in n for n in notes), notes)

    def test_your_own_audio_in_scenes(self):
        """A scene waits for the bar it comes in on, and the next one goes on with it."""
        self.record()
        als, _ = self.audio("Audio/crowd.wav @ Verse bars 3-7 (once); Audio/riser.wav @ Verse bar 1, Verse bar 3 (once)")
        live = sb.LiveSet(scenes.build(als, self.template)[0], self.template)
        names, clips = [value(x, "Name") for x in live.live.iterfind("Scenes/Scene")], {}
        for t in live.tracks:
            for slots_ in t.iterfind("DeviceChain/MainSequencer/ClipSlotList"):
                for name, slot in zip(names, slots_):
                    clip = next(iter(slot.iterfind("ClipSlot/Value/*")), None)
                    if clip is not None and value(clip, "Name") in ("Ant - crowd", "Ant - riser"):
                        clips[value(clip, "Name")[6:], name] = [float(value(clip, f"Loop/{p}")) for p in ("LoopStart", "LoopEnd")] + [value(clip, "Loop/LoopOn")]
        self.assertEqual({k: v for k, v in clips.items() if k[0] == "crowd"}, {("crowd", "Verse"): [-8, 8, "false"], ("crowd", "Chorus"): [8, 20, "false"]})
        self.assertEqual([k for k in clips if k[0] == "riser"], [("riser", "Verse")])
        self.assertEqual(clips["riser", "Verse"][:2], [0, 12])                                  # both of them, joined into one file

    def test_syncing_your_own_audio(self):
        self.record()
        line = "Ant | loops: {} | after: stop"
        first = line.format("Audio/crowd.wav @ Verse bars 1-3 (once); Audio/riser.wav > loops @ Chorus, Outro (once)") + "\nBee | after: stop\n"
        als = self.make(first)
        self.assertEqual(sync.compare(self.read(als), first, self.dir / "Songs")[0], "same")
        for text in ("Bee | after: stop\n" + line.format("Audio/crowd.wav @ Verse bars 1-3 (once)") + "\n", line.format("Audio/crowd.wav @ Verse bars 2-3 (once)") + "\n",
                     line.format("Audio/crowd.wav @ Verse (once)") + "\n", line.format("Audio/crowd.wav > loops @ Verse bars 1-9 (once)") + "\n",
                     line.format("Audio/crowd.wav @ Verse, Outro (once)").replace("| after", "| transpose: 3 | after") + "\n",
                     line.format("Audio/crowd.wav @ Verse (once)").replace("| after", "| arrangement: Verse play 3 bars; Chorus; Verse | after") + "\n",
                     line.format("Audio/crowd.wav @ Verse (once)").replace("| after", "| bpm: 100 | after") + "\n", "Ant | after: stop\n", first):
            got = self.sync(als, text)
            self.assertNotIn("losses", got, text)
            fresh = self.make(text)
            self.assertEqual(self.mine(als), self.mine(fresh), text)
            self.assertEqual(self.read(als).text().strip(), text.strip())
        # What you do to it in Live stays.
        def change(root):
            for el in [c for c in root.iter("AudioClip") if value(c, "Name") == "Ant - crowd"]:
                el.set("Mine", "1")
        self.edit(als, change)
        self.assertEqual(self.read(als).text().strip(), first.strip())
        self.assertNotIn("losses", self.sync(als, "\n".join(first.strip().split("\n")[::-1]) + "\n"))
        self.assertEqual([p.el.get("Mine") for p in sync.pieces_in(sb.LiveSet(als, self.template)) if p.name == "Ant - crowd"], ["1"])

    # ---- a small template for songs

    def small(self):
        path = self.dir / "template(song).als"
        text = TEMPLATE.replace(CLIP, "").replace("<Transport>", "<Scenes>" + SCENE.format(0, "") + SCENE.format(1, "") + "</Scenes><Transport>")
        path.write_bytes(gzip.compress(text.replace("<MainSequencer>", "<MainSequencer>" + slots("", "")).encode()))
        return path

    def test_a_template_for_songs(self):
        path = self.small()
        self.assertEqual(sb.song_template(self.template), path)
        write_wav(self.dir / "Loops/shaker 120.wav", 8)
        song = sb.read_song(self.dir / "Songs/Ant", {"loops": "neroli > loops @ Verse; p2 > drones @ Verse; Loops/shaker 120.wav > perc @ Verse"})
        als, _ = sb.build([song], "Ant", path, self.dir / "Cues", self.dir / "Out")
        self.assertEqual(sb.template_of(als, self.template).name.split(" [")[0], "template(song)")
        live = sb.LiveSet(als, sb.template_of(als, self.template))
        groups = {g.get("Id"): live.name(g) for g in live.tracks.findall("GroupTrack")}
        self.assertEqual([(live.name(t), groups[live.parent(t)]) for t in live.tracks if live.parent(t) in groups],
                         [("neroli", "loops"), ("p2", "drones"), ("shaker", "perc")])
        self.assertEqual({len(x) for t in live.tracks for x in [*t.iter("ClipSlotList"), *t.iter("Slots")]}, {2})
        ids = [e.get("Id") for e in live.root.iter() if sb.is_pointee(e)]
        self.assertEqual(len(ids), len(set(ids)))
        done, _ = scenes.build(als, sb.template_of(als, self.template), True)
        self.assertTrue(done.is_file())
        self.assertEqual(sb.template_of(self.make("Ant | after: stop\n"), self.template).name.split(" [")[0], "template")

    def test_many_syncs(self):
        rng = random.Random(7)
        write_wav(self.dir / "Loops/shaker 120.wav", 8)
        every = ("neroli > loops", "Altar > drones", "sus > drones", "p2 > drones", "p2 > loops", "RIMS > perc", "Loops/shaker 120.wav > perc")
        parts = {"Ant": ["Intro", "Verse", "Chorus", "Outro"], "Bee": ["Verse", "Verse #2", "Chorus", "End"], "Cat": ["Verse", "Bridge", "Chorus"]}

        def line(name):
            picked = [f"{x} @ {', '.join(rng.sample(parts[name], rng.randint(1, 3)))}{rng.choice(['', '', ' (session only)', ' (complex)'])}"
                      for x in rng.sample(every, rng.randint(0, 4))]
            more = rng.choice(["", "", " | play in: G", " | bpm: 100", " | count-in: 2"]) if name != "Cat" else ""
            return name + (f" | loops: {'; '.join(picked)}" if picked else "") + more + f" | after: {rng.choice(['stop', 'continue', 'crossover'])}"

        def text():
            return "\n".join(line(n) for n in rng.sample(list(parts), rng.randint(1, 3))) + "\n"
        als = self.make(text())
        for _ in range(25):
            now = text()
            self.assertNotIn("losses", self.sync(als, now), now)
            fresh = self.make(now)
            self.assertEqual(self.both(als), self.both(fresh), now)
