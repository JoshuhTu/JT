"""Run with: python3 -m unittest

Where the groups of a set play into, and sets where each song has a group of its own. They're checked with the template that
comes with the app, as real Live saved it.
"""
import gzip
import json
import random
import shutil
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

import session_app as app
import session_builder as sb
import session_busses
import session_scenes as scenes
import session_sync as sync
import session_template as tools
from session_busses import MIXER, OUT, SENDS
from session_sync import value
from test_session_builder import Case
from test_session_sync import SONGS, Base, random_line

STARTER = Path(__file__).resolve().parent / "app" / "starter" / "template.als"


def where(live, busses):
    """{group: the bus it plays into, or what Live calls the place}"""
    return {live.name(g): live.name(bus) if (bus := busses.bus_of(g)) is not None else value(g, f"{OUT}/Target") for g in busses.groups()}


class Checks(Case):
    def job(self):
        path = self.dir / "template.als"
        shutil.copyfile(STARTER, path)
        job = tools.Template(path)
        job.add_lanes()
        return job

    def check(self, job):
        ids = [e.get("Id") for e in job.root.iter() if sb.is_pointee(e)]
        self.assertEqual(len(ids), len(set(ids)))
        ids = [t.get("Id") for t in job.tracks]
        self.assertEqual(len(ids), len(set(ids)))
        returns = len(job.tracks.findall("ReturnTrack"))
        self.assertEqual({len(t.find(SENDS)) for t in job.tracks}, {returns})
        self.assertEqual(len(job.live.find("SendsPre")), returns)
        kinds = [t.tag == "ReturnTrack" for t in job.tracks]
        self.assertEqual(kinds, sorted(kinds))       # Live wants them last
        for t in job.tracks:                         # nothing plays into a track that's gone
            if value(t, f"{OUT}/Target").startswith("AudioOut/Track."):
                self.assertIn(value(t, f"{OUT}/Target").split(".")[1].split("/")[0], ids)


class Kinds(Checks):
    def test_every_way_and_back(self):
        job = self.job()
        self.assertEqual(session_busses.Busses(job).kind(), "group")
        before = {job.name(t): value(t, f"{OUT}/Target") for t in job.tracks}
        want = {"DRUMS": "DRUMS", "BASS": "GUITARS", "ACOUSTIC": "GUITARS", "ELECTRIC": "GUITARS", "KEYS": "KEYS", "SYNTH": "KEYS", "FX": "KEYS",
                "VOCALS": "VOX", "CHOIR": "VOX", "drones": "DRONES", "textures": "DRONES", "loops": "KEYS", "perc": "DRUMS"}
        for kind in ("returns", "audio", "returns", "group", "audio", "group"):
            session_busses.Busses(job).change(kind)
            self.check(job)
            got = session_busses.Busses(job)
            self.assertEqual(got.kind(), kind)
            plain = {name: session_busses.bare_name(x) for name, x in where(job, got).items()}
            self.assertEqual(plain, {name: "AudioOut/Main" for name in want} if kind == "group" else want)
            self.assertEqual(any(job.name(t) == sb.BUSSES for t in job.tracks), kind == "audio")
        self.assertEqual({job.name(t): value(t, f"{OUT}/Target") for t in job.tracks}, before)

    def test_your_own_mix_of_them(self):
        job = self.job()
        session_busses.Busses(job).change("returns", {"BASS": "KEYS", "KEYS": "BAND"})
        got = session_busses.Busses(job)
        self.assertEqual([session_busses.bare_name(where(job, got)[x]) for x in ("BASS", "KEYS", "DRUMS")], ["KEYS", "BAND", "DRUMS"])
        self.check(job)
        session_busses.Busses(job).change("audio")   # which goes where stays
        got = session_busses.Busses(job)
        self.assertEqual([where(job, got)[x] for x in ("BASS", "KEYS", "DRUMS")], ["KEYS", "BAND", "DRUMS"])

    def test_a_bus_keeps_its_effects_and_its_fader(self):
        job = self.job()
        session_busses.Busses(job).change("returns")
        bus = next(t for t in job.tracks if session_busses.bare_name(job.name(t)) == "VOX")
        bus.find("DeviceChain/DeviceChain/Devices").append(ET.Element("Reverb", Id="0"))
        sb.val(bus, MIXER[0], "0.5")
        session_busses.Busses(job).change("audio")
        bus = next(t for t in job.tracks if t.tag == "AudioTrack" and job.name(t) == "VOX")
        self.assertEqual((len(bus.findall("DeviceChain/DeviceChain/Devices/Reverb")), float(value(bus, MIXER[0]))), (1, 0.5))
        self.check(job)
        session_busses.Busses(job).change("group")   # nothing plays into it now, but the reverb is yours
        self.assertTrue(any(t.find(".//Reverb") is not None for t in job.tracks))

    def test_a_stem_never_lands_on_a_bus(self):
        job = self.job()
        session_busses.Busses(job).change("audio")
        (self.dir / "Out").mkdir()
        path = self.dir / "Out/template.als"
        path.write_bytes(job.packed())
        live = sb.LiveSet(path)
        for stem in ("Drums", "Keys", "Vox", "Guitars", "Drones"):
            track = live.track(stem)
            home = next((live.name(g) for g in live.tracks.findall("GroupTrack") if g.get("Id") == live.parent(track)), "")
            self.assertNotEqual(home, sb.BUSSES, stem)


class Routing(Checks):
    """The busses and groups you name, add and send places yourself."""
    def setUp(self):
        super().setUp()
        self.path = self.dir / "template.als"

    def start(self, kind="returns"):
        job = self.job()
        session_busses.Busses(job).change(kind)
        self.path.write_bytes(job.packed())

    def edit(self, **ask):
        tools.edit_routing(self.dir, ask)
        return self.now()

    def now(self):
        job = tools.Template(self.path)
        self.check(job)
        return job, session_busses.Busses(job)

    def refused(self, words, **ask):
        before = self.path.read_bytes()
        with self.assertRaisesRegex(sb.BuildError, words):
            tools.edit_routing(self.dir, ask)
        self.assertEqual(self.path.read_bytes(), before)

    def home(self, stem, live=None):
        live = live or sb.LiveSet(self.path)
        track = live.track(stem)
        return next((live.name(g) for g in live.tracks.findall("GroupTrack") if g.get("Id") == live.parent(track)), "")

    def test_a_bus_gets_another_name(self):
        for kind in ("returns", "audio"):
            self.start(kind)
            fed = {g for g, bus in self.now()[1].now().items() if bus == "GUITARS"}
            job, got = self.edit(bus="GUITARS", rename=" Strings  & gtrs ")
            self.assertEqual({g for g, bus in got.now().items() if bus == "Strings & gtrs"}, fed)
            self.assertNotIn("GUITARS", [x["name"] for x in got.shown()])
            says = {value(t, f"{OUT}/UpperDisplayString") for t in got.groups() if job.name(t) in fed}
            self.assertEqual(says, {"Strings & gtrs"} if kind == "audio" else {"Sends Only"})
            self.assertEqual(self.edit(bus="Strings & gtrs", rename="STRINGS & GTRS")[1].now()["BASS"], "STRINGS & GTRS")      # only bigger letters
            self.refused("already a bus called vox", bus="KEYS", rename="vox")
            for bad in ("", "A > B", "BUSSES", "no group", "TIMECODE"):
                self.refused("", bus="KEYS", rename=bad)
            self.refused("no bus called GUITARS", bus="GUITARS", rename="X")

    def test_a_bus_you_add(self):
        for kind in ("returns", "audio"):
            self.start(kind)
            _, got = self.edit(bus="BAND", add=True)
            row = next(x for x in got.shown() if x["name"] == "BAND")
            self.assertEqual((row["kind"], row["feeds"], row["out"], row["spare"], "BAND" in got.names()), (kind, [], "Main", True, True))
            tools.set_busses(self.dir, kind, {"BASS": "BAND"})
            self.refused("still in use", bus="BAND", remove=True)
            tools.set_busses(self.dir, kind, {"BASS": "GUITARS"})
            _, got = self.now()                      # moving a group away leaves it there, until you take it out
            self.assertIn("BAND", [x["name"] for x in got.shown()])
            before = got.now()
            _, got = self.edit(bus="BAND", remove=True)
            self.assertNotIn("BAND", [x["name"] for x in got.shown()])
            self.assertEqual(got.now(), before)

    def test_effects_keep_a_bus(self):
        self.start()
        job, got = self.edit(bus="BAND", add=True)
        got.find("BAND").find("DeviceChain/DeviceChain/Devices").append(ET.Element("Reverb", Id="0"))
        self.path.write_bytes(job.packed())
        self.assertFalse(next(x for x in self.now()[1].shown() if x["name"] == "BAND")["spare"])
        self.refused("effects", bus="BAND", remove=True)

    def test_where_a_bus_plays(self):
        for kind, other in (("returns", "audio"), ("audio", "returns")):
            self.start(kind)
            out = lambda got: {x["name"]: x["out"] for x in got.shown()}
            _, got = self.edit(bus="VOX", out="5/6")
            self.assertEqual((value(got.find("VOX"), f"{OUT}/Target"), out(got)["VOX"], out(got)["KEYS"]), ("AudioOut/External/S2", "5/6", "Main"))
            tools.set_busses(self.dir, other)        # it's yours, so it stays when you go another way
            self.assertEqual(out(self.now()[1])["VOX"], "5/6")
            _, got = self.edit(bus="VOX", out="Main")
            self.assertEqual((out(got)["VOX"], value(got.find("VOX"), f"{OUT}/Target")), ("Main", "AudioOut/GroupTrack" if other == "audio" else "AudioOut/Main"))
            for bad in ("2/3", "5/7", "65/66", "", "Mars", "0", "65", "01/2 "):
                self.refused("output", bus="VOX", out=bad)
            for n in (1, 2, 33, 63, 64):             # one output, and a pair of them, up to 64
                both = [(str(n), f"M{n - 1}")] + ([(f"{n}/{n + 1}", f"S{n // 2}")] if n % 2 else [])
                for say, target in both:
                    _, got = self.edit(bus="CLICK" if n == 2 else "VOX", out=say)
                    bus = got.find("CLICK" if n == 2 else "VOX")
                    self.assertEqual((value(bus, f"{OUT}/Target"), got.out_of(bus), value(bus, f"{OUT}/LowerDisplayString")), (f"AudioOut/External/{target}", say, say))

    def test_a_group_that_plays_straight_out(self):
        self.start("group")
        _, got = self.edit(group="BASS", out="3")
        self.assertEqual((got.kind(), {r["name"]: r["out"] for r in got.rows()}["BASS"], value(got.group("BASS"), f"{OUT}/Target")), ("group", "3", "AudioOut/External/M2"))
        self.edit(group="DRUMS", out="63/64")
        folder = self.song("Own", "bpm: 120\nSections:\nVerse 1 4\n", stems=("Bass", "Drums"))
        self.assertEqual(self.run_cli("build", folder)[0], 0)
        root = ET.fromstring(gzip.decompress((self.dir / "Builds/Own Project/Own.als").read_bytes()))
        outs = {value(g, "Name/EffectiveName"): value(g, f"{OUT}/Target") for g in root.iter("GroupTrack")}
        self.assertEqual((outs["BASS"], outs["DRUMS"]), ("AudioOut/External/M2", "AudioOut/External/S31"))      # and a set you build does too
        self.assertEqual(self.edit(group="BASS", out="Main")[1].out_of(self.now()[1].group("BASS")), "Main")
        self.start("returns")
        self.refused("plays through a bus", group="BASS", out="3")

    def test_one_straight_out_and_the_rest_on_busses(self):
        for kind in ("returns", "audio"):
            self.start(kind)
            _, got = self.edit(of={"BASS": ""})
            on = {r["name"]: r["bus"] for r in got.rows()}
            self.assertEqual((got.kind(), on["BASS"], on["DRUMS"], got.out_of(got.group("BASS"))), (kind, "", "DRUMS", "Main"))
            self.edit(group="BASS", out="9/10")
            _, got = self.edit(of={"DRUMS": "VOX"})      # moving another one leaves it alone
            on = {r["name"]: r["bus"] for r in got.rows()}
            self.assertEqual((on["BASS"], on["DRUMS"], got.out_of(got.group("BASS"))), ("", "VOX", "9/10"))
            _, got = self.edit(group="Horns", add=True)
            self.assertEqual((got.kind(), {r["name"]: r["bus"] for r in got.rows()}["BASS"]), (kind, ""))
            _, got = self.edit(kind="audio" if kind == "returns" else "returns")
            self.assertEqual({r["name"]: r["bus"] for r in got.rows()}["BASS"], "")
            _, got = self.edit(of={"BASS": "GUITARS"})
            self.assertEqual({r["name"]: r["bus"] for r in got.rows()}["BASS"], "GUITARS")
        self.start("group")                              # and one bus for one group, while the others play straight out
        tools.edit_routing(self.dir, [{"group": "KEYS", "out": "5"}, {"bus": "BAND", "add": True}, {"of": {"BASS": "BAND"}}])
        _, got = self.now()
        self.assertEqual(({r["name"] for r in got.rows() if r["bus"]}, got.kind(), got.out_of(got.group("KEYS"))), ({"BASS"}, "returns", "5"))
        self.assertEqual(self.edit(of={"BASS": ""})[1].kind(), "group")
        _, got = self.edit(kind="audio", of={"BASS": "VOX", "KEYS": ""})     # which kind it is and where each one goes, at once
        on = {r["name"]: r["bus"] for r in got.rows()}
        self.assertEqual((got.kind(), on["BASS"], on["KEYS"]), ("audio", "VOX", ""))
        for to in ("", "BAND"):                          # a new group goes where you say
            _, got = self.edit(group="Horns " + to, add=True, to=to)
            self.assertEqual({r["name"]: r["bus"] for r in got.rows()}[("Horns " + to).strip()], to)

    def test_how_loud_it_is(self):
        self.start("audio")
        _, got = self.edit(bus="VOX", level=-3.5)
        _, got = self.edit(group="BASS", level=None)
        self.assertEqual(({x["name"]: x["level"] for x in got.shown()}["VOX"], {x["name"]: x["level"] for x in got.rows()}["BASS"]), (-3.5, None))
        self.assertEqual(self.edit(bus="VOX", level=6)[1].level(self.now()[1].find("VOX")), 6.0)
        for bad in (7, -80, "loud", True):
            self.refused("up to 6 dB", bus="VOX", level=bad)

    def test_a_lot_at_once(self):
        """What the board sends when you save it: one new version of the template, whatever you moved."""
        self.start("group")
        steps = [{"kind": "returns"}, {"bus": "BAND", "add": True}, {"of": {"BASS": "BAND", "DRUMS": "BAND"}}, {"bus": "BAND", "rename": "Whole band"},
                 {"bus": "Whole band", "out": "7"}, {"bus": "Whole band", "level": -2}, {"group": "Horns", "add": True, "to": "Whole band"},
                 {"stem": "Aux Perc", "to": "Horns"}, {"group": "ACOUSTIC", "rename": "Team"}, {"group": "Team", "rename": "Team B"}, {"family": "electric", "to": "Team B"}]
        backup = tools.edit_routing(self.dir, steps)
        job, got = self.now()
        self.assertEqual(len(list((self.dir / "Backup").glob("*.als"))), 1, backup)
        row = next(x for x in got.shown() if x["name"] == "Whole band")
        self.assertEqual((sorted(row["feeds"]), row["out"], row["level"]), (["BASS", "DRUMS", "Horns"], "7", -2.0))
        self.assertEqual([self.home(x) for x in ("Aux Perc", "Acoustic 7", "EG 7")], ["Horns", "Team B", "Team B"])
        before = self.path.read_bytes(), (self.dir / "groups.json").read_text()
        with self.assertRaises(sb.BuildError):       # all of it, or nothing
            tools.edit_routing(self.dir, [{"stem": "Wide", "to": "BASS"}, {"bus": "Whole band", "level": 0}, {"bus": "Nobody", "out": "Main"}])
        self.assertEqual((self.path.read_bytes(), (self.dir / "groups.json").read_text()), before)
        tools.edit_routing(self.dir, [{"stem": "Aux Perc", "to": ""}])           # that isn't in the template, so it stays the same file
        self.assertEqual((self.path.read_bytes(), self.home("Aux Perc")), (before[0], "DRUMS"))

    def test_a_group_gets_another_name(self):
        self.start()
        self.assertEqual(self.home("Acoustic 7"), "ACOUSTIC")
        _, got = self.edit(group="ACOUSTIC", rename="Team B")            # a name that says nothing about what's in it
        self.assertEqual((got.now()["Team B"], self.home("Acoustic 7"), self.home("Bass 7")), ("GUITARS", "Team B", "BASS"))
        live = sb.LiveSet(self.path)                 # a song that asks for it by its old name
        self.assertEqual(live.name(live.named_group("acoustic")), "Team B")
        self.edit(group="Team B", rename="AG")
        live = sb.LiveSet(self.path)
        self.assertEqual([live.name(live.named_group(x)) for x in ("ACOUSTIC", "Team B", "ag")], ["AG"] * 3)
        self.assertEqual(self.home("Acoustic 7"), "AG")
        self.edit(group="AG", rename="ACOUSTIC")     # and back
        live = sb.LiveSet(self.path)
        self.assertEqual([live.name(live.named_group(x)) for x in ("ACOUSTIC", "Team B", "ag")], ["ACOUSTIC"] * 3)
        self.assertIsNone(live.named_group("Nobody"))
        self.refused("already a group", group="BASS", rename="drums")
        self.refused("loops you play live", group="BASS", rename="loops")
        self.refused("where your loops go", group="drones", rename="Wide")
        self.refused("no group called", group="Nobody", rename="X")

    def test_a_version_from_before_the_new_name(self):
        """A set you built keeps its own template, where the group still has the old name."""
        self.start()
        (self.dir / "Templates").mkdir()
        old = self.dir / "Templates" / "old.als"
        shutil.copyfile(self.path, old)
        self.edit(group="ACOUSTIC", rename="AG")
        live = sb.LiveSet(old)
        self.assertEqual(live.name(live.named_group("AG")), "ACOUSTIC")

    def test_a_group_you_add(self):
        for kind, bus in (("returns", "KEYS"), ("audio", "KEYS"), ("group", "")):
            self.start(kind)
            job, got = self.edit(group="Horns", add=True)
            self.assertEqual((got.kind(), self.home("Trumpets 9")), (kind, "Horns"))       # it knows what that's for
            inside = [t for t in job.tracks if job.parent(t) == next(g for g in got.groups() if job.name(g) == "Horns").get("Id")]
            self.assertEqual([(job.name(t), value(t, f"{OUT}/Target")) for t in inside], [("Horns", "AudioOut/GroupTrack")])
            if bus:
                self.assertEqual(got.now()["Horns"], session_busses.usual("Horns"))
            self.refused("already a group", group="HORNS", add=True)
            job, got = self.edit(group="Horns", remove=True)
            self.assertNotIn("Horns", [job.name(g) for g in got.groups()])
        self.start()
        self.assertEqual(self.edit(group="Horns", add=True, to="VOX")[1].now()["Horns"], "VOX")

    def test_a_group_with_something_in_it_stays(self):
        self.start()
        job, got = self.now()
        group = next(g for g in got.groups() if job.name(g) == "BASS")
        group.find("DeviceChain/DeviceChain/Devices").append(ET.Element("Reverb", Id="0"))
        self.path.write_bytes(job.packed())
        self.refused("something of yours", group="BASS", remove=True)
        self.refused("something of yours", group="drones", remove=True)
        names = [n for n in self.now()[1].now() if n not in ("BASS", "drones", "textures", "loops", "perc")]
        self.edit(group=names[0], remove=True)
        job, got = self.now()
        self.assertNotIn(names[0], got.now())
        next(g for g in got.groups() if job.name(g) == "BASS").find("DeviceChain/DeviceChain/Devices").clear()
        self.path.write_bytes(job.packed())
        for name in [*names[1:]]:
            self.edit(group=name, remove=True)
        self.refused("has to stay", group="BASS", remove=True)

    def test_a_stem_you_send_somewhere(self):
        self.start()
        self.edit(group="Horns", add=True)
        rules = {"Aux Perc": "Horns", "Wide Thing": "VOCALS", "Bass 3": "no group"}
        (self.dir / "groups.json").write_text(json.dumps({"stems": rules, "bass": "KEYS"}))
        self.assertEqual([self.home(x) for x in ("Aux Perc", "aux percussion 2", "Shaker", "Wide Thing", "Bass 3", "Bass 4")],
                         ["Horns", "Horns", "DRUMS", "VOCALS", "", "KEYS"])
        self.edit(group="Horns", rename="BRASS")     # what you said about it stays true
        self.assertEqual([self.home(x) for x in ("Aux Perc", "Wide Thing", "Bass 3", "Bass 4")], ["BRASS", "VOCALS", "", "KEYS"])
        self.edit(group="BRASS", remove=True)        # with nowhere to go, it's where it would be
        self.assertEqual(self.home("Aux Perc"), "DRUMS")

    def test_in_the_app(self):
        self.start()
        desk = app.Desk(self.dir)
        got = desk.templates({"do": "routing", "bus": "GUITARS", "rename": "STRINGS"})
        self.assertTrue((self.dir / got["backup"]).exists())
        self.assertIn("STRINGS", [x["name"] for x in got["template"]["busses"]["list"]])
        got = desk.groups({"stem": "Aux Perc 1", "group": "ACOUSTIC"})["template"]
        self.assertEqual(got["stems"], {"Aux Perc 1": "ACOUSTIC"})
        got = desk.groups({"family": "bass", "group": "ACOUSTIC"})["template"]
        got = desk.templates({"do": "routing", "group": "ACOUSTIC", "rename": "AG"})["template"]
        self.assertEqual((got["stems"], got["picks"]["bass"], got["renamed"]), ({"Aux Perc 1": "AG"}, "AG", {"acoustic": "AG"}))
        got = desk.groups({"stem": "aux perc", "group": "BASS"})["template"]       # the same stem, said again
        self.assertEqual(got["stems"], {"aux perc": "BASS"})
        got = desk.groups({"stem": "Aux Perc", "group": ""})["template"]
        self.assertEqual((got["stems"], got["picks"]["bass"], got["renamed"]), ({}, "AG", {"acoustic": "AG"}))
        got = desk.templates({"do": "routing", "steps": [{"bus": "STRINGS", "out": "12", "level": -1.5}, {"bus": "STRINGS", "level": -1.5}, {"stem": "Pad 7", "to": "BASS"}, {"family": "bass", "to": ""}]})["template"]
        self.assertEqual((got["stems"], "bass" in got["picks"], next(x["level"] for x in got["busses"]["list"] if x["name"] == "STRINGS")), ({"Pad 7": "BASS"}, False, -1.5))
        for steps in ([], [{"bus": "STRINGS", "level": "loud"}], [{"stem": "Click", "to": "BASS"}], "no"):
            with self.assertRaises((app.Refused, sb.BuildError)):
                desk.templates({"do": "routing", "steps": steps})
        for ask in ({"stem": "Click", "group": "BASS"}, {"stem": "...", "group": "BASS"}, {"family": "kazoo", "group": "BASS"}):
            with self.assertRaises(app.Refused):
                desk.groups(ask)
        with self.assertRaises(sb.BuildError):
            desk.templates({"do": "routing", "bus": "STRINGS", "remove": True})
        self.assertFalse(list(self.dir.glob(".*part*")))


class Songs(Base):
    """Sets from the app's own template."""
    busses, layout, flavor = "", "songs", None

    def setUp(self):
        super().setUp()
        shutil.copyfile(STARTER, self.template)
        if self.flavor:
            job = tools.Template(self.template)
            session_busses.Busses(job).change(self.flavor)
            self.template.write_bytes(job.packed())

    def make(self, text, name="Set", **how):
        self.count += 1
        log, songs = {}, sb.read_setlist(None, self.dir / "Songs", text)
        self.said = []
        als, self.said = sb.build(songs, name, self.template, self.dir / "Cues", self.dir / f"Out{self.count}", log, **{"busses": self.busses, "layout": self.layout, **how})
        sync.remember(als, name, text, songs, log)
        return als

    def sync(self, als, text, **more):
        got = sync.sync(als, text, "Set", self.dir / "Songs", sb.template_of(als, self.template), self.dir / "Cues", **more)
        if "notes" in got:
            self.check_valid(ET.fromstring(gzip.decompress((more.get("to") or als).read_bytes())), als.parent)
        return got

    def read(self, als):
        return sync.read(als, sb.template_of(als, self.template))

    def check_valid(self, root, project):
        """Real sets count their tracks and everything that can be automated apart, so a track can share a number with a knob."""
        for ids in ([e.get("Id") for e in root.iter() if sb.is_pointee(e)], [t.get("Id") for t in root.find("LiveSet/Tracks")]):
            self.assertEqual(len(ids), len(set(ids)))
            self.assertGreater(int(root.find("LiveSet/NextPointeeId").get("Value")), max(map(int, ids)))
        homes = {t.get("Id") for t in root.iter("GroupTrack")}
        for t in root.find("LiveSet/Tracks"):
            self.assertIn(value(t, "TrackGroupId", "-1"), homes | {"-1"})
        for ref in root.iter("SampleRef"):
            self.assertTrue((project / ref.find("FileRef/RelativePath").get("Value")).is_file(), ref.find("FileRef/RelativePath").get("Value"))

    def open(self, als):
        return sb.LiveSet(als, sb.template_of(als, self.template))

    def shape(self, als, clips=True):
        """[(group, [(track, where it plays, how many clips)])] from top to bottom"""
        live, out = self.open(als), []
        busses = session_busses.Busses(live)
        ids = {g.get("Id"): live.name(g) for g in live.tracks.findall("GroupTrack")}
        for t in live.tracks:
            bus = busses.bus_of(t)
            to = live.name(bus) if bus is not None else value(t, f"{OUT}/Target")
            home = ids.get(live.parent(t), "")
            if t.tag == "GroupTrack":
                out.append((live.name(t), to, value(t, "Color"), []))
            else:
                n = sum(1 for _ in t.iter("AudioClip")) if clips else 0
                (next(x[3] for x in reversed(out) if x[0] == home) if home else out).append((live.name(t), to, n))
        return out

    def songs(self, als):
        """{song: [its tracks]}, in the order they're in"""
        return {x[0]: [t[0] for t in x[3]] for x in self.shape(als) if len(x) == 4 and x[0] in SONGS}


class Folders(Songs):
    def test_every_song_has_its_own(self):
        als = self.make("Ant\nCat | after: stop\nBee | after: stop\n")
        self.assertEqual(self.songs(als), {"Ant": ["Bass", "Drums", "Keys 1"], "Cat": ["Bass", "Loop"], "Bee": ["Bass", "Drums"]})
        self.assertEqual(list(self.songs(als)), ["Ant", "Cat", "Bee"])
        colors = [x[2] for x in self.shape(als) if x[0] in SONGS]
        self.assertEqual(len(set(colors)), 3)
        live = self.open(als)
        for g in live.tracks.findall("GroupTrack"):
            if live.name(g) in SONGS:
                self.assertEqual((value(g, "TrackUnfolded"), value(g, f"{OUT}/Target")), ("false", "AudioOut/Main"))
                for t in live.tracks:
                    if live.parent(t) == g.get("Id"):
                        self.assertEqual({value(t, "Color"), *(value(c, "Color") for c in t.iter("AudioClip"))}, {value(g, "Color")})
        names = [x[0] for x in self.shape(als)]
        self.assertLess(max(names.index(x) for x in ("Click +CLICK", "Guide +GUIDE", "TEMPO", "SECTIONS")), names.index("Ant"))
        self.assertFalse({"DRUMS", "BASS", "KEYS", "VOCALS", "STEM"} & set(names))

    def test_it_plays_the_same(self):
        text = "Ant | after: crossover\nCat | arrangement: Chorus from Bee; Verse | after: continue\nBee | after: stop\n"
        self.quiet_rings()
        heard = []
        for layout in ("", "songs"):
            als = self.make(text, layout=layout)
            heard.append(sorted((c[0], c[1], c[2], c[3], c[4], c[5], *c[7:]) for cs in self.clips(als).values() for c in cs))
            marks = self.marks(als)
        self.assertEqual(*heard)
        self.assertEqual(marks, self.marks(self.make(text, layout="")))

    def quiet_rings(self):
        """Which stems ring together depends on what shares a group, so that's not the same in both."""
        (self.dir / "Sounds").mkdir(exist_ok=True)
        (self.dir / "Sounds/sounds.json").write_text(json.dumps({"rings": False}))
        self.addCleanup(sb.sounds.update, dict(sb.sounds))

    def test_what_a_song_plays_twice(self):
        als = self.make("Ant | after: stop\nBee | after: stop\nAnt | key: +2 | after: stop\nCat | after: stop\n")
        self.assertEqual(list(self.songs(als)), ["Ant", "Bee", "Cat"])

    def test_your_own_order_names_and_colors_stay(self):
        als = self.make("Ant | after: stop\nBee | after: stop\n")

        def mine(root):
            for g in root.iter("GroupTrack"):
                if sb.LiveSet.name(g) == "Bee":
                    for path, v in (("Name/EffectiveName", "Closer"), ("Name/UserName", "Closer"), ("Color", 3)):
                        sb.val(g, path, v)
        self.edit(als, mine)
        got = self.sync(als, "Bee | after: stop\nCat | after: stop\nAnt | after: stop\n")
        self.assertNotIn("losses", got)
        found = [x for x in self.shape(als) if x[0] in ("Ant", "Closer", "Cat", "Bee")]
        self.assertEqual([(x[0], x[2] == "3") for x in found], [("Closer", True), ("Cat", False), ("Ant", False)])
        self.assertEqual([t[0] for t in found[0][3]], ["Bass", "Drums"])
        got = self.sync(als, "Cat | after: stop\nAnt | after: stop\n", sure=True)       # and a song you take out takes its group along
        self.assertEqual([x[0] for x in self.shape(als) if x[0] in ("Ant", "Closer", "Cat", "Bee")], ["Cat", "Ant"])
        self.assertIn("the group of Bee went too", " ".join(got["notes"]))

    def test_a_group_with_something_of_yours_in_it_stays(self):
        als = self.make("Ant | after: stop\nBee | after: stop\n")

        def mine(root):
            live = root.find("LiveSet")
            bee = next(g for g in root.iter("GroupTrack") if sb.LiveSet.name(g) == "Bee")
            bass = [t for t in root.iter("AudioTrack") if value(t, "TrackGroupId") == bee.get("Id")][0]
            clip = next(bass.iter("AudioClip"))
            slot = bass.find("DeviceChain/MainSequencer/ClipSlotList/ClipSlot/ClipSlot/Value")
            self.assertIsNotNone(slot, live)
            slot.append(ET.fromstring(ET.tostring(clip)))
        self.edit(als, mine)
        self.sync(als, "Ant | after: stop\n", sure=True)
        self.assertIn("Bee", self.songs(als))

    def test_a_group_you_named_for_a_stem(self):
        als = self.make("Ant | tracks: Keys = Rhodes > DRUMS | after: stop\n", busses="audio")
        ant = next(x for x in self.shape(als) if x[0] == "Ant")
        self.assertEqual(dict(t[:2] for t in ant[3])["Rhodes"], "DRUMS")        # so it's on that one's bus
        self.assertFalse([n for n in self.said if "no group called" in n])
        als = self.make("Ant | tracks: Keys = Rhodes > Nowhere | after: stop\n")
        self.assertTrue([n for n in self.said if "no group called Nowhere" in n])

    def test_effects_on_a_group(self):
        job = tools.Template(self.template)
        drums = next(g for g in job.groups() if job.name(g) == "DRUMS")
        drums.find("DeviceChain/DeviceChain/Devices").append(ET.Element("GlueCompressor", Id="0"))
        self.template.write_bytes(job.packed())
        self.make("Ant | after: stop\n")
        self.assertTrue([n for n in self.said if "the effects on your DRUMS group aren't in this set" in n], self.said)

    def test_a_fader_you_set_on_a_group(self):
        job = tools.Template(self.template)
        drums = next(g for g in job.groups() if job.name(g) == "DRUMS")
        sb.val(drums, MIXER[0], "0.5")
        track = next(t for t in job.tracks if job.name(t) == "Drums")
        sb.val(track, MIXER[0], "0.8")
        self.template.write_bytes(job.packed())
        live = self.open(self.make("Bee | after: stop\n"))
        self.assertAlmostEqual(float(value(next(t for t in live.tracks if live.name(t) == "Drums"), MIXER[0])), 0.4)

    def test_what_you_play_live_from_stays(self):
        job = tools.Template(self.template)
        job.add_lanes()
        for name, path, v in (("VOCALS", "DeviceChain/MainSequencer/MonitoringEnum", 0), ("CHOIR", "DeviceChain/MainSequencer/Recorder/IsArmed", True)):
            home = next(g for g in job.groups() if job.name(g) == name)
            for t in job.tracks:
                if job.parent(t) == home.get("Id"):
                    sb.val(t, path, v)
        self.template.write_bytes(job.packed())
        names = [x[0] for x in self.shape(self.make("Ant | after: stop\n"))]
        self.assertLessEqual({"VOCALS", "CHOIR", "drones", "textures", "loops", "perc"}, set(names))
        self.assertNotIn("DRUMS", names)

    def test_a_template_without_groups(self):
        root = tools.opened(self.template)
        tracks = root.find("LiveSet/Tracks")
        for g in tracks.findall("GroupTrack"):
            tracks.remove(g)
        for t in tracks:
            sb.val(t, "TrackGroupId", -1)
        self.template.write_bytes(gzip.compress(ET.tostring(root)))
        with self.assertRaisesRegex(sb.BuildError, "no group to copy"):
            self.make("Ant\n")

    def test_session_view(self):
        als = self.make("Ant | after: stop\nBee | after: stop\n")
        path, _ = scenes.build(als, sb.template_of(als, self.template), both=True)
        root = ET.fromstring(gzip.decompress(path.read_bytes()))
        groups = {g.get("Id"): sb.LiveSet.name(g) for g in root.iter("GroupTrack")}
        rows = {}
        for t in root.iter("AudioTrack"):
            if groups.get(value(t, "TrackGroupId")) in SONGS and not sb.LiveSet.name(t).startswith(sb.RING_OUT):
                rows.setdefault(groups[value(t, "TrackGroupId")], []).append(
                    {k for k, slot in enumerate(t.iterfind("DeviceChain/MainSequencer/ClipSlotList/ClipSlot")) if slot.find("ClipSlot/Value/AudioClip") is not None})
        self.assertTrue(all(rows["Ant"]) and all(rows["Bee"]))
        self.assertFalse(set().union(*rows["Ant"]) & set().union(*rows["Bee"]))


class Asked(Songs):
    """Busses for one set, whatever the template has."""
    layout = ""

    def test_the_template_stays_as_it_is(self):
        was = self.template.read_bytes()
        for kind in ("returns", "audio", "group"):
            als = self.make("Ant | after: stop\n", busses=kind)
            self.assertEqual(self.template.read_bytes(), was)
            live = self.open(als)
            self.assertEqual(session_busses.Busses(live).kind(), kind)
            data = json.loads(sync.record_path(als).read_text(encoding="utf-8"))
            self.assertEqual((data["busses"], data["layout"]), (kind, ""))
        self.assertLessEqual(len(list((self.dir / "Templates").glob("*.als"))), 3)

    def test_from_terminal(self):
        (self.dir / "Set.txt").write_text("Ant | after: stop\nBee | after: stop\n")
        out = self.dir / "Typed"
        self.assertEqual(sb.main(["--template", str(self.template), "--songs", str(self.dir / "Songs"), "--out", str(out), "build", str(self.dir / "Set.txt"),
                                  "--layout", "songs", "--busses", "returns"]), 0)
        als, = out.glob("*/*.als")
        self.assertEqual(list(self.songs(als)), ["Ant", "Bee"])
        self.assertEqual({t[1] for x in self.shape(als) if x[0] == "Bee" for t in x[3]}, {"C-DRUMS", "D-GUITARS"})      # after the click and the guide

    def test_a_sync_later_with_another_template(self):
        als = self.make("Ant | after: stop\n", busses="audio", layout="songs")
        shape = self.shape(als)
        job = tools.Template(self.template)
        session_busses.Busses(job).change("returns")
        self.template.write_bytes(job.packed())
        self.sync(als, "Ant | after: stop\nBee | after: stop\n")
        self.assertEqual([x for x in self.shape(als) if x[0] not in ("Bee", "Click +CLICK", "Guide +GUIDE", "TEMPO", "SECTIONS")],
                         [x for x in shape if x[0] not in ("Click +CLICK", "Guide +GUIDE", "TEMPO", "SECTIONS")])
        bee = next(x for x in self.shape(als) if x[0] == "Bee")
        self.assertEqual([t[1] for t in bee[3]], ["GUITARS", "DRUMS"])


class Untouched(Songs):
    """Syncing a set you didn't change gives what building the new setlist from scratch gives, also in groups."""

    def test_sync_equals_a_fresh_build(self, rounds=5, seed=21):
        rng = random.Random(seed)
        lines = [random_line(rng) for _ in range(3)]
        als, done = self.make("\n".join(lines)), 0
        for _ in range(rounds):
            what = rng.random()
            if what < .4 and len(lines) > 1:
                lines.insert(rng.randrange(len(lines)), lines.pop(rng.randrange(len(lines))))
            elif what < .7 and len(lines) < 5:
                lines.insert(rng.randint(0, len(lines)), random_line(rng))
            elif len(lines) > 1:
                lines.pop(rng.randrange(len(lines)))
            text = "\n".join(lines)
            with self.subTest(text=text):
                try:
                    fresh = self.make(text)
                except sb.BuildError:
                    continue
                self.assertIn("notes", self.sync(als, text))
                self.assert_same_set(als, fresh)
                self.assertEqual(list(self.songs(als)), list(self.songs(fresh)))
                self.assertEqual(self.read(als).data["layout"], "songs")
                self.assertEqual(sync.compare(self.read(als), text, self.dir / "Songs")[0], "same")
                done += 1
        self.assertGreater(done, rounds / 2)         # some of these can't be built, but not most of them


class UntouchedOnReturns(Untouched):
    flavor = "returns"
    test_sync_equals_a_fresh_build = lambda self: Untouched.test_sync_equals_a_fresh_build(self, seed=22)


class UntouchedOnAudio(Untouched):
    busses = "audio"
    test_sync_equals_a_fresh_build = lambda self: Untouched.test_sync_equals_a_fresh_build(self, seed=23)


class UntouchedRouted(Untouched):
    """The same in a template with busses, groups and stems of your own."""
    flavor, layout = "returns", "shared"

    def setUp(self):
        super().setUp()
        for ask in ({"bus": "GUITARS", "rename": "STRINGS"}, {"bus": "BAND", "add": True}, {"bus": "BAND", "out": "3/4"}, {"group": "KEYS", "rename": "Team B"},
                    {"group": "Horns", "add": True, "to": "BAND"}, {"group": "CHOIR", "remove": True}):
            tools.edit_routing(self.template.parent, ask)
        told = json.loads((self.template.parent / "groups.json").read_text())
        (self.template.parent / "groups.json").write_text(json.dumps({**told, "stems": {"Loop": "Horns"}}))

    def test_sync_equals_a_fresh_build(self, rounds=4, seed=24):
        rng, done = random.Random(seed), 0
        als, lines = self.make("Ant\nCat"), ["Ant", "Cat"]
        live = self.open(als)
        home = lambda name: next(live.name(g) for t in live.tracks if live.name(t) == name and next(t.iter("AudioClip"), None) is not None for g in live.tracks if g.get("Id") == live.parent(t))
        self.assertEqual((home("Loop"), home("Keys 1"), home("Bass")), ("Horns", "Team B", "BASS"))
        self.assertEqual(session_busses.Busses(live).now()["Horns"], "BAND")
        for _ in range(rounds):
            lines = rng.sample(lines, len(lines)) if rng.random() < .4 else [*lines, random_line(rng)][-4:]
            text = "\n".join(lines)
            with self.subTest(text=text):
                try:
                    fresh = self.make(text)
                except sb.BuildError:
                    continue
                self.assertIn("notes", self.sync(als, text))
                self.assert_same_set(als, fresh)
                done += 1
        self.assertGreater(done, 1)


if __name__ == "__main__":
    unittest.main()
