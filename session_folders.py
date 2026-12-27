"""A set where each song has a group of its own, named after it, with its tracks inside. Used by session_builder.py.

Usually every song in a setlist plays on the same tracks, the template's own. Here the template's tracks are only the
model: each song gets copies of the ones it needs, with their effects and faders, in its own color. The click, the
guide, the sections and the groups you play live from are still there once, for all songs.
"""
from collections import Counter

import session_builder as sb
import session_busses
from session_loops import CALLED
from session_sync import value

LAYOUT = "songs"                 # what a set's record calls it
OUT, MIXER = session_busses.OUT, session_busses.MIXER
COLORS = (9, 15, 19, 24, 20, 12, 17, 14, 22, 26, 2, 25)      # far apart next to each other
MAIN = ("AudioOut/Main", "AudioOut/Master")
LANES = {name for names in CALLED.values() for name in names.split()}


class Folders:
    """The songs' groups in a set. `model` is the template that their tracks are copied from."""

    def __init__(self, live, model=None):
        self.live, self.model = live, model or live
        self.title = ""                              # the song that's going in
        self.where, self.made, self.copies = {}, [], []      # {title: its group}, the new groups, and the tracks that are like the template's

    def enter(self, title):
        self.title = title

    def recognise(self, title, tracks):
        """In a set you've changed, a song's group is the one most of its tracks are in, whatever you call it now."""
        homes = Counter(self.live.parent(t) for t in tracks)
        found = next((g for number, _ in homes.most_common() for g in self.all() if g.get("Id") == number), None)
        if found is not None:
            self.where[title] = found

    # ---- the groups

    def places(self):
        """The groups of the template that aren't there to play live from."""
        return [g for g in self.live.groups() if self.live.name(g).strip().lower() not in LANES and self.live.parent(g) == "-1"]

    def all(self):
        """The songs' groups. In a set that was built before, that's any group you don't have in your template."""
        old = [] if self.model is self.live else [g for g in self.places() if self.model.named_group(self.live.name(g)) is None]
        return old + [g for g in self.made if any(g is t for t in self.live.tracks)]

    def called(self, title):
        return next((g for g in self.all() if self.live.name(g).strip() == title.strip()), None)

    def folder(self):
        """This song's group, or a new one."""
        found = self.of(self.title)
        if found is None:
            found = self.where[self.title] = self.make()
        return found

    def of(self, title):
        found = self.where.get(title)
        return found if any(found is g for g in self.all()) else self.called(title)

    def block(self, group):
        """A group and everything in it."""
        inside = [group]
        for t in self.live.tracks:
            if t is not group and any(self.live.parent(t) == g.get("Id") for g in inside):
                inside.append(t)
        return inside

    def make(self):
        live, model = self.live, self.model
        like, used = next(iter(model.groups()), None), [int(value(g, "Color", "0")) for g in self.all()]
        if like is None:
            raise sb.BuildError("Your template has no group to copy, so I can't make one for each song. Make a group in Ableton first, "
                                "or have your songs share their tracks.")
        g = live.taken_over(like, model)
        for box in g.findall("DeviceChain/DeviceChain/Devices"):
            for el in list(box):
                box.remove(el)
        for send in g.iter("Send"):
            sb.val(send, "Manual", sb.SEND_OFF)
        for path, v in (("Name/EffectiveName", self.title), ("Name/UserName", self.title), ("Name/Annotation", ""), ("TrackGroupId", -1), ("TrackUnfolded", False),
                        ("Color", next((c for c in COLORS if c not in used), COLORS[len(used) % len(COLORS)])), *zip(MIXER, (1, 0, True)), ("DeviceChain/Mixer/SoloSink", False)):
            sb.val(g, path, v)
        self.output(g, MAIN[0], "Master")
        every, last, first = list(live.tracks), self.all()[-1:], self.places()[:1]
        spot = every.index(self.block(last[0])[-1]) + 1 if last else every.index(first[0]) if first else \
            next((k for k, t in enumerate(every) if t.tag == "ReturnTrack"), len(every))
        live.tracks.insert(spot, g)
        self.made.append(g)
        return g

    # ---- the tracks in them

    def track(self, label, taken=(), group="", midi=False):
        """The track for this name in the song's group, or a new one like the template's."""
        live, model = self.live, self.model
        home = live.homes.get(label)
        if home is not None and not any(home is other for other in taken):
            return home
        g = self.folder()
        inside = [t for t in live.tracks if live.parent(t) == g.get("Id") and t.tag == ("MidiTrack" if midi else "AudioTrack")]
        same = [t for t in inside if sb.track_key(live.name(t)) == sb.track_key(label)]
        for t in sorted(same, key=lambda t: sb.words(live.name(t)) != sb.words(label)):
            if not any(t is other for other in taken):
                return t
        asked, apart = model.asked(label, group)
        like = next((t for t in model.alike(label, asked, apart, midi) if not any(t is x for x in live.added)), None)
        if like is not None:
            name = model.name(like)
            t = live.taken_over(like, model)
            self.copies.append(t)
        else:
            name = label
            t = live.copied(live.midi_track() if midi else live.pattern, label)
            sb.val(t, "DeviceChain/Mixer/Speaker/Manual", True)
        if any(live.name(x) == name for x in inside):
            name = label
        for path, v in (("Name/EffectiveName", name), ("Name/UserName", name), ("TrackGroupId", g.get("Id")), ("Color", value(g, "Color"))):
            sb.val(t, path, v)
        place = asked
        if place is None and not apart:              # where the template has it, or would put it
            place = next((x for x in model.groups() if like is not None and x.get("Id") == model.parent(like)), None)
            place = model.home_group(sb.family(label)) if place is None else place
        self.follow(t, like, place)
        live.tracks.insert(list(live.tracks).index(self.block(g)[-1]) + 1, t)
        live.added.append(t)
        return t

    def output(self, track, target, upper, lower=""):
        for path, v in (("Target", target), ("UpperDisplayString", upper), ("LowerDisplayString", lower)):
            sb.val(track, f"{OUT}/{path}", v)

    def levels(self, track):
        """{return track: how much of this one goes there}"""
        returns = [session_busses.bare_name(self.model.name(t)) for t in self.model.tracks.findall("ReturnTrack")]
        return {n: float(x.get("Value")) for n, x in zip(returns, track.iterfind(f"{session_busses.SENDS}/TrackSendHolder/Send/Manual")) if float(x.get("Value")) > .0004}

    def bus(self, track):
        """The name of the bus a song's track plays into, or '' when it plays with its song's group."""
        found = session_busses.Busses(self.live).bus_of(track) if value(track, f"{OUT}/Target") != "AudioOut/GroupTrack" else None
        return session_busses.bare_name(self.live.name(found)) if found is not None else ""

    def along(self, track, like):
        """Have a track play into the same bus as another one."""
        self.output(track, *(value(like, f"{OUT}/{x}") for x in ("Target", "UpperDisplayString", "LowerDisplayString")))
        for x, y in zip(track.iterfind(f"{session_busses.SENDS}/TrackSendHolder/Send/Manual"), like.iterfind(f"{session_busses.SENDS}/TrackSendHolder/Send/Manual")):
            x.set("Value", y.get("Value"))

    def follow(self, track, like, place):
        """Have a track play where its group does in the template: straight out with the song's group, or to its bus."""
        source, up = like, self.levels(like) if like is not None else {}
        if place is not None and (like is None or value(like, f"{OUT}/Target") == "AudioOut/GroupTrack"):
            source, up = place, {**up, **self.levels(place)}
            down = float(value(place, MIXER[0], "1"))
            sb.val(track, MIXER[0], float(value(track, MIXER[0], "1")) * down if down != 1 else value(track, MIXER[0], "1"))
        here = [session_busses.bare_name(self.live.name(t)) for t in self.live.tracks.findall("ReturnTrack")]
        for name, x in zip(here, track.iterfind(f"{session_busses.SENDS}/TrackSendHolder/Send/Manual")):
            x.set("Value", f"{up[name]:.10g}" if name in up else sb.SEND_OFF)
        target = value(source, f"{OUT}/Target") if source is not None else MAIN[0]
        words = [value(source, f"{OUT}/{x}") for x in ("UpperDisplayString", "LowerDisplayString")] if source is not None else []
        if target.startswith("AudioOut/Track."):     # it has another number here
            bus = session_busses.Busses(self.model).bus_of(source)
            name = self.model.name(bus) if bus is not None else None
            bus = next((t for t in session_busses.Busses(self.live).inside() if self.live.name(t) == name), None)
            target = MAIN[0] if bus is None else f"AudioOut/Track.{bus.get('Id')}/TrackIn"
        if target in MAIN or target == "AudioOut/GroupTrack":
            self.output(track, "AudioOut/GroupTrack", "Group")
        else:
            self.output(track, target, *words)

    # ---- leaving nothing behind

    @staticmethod
    def bare(track):
        """An audio track that nothing is on, and that isn't there to play or sing into."""
        return track.tag == "AudioTrack" and not any(True for _ in track.iter("AudioClip")) and value(track, "DeviceChain/MainSequencer/MonitoringEnum", "1") != "0" \
            and value(track, "DeviceChain/MainSequencer/Recorder/IsArmed", "false") != "true"

    def clear(self):
        """Take out the template's own places for stems, which the songs have copies of now. Returns what to tell you."""
        live, lost = self.live, []
        for g in self.places():
            inside = self.block(g)[1:]
            known = sb.family(live.name(g)) or any(sb.family(live.name(t)) for t in inside)
            if not known or not all(self.bare(t) for t in inside):
                continue
            if g.find("DeviceChain/DeviceChain/Devices/*") is not None:
                lost.append(live.name(g))
            for t in [g, *inside]:
                live.tracks.remove(t)
        for t in [t for t in live.originals if live.parent(t) == "-1" and sb.kind(live.name(t)) == "stem" and sb.family(live.name(t)) and self.bare(t)]:
            if any(t is x for x in live.tracks):
                live.tracks.remove(t)
        gone = [t for t in live.originals if not any(t is x for x in live.tracks)]
        live.originals = [t for t in live.originals if not any(t is x for x in gone)]
        return [f"the effects on your {', '.join(lost)} group{'s' * (len(lost) > 1)} aren't in this set, because every song has its own group. "
                "Put them on a bus, and they'll work for every song."] if lost else []

    def settle(self, titles, gone=()):
        """After a sync: the groups are in the order of the songs, and empty ones go. Returns what to tell you."""
        live, told = self.live, []
        for g in self.made:
            if any(g is t for t in live.tracks) and len(self.block(g)) == 1:
                live.tracks.remove(g)
        for title in dict.fromkeys(gone):
            g = self.of(title) if title not in titles else None
            if g is not None and not any(el.tag in ("AudioClip", "MidiClip") for t in self.block(g) for el in t.iter()):
                for t in self.block(g):
                    live.tracks.remove(t)
                told.append(title)
        want = []
        for title in dict.fromkeys(titles):
            g = self.of(title)
            if g is not None and not any(g is x for x in want):
                want.append(g)
        every = list(live.tracks)
        if want != sorted(want, key=every.index):
            blocks = [self.block(g) for g in want]
            moving = [t for b in blocks for t in b]
            spot = min(every.index(t) for t in moving)
            rest = [t for t in every if not any(t is x for x in moving)]
            live.tracks[:] = rest[:spot] + moving + rest[spot:]
        return [f"the group{'s' * (len(told) > 1)} of {', '.join(told)} went too. The set from before is in Backup."] if told else []
