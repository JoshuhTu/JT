"""How the groups of a template get to your outputs: straight, through return tracks, or through audio tracks.

A bus is one place for what belongs together, like DRUMS and percussion, with one fader and one spot for effects.
With return tracks every group is sent to its bus. With audio tracks the group plays into one, and those are
together in a group called BUSSES. `change` turns a template from any of the three into any other.
"""
import copy
import math
import re

import session_builder as sb
from session_loops import lane_in
from session_sync import value

KINDS = ("group", "returns", "audio")
NAMES = ("DRUMS", "GUITARS", "KEYS", "VOX", "DRONES")
TOOLS = ("CLICK", "GUIDE")          # these have a bus whatever you pick, so nobody hears them by accident
COLORS = {"DRUMS": 14, "BASS": 2, "GUITARS": 9, "KEYS": 19, "VOX": 17, "DRONES": 42, "CLICK": 13, "GUIDE": 13}
KINDS_OF = {"drums": "DRUMS", "percussion": "DRUMS", "bass": "GUITARS", "acoustic": "GUITARS", "electric": "GUITARS", "keys": "KEYS", "synth": "KEYS",
            "strings": "KEYS", "brass": "KEYS", "fx": "KEYS", "vocals": "VOX", "choir": "VOX"}
LANES_OF = {"perc": "DRUMS", "loops": "KEYS", "drones": "DRONES", "textures": "DRONES", "arps": "KEYS", "strings": "KEYS", "vox": "VOX", "fx": "KEYS"}
OUT = "DeviceChain/AudioOutputRouting"
SENDS = "DeviceChain/Mixer/Sends"
LETTERS = "ABCDEFGHIJKL"            # Live has room for twelve return tracks
FULL = 0.7                          # a send this far up is how a track gets to its bus, and not a bit of reverb
OUTPUTS = 64                        # as many as the page lets you pick from, one by one or as a pair
MIXER = ("DeviceChain/Mixer/Volume/Manual", "DeviceChain/Mixer/Pan/Manual", "DeviceChain/Mixer/Speaker/Manual")


def usual(name):
    """The bus for a group with this name."""
    lane = lane_in(name) if name.islower() else ""
    return LANES_OF.get(lane) or KINDS_OF.get(sb.family(name)) or "KEYS"


def bare_name(name):
    """What a return track is called without the letter Live puts in front."""
    return re.sub(r"^[A-L]-", "", name).strip()


def good_name(name, what):
    """A name for a bus or a group. A song's text uses these signs, so they can't be in one."""
    name = re.sub(r"\s+", " ", str(name)).strip()
    if not name or len(name) > 60 or re.search(r"[;=>|#]", name) or name.lower() == sb.NO_GROUP or name.upper() == sb.BUSSES:
        raise sb.BuildError(f"Give the {what} another name, without any of these: ; = > | #" if name else f"Give the {what} a name first.")
    return name


class Busses:
    """The busses of a template that's open, to look at or to change."""

    def __init__(self, job):
        self.job, self.tracks, self.live = job, job.tracks, job.live
        self.home = next((g for g in self.tracks.findall("GroupTrack") if job.name(g).strip().upper() == sb.BUSSES), None)

    def returns(self):
        return self.tracks.findall("ReturnTrack")

    def called(self, track):
        return bare_name(value(track, "Name/UserName") or self.job.name(track))

    def sends(self, track):
        return track.findall(f"{SENDS}/TrackSendHolder/Send/Manual")

    def inside(self):
        """The audio tracks that are busses."""
        return [] if self.home is None else [t for t in self.tracks.findall("AudioTrack") if self.job.parent(t) == self.home.get("Id")]

    def bus_of(self, track):
        """The bus a track or group goes to now, or None."""
        target = value(track, f"{OUT}/Target")
        m = re.match(r"AudioOut/Track\.(\d+)/", target)
        if m:
            return next((t for t in self.tracks if t.get("Id") == m[1] and t.tag == "AudioTrack"), None)
        up = [k for k, x in enumerate(self.sends(track)) if float(x.get("Value")) > FULL]
        return self.returns()[up[0]] if target == "AudioOut/None" and len(up) == 1 and up[0] < len(self.returns()) else None

    def groups(self):
        """The groups that a bus is for: a song's stems, and what you play live."""
        return [g for g in self.tracks.findall("GroupTrack") if g is not self.home and self.job.parent(g) == "-1" and not self.job.is_tool(g)]

    def tools(self):
        """The click, the guide and what else has a bus of its own already."""
        groups = self.groups()
        return [t for t in self.tracks if t.tag != "ReturnTrack" and t is not self.home and self.job.parent(t) == "-1" and not any(t is g for g in groups)
                and self.bus_of(t) is not None and not sb.is_timecode(self.job.name(t))]

    def straight(self, track):
        """Whether it plays to Main or to an output of its own, without a bus."""
        return re.match(r"AudioOut/(Main$|Master$|External/)", value(track, f"{OUT}/Target")) is not None

    def kind(self):
        """Which of the three it is now, going by the groups that have a bus. '' when it's a mix of your own."""
        found = {(lambda bus: "" if bus is None else "returns" if bus.tag == "ReturnTrack" else "audio")(self.bus_of(g)) for g in self.groups() if not self.straight(g)}
        return found.pop() if len(found) == 1 else "" if found else "group"

    def now(self):
        """{group: its bus}, with the usual one for groups that have none."""
        return {self.job.name(g): self.called(bus) if bus is not None else usual(self.job.name(g)) for g in self.groups() for bus in [self.bus_of(g)]}

    def every(self):
        """All the busses there are, but not the one for timecode: return tracks, and the audio tracks in BUSSES."""
        return self.inside() + [t for t in self.returns() if not sb.is_timecode(self.called(t))]

    def shown(self):
        """The busses as the window lists them: [{name, kind, feeds, tools, out, spare}]. A spare one can go once nothing plays into it."""
        at = [(self.job.name(t), self.bus_of(t), tool) for some, tool in ((self.groups(), False), (self.tools(), True)) for t in some]
        return [{"name": self.called(b), "kind": "returns" if b.tag == "ReturnTrack" else "audio", "out": self.out_of(b), "color": int(value(b, "Color") or 13), "level": self.level(b),
                 "feeds": [n for n, to, tool in at if to is b and not tool], "tools": [n for n, to, tool in at if to is b and tool], "spare": self.spare(b, self.groups() + self.tools())}
                for b in self.every()]

    def rows(self):
        """The groups as the window lists them: [{name, bus, out, level}]. `out` only says something when they have no bus."""
        return [{"name": self.job.name(g), "bus": self.called(bus) if bus is not None else "", "out": self.out_of(g), "level": self.level(g)} for g in self.groups() for bus in [self.bus_of(g)]]

    def names(self):
        """The busses to pick from: the ones you have, and the usual ones."""
        kind = self.kind()
        here = list(dict.fromkeys([*self.now().values(), *(self.called(b) for b in self.every() if kind != "group" and not self.tools_only(b)
                                                           and (b.tag == "ReturnTrack") == (kind != "audio"))]))
        return here + [n for n in NAMES if not any(x.upper().rstrip("S") == n.rstrip("S") for x in here)]

    # ---- changing them

    def change(self, kind, want=None):
        """`want` is {group: bus} where you want another one than usual, or '' for straight out. A group that plays straight
        out while others have a bus stays that way."""
        groups, tools, want, was = self.groups(), self.tools(), want or {}, self.kind()
        free = [g for g in groups if kind != "group" and not want.get(self.job.name(g), "" if was in KINDS[1:] and self.straight(g) else "bus")]
        had = [b for b in dict.fromkeys(self.bus_of(t) for t in groups + tools) if b is not None]
        old = {self.called(b).upper(): b for b in had}
        plan = [(t, self.called(self.bus_of(t))) for t in tools]
        if kind != "group":
            now = self.now()
            plan += [(g, (want.get(self.job.name(g)) or now[self.job.name(g)]).strip()) for g in groups if not any(g is f for f in free)]
        else:
            for g in groups:
                self.leave(g)
                self.output(g, "AudioOut/Main", "Master")
        for g in free:
            if not self.straight(g):
                self.leave(g)
                self.output(g, "AudioOut/Main", "Master")
        by, places = "audio" if kind == "audio" else "returns", {}
        for name in dict.fromkeys(name for _, name in sorted(plan, key=lambda x: (x[1].upper() in TOOLS, 0))):
            places[name] = self.track_for(name, old.get(name.upper())) if by == "audio" else self.return_for(name, old.get(name.upper()))
        for track, name in plan:
            self.leave(track)
            if by == "audio":
                self.output(track, f"AudioOut/Track.{places[name].get('Id')}/TrackIn", self.job.name(places[name]), "Track In")
            else:
                self.output(track, "AudioOut/None", "Sends Only")
                at = next(k for k, t in enumerate(self.returns()) if t is places[name])
                self.sends(track)[at].set("Value", "1")
        if kind != was:                              # else you only moved a group, and may want the empty one
            self.clear([b for b in had if not any(b is p for p in places.values())])

    def send(self, want):
        """Some groups to another bus, or straight out with ''. The others stay where they are."""
        kind = self.kind()
        if kind == "group" and any(want.values()):
            to = {self.called(b).upper(): b for b in self.every()}.get(next(v for v in want.values() if v).strip().upper())
            kind = "audio" if to is not None and to.tag != "ReturnTrack" else "returns"
            want = {**{self.job.name(g): "" for g in self.groups()}, **want}
        if not kind:
            raise sb.BuildError("Pick return tracks or audio tracks first, so there's a bus to send it to.")
        if kind != "group":
            self.change(kind, want)

    # ---- one bus at a time

    def find(self, name):
        found = next((b for b in self.every() if self.called(b).upper() == str(name).strip().upper()), None)
        if found is None:
            raise sb.BuildError(f"There's no bus called {name} in your template any more.")
        return found

    def fresh(self, name, but=None):
        """This name, when it can be one for a bus."""
        name = good_name(name, "bus")
        if any(b is not but and self.called(b).upper() == name.upper() for b in [*self.every(), *self.returns()]):
            raise sb.BuildError(f"There's already a bus called {name}.")
        if sb.is_timecode(name):
            raise sb.BuildError("The bus for timecode comes by itself when you turn timecode on.")
        return name

    def rename(self, old, new):
        bus = self.find(old)
        new = self.fresh(new, bus)
        at = next((k for k, t in enumerate(self.returns()) if t is bus), None)
        sb.val(bus, "Name/UserName", new)
        sb.val(bus, "Name/EffectiveName", new if at is None else f"{LETTERS[at]}-{new}")
        for t in self.tracks:                        # what Live shows on the tracks that play into it
            if at is None and value(t, f"{OUT}/Target").startswith(f"AudioOut/Track.{bus.get('Id')}/"):
                sb.val(t, f"{OUT}/UpperDisplayString", new)

    def add(self, name):
        """A new bus of the kind you use now, for you to send groups to."""
        name = self.fresh(name)
        return self.track_for(name, None) if self.kind() == "audio" else self.return_for(name, None)

    def tools_only(self, bus):
        """Whether only the click, the guide or the like play into this one."""
        return any(self.bus_of(t) is bus for t in self.tools()) and not any(self.bus_of(g) is bus for g in self.groups())

    def spare(self, bus, but=()):
        """Whether it can go: nothing plays into it, not even a little, and there are no effects on it. `but` are tracks that don't count when it's their bus."""
        tracks = [t for t in self.tracks if t is not bus and not (any(t is x for x in but) and self.bus_of(t) is bus)]
        if any(self.bus_of(t) is bus for t in tracks) or len(bus.findall("DeviceChain/DeviceChain/Devices/*")):
            return False
        at = next((k for k, t in enumerate(self.returns()) if t is bus), None)
        return at is None or not any(float(self.sends(t)[at].get("Value")) > .0004 for t in tracks if at < len(self.sends(t)))

    def remove(self, name):
        bus = self.find(name)
        if not self.spare(bus):
            raise sb.BuildError(f"{self.called(bus)} is still in use. Move its groups to another bus, and take its effects off in Ableton first.")
        self.clear([bus])

    def out_of(self, bus):
        """Where a bus plays: 'Main', one output like '3', a pair of them like '3/4', or what Live calls the place."""
        target = value(bus, f"{OUT}/Target")
        own = re.fullmatch(r"AudioOut/External/([MS])(\d+)", target)
        if own:
            n = int(own[2])
            return str(n + 1) if own[1] == "M" else f"{n * 2 + 1}/{n * 2 + 2}"
        return "Main" if target in ("AudioOut/Main", "AudioOut/Master", "AudioOut/GroupTrack") else \
            " ".join(filter(None, (value(bus, f"{OUT}/{x}") for x in ("UpperDisplayString", "LowerDisplayString")))) or "Nowhere"

    def send_out(self, bus, out):
        """Have a bus, or a group that plays straight out, play to 'Main', to one output or to a pair of them."""
        own = re.fullmatch(r"(\d{1,2})(?:/(\d{1,2}))?", str(out))
        one, two = (int(own[1]), int(own[2] or 0)) if own else (0, 0)
        if out == "Main":
            self.output(bus, *(("AudioOut/GroupTrack", "Group") if self.job.parent(bus) != "-1" else ("AudioOut/Main", "Master")))
        elif own and not two and 1 <= one <= OUTPUTS:
            self.output(bus, f"AudioOut/External/M{one - 1}", "Ext. Out", str(one))
        elif own and one % 2 and two == one + 1 <= OUTPUTS:
            self.output(bus, f"AudioOut/External/S{one // 2}", "Ext. Out", f"{one}/{two}")
        else:
            raise sb.BuildError("I don't know that output.")

    def level(self, track):
        """How loud a track is, in dB. None when its fader is all the way down."""
        at = float(value(track, MIXER[0]) or 1)
        return round(20 * math.log10(at), 1) if at > .0004 else None

    def set_level(self, track, db):
        if db is not None and (isinstance(db, bool) or not isinstance(db, (int, float)) or not -70 <= db <= 6):
            raise sb.BuildError("A fader goes from silent up to 6 dB.")
        sb.val(track, MIXER[0], sb.SEND_OFF if db is None or db <= -68 else round(10 ** (db / 20), 7))

    def group(self, name):
        found = next((g for g in self.groups() if self.job.name(g) == name), None)
        if found is None:
            raise sb.BuildError(f"There's no group called {name} in your template any more.")
        return found

    def output(self, track, target, upper, lower=""):
        for path, v in (("Target", target), ("UpperDisplayString", upper), ("LowerDisplayString", lower)):
            sb.val(track, f"{OUT}/{path}", v)

    def leave(self, track):
        """Take a track off its bus."""
        bus = self.bus_of(track)
        if bus is not None and bus.tag == "ReturnTrack":
            self.sends(track)[next(k for k, t in enumerate(self.returns()) if t is bus)].set("Value", sb.SEND_OFF)

    def take(self, bus, old):
        """What you had on the old bus comes along: its effects, fader and color."""
        if old is None or old is bus:
            return
        there, here = bus.find("DeviceChain/DeviceChain/Devices"), old.find("DeviceChain/DeviceChain/Devices")
        if there is not None and here is not None:
            for el in list(here):
                here.remove(el)
                there.append(el)
        for path in (*MIXER, "Color"):
            if old.find(path) is not None:
                sb.val(bus, path, value(old, path))
        for end in ("Target", "UpperDisplayString", "LowerDisplayString"):
            if value(old, f"{OUT}/Target").startswith("AudioOut/External"):       # an output of its own on your interface
                sb.val(bus, f"{OUT}/{end}", value(old, f"{OUT}/{end}"))

    def track_for(self, name, old):
        """The audio track that's this bus."""
        found = next((t for t in self.inside() if self.called(t).upper() == name.upper()), None)
        if found is not None:
            return found
        job, every = self.job, [t for t in self.tracks if t.tag != "ReturnTrack"]
        inner = next((t for t in self.tracks.findall("AudioTrack") if value(t, f"{OUT}/Target") == "AudioOut/GroupTrack" and not job.is_tool(t)), None)
        if self.home is None:
            like = self.groups()
            if not like or inner is None:
                raise sb.BuildError("There's no group in your template to copy. Make one in Ableton first, then set up busses.")
            self.home = job.clone(like[0], sb.BUSSES, every[-1])
            for send in self.home.iter("Send"):
                sb.val(send, "Manual", sb.SEND_OFF)
            for path, v in (*((p, x) for p, x in zip(MIXER, (1, 0, True))), ("Color", 13), ("TrackUnfolded", True)):
                sb.val(self.home, path, v)
            self.output(self.home, "AudioOut/Main", "Master")
        t = job.clone(inner, name, (self.inside() or [self.home])[-1])
        job.quiet(t)
        for path, v in (("TrackGroupId", self.home.get("Id")), ("Color", COLORS.get(name.upper(), 13)), ("DeviceChain/MainSequencer/MonitoringEnum", 0),      # always in
                        ("DeviceChain/AudioInputRouting/Target", "AudioIn/None"), ("DeviceChain/AudioInputRouting/UpperDisplayString", "No Input"),
                        ("DeviceChain/AudioInputRouting/LowerDisplayString", "")):
            sb.val(t, path, v)
        self.take(t, old)
        return t

    def return_for(self, name, old):
        """The return track that's this bus."""
        found = next((t for t in self.returns() if self.called(t).upper() == name.upper()), None)
        if found is None:
            found = self.add_return(name)
            self.take(found, old)
        return found

    def add_return(self, name):
        """A new return track. Every track gets a send for it."""
        job, returns, pre = self.job, self.returns(), self.live.find("SendsPre")
        homes = [t.find(SENDS) for t in self.tracks]
        if len(returns) >= len(LETTERS):
            raise sb.BuildError("Live has room for 12 return tracks, and your template has them all. Take one out, or use audio tracks for the busses.")
        if pre is None or len(pre) != len(returns) or any(h is None or len(h) != len(returns) for h in homes):
            raise sb.BuildError("The sends in your template aren't laid out the way I expect. Save it once from Live 12, then try again.")
        lent = None
        if not returns:                              # the starter always has some
            lent = job.lent()
            if lent is None:
                raise sb.BuildError("There's no return track in your template to copy. Add one in Ableton, save it, then try again.")
        like = returns[-1] if returns else lent.find("LiveSet/Tracks/ReturnTrack")
        for home in (*homes, pre):
            more = copy.deepcopy(home[-1] if len(home) else like.find(SENDS)[-1] if home is not pre else lent.find("LiveSet/SendsPre")[-1])
            more.set("Id", str(1 + max((int(x.get("Id")) for x in home), default=-1)))
            for el in list(more.iter()):
                if sb.is_pointee(el):
                    el.set("Id", str(job.new_id()))
                for key in el.findall("KeyMidi"):
                    el.remove(key)
            if home is pre:
                more.set("Value", "false")
            else:
                sb.val(more, "Send/Manual", sb.SEND_OFF)
            home.append(more)
        bus = copy.deepcopy(like)
        bus.set("Id", str(job.new_id()))
        moved = {}
        for el in list(bus.iter()):
            if sb.is_pointee(el):
                moved[el.get("Id")] = str(job.new_id())
                el.set("Id", moved[el.get("Id")])
            for key in el.findall("KeyMidi"):
                el.remove(key)
        for path in ("AutomationEnvelopes/Envelopes", "DeviceChain/DeviceChain/Devices"):
            for box in bus.findall(path):
                for el in list(box):
                    box.remove(el)
        sends = bus.find(SENDS)
        while len(sends) > len(returns) + 1:         # one from the starter has as many as it had there
            sends.remove(sends[-1])
        if not returns:
            rows = len(self.live.findall("Scenes/Scene"))
            for slots in [*bus.iter("ClipSlotList"), *bus.iter("Slots")]:
                for el in list(slots)[rows:]:
                    slots.remove(el)
                while len(slots) and len(slots) < rows:
                    more = copy.deepcopy(slots[-1])
                    more.set("Id", str(len(slots)))
                    slots.append(more)
        for path, v in (("Name/EffectiveName", f"{LETTERS[len(returns)]}-{name}"), ("Name/UserName", name), ("Name/Annotation", ""),
                        ("Color", COLORS.get(name.upper(), 13)), *zip(MIXER, (1, 0, True)), ("DeviceChain/Mixer/SoloSink", False)):
            sb.val(bus, path, v)
        for x in self.sends(bus):
            x.set("Value", sb.SEND_OFF)
        self.output(bus, "AudioOut/Main", "Master")
        self.tracks.insert(list(self.tracks).index(returns[-1]) + 1 if returns else len(self.tracks), bus)
        return bus

    def clear(self, spare):
        """Take out busses that nothing goes to anymore."""
        for bus in spare:
            if not self.spare(bus):
                continue
            if bus.tag != "ReturnTrack":
                self.tracks.remove(bus)
                continue
            at = next(k for k, t in enumerate(self.returns()) if t is bus)
            self.tracks.remove(bus)
            for home in (*(t.find(SENDS) for t in self.tracks), self.live.find("SendsPre")):
                home.remove(home[at])
                for k, el in enumerate(home):
                    el.set("Id", str(k))
            for k, t in enumerate(self.returns()):
                sb.val(t, "Name/EffectiveName", f"{LETTERS[k]}-{self.called(t)}")
        if self.home is not None and not self.inside():
            self.tracks.remove(self.home)
            self.home = None
