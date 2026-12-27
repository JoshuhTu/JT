import gzip
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import wave
from pathlib import Path
from unittest import mock

import session_app as app
import session_builder as sb
import session_loops as sounds
from test_session_builder import TEMPLATE
from test_session_loops import with_loops


def tone(path, seconds=1, level=8000):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, 8000, 0, "NONE", ""))
        w.writeframes((level).to_bytes(2, "little", signed=True) * int(8000 * seconds))


class SaveSong(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.song = self.dir / "Song"
        tone(self.song / "Bass.wav")

    def save(self, text, settings, order=None):
        (self.song / "song.txt").write_text(text)
        app.save_song(self.song, settings, order)
        return (self.song / "song.txt").read_text()

    def test_changes_only_what_it_was_asked_to(self):
        text = "# mine\nbpm: 70\nkey: E  # low\nplay in:\nafter: stop\n\nSections:\n# note\nVerse 4\n\nTempo changes:\nbar 2 @60\n"
        got = self.save(text, {"play in": "D", "click": "none"}, ["Verse", "Verse fade in 1 bar"])
        self.assertEqual(got, "# mine\nbpm: 70\nkey: E  # low\nplay in: D\nafter: stop\nclick: none\n\nSections:\n# note\n"
                              "Verse 4\n\nTempo changes:\nbar 2 @60\n\nArrangement:\nVerse\nVerse fade in 1 bar\n")
        song = sb.read_song(self.song)
        self.assertEqual((song.transpose, song.click, len(song.order)), (-2, "none", 2))
        # and back again
        self.assertEqual(app.save_song(self.song, {"play in": ""}, []), self.song / "song.txt")
        self.assertNotIn("Arrangement", (self.song / "song.txt").read_text())
        self.assertIn("play in:\n", (self.song / "song.txt").read_text())

    def test_when_its_timecode_starts(self):
        text = "bpm: 70\nSections:\nVerse 4\n"
        self.assertIn("timecode: 05:00:00:00\n", self.save(text, {"timecode": "5"}))
        self.assertIn("timecode: none\n", self.save(text, {"timecode": "None"}))
        with self.assertRaisesRegex(sb.BuildError, "05:00:00:00"):
            self.save(text, {"timecode": "later"})
        self.assertEqual((self.song / "song.txt").read_text(), text)      # and nothing was written

    def test_your_own_audio_is_saved(self):
        text = "bpm: 70\nSections:\nVerse 4\n"
        got = self.save(text, {"loops": "Audio/riser.wav > SYNTH @ Verse bars 3-6 (once)"})
        use = sb.read_song(self.song).loops[0]
        self.assertEqual((use.what, use.group, use.once, use.cuts), ("Audio/riser.wav", "SYNTH", True, {0: [(3, 1, 6, 0)]}))
        self.assertEqual(self.save(got, {"loops": ""}), text)

    def test_your_cues_and_tracks(self):
        text = "bpm: 70\nSections:\nVerse 4\n"
        got = self.save(text, {"my cues": "Drums in @ Verse bar 2 beat 3", "new tracks": "Pad > KEYS; Lead (MIDI)"})
        song = sb.read_song(self.song)
        self.assertEqual((song.placed, song.more), ([(0, 6, "Drums in")], [("Pad", "KEYS", False), ("Lead", "", True)]))
        self.assertEqual(self.save(got, {"my cues": "", "new tracks": ""}), text)

    def test_arrangement_in_the_middle_is_replaced(self):
        got = self.save("bpm: 70\ntranspose: 1\nArrangement:\nVerse\nVerse\nSections:\nVerse 4\n", {"transpose": ""}, ["Verse"])
        self.assertEqual(got, "bpm: 70\nSections:\nVerse 4\n\nArrangement:\nVerse\n")

    def test_refuses_smuggled_lines(self):
        for settings, order in (({"after": "stop\ncues: none"}, None), ({"bpm": "9"}, None), ({}, ["Verse\nChorus"])):
            with self.assertRaises(app.Refused):
                self.save("bpm: 70\nSections:\nVerse 4\n", settings, order)

    def test_draft_leaves_the_folder_alone(self):
        text, guessed = app.draft(self.song)
        self.assertTrue(guessed)
        self.assertIn("title: Song", text)
        self.assertEqual([p.name for p in self.song.iterdir()], ["Bass.wav"])


class Server(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.dir)
        patch = mock.patch.object(app, "HOME", self.dir / "home")
        patch.start()
        self.addCleanup(patch.stop)
        tone(self.dir / "Songs/One/Bass.wav", 2)
        (self.dir / "secret.txt").write_text("no")
        self.server, self.desk, self.token = app.make_server(self.dir)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def ask(self, what, body=None, **headers):
        head = {"X-App": self.token, **{k.replace("_", "-"): v for k, v in headers.items()}}
        r = urllib.request.Request(self.url + what, None if body is None else json.dumps(body).encode(),
                                   {k: v for k, v in head.items() if v})
        try:
            with app.DIRECT.open(r, timeout=60) as got:
                return got.status, got.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_only_its_own_window_gets_in(self):
        self.assertEqual(self.ask("/api/library")[0], 200)
        self.assertEqual(self.ask("/api/library", X_App="")[0], 403)
        self.assertEqual(self.ask("/api/library", Host="evil.example")[0], 403)
        self.assertEqual(self.ask("/", Host="evil.example")[0], 403)
        self.assertEqual(self.ask("/api/forget", {}, Origin="http://evil.example")[0], 403)
        self.assertEqual(self.ask("/api/lock", {})[0], 404)

    def test_hears_several_cues_on_their_beats(self):
        tone(self.dir / "Cues/Chorus.wav", .1)
        tone(self.dir / "Cues/3.wav", 1, 4000)
        hear = lambda run, bpm=120: self.ask("/api/hear?" + urllib.parse.urlencode({"run": run if isinstance(run, str) else json.dumps(run), "bpm": bpm}))
        code, body = hear([[0, "Chorus"], [1, "3"], [2, "Chorus"]])
        self.assertEqual(code, 200)
        (self.dir / "heard.wav").write_bytes(body)
        got = sb.read_sound(self.dir / "heard.wav")
        at = lambda second: round(got[int(second * sb.RATE)], -2)
        self.assertEqual([at(t) for t in (.05, .3, .55, .95, 1.05)], [8000, 0, 4000, 4000, 8000])
        self.assertAlmostEqual(len(got) / sb.RATE, 1.1, places=2)
        self.assertEqual({hear([[0, "3"]], bpm)[0] for bpm in ("nan", "0", "99999999")}, {200})
        for odd in ("{", "[]", "3", "[[0]]", '[[0, ""]]', '{"a": 1}', [[0, "3"], [1e9, "3"]], [["nan", "3"]], [[-1, "3"]], [[0, "3"]] * 99):
            self.assertEqual(hear(odd)[0], 404, odd)
        self.assertEqual(hear([[0, "3"]], "x")[0], 404)
        self.assertEqual(self.ask("/api/hear?cue=+")[0], 404)

    def test_practice_mixes(self):
        folder, piece = str(self.dir / "Songs/One"), bytes(4 * 4800)
        def step(do, **more):
            code, got = self.ask("/api/mixes", {"do": do, **more})
            return code, json.loads(got)
        def pour(n, k, data, token=None):
            r = urllib.request.Request(f"{self.url}/api/pour?n={n}&k={k}", data, {"X-App": token or self.token})
            try:
                with app.DIRECT.open(r, timeout=30) as got:
                    return got.status
            except urllib.error.HTTPError as e:
                return e.code
        for begin, inside in (({"folder": folder}, f"{folder}/Edits/Practice Mixes"), ({"set": "Sun/day"}, f"{self.dir}/Setlist Builds/Practice Mixes/Sun day")):
            n = step("begin", **begin)[1]["n"]
            self.assertEqual(step("open", n=n, rate=48000, files=["Drums/1 A", "Keys/1 A"]), (200, {"files": 2}))
            self.assertEqual([pour(n, 0, piece), pour(n, 1, piece), pour(n, 1, piece), pour(n, 5, piece), pour(n - 1, 0, piece), pour(n, 0, piece, "no")], [200, 200, 200, 400, 400, 403])
            self.assertEqual(step("close", n=n)[0], 200)
            code, got = step("finish", n=n)
            self.assertEqual((code, got["files"], got["folder"]), (200, 2, inside))
            self.assertTrue(got["path"].startswith(inside + "/Drums/1 A.") and Path(got["path"]) in self.desk.built)
        self.assertEqual(step("begin", folder="/etc")[0], 400)
        self.assertEqual(step("stop", n=99)[0], 200)
        there = str(self.desk.listing(self.dir / "Songs", True))
        self.assertIn("Bass.wav", there)
        self.assertNotIn("Practice", there)                      # they aren't new stems

    def test_keeps_audio_you_drop_on_it(self):
        def drop(name, data, **headers):
            head = {"X-App": self.token, **headers}
            r = urllib.request.Request(self.url + "/api/keep?" + urllib.parse.urlencode({"name": name}), data, head)
            try:
                with app.DIRECT.open(r, timeout=20) as got:
                    return got.status, json.loads(got.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
        tone(self.dir / "came/a.wav", 200)           # more than the window sends in any other way
        tone(self.dir / "came/b.wav", 1)
        a, b = ((self.dir / f"came/{x}.wav").read_bytes() for x in "ab")
        self.assertGreater(len(a), 1000000)
        code, got = drop("../../My; riser @ 2.WAV", a)
        self.assertEqual((code, got["what"], got["seconds"]), (200, "Audio/My%3B riser %40 2.wav", 200))
        path = Path(got["path"])
        self.assertEqual((path.parent, path.read_bytes()), (self.dir / "Audio", a))
        self.assertEqual(sounds.place(urllib.parse.unquote(got["what"]), self.dir), path)
        self.assertEqual(drop("../../My; riser @ 2.WAV", a)[1]["path"], str(path))       # the same file again
        self.assertEqual(Path(drop("../../My; riser @ 2.WAV", b)[1]["path"]).stem, path.stem + " 2")
        self.assertEqual([x["seconds"] for x in json.loads(self.ask("/api/library")[1])["audio"]], [1, 200])
        self.assertEqual(self.ask(f"/api/file?path={urllib.parse.quote(str(path))}", Range="bytes=0-3"), (206, b"RIFF"))
        for name, data in (("notes.txt", b"hello"), ("empty.wav", b""), ("odd.wav", b"not audio at all"), (".wav", a), ("", a), ("odd.mp3", b"nope")):
            code, got = drop(name, data)
            self.assertEqual(code, 400, name)
            self.assertIn("error", got)
            self.assertNotIn(tempfile.gettempdir(), got["error"])
        self.assertEqual(drop("x.wav", b, **{"X-App": "no"})[0], 403)
        self.assertEqual(sorted(p.name for p in (self.dir / "Audio").iterdir()), sorted([path.name, path.stem + " 2.wav"]))
        until = time.time() + 5                      # it counts itself out just after it answers
        while self.desk.busy and time.time() < until:
            time.sleep(0.01)
        self.assertEqual(self.desk.busy, 0)
        if shutil.which("ffmpeg"):
            subprocess.run(["ffmpeg", "-v", "error", "-i", str(self.dir / "came/b.wav"), str(self.dir / "came/b.mp3")], check=True)
            code, got = drop("b.mp3", (self.dir / "came/b.mp3").read_bytes())
            self.assertEqual((code, got["what"]), (200, "Audio/b.wav"))
            self.assertAlmostEqual(got["seconds"], 1, delta=.1)

    def test_a_file_that_stops_halfway(self):
        tone(self.dir / "b.wav", 1)
        data = (self.dir / "b.wav").read_bytes()
        with socket.create_connection(self.server.server_address) as s:
            s.sendall((f"POST /api/keep?name=b.wav HTTP/1.1\r\nHost: {self.url[7:]}\r\nX-App: {self.token}\r\n"
                       f"Content-Length: {len(data)}\r\n\r\n").encode() + data[:500])
            s.shutdown(socket.SHUT_WR)
            self.assertIn(b"didn't come in whole", s.makefile("rb").read())
        self.assertEqual((self.desk.busy, (self.dir / "Audio").exists()), (0, False))

    def test_reads_only_song_files(self):
        song = self.dir / "Songs/One/Bass.wav"
        code, body = self.ask(f"/api/file?path={song}", Range="bytes=0-3")
        self.assertEqual((code, body), (206, b"RIFF"))
        for bad in (self.dir / "secret.txt", f"{self.dir}/Songs/../secret.txt", "/etc/passwd", f"{self.dir}/Songs/One"):
            self.assertEqual(self.ask(f"/api/file?path={bad}")[0], 404, bad)
        self.assertEqual(self.ask("/api/open", {"path": "/etc/hosts", "how": "live"})[0], 400)

    def test_peaks(self):
        info = {"start": 44, "frame": 2, "bits": 16, "frames": 16000, "little": True}
        code, body = self.ask("/api/peaks", {"path": str(self.dir / "Songs/One/Bass.wav"), "info": info})
        self.assertEqual(code, 200)
        self.assertEqual(set(json.loads(body)["peaks"]), {0.244})

    def test_a_song_without_audio(self):
        new = {"title": "Way: Maker", "bpm": "68", "key": "E", "time": "6/8", "count": "2", "rows": [["Intro", 4, ""], ["Verse 1", 8, ""]]}
        code, got = self.ask("/api/save_map", new)
        folder = Path(json.loads(got)["folder"])
        self.assertEqual((code, folder), (200, self.dir / "Songs/Way Maker"))
        song = app.sb.read_song(folder)
        self.assertEqual((song.title, song.bpm, song.key, song.count_in, [(s.name, s.bars, s.sig) for s in song.sections]),
                         ("Way: Maker", 68, "E", 2, [("Intro", 4, (6, 8)), ("Verse 1", 8, (6, 8))]))
        self.assertEqual(self.ask("/api/save_map", {**new, "title": "way maker"})[0], 400)      # never over another song
        files = json.loads(self.ask("/api/library")[1])["roots"][0]["files"]
        self.assertIn(["E", "68"], [f[2] for f in files if len(f) > 2])
        for bad in ({"rows": []}, {"rows": [["A\nbpm", 4, ""]]}, {"rows": [["Intro", 0, ""]]}, {"bpm": "fast"}, {"title": ""}, {"key": "H"}):
            self.assertEqual(self.ask("/api/save_map", {**new, "title": "Other", **bad})[0], 400, bad)
        self.assertFalse((self.dir / "Songs/Other").exists())

    def test_editing_a_map_keeps_the_rest(self):
        path = self.dir / "Songs/One/song.txt"
        path.write_text("title: One\nbpm: 70\nkey: D\nplay in: E\nafter: continue\n\nSections:\nIntro 4\nVerse 8 6/8 @72\n\nArrangement:\nVerse\nIntro\n")
        folder = str(path.parent)
        now = json.loads(self.ask("/api/map", {"folder": folder})[1])
        self.assertEqual(now["rows"], [["Intro", 4, ""], ["Verse", 8, "6/8 @72"]])
        now["rows"][0][1] = 2
        self.assertEqual(json.loads(self.ask("/api/save_map", {**now, "folder": folder})[1])["gone"], [])
        song = app.sb.read_song(path.parent)
        self.assertEqual((song.sections[0].bars, song.sections[1].sig, song.after, song.transpose, len(song.order)), (2, (6, 8), "continue", 2, 2))
        now["rows"][1][0] = "Bridge"                 # the arrangement asks for a verse
        self.assertEqual(json.loads(self.ask("/api/save_map", {**now, "folder": folder})[1])["gone"], ["arrangement"])
        was = path.read_text()
        self.assertEqual(self.ask("/api/save_map", {**now, "folder": folder, "bpm": "x"})[0], 400)
        self.assertEqual(path.read_text(), was)

    def test_editing_a_map_keeps_your_cues(self):
        path = self.dir / "Songs/One/song.txt"
        path.write_text("title: One\nbpm: 70\nmy cues: Go @ Verse bar 3; Up @ Verse #2 beat 2; Big @ Chorus bar 8; Gone @ Tag\nnew tracks: Pad; Lead (MIDI) > KEYS @ Verse; Harp @ Tag\n\n"
                        "Sections:\nVerse 8\nChorus 8\nVerse 8\nTag 4\n\nArrangement:\nVerse\nTag\n")
        folder = str(path.parent)
        now = json.loads(self.ask("/api/map", {"folder": folder})[1])
        change = {**now, "folder": folder, "rows": [["Verse 2", 8, "", 2], ["Verse 1", 8, "", 0], ["Verse 1", 8, "", None], ["Chorus", 6, "", 1]]}
        got = json.loads(self.ask("/api/save_map", change)[1])
        self.assertEqual((got["gone"], got["cues"]), (["arrangement"], ["Gone", "Big"]))
        song = app.sb.read_song(path.parent)
        self.assertEqual((song.placed, song.misplaced, song.more), ([(0, 1, "Up"), (1, 8, "Go")], [], [("Pad", "", False), ("Lead", "KEYS", True, "Verse 1"), ("Harp", "", False)]))
        # without word of which is which, sections are told apart by name
        now = json.loads(self.ask("/api/map", {"folder": folder})[1])
        got = json.loads(self.ask("/api/save_map", {**now, "folder": folder, "rows": [["Verse 1", 8, ""], ["Verse 2", 8, ""]]})[1])
        self.assertEqual(got["cues"], [])
        self.assertIn("my cues: Go @ Verse 1 bar 3; Up @ Verse 2 beat 2\n", path.read_text().replace("Up @ Verse 2 beat 2; Go @ Verse 1 bar 3", "Go @ Verse 1 bar 3; Up @ Verse 2 beat 2"))

    def test_editing_a_map_keeps_your_empty_sections(self):
        path = self.dir / "Songs/One/song.txt"
        order = "Arrangement:\nVerse play 12 bars\nBreak empty 4 bars fade in 1 bar # mine\nVerse\n"
        path.write_text("title: One\nbpm: 70\nmy cues: Go @ Break bar 3; Up @ Verse bar 11\nloops: RIMS > perc @ Break, Verse bar 12\n\nSections:\nVerse 8\nTag 2\n\n" + order)
        folder = str(path.parent)
        now = json.loads(self.ask("/api/map", {"folder": folder})[1])
        got = json.loads(self.ask("/api/save_map", {**now, "folder": folder, "rows": [["Tag", 2, "", 1], ["Verse", 4, "", 0]]})[1])
        self.assertEqual((got["gone"], got["cues"], got["loops"]), ([], [], []))
        text = path.read_text()
        self.assertIn("my cues: Go @ Break bar 3; Up @ Verse bar 11\nloops: RIMS > perc @ Verse bar 12, Break\n", text)
        self.assertIn(order, text)
        # without the arrangement there's no Break either
        got = json.loads(self.ask("/api/save_map", {**now, "folder": folder, "rows": [["Tag", 2, "", 0], ["End", 4, "", 1]]})[1])
        self.assertEqual((got["gone"], got["cues"]), (["arrangement"], ["Go", "Up"]))

    def test_editing_a_map_keeps_sections_from_other_songs(self):
        other = self.dir / "Songs/Two"
        tone(other / "Bass.wav", 8)
        (other / "song.txt").write_text("title: Two\nbpm: 60\nSections:\nVerse 2\nChorus 4\nChorus 2\n")
        path = self.dir / "Songs/One/song.txt"
        order = "Arrangement:\nVerse with Bass -6 dB\nChorus #2 from Two with Bass +2 dB without Bass bar 2\nVerse\n"
        path.write_text("title: One\nbpm: 70\nmy cues: Go @ Chorus #2 from Two bar 2; Up @ Verse bar 8\nnew tracks: Lead (MIDI) @ Chorus #2 from Two\n"
                        "loops: RIMS > perc @ Verse, Chorus #2 from Two bar 1\n\nSections:\nVerse 8\nTag 2\n\n" + order)
        folder = str(path.parent)
        now = json.loads(self.ask("/api/map", {"folder": folder})[1])
        got = json.loads(self.ask("/api/save_map", {**now, "folder": folder, "rows": [["Tag", 2, "", 1], ["Verse", 9, "", 0]]})[1])
        self.assertEqual((got["gone"], got["cues"], got["loops"]), ([], [], []))
        text = path.read_text()
        for line in ("my cues: Go @ Chorus #2 from Two bar 2; Up @ Verse bar 8\n", "new tracks: Lead (MIDI) @ Chorus #2 from Two\n",
                     "loops: RIMS > perc @ Verse, Chorus #2 from Two bar 1\n", order):
            self.assertIn(line, text)
        song = app.sb.read_song(path.parent, songs=self.dir / "Songs")
        self.assertEqual((song.misplaced, song.lost_loops, [s.called for s in song.known]), ([], [], ["Tag", "Verse", "Chorus #2 from Two"]))
        # Its lines are as you'd write them
        self.assertEqual(self.ask("/api/save", {"folder": folder, "order": ["Verse", "Chorus from Two play 6 bars"]})[0], 200)
        self.assertEqual([t.bars for t in app.sb.read_song(path.parent).order], [0, 6])

    def test_sections_you_save(self):
        ask = lambda **x: (lambda code, got: (code, json.loads(got)))(*self.ask("/api/section", x))
        text = "section: Chorus from One play 4 bars\n"
        self.assertEqual(ask(name="Big chorus", text=text), (200, {"sections": [{"name": "Big chorus", "text": text}]}))
        self.assertEqual(json.loads(self.ask("/api/library")[1])["sections"], [{"name": "Big chorus", "text": text}])
        self.assertIn("already have", ask(name="Big chorus", text="other")[1]["error"])
        self.assertEqual(ask(name="Huge chorus", was="Big chorus", text=text)[1], {"sections": [{"name": "Huge chorus", "text": text}]})
        for name in ("../secret", "", ".x", "a/b", "a\nb"):
            self.assertEqual(ask(name=name, text=text)[0], 400, name)
            self.assertIn(ask(name=name, drop=True)[0], (400,), name)
        self.assertEqual(ask(name="Huge chorus", drop=True)[1], {"sections": []})
        self.assertEqual((self.dir / "Sections/Removed/Huge chorus.txt").read_text(), text)
        self.assertEqual((self.dir / "secret.txt").read_text(), "no")

    def test_the_template_view(self):
        path = self.dir / "template.als"
        path.write_bytes(gzip.compress(TEMPLATE.encode()))
        desk = app.Desk(self.dir)
        first = desk.template({})
        self.assertIn("Drums", [r["name"] for r in first["rows"]])
        self.assertEqual(desk.template({"saved": first["saved"]}), {"same": True})
        (self.dir / "Songs/One/song.txt").write_text("bpm: 120\nSections:\nVerse 1\n")
        old = Path(json.loads(self.ask("/api/build", {"folder": str(self.dir / "Songs/One")})[1])["path"])
        self.assertEqual(app.sb.template_of(old, path).read_bytes(), path.read_bytes())

        was, renamed = path.read_bytes(), gzip.compress(TEMPLATE.replace('Value="Drums"', 'Value="Kit"').encode())
        path.write_bytes(renamed[:200])              # Ableton is still writing it
        self.assertIn("Drums", [r["name"] for r in desk.template({"saved": first["saved"]})["rows"]])
        os.utime(path, (1, 1))                       # and this one stays broken
        self.assertIn("error", desk.template({"saved": first["saved"]}))
        path.write_bytes(renamed)
        os.utime(path, (2, 2))
        now = desk.template({"saved": first["saved"]})
        self.assertIn("Renamed Drums to Kit", now["news"]["text"])
        self.assertEqual(app.sb.template_of(old, path).read_bytes(), was)        # the set you had keeps the version it was made with
        new = Path(json.loads(self.ask("/api/build", {"folder": str(self.dir / "Songs/One"), "over": "beside"})[1])["path"])
        self.assertEqual((new.parent, new.name, app.sb.template_of(new, path).read_bytes()), (old.parent, "One 2.als", renamed))
        self.assertEqual(app.sb.template_of(old, path).read_bytes(), was)        # also with a newer one beside it
        self.assertIn(b'Value="Kit"', gzip.decompress(new.read_bytes()))
        self.assertEqual(len(list((self.dir / "Templates").glob("*.als"))), 2)

    def test_loops_to_pick_from(self):
        tone(self.dir / "Loops/Drones/warm C 72bpm.wav", 4)
        drone = self.dir / "drone.wav"
        tone(drone, 32)
        (self.dir / "template.als").write_bytes(gzip.compress(with_loops(TEMPLATE).replace("/drone.wav", str(drone)).encode()))
        home = self.dir / "me"
        tone(home / "Splice/sounds/packs/Haze/HZ_120_shaker_dust.wav", 4)
        tone(home / "Splice/sounds/packs/Haze/kick_01.wav", 0.2)              # one hit isn't a loop
        ask = lambda **x: json.loads(self.ask("/api/loops", x)[1])
        with mock.patch.object(Path, "home", return_value=home):
            got = ask()
            self.assertEqual([(q["name"], q["lane"], q["midi"], q["missing"]) for q in got["own"]],
                             [("Altar", "drones", False, True), ("sus", "drones", True, False), ("p2", "drones", False, False),
                              ("neroli", "loops", False, True), ("p2", "loops", False, True), ("RIMS", "perc", False, True)])
            self.assertEqual(sorted((Path(q["path"]).name, q["lane"], q["bpm"], q["key"], got["folders"][q["from"]]["name"]) for q in got["files"]),
                             [("HZ_120_shaker_dust.wav", "perc", 120, "", "Splice"), ("warm C 72bpm.wav", "drones", 72, "C", "Loops folder")])
            self.assertEqual(ask(stamp=got["stamp"]), {"stamp": got["stamp"], "same": True})
            # the window can read those, and nothing else
            token = f"?token={self.token}&path="
            for path, status in ((drone, 200), (home / "Splice/sounds/packs/Haze/HZ_120_shaker_dust.wav", 200), (self.dir / "secret.txt", 404)):
                self.assertEqual(self.ask("/api/file" + token + urllib.parse.quote(str(path)))[0], status, path)
            # what you like, and folders of your own, are remembered
            more = self.dir / "My samples"
            tone(more / "tamb 90.wav", 3)
            self.assertEqual(ask(like="p2 > drones", on=True)["liked"], ["p2 > drones"])
            with mock.patch.object(app, "pick_folder", return_value=str(more) + "/"):
                self.assertEqual(ask(add=True)["folders"][-1], {"name": "My samples", "path": str(more), "count": 1, "there": True, "mine": True})
            again = app.Desk(self.dir).loops({})
            self.assertEqual((again["liked"], len(again["folders"]), len(again["files"])), (["p2 > drones"], 3, 3))
            got = ask(like="p2 > drones", on=False, drop=str(more))
            self.assertEqual((got["liked"], len(got["files"])), ([], 2))

    def test_loops_in_a_song(self):
        (self.dir / "template.als").write_bytes(gzip.compress(with_loops(TEMPLATE).encode()))
        path = self.dir / "Songs/One/song.txt"
        path.write_text("title: One\nbpm: 120\nkey: E\nSections:\nVerse 2\nChorus 2\nVerse 2\n")
        folder = str(path.parent)
        text = "p2 > drones @ Verse, Verse #2; RIMS > perc @ Chorus (beats, session only)"
        self.assertEqual(self.ask("/api/save", {"folder": folder, "settings": {"loops": text}})[0], 200)
        self.assertIn(f"loops: {text}\n", path.read_text())
        als = Path(json.loads(self.ask("/api/build", {"folder": folder})[1])["path"])
        clips = [gzip.decompress(p.read_bytes()).count(b'Value="/drone.wav"') for p in (self.dir / "template.als", als)]
        self.assertGreater(clips[1], clips[0])
        # editing the map takes them along, and says which ones have no place left
        now = json.loads(self.ask("/api/map", {"folder": folder})[1])
        got = json.loads(self.ask("/api/save_map", {**now, "folder": folder, "rows": [["Verse 1", 2, "", 0], ["Verse 2", 2, "", 2]]})[1])
        self.assertEqual((got.get("gone"), got.get("cues"), got.get("loops")), ([], [], ["RIMS @ Chorus"]), got)
        self.assertIn("loops: p2 > drones @ all\n", path.read_text())
        # a section that gets shorter can lose the only bars a loop had
        text = "p2 > drones @ Verse 1 bars 2-6, Verse 2; RIMS > perc @ Verse 1 bars 5-6"
        rows = lambda bars: {**json.loads(self.ask("/api/map", {"folder": folder})[1]), "folder": folder, "rows": [["Verse 1", bars, "", 0], ["Verse 2", 2, "", 1]]}
        self.ask("/api/save_map", rows(8))
        self.assertEqual(self.ask("/api/save", {"folder": folder, "settings": {"loops": text}})[0], 200)
        got = json.loads(self.ask("/api/save_map", rows(6))[1])
        self.assertEqual(got.get("loops"), [], got)
        self.assertIn(f"loops: {text}\n", path.read_text())
        got = json.loads(self.ask("/api/save_map", rows(4))[1])
        self.assertEqual(got.get("loops"), ["RIMS @ Verse 1 bars 5-6"], got)
        self.assertIn("loops: p2 > drones @ Verse 1 bars 2-", path.read_text())
        self.assertNotIn("RIMS", path.read_text())
        self.assertEqual(json.loads(self.ask("/api/map", {"folder": folder})[1])["rows"][0][1], 4)

    def test_a_template_for_single_songs(self):
        main = self.dir / "template.als"
        main.write_bytes(gzip.compress(TEMPLATE.encode()))
        self.assertEqual(json.loads(self.ask("/api/library")[1])["song template"], "template.als")
        single = self.dir / "template(song).als"
        single.write_bytes(gzip.compress(TEMPLATE.replace('Value="Drums"', 'Value="Kit"').encode()))
        self.assertEqual(json.loads(self.ask("/api/library")[1])["song template"], single.name)
        with mock.patch.object(app, "show") as show:
            self.ask("/api/open", {"template": "song"})
            self.ask("/api/open", {"template": True, "how": "finder"})
        self.assertEqual([x.args for x in show.call_args_list], [(single, "live"), (main, "finder")])
        (self.dir / "Songs/One/song.txt").write_text("bpm: 120\nSections:\nVerse 1\n")
        song = json.loads(self.ask("/api/build", {"folder": str(self.dir / "Songs/One")})[1])["path"]
        self.assertIn(b'Value="Kit"', gzip.decompress(Path(song).read_bytes()))

    def test_opening_a_folder_with_a_song_txt(self):
        with tempfile.TemporaryDirectory() as other:
            (Path(other) / "A").mkdir(exist_ok=True)
            (Path(other) / "A" / "Bass.wav").write_bytes(next((self.dir / "Songs").rglob("*.wav")).read_bytes())
            (Path(other) / "A" / "song.txt").write_text("title: A\nbpm: 70\nSections:\nVerse 4\n")
            with mock.patch.object(app, "pick_folder", return_value=other):
                code, got = self.ask("/api/choose", {"master": True})
            self.assertEqual((code, json.loads(got)["found"]), (200, True))

    def test_stems_that_are_only_in_dropbox(self):
        stem = next((self.dir / "Songs").rglob("*.wav"))
        gone, let = {stem}, threading.Event()

        def bring(path, *rest, **more):
            if Path(path) in gone:
                let.wait(5)
                gone.discard(Path(path))
            return open(path, *rest, **more)
        with mock.patch.object(app, "away", lambda p, now=None: Path(p) in gone), mock.patch.object(app, "open", bring, create=True):
            files = json.loads(self.ask("/api/library")[1])["roots"][0]["files"]
            self.assertEqual([f[0] for f in files if f[4]], [stem.relative_to(self.dir / "Songs").as_posix()])
            self.assertEqual(self.ask("/api/peaks", {"path": str(stem), "info": {}})[0], 400)       # not downloaded for a drawing
            ask = {"paths": [str(stem)], "start": True}
            self.assertEqual(json.loads(self.ask("/api/fetch", ask)[1]), {"left": [str(stem)], "missed": []})
            let.set()
            for _ in range(100):
                got = json.loads(self.ask("/api/fetch", {**ask, "start": False})[1])
                if not got["left"]:
                    break
                time.sleep(0.02)
            self.assertEqual(got, {"left": [], "missed": []})
        self.assertEqual(self.ask("/api/fetch", {"paths": ["/etc/hosts"]})[0], 400)

    def test_setlists_are_not_overwritten_by_accident(self):
        save = lambda **x: self.ask("/api/save_set", {"name": "Sunday", "text": "One\n", **x})[0]
        self.assertEqual(save(), 200)
        self.assertEqual(save(), 400)
        self.assertEqual(save(was="Sunday"), 200)
        self.assertEqual(save(name="../up"), 400)

    def test_a_problem_reaches_the_window(self):
        (self.dir / "Songs/One/song.txt").write_text("bpm: 70\nSections:\nVerse 4\n")
        code, body = self.ask("/api/build", {"folder": str(self.dir / "Songs/One")})
        self.assertEqual(code, 400)
        self.assertIn("no template", json.loads(body)["error"])

    def test_builds_go_where_settings_say(self):
        (self.dir / "template.als").write_bytes(gzip.compress(TEMPLATE.encode()))
        folder = self.dir / "Songs/One"
        (folder / "song.txt").write_text("bpm: 120\ncues: none\nSections:\nVerse 1\n")
        build = lambda **x: json.loads(self.ask("/api/build", x)[1])
        for name in ("One", "One 2"):                 # the second build must not see the first one's audio
            made = build(folder=str(folder), over="beside")
            self.assertEqual((made["name"], made["where"]), (name, "One/Edits/One Project"))
            self.assertEqual(made["notes"], ["One: no matching track in your template, so I added: Bass."])
        self.assertEqual([n for n, _ in sb.find_stems(folder)], ["Bass"])
        self.assertEqual(len(self.desk.library(None)["roots"][0]["files"]), 2)
        self.assertEqual(build(name="Sun", text="One\n")["where"], "Setlist Builds/Sun Project")
        away = self.dir / "Away"
        away.mkdir()
        with mock.patch.object(app, "pick_folder", return_value=str(away)):
            self.ask("/api/settings", {"choose": "songs", "own": False})
            self.ask("/api/settings", {"choose": "sets"})
        self.assertEqual(app.Desk(self.dir).settings({})["sets"], {"path": str(away), "usual": False})
        self.assertTrue(build(folder=str(folder))["path"].startswith(str(away)))
        with mock.patch.object(app, "pick_folder", return_value=str(folder)):
            self.assertEqual(self.ask("/api/settings", {"choose": "sets"})[0], 400)
        away.rename(self.dir / "Gone")
        self.assertIn("isn't there", build(folder=str(folder))["error"])
        self.ask("/api/settings", {"usual": "songs"})
        self.assertEqual(build(folder=str(folder))["where"], "Builds/One Project")

    def test_a_new_build_stays_in_its_project(self):
        (self.dir / "template.als").write_bytes(gzip.compress(TEMPLATE.encode()))
        folder = self.dir / "Songs/One"
        (folder / "song.txt").write_text("bpm: 120\ncues: none\nSections:\nVerse 1\n")
        build = lambda **x: json.loads(self.ask("/api/build", x)[1])
        files = lambda project: {p.relative_to(project).as_posix(): p.read_bytes() for p in project.rglob("*") if p.is_file() and p.suffix != ".als" and p.suffix != ".json"}
        for what, home in (({"folder": str(folder)}, folder / "Edits"), ({"name": "Sun", "text": "One | after: stop\n", "was": "Sun"}, self.dir / "Setlist Builds")):
            first = Path(build(**what)["path"])
            project, was, audio = first.parent, first.read_bytes(), files(first.parent)
            self.assertTrue([x for x in audio if x.endswith(".wav")])
            asked = build(**what)["ask"]             # it asks first, and has done nothing yet
            self.assertEqual((asked["name"], asked["free"], asked["touched"], first.read_bytes()), (first.stem, f"{first.stem} 2", False, was))
            self.assertFalse((project / "Backup").exists())
            mine = gzip.compress(gzip.decompress(was).replace(b"Drums", b"Mine!"))
            first.write_bytes(mine)                  # you did something in Ableton
            self.assertTrue(build(**what)["ask"]["touched"])
            self.assertEqual(build(**what, over="rewrite")["path"], str(first))
            self.assertEqual([p.read_bytes() for p in (project / "Backup").iterdir()], [mine])
            self.assertEqual(gzip.decompress(first.read_bytes()), gzip.decompress(was))
            beside = Path(build(**what, over="beside")["path"])
            self.assertEqual((beside.parent, beside.stem), (project, f"{first.stem} 2"))
            self.assertEqual(files(project), audio)  # they share the audio
            self.assertEqual([p.name for p in home.iterdir()], [project.name])
            self.assertEqual(build(**what)["ask"]["name"], beside.stem)          # the last one you built
        got = json.loads(self.ask("/api/state", {"name": "Sun", "text": "One | after: stop\n"})[1])
        self.assertEqual((got["status"], got["path"]), ("same", str(beside)))

    def test_a_build_that_fails_changes_nothing(self):
        (self.dir / "template.als").write_bytes(gzip.compress(TEMPLATE.encode()))
        folder = self.dir / "Songs/One"
        (folder / "song.txt").write_text("bpm: 120\ncues: none\nSections:\nVerse 1\n")
        first = Path(json.loads(self.ask("/api/build", {"folder": str(folder)})[1])["path"])
        look = lambda: {p: p.read_bytes() for p in first.parent.rglob("*") if p.is_file()}
        was = look()
        tone(folder / "Organ.wav", 4)
        with mock.patch.object(sb.LiveSet, "save", side_effect=OSError("no room")):
            self.assertNotEqual(self.ask("/api/build", {"folder": str(folder), "over": "rewrite"})[0], 200)
        self.assertEqual(look(), was)

    def test_a_project_from_before(self):
        """One from an older version, without a record: its audio is used again, and it asks too."""
        (self.dir / "template.als").write_bytes(gzip.compress(TEMPLATE.encode()))
        folder = self.dir / "Songs/One"
        (folder / "song.txt").write_text("bpm: 120\ncues: none\nSections:\nVerse 1\n")
        build = lambda **x: json.loads(self.ask("/api/build", {"folder": str(folder), **x})[1])
        first = Path(build()["path"])
        shutil.rmtree(first.parent / "Session Builder")
        sounds = sorted((first.parent / "Samples").rglob("*.wav"))
        self.assertEqual((build()["ask"]["name"], build()["ask"]["touched"]), ("One", False))
        self.assertEqual(build(over="rewrite")["path"], str(first))
        self.assertEqual(sorted((first.parent / "Samples").rglob("*.wav")), sounds)
        first.unlink()                               # you threw the set away, but not its folder
        self.assertEqual(build()["path"], str(first))
        first.rename(first.with_name("My own mix.als"))                          # what you named yourself is never replaced
        self.assertEqual(build()["path"], str(first))
        self.assertTrue(first.with_name("My own mix.als").exists())

    def test_a_song_and_a_setlist_with_one_name(self):
        (self.dir / "template.als").write_bytes(gzip.compress(TEMPLATE.encode()))
        folder, both = self.dir / "Songs/One", self.dir / "Both"
        (folder / "song.txt").write_text("bpm: 120\ncues: none\nSections:\nVerse 1\n")
        both.mkdir()
        with mock.patch.object(app, "pick_folder", return_value=str(both)):
            self.ask("/api/settings", {"choose": "songs", "own": False})
            self.ask("/api/settings", {"choose": "sets"})
        build = lambda **x: json.loads(self.ask("/api/build", x)[1])
        song = Path(build(folder=str(folder))["path"])
        a_set = Path(build(name="One", text="One\n")["path"])
        self.assertNotEqual(song.parent, a_set.parent)
        self.assertEqual(Path(build(folder=str(folder), over="rewrite")["path"]), song)
        self.assertEqual(Path(build(name="One", text="One\n", was="One", over="rewrite")["path"]), a_set)
        self.assertEqual(json.loads(self.ask("/api/state", {"name": "One", "text": "One\n"})[1])["path"], str(a_set))

    def test_the_window_remembers_its_look(self):
        about = lambda: json.loads(re.search(r"SESSION_LOOKS = (\{.*?\})", self.ask("/")[1].decode())[1])
        self.assertEqual(about(), {"theme": "stage", "views": "arr", "tab": "views", "layout": "shared", "busses": ""})
        for change in ({"theme": "colour"}, {"views": "both"}, {"tab": "focus"}, {"layout": "songs", "busses": "audio"}):
            self.assertEqual(self.ask("/api/settings", change)[0], 200)
        self.assertEqual(about(), {"theme": "colour", "views": "both", "tab": "focus", "layout": "songs", "busses": "audio"})
        for change in ({"theme": "<script>"}, {"views": None}, {"theme": ["desk"]}, {"tab": True}, {"layout": "piles"}, {"busses": 3}):
            self.assertEqual(self.ask("/api/settings", change)[0], 400)
        self.assertEqual(app.Desk(self.dir).looks(), {"theme": "colour", "views": "both", "tab": "focus", "layout": "songs", "busses": "audio"})
        (app.HOME / "settings.json").write_text('{"theme": "gone", "views": [], "own": false}')
        desk = app.Desk(self.dir)
        self.assertEqual((desk.looks(), desk.places), ({"theme": "stage", "views": "arr", "tab": "views", "layout": "shared", "busses": ""}, {"own": False}))

    def test_timecode_is_a_setting(self):
        ask = lambda **x: json.loads(self.ask("/api/sounds", x)[1])
        got = ask()
        self.assertEqual((got["timecode"], got["output"]), ("", 0))
        got = ask(timecode="29.97", output=7)
        self.assertEqual((got["timecode"], got["output"], got["changed"], sb.sounds["turn"]), ("29.97", 7, False, 1))
        for wrong in ({"timecode": "26"}, {"output": 65}, {"output": True}, {"output": "2"}, {"timecode": None}):
            got = ask(**wrong)
            self.assertEqual((got["timecode"], got["output"], sb.sounds["turn"]), ("29.97", 7, 1), wrong)
        self.assertEqual(ask(timecode="")["timecode"], "")

    def test_a_click_for_one_song(self):
        tones = lambda **x: json.loads(self.ask("/api/tones", x)[1])
        self.assertEqual(tones(), tones(click="beep"))
        self.assertNotEqual(tones(), tones(click="stick"))
        self.assertEqual(tones(click="../secret"), tones())
        self.assertEqual(self.ask("/api/tones", {"click": "stick"}, X_App="")[0], 403)
        (self.dir / "Songs/One/song.txt").write_text("bpm: 90\nSections:\nA 2\n")
        app.save_song(self.dir / "Songs/One", {"click": "Sticks", "cues": "none"})
        song = sb.read_song(self.dir / "Songs/One")
        self.assertEqual((song.click, song.sound, song.cues), ("make", "Sticks", "none"))

    def test_a_setlist_stays_in_step_with_ableton(self):
        (self.dir / "template.als").write_bytes(gzip.compress(TEMPLATE.encode()))
        (self.dir / "Songs/One/song.txt").write_text("bpm: 120\ncues: none\nSections:\nVerse 1\n")
        def ask(what, **x):
            code, body = self.ask(f"/api/{what}", {"name": "Sun", **x})
            return json.loads(body)
        one, two = "One | after: stop\n", "One | after: continue\nOne | after: stop\n"
        self.assertEqual(ask("state", text=one), {})
        als = Path(ask("build", text=one)["path"])
        got = ask("state", text=one)
        self.assertEqual((got["status"], got["path"], [s["name"] for s in got["songs"]]), ("same", str(als), ["One"]))
        self.assertEqual(ask("state", text=two)["status"], "mine")
        self.assertIn("just now", ask("sync", text=two, seen="old")["error"])
        self.assertEqual(ask("sync", text=two, seen=got["seen"])["path"], str(als))
        self.assertEqual((self.dir / "Setlists/Sun.txt").read_text(), two)
        self.assertEqual(len(list((als.parent / "Backup").iterdir())), 1)
        got = ask("state", text=two)
        self.assertEqual(got["status"], "same")

        root = gzip.decompress(als.read_bytes()).decode()        # Live: the first song now ends with a stop
        als.write_bytes(gzip.compress(root.replace("SONG END", "STOP").encode()))
        got = ask("state", text=two)
        self.assertEqual(got["status"], "theirs")
        self.assertEqual(ask("state", text=one)["status"], "both")
        self.assertIn("Look at them first", ask("sync", text=one, seen=got["seen"])["error"])
        mine = "# theirs, in the window's words\nOne | count-in: 1 | after: stop\nOne | after: stop\n"
        self.assertEqual(ask("adopt", text=mine, seen=got["seen"]), {})
        got = ask("state", text=mine)
        self.assertEqual(got["status"], "same")

        self.assertIn("already have", ask("sync", text=mine, seen=got["seen"], new="Sun")["error"])
        new = Path(ask("sync", text=mine, seen=got["seen"], new="Late")["path"])
        self.assertEqual((new.name, new.parent), ("Late.als", als.parent))
        self.assertEqual([ask("state", name=n, text=mine)["path"] for n in ("Sun", "Late")], [str(als), str(new)])
        self.assertIn("no scenes", ask("session")["error"])

    def test_a_song_stays_in_step_with_ableton(self):
        (self.dir / "template.als").write_bytes(gzip.compress(TEMPLATE.encode()))
        folder = self.dir / "Songs/One"
        (folder / "song.txt").write_text("bpm: 120\ncues: none\nSections:\nVerse 1\n")
        ask = lambda what, **x: json.loads(self.ask(f"/api/{what}", {"folder": str(folder), **x})[1])
        self.assertEqual(ask("state"), {})
        als = Path(ask("build")["path"])
        got = ask("state")
        self.assertEqual((got["status"], got["path"], got["free"]), ("same", str(als), "One 2"))
        app.save_song(folder, {"loop": "none"})
        self.assertEqual(ask("state")["status"], "mine")
        self.assertIn("just now", ask("sync", seen="old")["error"])
        self.assertEqual(ask("sync", seen=got["seen"])["path"], str(als))
        root = gzip.decompress(als.read_bytes()).decode()        # Live: the song ends another way now
        als.write_bytes(gzip.compress(root.replace("STOP", "SONG END").encode()))
        got = ask("state")
        self.assertEqual((got["status"], got["changed"]), ("theirs", ["no stop at the end"]))
        self.assertIn("Look at them first", ask("sync", seen=got["seen"])["error"])
        self.assertIn("just now", ask("take_song", seen="old")["error"])
        self.assertEqual(ask("take_song", seen=got["seen"]), {})
        self.assertIn("after: continue", (folder / "song.txt").read_text())
        self.assertEqual(ask("state")["status"], "same")
        self.assertFalse((self.dir / "Setlists").exists())

    def test_newest_set_of_a_song(self):
        desk, song = app.Desk(self.dir), self.dir / "Songs/One"
        self.assertIsNone(desk.newest(song))
        code, got = self.ask("/api/session", {"folder": str(song)})
        self.assertIn("Build this song first", json.loads(got)["error"])
        for n, name in enumerate(("One", "One 2", "My edit", "My edit - Session", "One - Session 2", "My edit - Both")):
            path = song / "Edits/One Project" / f"{name}.als"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"")
            os.utime(path, (n + 1, n + 1))
        self.assertEqual(desk.newest(song).name, "My edit.als")

    def test_added_folders_are_remembered(self):
        tone(self.dir / "Else/Two/Pad.wav")
        with mock.patch.object(app, "pick_folder", return_value=str(self.dir / "Else")):
            self.assertTrue(json.loads(self.ask("/api/choose", {"master": True})[1])["found"])
        self.assertEqual(len(app.Desk(self.dir).library(None)["roots"]), 2)
        self.ask("/api/forget", {})
        self.assertEqual(len(app.Desk(self.dir).library(None)["roots"]), 1)


class Start(unittest.TestCase):
    def test_it_never_looks_up_the_computers_name(self):         # that can take a Mac seconds
        with tempfile.TemporaryDirectory() as d, mock.patch("socket.getfqdn", side_effect=AssertionError("looked up")):
            server = app.make_server(Path(d))[0]
            server.server_close()


class MenuBar(unittest.TestCase):
    """The server's side of the menu bar icon, with a small script in place of macOS's."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.dir)
        for name, value in (("HOME", self.dir), ("MAC", True), ("IDLE", 0)):
            patch = mock.patch.object(app, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def serve(self, script):
        real = app.subprocess.Popen
        fake = lambda args, **more: real([sys.executable, "-c", script], **more)
        with mock.patch.object(app.subprocess, "Popen", fake), mock.patch.object(app, "bring") as bring:
            thread = threading.Thread(target=app.serve, daemon=True)
            thread.start()
            thread.join(20)
        self.assertFalse(thread.is_alive())
        return [c[0] for c in bring.call_args_list]

    def test_it_opens_windows_and_quits(self):
        got = self.serve("import sys, time; sys.stdin.readline(); print('open', flush=True); "
                         "print('settings', flush=True); print('quit', flush=True); time.sleep(60)")
        port = json.loads((self.dir / "running.json").read_text())["port"]
        self.assertEqual(got, [(f"http://127.0.0.1:{port}/", False), (f"http://127.0.0.1:{port}/#settings", False)])

    def test_without_the_icon_it_still_stops_by_itself(self):
        self.assertEqual(self.serve("raise SystemExit(1)"), [])

    def test_it_starts_again_once_its_files_are_updated(self):
        looks = iter(["old", "old", "", "half", "new", "new"])
        with mock.patch.object(app, "stamp", lambda: next(looks)), mock.patch.object(app, "restart") as restart, \
                mock.patch.object(app, "LOOK", 0):
            self.serve("import sys; sys.stdin.read()")
        restart.assert_called_once_with()
        self.assertIsNone(next(looks, None))         # it waited until they stopped changing
        was = json.loads((self.dir / "running.json").read_text())
        with mock.patch.object(app, "restart"):      # and the open window finds it where it was
            thread = threading.Thread(target=app.serve, args=(True,), daemon=True)
            with mock.patch.object(app.subprocess, "Popen", side_effect=lambda *a, **k: mock.Mock(stdout=[])):
                thread.start()
                thread.join(20)
        self.assertEqual(json.loads((self.dir / "running.json").read_text()), was)

    def test_it_does_not_start_again_from_a_broken_file(self):
        bad = self.dir / "half.py"
        bad.write_text("def half(")
        self.assertTrue(app.whole())
        with mock.patch.object(app, "CODE", [bad]):
            self.assertFalse(app.whole())

    def test_the_panel_is_told_what_was_built(self):
        desk = app.Desk(self.dir)
        desk.menu = mock.Mock()
        desk.finished(self.dir / "Sunday.als")
        self.assertEqual(json.loads(desk.menu.stdin.write.call_args[0][0]), {"last": "Sunday", "unsaved": False})
        desk.seen, desk.unsaved = app.time.time(), True
        desk.tell()
        self.assertTrue(json.loads(desk.menu.stdin.write.call_args[0][0])["unsaved"])

    def test_an_open_window_comes_to_the_front(self):
        for answer, opened in (("yes", 0), ("no", 1)):
            with mock.patch.object(app, "browser", return_value=("Google Chrome", Path("/x"))), \
                    mock.patch.object(app.subprocess, "run", return_value=mock.Mock(stdout=answer + "\n")), \
                    mock.patch.object(app, "window") as window:
                app.bring("http://127.0.0.1:1/", True)
            self.assertEqual(window.call_count, opened)


class Inside(unittest.TestCase):
    """The server's side of the Mac app: lines of JSON to it and back."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.dir)
        self.base = self.dir / "Mine é"
        tone(self.base / "Songs/Way/Bass.wav")
        (self.base / "Songs/Way/song.txt").write_text("bpm: 70\nSections:\nVerse 4\n")
        with gzip.open(self.base / "template.als", "wb") as f:
            f.write(TEMPLATE.encode())

    def start(self, **ask):
        self.process = subprocess.Popen([sys.executable, app.__file__, "inside"], text=True, encoding="utf-8", stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, env={**os.environ, "SESSION_APP_HOME": str(self.dir / "home")})
        self.addCleanup(self.process.communicate)
        self.addCleanup(self.process.kill)
        self.send({"folder": str(self.base), **ask})
        got = self.hear()
        self.url, self.token = got["url"], got["token"]
        return got, self.hear()

    def send(self, what):
        self.process.stdin.write((what if isinstance(what, str) else json.dumps(what)) + "\n")
        self.process.stdin.flush()

    def hear(self):
        return json.loads(self.process.stdout.readline())

    def ask(self, what, body):
        got = urllib.request.Request(self.url + "api/" + what, json.dumps(body).encode(), {"X-App": self.token})
        with app.DIRECT.open(got, timeout=30) as r:
            return json.load(r)

    def test_the_app_asks_you_for_folders(self):
        self.start()
        picked = self.dir / "Builds é"
        picked.mkdir()
        got = []
        for paths, path in (([str(picked)], str(picked)), ([], str(picked))):      # the second: you changed your mind
            thread = threading.Thread(target=lambda: got.append(self.ask("settings", {"choose": "sets"})))
            thread.start()
            asked = self.hear()
            self.assertEqual((asked["what"], asked["many"], asked["prompt"]), ("folder", False, "Choose where your setlist builds go"))
            self.send({"picked": 99, "paths": []})            # an answer to nothing changes nothing
            self.send({"picked": asked["pick"], "paths": paths})
            thread.join(20)
            self.assertEqual((got[-1]["sets"]["path"], got[-1]["home"]), (path, str(self.base)))
        self.assertEqual(self.ask("home", {}), {})
        self.assertEqual(self.hear(), {"home": True})

    def test_it_stops_with_the_app_and_goes_on_where_it_was(self):
        first, now = self.start()
        self.assertEqual(now, {"last": "", "unsaved": False})
        als = Path(self.ask("build", {"folder": str(self.base / "Songs/Way")})["path"])
        self.assertEqual(self.hear(), {"last": "Way", "unsaved": False})
        self.process.stdin.close()                            # the app is gone
        self.assertEqual(self.process.wait(20), 0)
        port = int(self.url.split(":")[2].strip("/"))
        again, now = self.start(port=port, token=self.token)
        self.assertEqual((again, now["last"]), (first, als.stem))
        self.send("quit")
        self.assertEqual(self.process.wait(20), 0)
        self.assertFalse((self.dir / "home/running.json").exists())       # that's for the other way to open it

    def test_the_page_has_its_own_fonts(self):
        self.start()
        page = app.DIRECT.open(self.url, timeout=20).read().decode()
        self.assertIn("window.SESSION_INSIDE = true", page)
        self.assertNotIn("fonts.googleapis", page)
        css = app.DIRECT.open(self.url + "fonts/fonts.css", timeout=20).read().decode()
        names = set(re.findall(r"url\(([^)]+)\)", css))
        self.assertGreater(len(names), 10)
        for name in names:
            self.assertEqual(app.DIRECT.open(self.url + "fonts/" + name, timeout=20).read(4), b"wOF2")
        for bad in ("fonts/../index.html", "fonts/none.css", "fonts/OFL.txt"):
            with self.assertRaises(urllib.error.HTTPError):
                app.DIRECT.open(self.url + bad, timeout=20)


class MacApp(unittest.TestCase):
    def test_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            made = app.make_app(Path(tmp))
            made = app.make_app(Path(tmp))                      # again, over the first
            script = made / "Contents/MacOS/launch"
            self.assertTrue(os.access(script, os.X_OK))
            self.assertEqual(os.system(f"bash -n '{script}'"), 0)
            helper = made / "Contents/Resources/open.command"   # for folders macOS keeps apps out of
            self.assertTrue(os.access(helper, os.X_OK))
            self.assertEqual(os.system(f"bash -n '{helper}'"), 0)
            self.assertIn("open.command", script.read_text())
            (made / "Contents/Info.plist").write_text("someone else's")
            with self.assertRaises(SystemExit):
                app.make_app(Path(tmp))


if __name__ == "__main__":
    unittest.main()
