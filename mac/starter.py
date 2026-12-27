#!/usr/bin/env python3
"""Make the template that new people start with: app/starter/template.als and the sound its one clip plays.

    python3 mac/starter.py <a set without clips, saved by Live> <a set with an audio clip and a MIDI clip>

It keeps only what Live itself puts in every set. Names, volumes, buses, mappings, devices, sounds and what other
apps stored in the set are taken out or put back to how Live has them in a new set, and it prints every word that's left.
"""
import collections
import copy
import gzip
import re
import sys
import wave
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import session_builder as sb  # noqa: E402
from session_builder import val  # noqa: E402

# (name, colour, how it's called in the set it comes from, the tracks in it)
TRACKS = [
    ("Click +CLICK", 13, "Click Track", ()), ("Guide +GUIDE", 13, "Guide", ()), ("TEMPO", 56, "TEMPO", ()), ("SECTIONS", 56, "SECTIONS", ()),
    ("DRUMS", 14, "DRUMS", ("Drums", "Aux Drums", "Perc", "Loop")), ("BASS", 2, "BASS", ("Bass", "Synth Bass")),
    ("ACOUSTIC", 20, "AG", ("AG 1", "AG 2")), ("ELECTRIC", 9, "EGS", ("EG 1", "EG 2", "EG 3", "EG 4")),
    ("KEYS", 19, "KEYS", ("Piano", "Organ", "Keys 1", "Keys 2")), ("SYNTH", 1, "SYNTH/ARP", ("Synth Pad", "Synth Lead", "Arp", "Strings")),
    ("FX", 5, "FXs", ("FX", "Synth Loop")), ("VOCALS", 17, "VOCALS", ("BGVS", "Vox FX")), ("CHOIR", 16, "CHOIR", ("Choir",)), ("STEM", 8, "STEM", ())]
BUSES = [("CLICK", 13, "CLICK"), ("GUIDE", 13, "GUIDE")]


def named(track):
    own = track.find("Name/UserName")
    return own.get("Value") if own is not None else ""


def call(track, name, shown=None):
    val(track, "Name/UserName", name)
    val(track, "Name/EffectiveName", shown or name)
    val(track, "Name/Annotation", "")
    val(track, "Name/MemorizedFirstClipName", "")


def plain(track, buses):
    """As Live makes a new one: 0 dB, in the middle, nothing on it."""
    for path in ("AutomationEnvelopes/Envelopes", "DeviceChain/DeviceChain/Devices", "TakeLanes/TakeLanes"):
        for box in track.findall(path):
            for el in list(box):
                box.remove(el)
    for box in [*track.iter("Events"), *track.iterfind("DeviceChain/MainSequencer/ClipSlotList/ClipSlot/ClipSlot/Value")]:
        for el in [x for x in box if x.tag in ("AudioClip", "MidiClip")]:
            box.remove(el)
    for path, value in (("DeviceChain/Mixer/Volume/Manual", 1), ("DeviceChain/Mixer/Pan/Manual", 0), ("DeviceChain/Mixer/Speaker/Manual", True),
                        ("DeviceChain/Mixer/SoloSink", False), ("TrackDelay/Value", 0), ("LinkedTrackGroupId", -1), ("Freeze", False)):
        val(track, path, value)
    for path, value in (("Target", "AudioIn/External/S0"), ("UpperDisplayString", "Ext. In"), ("LowerDisplayString", "1/2")):
        val(track, f"DeviceChain/AudioInputRouting/{path}", value)
    for path, value in (("Target", "MidiOut/None"), ("UpperDisplayString", "None"), ("LowerDisplayString", "")):
        val(track, f"DeviceChain/MidiOutputRouting/{path}", value)
    for box in [*track.iterfind("DeviceChain/Mixer/Sends"), *track.iterfind("Mixer/Sends")]:
        keep_only(box, buses)


def keep_only(box, places):
    for i, el in reversed(list(enumerate(box))):
        if i not in places:
            box.remove(el)
    for i, el in enumerate(box):
        el.set("Id", str(i))


def goes_to(track, target, upper, lower=""):
    for path, value in (("Target", target), ("UpperDisplayString", upper), ("LowerDisplayString", lower)):
        val(track, f"DeviceChain/AudioOutputRouting/{path}", value)


def make(bare, clips, out):
    root = ET.fromstring(gzip.decompress(bare.read_bytes()))
    live = root.find("LiveSet")
    tracks, had = live.find("Tracks"), list(live.find("Tracks"))
    returns = [t for t in had if t.tag == "ReturnTrack"]
    buses = [next(i for i, t in enumerate(returns) if named(t) == was) for _, _, was in BUSES]
    everything = {t: [x for x in had if x.find("TrackGroupId") is not None and x.find("TrackGroupId").get("Value") == t.get("Id")] for t in had}
    kept = []
    for name, color, was, inside in TRACKS:
        top = next(t for t in had if named(t) == was)
        plain(top, buses)
        call(top, name)
        val(top, "Color", color)
        kept.append(top)
        sends = [x for x in top.iterfind("DeviceChain/Mixer/Sends/TrackSendHolder/Send/Manual")]
        for i, x in enumerate(sends):
            x.set("Value", "1" if (i, name) in ((0, "Click +CLICK"), (1, "Guide +GUIDE")) else sb.SEND_OFF)
        if name in ("Click +CLICK", "Guide +GUIDE", "TEMPO"):
            goes_to(top, "AudioOut/None", "Sends Only")
        else:
            goes_to(top, "AudioOut/Main", "Master")
        for t, called in zip(everything[top], inside):
            plain(t, buses)
            call(t, called)
            val(t, "Color", color)
            goes_to(t, "AudioOut/GroupTrack", "Group")
            for x in t.iterfind("DeviceChain/Mixer/Sends/TrackSendHolder/Send/Manual"):
                x.set("Value", sb.SEND_OFF)
            kept.append(t)
        assert len(everything[top]) >= len(inside), name
    for k, (i, (name, color, _)) in enumerate(zip(buses, BUSES)):
        plain(returns[i], buses)
        call(returns[i], name, f"{'AB'[k]}-{name}")
        val(returns[i], "Color", color)
        goes_to(returns[i], "AudioOut/Main", "Master")
        for x in returns[i].iter("Send"):
            val(x, "Manual", sb.SEND_OFF)
        kept.append(returns[i])
    for t in had:
        tracks.remove(t)
    tracks.extend(kept)
    keep_only(live.find("SendsPre"), buses)
    for el in live.find("SendsPre"):
        el.set("Value", "false")
    # The rest of the set
    main = live.find("MainTrack")
    for name, value in (("Tempo", 120), ("TimeSignature", 201)):       # 201 is 4/4
        param = main.find(f"DeviceChain/Mixer/{name}")
        val(param, "Manual", value)
        for env in main.iterfind("AutomationEnvelopes/Envelopes/AutomationEnvelope"):
            if env.find("EnvelopeTarget/PointeeId").get("Value") == param.find("AutomationTarget").get("Id"):
                box = env.find("Automation/Events")
                for el in list(box)[1:]:
                    box.remove(el)
                box[0].set("Value", str(value))
    for main in [x for x in (live.find("MainTrack"), live.find("PreHearTrack")) if x is not None]:
        for path in ("AutomationEnvelopes/Envelopes", "DeviceChain/DeviceChain/Devices"):
            for box in main.findall(path):
                for el in list(box):
                    if path.endswith("Devices") or el.find("EnvelopeTarget/PointeeId") is None:
                        box.remove(el)
        val(main, "DeviceChain/Mixer/Volume/Manual", 1)
        val(main, "DeviceChain/Mixer/Pan/Manual", 0)
        goes_to(main, "AudioOut/External/S0", "Ext. Out", "1/2")
    for path in ("Locators/Locators", "GroovePool/Grooves", "DetailClipKeyMidis", "LinkedTrackGroups", "TuningSystems", "SignalModulations"):
        for box in live.findall(path):
            for el in list(box):
                box.remove(el)
    for path, value in (("Transport/LoopOn", False), ("Transport/LoopStart", 0), ("Transport/LoopLength", 16), ("Transport/CurrentTime", 0),
                        ("Transport/PunchIn", False), ("Transport/PunchOut", False), ("HighlightedTrackIndex", 0), ("Annotation", ""),
                        ("SmpteFormat", 0), ("AutomationMode", False), ("ArrangementOverdub", False)):
        val(live, path, value)
    for scene in live.iterfind("Scenes/Scene"):
        for path, value in (("Name", ""), ("Annotation", ""), ("Color", -1), ("Tempo", 120), ("IsTempoEnabled", False), ("IsTimeSignatureEnabled", False)):
            val(scene, path, value)
    for parent in list(root.iter()):
        for el in list(parent):
            if el.tag.endswith("KeyMidi") and el.find("PersistentKeyString") is not None:
                parent.remove(el)
    for el in root.iter("ViewData"):
        el.set("Value", "{}")
    # One clip of each kind, for the builder to copy
    lent = ET.fromstring(gzip.decompress(clips.read_bytes()))
    audio = copy.deepcopy(next(c for c in lent.iter("AudioClip") if c.get("Time") is not None))
    midi = copy.deepcopy(next(lent.iter("MidiClip")))
    wav = out / "Samples" / "Stem.wav"
    wav.parent.mkdir(parents=True, exist_ok=True)
    seconds, rate = 2, 48000
    with wave.open(str(wav), "wb") as w:             # silence, so it's never heard
        w.setparams((1, 2, rate, 0, "NONE", ""))
        w.writeframes(bytes(2 * rate * seconds))
    for c, name in ((audio, "Leave this clip here"), (midi, "Leave this clip here")):
        c.set("Id", "0")
        c.set("Time", "0")
        for path, value in (("CurrentStart", 0), ("CurrentEnd", 4), ("Loop/LoopStart", 0), ("Loop/LoopEnd", 4), ("Loop/StartRelative", 0), ("Loop/LoopOn", False),
                            ("Loop/OutMarker", 4), ("Loop/HiddenLoopStart", 0), ("Loop/HiddenLoopEnd", 4), ("Name", name), ("Annotation", ""), ("Color", 8),
                            ("Disabled", c is audio), ("ScrollerTimePreserver/LeftTime", 0), ("ScrollerTimePreserver/RightTime", 4), ("GrooveSettings/GrooveId", -1),
                            ("PitchCoarse", 0), ("PitchFine", 0), ("SampleVolume", 1), ("TakeId", 1), ("ScaleInformation/Root", 0), ("ScaleInformation/Name", 0),
                            ("TimeSelection/AnchorTime", 0), ("TimeSelection/OtherTime", 0), ("IsSongTempoLeader", False)):
            val(c, path, value)
        for path in ("Envelopes/Envelopes", "SavedWarpMarkersForStretched", "Onsets/UserOnsets", "WarpMarkers", "Notes/KeyTracks", "Notes/PerNoteEventStore/EventLists"):
            for box in c.findall(path):
                for el in list(box):
                    box.remove(el)
    ET.SubElement(audio.find("WarpMarkers"), "WarpMarker", Id="0", SecTime="0", BeatTime="0")
    ET.SubElement(audio.find("WarpMarkers"), "WarpMarker", Id="1", SecTime="2", BeatTime="4")
    ref = audio.find("SampleRef/FileRef")
    for path, value in (("RelativePathType", 3), ("RelativePath", "Samples/Stem.wav"), ("Path", ""), ("Type", 1), ("LivePackName", ""), ("LivePackId", ""),
                        ("OriginalFileSize", wav.stat().st_size), ("OriginalCrc", 0), ("SourceHint", "")):
        val(ref, path, value)
    for path, value in (("LastModDate", 0), ("DefaultDuration", seconds * rate), ("DefaultSampleRate", rate)):
        val(audio, f"SampleRef/{path}", value)
    for box in audio.findall("SampleRef/SourceContext"):
        for el in list(box):
            box.remove(el)
    stem = next(t for t in kept if named(t) == "STEM")
    sections = next(t for t in kept if named(t) == "SECTIONS")
    sb.LiveSet.events(stem).append(audio)
    sections.find("DeviceChain/MainSequencer/ClipTimeable/ArrangerAutomation/Events").append(midi)
    ET.indent(root, "\t")
    # The same bytes every time
    with open(out / "template.als", "wb") as f, gzip.GzipFile(filename="", mode="wb", fileobj=f, mtime=0) as z:
        z.write(b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root))
    said = collections.Counter()
    for el in root.iter():
        for key, value in el.attrib.items():
            if value and value not in ("true", "false", "{}") and not re.fullmatch(r"-?[\d.]+(e[-+]?\d+)?", value) and el.tag != "NamedRemoteableKeyMidi":
                said[f"{el.tag} {key}: {value}"] += 1
    return said


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    to = HERE.parent / "app" / "starter"
    for line, n in sorted(make(Path(sys.argv[1]), Path(sys.argv[2]), to).items()):
        print(n, line)
    print("Tracks:", len(sb.LiveSet(to / "template.als").tracks))
