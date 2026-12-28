# Stage Session

Turns a folder of stems and a short text file into an Ableton Live set that is
marked up for AbleSet. It can also combine several songs into one setlist.

For each song it:

- puts every stem on its own track, matched by name to the tracks in your template
- adds AbleSet locators for the song (with its key and tempo), each section and the end
- adds a click and spoken section cues, with a count-in
- leads the tempo with a copy of the click on your `TEMPO` track, not automation
- warps every clip as Complex, so you can change the tempo later
- sets time signatures, and transposes everything except drums, percussion and plain `Loop` stems

> Built sets open in Live 12.4 with real stems, but haven't been tested in AbleSet yet. Listen through a set before you rely on it for a service or show.

## Stage Session, the Mac app

All of this is one Mac app, with its own window and nothing else to install. It needs
macOS 13 or later, and there's one download for Macs with an Apple chip and one for
Macs with an Intel processor. The sets it makes open in Ableton Live 12.4 or newer,
Standard or Suite.

1. Unzip it and drag **Stage Session** to Applications.
2. Open it. Apple doesn't know who made it yet, so your Mac says no the first time.
   Go to **System Settings › Privacy & Security**, scroll down and press **Open Anyway**.
3. **Set it up** makes a `Stage Session` folder in Music, with a complete starter
   template, and places for your songs and setlists. **Change…** puts it somewhere
   else. If you have a folder with `template.als` and `Songs` in it already, choose
   **I already have a folder…**. If you've used Session Builder, it suggests that one.
4. Open a song folder, or press **Make a practice song** to try everything first.

Everything stays in that folder as ordinary files. **Settings › Your sets** changes
the folder, or makes a new one. The three steps in the menu bar open the window or the
last set you built, and closing the window leaves the app there. **Stage Session ›
Quit** stops it.

The app has its own copy of the `session_….py` files and of Python, so replacing the
files in your folder doesn't change it. A new version is a new download.

### Keys

They work like Ableton's where the app does the same thing. Press `?` for the list.

| Key | What it does |
| --- | --- |
| Space, ⇧Space | Play from what you selected or stop, carry on from where it stopped |
| ← →, ↑ ↓ | Section before or after, track above or below. In Session it's the other way round |
| ⌥← ⌥→, ⌥↑ ⌥↓ | Move the section earlier or later, go to the song before or after |
| Return, Home | Play the selected section, go to the start |
| Tab, A, B, L | Switch between Arrangement and Session, Arrangement, both, loops |
| S, 0, U | Solo or mute the track, open or close its group |
| +, − | Zoom |
| C | Add a cue at the playhead |
| ⌘D, ⌘I, ⌘T | Duplicate the section, add an empty one, add a track |
| ⌘C, ⌘X, ⌘V | Copy, cut and paste a clip in Session View. ⌥ and drag copies it too |
| ⌘R, Delete | Rename, or take out, what you selected |
| ⌘Z, ⇧⌘Z | Undo, redo |
| R, Esc | Busses and routing, put away what you selected |
| ⌘S, ⌘B, ⌘F | Save, build, search |
| ⌘1, ⌘2, ⌘3, ⌘, | Songs, Setlist, Template, Settings |

### Where things are

The panel under a song or a setlist only opens when you pick a section, a track or a
clip. Esc puts it away again.

- **Add** has cues, tracks, audio and sections. **More** has the song map, practice mixes
  and the text, and on the Setlist tab your other setlists and Planning Center.
- **Click, cues and ending** opens the settings you don't need all the time.
- **Right-click** a section, scene, clip, track, group, cue or song to see what you can do
  with it.
- **M** and **S** show up on a track when you point at it, and stay when they're on.

**Settings › Look and keys** gives Tab back to moving between buttons. In a browser, ⌘T, ⌘R
and ⌘1 to ⌘3 belong to the browser.

## How it fits together

| Part | What it does | Where |
| --- | --- | --- |
| The builder | Reads a song's stems and text, and writes the Live set | `session_builder.py`, `session_scenes.py` |
| Tools for it | Template, cues, loops, imports, syncing, timecode, the practice song | the other `session_….py` files |
| Planning Center | Reads your service plans, and nothing else | `session_planning.py` |
| Practice mixes | Saves what the page mixes, one file for every player | `session_mixes.py` |
| Where groups play into | Rewires a template or a set: straight out, return tracks or audio tracks | `session_busses.py` |
| A group for each song | Copies the template's tracks into a group per song | `session_folders.py` |
| What rings on | The little room a cut section fades into | `session_rings.py` |
| The server | Answers the page: lists your songs, plays files, saves, builds | `session_app.py` |
| The page | Everything you see and click | `app/index.html` |
| The Mac app | The window, the menus, the menu bar icon and the first start | `mac/main.js`, `mac/welcome.html` |

An `.als` file is text (XML) in a zip-like wrapper. The builder unpacks your template,
adds tracks, clips and locators to that text, and packs it up as a new set. The Mac
app starts the server, and shows the page in its window. The page asks the server for
things at addresses such as `/api/build`. Nothing leaves your computer, except the
questions to Planning Center when you connect it.

`python3 -m unittest` tries the builder and the server with made-up songs. To make the
Mac app, on a Mac or on Linux: `python3 mac/build.py arm64` for Apple chips, `x64` for
Intel. The zip lands in `mac/out`. `node mac/icons.js` draws its icons,
`python3 mac/starter.py` makes the starter template from a template of your own, and
`.github/workflows/mac.yml` tries the app on both kinds of Mac.

# Using it from Terminal

Everything the app does can be done with text files and Terminal too, and the rest of
this page says how, with the app's buttons next to it. You need Python 3.8 or newer. There is nothing else to install.

## 1. Make your template (once)

In the app, the **Template** tab does this for you. **Set up a new template…** first asks
what you play from: **Multitracks**, **Loops and instruments**, or **Both**. That ticks
what suits it, and you can change any of it:

- **BPM clicks**, in Arrangement View and as scenes in Session View.
- **Cues and counts** to start by hand. They come from your guide pack when you have one
  in your folder, like MultiTracks' Click and Guide Samples, or else from the voice in
  Settings.
- **Drones, textures, loops and percussion**: groups with empty tracks to drop your own
  on, and a row for every key in Session View. **Arps, strings, vox and FX** are there
  too, for a set you play from loops. The Template tab can also add any of these to the
  template you have.
- **Groups for your songs' stems**, from drums to choir.
- **Busses**: see below.

**Use another set…** takes a copy of a set of yours: it says what's missing and adds it,
and can take out clips and locators that songs left in it. **Routing** shows which group
each kind of stem ends up in, and you can drag it to another one.

To make one by hand:

1. In Live 12, open a new set.
2. Add an audio track named `Stem`. New tracks are copied from it, so set its
   output and any devices the way you want them.
3. In **Arrangement View**, drag any WAV file onto the `Stem` track.
4. Optional: add tracks you always use, such as `Drums`, `Bass`, `Click` and
   `Cues +GUIDE`, with their own outputs. Matching stems go to them: `Drums` finds
   `Drums (Live)`, and `AG` finds `AG 1`. A stem with no match gets a new
   track, in the group of a similar one if there is one. AbleSet uses
   `+GUIDE` to mute cues when you jump or loop.
5. Optional: add an empty MIDI track named `Sections` to get AbleSet section clips
   as well as markers. The template needs one MIDI clip on any track to copy.
6. Save it as `template.als` in this folder, then check it:

```bash
python3 session_builder.py check
```

If you want a simpler template for single songs, save it as `template(song).als` next
to `template.als`. Building one song then starts from that one, and setlists still
start from `template.als`. Loops and BPM clicks come from `template.als` for both.

## 2. Add a song

Put the stems in a folder such as `Songs/Way Maker`, then draft its settings:

```bash
python3 session_builder.py new "Songs/Way Maker"
```

If the pack has its own Ableton set with section markers, as MultiTracks.com packs
do, this fills in the sections, tempo changes, key and count-off for you, and uses
the pack's click and guide. Otherwise it puts in placeholder sections to replace.

`song.txt` looks like this:

```text
title: Way Maker
bpm: 68
time: 4/4
key: E
play in: D
count-in: 1
after: stop

Sections:
Intro 4
Verse 1 8
Chorus 1 8
Bridge 8 @72
Tag 2 6/8

Tempo changes:
bar 27 beat 3 @66
```

Each section is a name and a number of bars. `@72` changes the tempo and `6/8`
the time signature, from that section on. BPM counts quarter notes, as Live does.
`Tempo changes` is optional,
for changes inside a section. Bar 1 is the first bar of the first section.
With no stems, you get the markers, click and cues only.

| Setting | Meaning | If left out |
| --- | --- | --- |
| `key`, `play in` | Key of the stems, and the key you want | No transposing |
| `transpose` | Semitones, instead of `play in` | |
| `original bpm` | Tempo the stems were recorded at, if not `bpm` | Same as `bpm` |
| `audio from` | `session` to use the clips in Session View (see below) | `arrangement` |
| `stem lead-in` | Time in the stems before the first section: `2 bars` or `1.5 s` | `0 bars` |
| `count-in` | Bars of click before the first section | `1` |
| `loop` | Bars of click that AbleSet loops after the song, or `none` | `4 bars` |
| `gap` | Empty bars after that | `2` |
| `after` | `stop`, or `continue` to the next song | `stop` |
| `click` | `make` one with the sound in Settings, the name of another sound such as `Sticks`, the multitrack's own (`pack`), or `none` | `make` |
| `cues` | `make` section cues that also count you in, `count` before every section, `names` without counts, the multitrack's own guide (`pack`), or `none` | `make` |

In the app these are **Click** and **Section cues**, on the Songs tab and for each
song in a setlist. **Settings sound** follows the click you chose in Settings, also
when you change it later. If a sound you named is gone, or a multitrack has no click
of its own, the song gets the one in Settings and the app says so.

### Audio from Session View

A pack's Ableton set can hold a song twice: long stems in Arrangement View, and
one clip per section in Session View. In the app, **Import audio from** on the
Songs tab picks which one to use. In Terminal, add `--from session` to `new`.

- **Arrangement** uses the long stems and the set's locators. The pieces Live
  keeps in `Samples/Processed` don't count as stems.
- **Session** turns each scene into a section, named after its clip on the
  SECTIONS track, and joins each track's clips into one file, at the volume they
  have in Ableton. A count-off scene becomes the count-in.

Each view keeps its own sections. When you switch, the other version waits as
`song from arrangement.txt` or `song from session.txt`. The joined files are a
cache outside your folders and are made again when needed. Clips that were
transposed or stretched to another tempo have to be consolidated in Live first.

### A song without audio

In the app, **New song** makes a song from a title, BPM, key, time signature and
its sections. Add sections with the buttons, or type or paste a map such as
`I 4, V1 8, C, B x2, O`. Sections without a number get the usual 4 or 8 bars, to
change to what the song has. **Find it on MultiTracks.com** searches for the
song's page in your browser. The app doesn't read that site itself.

It works like any other song, with markers, a click and cues. Put stems in its
folder later and they're used too. **More › Edit map** changes the sections of any song.
Cues you placed stay with their section when you move or rename it. If their
section or bar is gone, they go too, and the app says which.

### Your own cues

The **Cues** lane under the sections shows what is said and when. The section cues
are on top, the counts and your own cues are below. Click in the lane to add one
there, or press C to add one at the playhead. Type what to say, or pick
counts and names, as many as you like. They go one after the other, so `Chorus` and
`2 3 4` become Chorus, 2, 3, 4. The arrows move one by a beat, and the section, bar
and beat move them all. **Count into** adds the count for the next section to the bar
before it, and its name if the section cues are off. Click one of yours to hear,
change or remove it. In Session View, the **Cues** column does the same for each
scene. This works for any song, with or without stems. When you play the song in the
app, you hear these cues too.

In `song.txt` or on a setlist line it's `my cues`:

```text
my cues: Drums in @ Verse 1 bar 3 beat 2; Selah @ Chorus #2
```

Numbers become a count with one on each beat, so `3 4 @ Verse 1 bar 8 beat 3` says
them on beats 3 and 4. In 6/8, `1 2` are the two big beats and `4 5 6` are eighth
notes.

Without a bar and beat, a cue is at the start of its section. Without `#2`, it
plays each time that section does. The cues are on a track of their own,
`MY CUES +GUIDE`, which goes to the same place as `Guide`, in Arrangement and
Session View. They use the same voice and recordings as the other cues.

### New empty tracks

**Add › Track…** makes an empty audio or MIDI track to record or play on, in the
group you pick. In `song.txt` or on a setlist line it's `new tracks`:

```text
new tracks: Pad > KEYS; Lead synth (MIDI) > SYNTH/ARP; Talkback; Organ (MIDI) @ Verse 2
```

One with a section after `@` is only for that section. A MIDI track gets an empty clip each
time the section plays, ready to play into. Live has no empty audio clips, so an audio track
is just there to record on.

Syncing adds each one once. If you rename or delete it in Ableton, it stays that way.

### Loops, percussion, drones and textures

Turn on **Loops** at the top of the Songs or Setlist tab, or press `L`, to put loops
under a song. Turn it off to get the usual page back, with the loops still in the song.

Each loop has a row of its own in its group: perc, loops, drones or textures, and arps,
strings, vox or fx if your template has those. Their names are in small letters, so
that a group called `FX` or `STRINGS` is still for your songs' stems. Click a
section in the row to add the loop there or take it out. As many as you like can play
at once. Below that is everything you can pick from:

- **Your template**: the tracks in those groups. The app uses the clip for the song's key, and moves another one if that's missing.
- **Splice**: loops you downloaded with the Splice app. New ones show up by themselves.
- **Loops folder**: sounds you put in a folder called `Loops`, next to `Songs`.
- Any other folder, with **Add a sample folder**.

Samples get their tempo and key from their file names, such as `shaker 72bpm` or
`HZ_70_pluck_Gmaj`. One-shots in the Splice folder are left out. If a tempo is wrong
or missing, click the loop and fill in **Recorded at**. **Tempo** hides samples that are
too far from the song, 10 BPM to begin with. Half and double time count too.

Loops are warped to the song's tempo, perc in Beats and the rest in Complex, and moved
to its key. Click a loop to change either. Press play on a sound to hear it that way.
MIDI loops play an instrument in Live, so you can only hear those there.

In Arrangement you can also drag either end of a loop's block to make it shorter or
longer. Perc and loops repeat to fill the space, with a small mark where they start over,
and drones and textures keep going. It moves a bar at a time, or a beat while you hold
Command. The rest stays where it is in the music, like cropping a clip in Live. Click
an end and the arrow keys move it by a bar, or by a beat with Shift. A scene in Session View always has the whole section.

A loop that doesn't fit a section a whole number of times starts over at the next one, to
stay in step with it. Live shows that as one clip after another.

A loop goes in the view you're looking at: Arrangement, Session, or Both. **Send to
Session** and **Send to Arrangement** copy them over. New loop tracks from a sample, or
with their fader all the way down in the template, start at -12 dB. After that, syncing
leaves your faders alone.

In `song.txt` or on a setlist line it's `loops`:

```text
loops: neroli > loops @ Verse 1, Chorus #2; Loops/shaker 72bpm.wav > perc @ all (beats); Altar > drones @ Bridge (session only)
```

`all` is every section that was recorded. For an empty one you added, write its name too:
`all, Break`. `Verse 1 bars 3-6` is only part of a section, `Verse 1 bar 3` is one bar, and `Verse 1 bars
3.2-6.1` goes from beat 2 of bar 3 to the end of beat 1 of bar 6.

In the brackets you can put `beats` or `complex`, `own key`, a tempo such as `72 bpm`, and
`arrangement only` or `session only`.

## 3. Build it

```bash
python3 session_builder.py build "Songs/Way Maker"
```

The set appears in `Builds`, with its audio copied in. Building again makes a new
numbered copy, so it never overwrites a set you have edited.

## Session Builder, the app from before

On a Mac you can do all of this in a window instead of Terminal. Keep all
the `session_….py` files and the `app` folder together, then run this once in
that folder:

```bash
python3 session_app.py install
```

That puts **Session Builder** in Applications. It lists what's in `Songs`, plays
it, and saves your changes to `song.txt` and `Setlists`. **Build song** and
**Build setlist** save the text, build the set and open it in Live. Run the
install again if you move the folder. New versions of the files need no reinstall.
When you replace them, the app notices and restarts itself once your changes are saved.

Stems that Dropbox keeps online-only are downloaded when you press **Play**, which
starts once they're here. To have them ready, right-click the song's folder in
Finder and choose **Make available offline**.

If the folder is somewhere macOS keeps apps out of, such as Dropbox, the app opens
through Terminal instead. You can close that Terminal window once it's open.

Song builds go into the song's own folder, under `Edits`, and setlist builds into
`Setlist Builds`. You can change both in **Settings**. Stems are never read from
a folder called `Edits`.

While it's open, Session Builder has an icon in the menu bar, with buttons to open
its window, open the last set you built, and quit. Closing the window leaves the
icon there.

It runs on your computer only and needs no internet. It opens in a window of its
own if you have Chrome, Edge or Brave, or else as a tab in your browser.

## Keeping a setlist and Ableton in step

Once you've built a setlist, the app stays linked to that Ableton set:

- **You change something in Ableton and save.** The app picks it up within a few
  seconds: song order, sections moved or removed, tempo, key, stops and loops.
- **You change something in the app.** Save the set in Ableton first, then press
  **Sync**. It updates the same project. Your mix, plugins, routing, extra tracks,
  clips and automation stay, and move along with their song.
- **You changed both.** The app asks which version to keep.
- **Save as new…** makes another set in the same project, sharing its audio.

If the set is open while you sync and Ableton asks to save it, choose **Don't
Save**, or it writes the old version over the new one. The version from before
each sync is in the project's `Backup` folder. If a sync would drop something you
made, it lists it and asks first. A song changed in a way that can't be written in
a setlist moves as one piece, and a song you only added in Ableton stays there.

Setlists built before this existed need building once more.

### A song by itself

A song you built on its own page stays linked to its set too. **Sync** puts your
changes from the app into that set, and your work in Ableton stays in it.

The other way it asks first, because every setlist uses the same song. When you save
a change in Ableton, the song's page says what it was, such as "132 BPM" or "sections in
another order":

- **Bring it in** writes it into the song (`song.txt`). Your setlists follow the next
  time you sync them, unless a setlist has its own key, tempo or order for that song.
- **Keep this one** leaves the song as it is in the app, and puts the set back in step
  with it.

After you bring in another order, press **Sync** once more when it asks, so the spoken
cues follow it. **Build it again** starts over from the song, and **Keep both** leaves the
set you have alone and makes another one beside it. Songs built before this existed need
building once more.

## One project folder

Every song and every setlist has one Ableton project folder. When you build again,
sync, or make a Session View set, the new `.als` goes in that folder and uses the
audio that's there already. If it would replace your last one, the app asks first:

- **Rewrite it** puts the new one in its place, then opens it in Ableton. The old one
  goes into the project's `Backup` folder.
- **Keep both** saves the new one beside it, such as `Sunday 2.als`.
- **Cancel** changes nothing.

Building again starts from your songs, so what you changed in the set in Ableton is
only in the old one. **Sync** keeps your work in Ableton. A set you saved under a name
of your own is never replaced.

## The click after each song

Every song that ends in `stop` or `continue` is followed by a section with only
the click, marked with the song's name and `+LOOP`. AbleSet repeats it until you
move on. It plays at the song's last tempo. `loop: 8 bars` changes its length and
`loop: none` turns it off, in `song.txt` or on a setlist line. On the Setlist tab, click
the loop after a song to remove it or change its length. A crossover has
none, because it goes straight into the next song, and nor does a song without a
click.

## The Template tab

The **Template** tab shows the tracks, groups, routing and volumes in `template.als`,
and what the app needs from it. **Open in Ableton** opens it. Change what you like
and save it with Command-S, under the same name. The tab updates by itself and says
what changed.

Everything you build from then on uses the new version. Sets you built before keep
the version they were made with, also when you sync them or make a Session View set.
The versions are in the `Templates` folder, so leave that where it is.

**Your templates** lists the ones you made, by name, and any other `.als` you put in the
folder yourself. **Use** switches to one, and what you changed in the one before stays
with that one. **Save a copy as** goes on with a copy under another name. They're in
the `My Templates` folder. Close `template.als` in Ableton before you switch, or it
saves the old one over the new one.

## Busses

A bus is one place where several groups come together, with one fader and one set of
effects. The **Template** tab has three ways:

- **Straight out**: every group plays to Main by itself.
- **Return tracks**: groups play only into a return track, such as `DRUMS`, `GUITARS`,
  `KEYS`, `VOX` and `DRONES`. Live has room for 12 returns.
- **Audio tracks**: groups play into audio tracks inside a group called `BUSSES`, so
  your returns stay free for reverb and delay.

Under it you choose which bus each group goes to. Your click and guide keep a bus of
their own. When you change the way, a bus takes its effects, fader and output along,
and the template from before goes into `Backup`.

**Routing**, on the Songs, Setlist and Template tabs, or the R key, opens all of it as a
board. Stems sit in their group, and groups sit in the bus they play into:

- **Drag** a stem to another group, or a group to another bus. Or click it and pick from the
  list. A stem you drag there goes there in every song from now on.
- **Click a bus** to rename it, set its level, and choose where it plays: Main, one output
  or a pair, from 1 to 64. Groups have the same.
- **Right-click** anything for the rest. **Remove** is there when nothing plays into it.
- The groups for loops you play live keep their names, because the app finds them by name.

Nothing changes until you press **Save**, and ⌘Z takes back one step at a time.

This changes `template.als`, so close it in Ableton first. Songs that ask for a group
by the name it had before still find it. What you said about stems and names is kept
in `groups.json`, next to your template.

A setlist can have other busses than your template: choose them under **In Ableton**
on the **Setlist** tab before you build.

## Live cues and BPM clicks in the template

**Add cues and BPM clicks** on the app's **Template** tab adds these to
`template.als`, so every set you build has them. Close the template in Live first.
The old one goes into `Backup`.

- `LIVE CUES` has a clip for every section name and calls like "One more time", in
  Session View scenes at the bottom. Start one and only that cue plays, while the
  arrangement or your other clips go on. It sounds the same at any tempo, and
  you can drag it into the arrangement. The counts at the top, like `1 2 3 4 (4/4)`
  and the pickup `3 4 (4/4)`, do follow the tempo. Each lasts a bar with every
  number on its own beat, so start them on the bar. There are counts for 4/4, 3/4,
  2/4, 5/4, 6/4, 6/8, 9/8, 12/8, 5/8, 7/8 and any other time signature your songs
  use. Your own numbers go in `Cues` as `1.wav`, `2.wav` and so on.
  **Update the cues** adds new recordings
  from `Cues` and section names from new songs.
- `4/4 FLOWS` and `6/8 FLOWS` have a click for each BPM in Arrangement View. The
  tempos and the click come from your scenes with names like `62 BPM`, or else
  run from 60 to 100. A build puts them after the last song. Each has a marker, so
  you can pick `62 BPM 4/4` in AbleSet and it loops until you stop. AbleSet
  doesn't number them as songs. Sets built before this don't get them by syncing.

## A Session View version

**Make Session View set** turns a setlist's Ableton set, as you last saved it,
into scenes in a second set next to it, called `<name> - Session`:

- Each count-in and section is a scene with its tempo, and starts the next one
  after its own length.
- After the song comes a `FLOW` scene with only the click, which repeats.
- The scenes your template already has stay, below the new ones. Tracks the songs
  don't use, like pads, keep playing when a scene starts.

A scene has one tempo, so a section that slows down plays at an even one. Fades
and joined clips are written to new audio files. Automation you drew stays in the
arrangement. AbleSet keeps using the arrangement set, which isn't changed.

The button is on the Songs tab too, for the song's own set.

With the view set to **Both**, the button makes one set with both views, called
`<name> - Both`. Its arrangement and markers are the same as in the first set, so
AbleSet can use it. When you start a scene, Live plays that instead of the
arrangement until you press Back to Arrangement. It's a separate copy: changes in
it don't sync back to the setlist, so make it again after you change things.

## Views and looks

**Arrangement**, **Session** and **Both** at the top switch how you see a song or
a setlist, as often as you like. What you selected, changed or are playing stays
as it is, and each view opens where you left it. Tab switches between the first two.

**Settings** has three looks: Stage (dark), Desk (light) and Colour, which gives
each song its own colour. The app opens in the look and view you used last.

## Naming, grouping and leaving out tracks

Stems without a track of their own get a new one, in the group that fits:
`Wurli` goes with your keys, `Oohs` with your vocals, `Shaker` with your drums.
To choose yourself, click a track in the app and change its **Name** or **Group**.
In `song.txt` or on a setlist line that's `tracks`:

```
tracks: Wurli = Rhodes > KEYS; Track 7.wav > CHOIR; Oohs > no group
```

`leave out` in `song.txt` skips stems, by track name or file name. The audio
stays in the folder:

```text
leave out: Bass; EG 2.wav
```

## Moving sections and fading them

Leave `Sections:` as the song was recorded, and add the order you want to play:

```
Arrangement:
Intro
Verse 1
Chorus
Bridge fade in 1 bar
Bridge #2 fade out 2 beats
Chorus #3
Ending
```

`#3` means the third section with that name. Repeat a line to play a section
again, and leave a line out to skip it. The stems, click, guide, tempo changes,
markers and SECTIONS clips all follow the new order.

Where two sections weren't recorded one after the other, the stems play right up to
the cut and ring on over the next section, like in a room. Every group gets a track
called **Ring out** for that, at its end, so its fader and mute go for the ringing too.
Add `fade out` or `fade in`, in beats or bars, to set your own instead, or
`fade out 0 beats` for a hard cut. Settings can turn the ringing off for everything you
build. Then the stems fade out over the last beat. The click
and guide never fade. The guide track is cut one bar early, so it calls the
section that really comes next. If your pack calls sections earlier than that,
use `cues: make`.

In the app you can also click a section on the Setlist tab and move, copy, fade or
remove it there. That changes the song in this setlist only.

## Longer, shorter and empty sections

Pull the end of a section to make it longer or shorter, a bar at a time. The rest of the
song moves along, and Escape puts it back. Or click the section and type its **Length**.

A shorter section stops early. A longer one has bars that nobody recorded, so you pick what
fills them:

- **Repeat the last bars** plays the end of the section again. You can pick how many bars go
  round.
- **Let it ring out** lets the last notes fade over one bar. The rest is only the click.
- **Stay empty** stops the stems there.

**Add section** puts an empty section after the one you clicked. You can also drag the button
to any spot, such as between two songs in a setlist. It has a click, a marker and its name
called, and you can give it a name, a length, cues and loops. To take a section out, click it
and press Delete, or use **Remove**.

The click goes on through all of it. Where the click comes from the multitrack, those bars
use other bars of it in the same time and tempo. If there are none, they get the click you
chose in Settings.

In `song.txt` it looks like this:

```text
Arrangement:
Verse 1 play 6 bars
Chorus play 12 bars repeat 2 bars
Break empty 4 bars
Bridge play 8 bars ring out
Chorus #2 play 12 bars then empty
Drums empty 2 bars 6/8 fade in 1 bar
Break
```

Without a number, `repeat` uses as many of the last bars as it can. Lengths count in the
section's own time signature. An empty section is in the song's first one, unless you write
another. Its name alone plays it again, just as long.

If you change a section's length in Ableton itself, sync leaves that song the way you made it
there, but the app doesn't learn the new length. To have it in both, do it in the app, then
sync. If you also change that song's sections in the app, sync asks before it puts the app's
version back.

## What plays in each section

**Take a track out of one section.** Click its audio in that section and press Delete, or use
**Take out of**. On a group, all its tracks go. Click the section to see what's out and to
bring it back. You can also pull the ends of a stem's audio, a bar at a time, or a beat while
you hold Command.

**Put your own audio in.** Drag a file from Finder onto the spot where you want it, or click a
section and use **Add audio…**. WAV, AIFF, MP3 and M4A work. The app copies it to the `Audio`
folder. It plays once each time the section starts, and goes on into the next section if it's
long. Drag it to another spot, pull its ends, or press Delete to take it out. It's warped to
the song's tempo if you fill in **Recorded at**, or if the tempo is in the file's name.

**Add a track to play or record on.** Click a section and use **Add empty track**. After you
record in Live, syncing keeps what you played and moves it along with the section.

All of it works on the Songs and the Setlist tab, in Arrangement and Session View, and you hear
it when you press play. In a file it looks like this:

```text
loops: Audio/riser.wav @ Chorus #2 (once); Audio/crowd.wav > CHOIR @ Bridge bars 3-8 (once)
new tracks: Lead synth (MIDI) @ Verse 2

Arrangement:
Verse 1
Verse 2 without Drums, Bass bars 1-4
Chorus
```

`without` takes the names of stems, as many as you like. With `bars` it's only those bars of the
section.

**Change how loud a track is in one section.** Click its audio in that section and move **Volume
here**, from -24 to +12 dB. In a file that's `Chorus with Drums -6 dB, Bass +2 dB`, before any
`without`.

## Clips in Session View

In Session View each square is what one track plays in one section. You can move them around
like in Ableton:

- **Copy and paste**: click a clip, press ⌘C, click the square in another section and press ⌘V.
  Drag a clip to move it, or hold ⌥ while you drag to copy it.
- **Delete** takes it out of that section only.
- **Right-click** for the same, and for **Play another section here…**. **Put its own part
  back** undoes that.
- Click a group's name to see each of its tracks.

A clip you paste shows the section it comes from. If that section is shorter, it repeats until
the new one is full. It works for stems, loops and your own audio, on both tabs. Stems stay in
their own song: to use one from another song, add that section with **Section from a song…**. Session
and Arrangement show the same song, so it changes in both.

In a file, write the section after `from`:

```text
Arrangement:
Verse 1
Verse 2 with Drums from Chorus #2, Bass -2 dB without Keys
```

If a track or a section has `from` in its name, write that space as `%20`: `Gift from%20God`.

## Sections from other songs

**Section from a song…**, under **Add**, shows the sections of any song in your `Songs` folder.
Click one to add it after the section you picked, or drag it to where you want it. The arrow plays
it the way it will sound here. On the Setlist tab you can also drag a section from one song onto
another. It's copied, so the first song stays as it was.

It plays in the key and at the tempo of the song you put it in. Drums keep their pitch. The closer
the two keys and tempos are, the better it sounds, and the app says when the tempos are more than
20% apart. Its stems go on the tracks with the same names, or on new ones. Its fades, volumes,
loops, cues and empty tracks come along, and you can change all of them without changing the song it
came from.

**Save section…**, when you right-click one, keeps it with everything in it, under a name you
pick. You find it again under **Section from a song…**, in **Saved sections**. Each one is a small text file in the `Sections` folder
that points to the song it came from, so keep that song. One you remove goes to `Sections/Removed`.

In a file, write the song's folder after `from`:

```text
Arrangement:
Verse 1
Chorus #2 from Way Maker play 12 bars with Drums -6 dB
Bridge from Way Maker without Bass bars 1-2
```

If you move or delete one of these sections in Ableton, the app picks that up like any other
section. If the other song's folder or section gets a new name, the app shows the section as missing
until you put it in again.

## Crossing over into the next song

In a setlist, end a song with `after: crossover`. Its stems fade out while the
next song's click, guide and count-in play over its last bars, and then the next
song comes in. Use `start at` to pick the section it comes in on, and `count-in`
to set how many bars the crossover lasts:

```
Way Maker | after: crossover
Gratitude | start at: Chorus #2 | count-in: 4
```

The crossover plays at the next song's tempo, so the count-in is right and the
last bars of the first song stretch to match. The next song's AbleSet marker sits
where the crossover starts.

## Changing the tempo

Add an audio track named `TEMPO` to your template, with its output set to Sends
Only. Each song gets a copy of its click clip there, set as Live's tempo leader.
The copy is silent: the builder turns that track's sends off.

While it leads, Live locks its tempo field. To change the BPM, select the clip on
`TEMPO` and switch it from Leader to Follower. Live then uses the song's opening
BPM, which you can change, and every stem follows. Tempo changes inside the song
stay off until you make the clip the leader again.

Without a `TEMPO` track, the click you hear is the leader. A pack's click can't
lead at a different `bpm`, because a leader always plays at its recorded speed, so
those songs, and songs with no click, use tempo automation for any changes.

## Setlists

List song folders in a text file such as `Setlists/Sunday.txt`. You can change
settings for that set only:

```text
Way Maker | play in: D | bpm: 70
Goodness of God | after: continue
```

```bash
python3 session_builder.py build "Setlists/Sunday.txt"
```

In the app, a new setlist starts out empty. Add a song from your folders, make a **New
song** with only a BPM, a key and sections to put your own tracks on, or bring in a plan
from Planning Center.

The **Setlist** tab then shows the whole set as steps, each song starting where
the last one ends. Beside each song you choose what happens after it: **Stop**, **Next
song** or **Crossover**. The arrows move a song up or down, and the cross takes it out of
the setlist. Click a section to change it, or drag it to another place in its song.

**Tracks** opens the tracks under the steps. Click a group to open it and mute or solo
single tracks. Click a track, then **Remove** it from the selected song or from every
song. **Key**, **BPM** and **Click** change the selected song.
**More › Whole set in…** moves the whole setlist: up or down a half step, back to the
original keys, or into one key. Minor songs then go to its relative minor, such as Em
for G. **Play** uses the new keys and tempos too, and when you change one while it plays, it
carries on from there. That's quick maths, so Live sounds cleaner than the app, most of all far from the
recording. All of this only changes the setlist, and mute and solo only change what you hear in the app.

### Shared tracks, or a group for each song

**In Ableton** on the **Setlist** tab says how the next set is laid out:

- **Songs share tracks**: every song plays on your template's tracks, one after the
  other. One fader for the drums works for every song.
- **A group for each song**: every song has a folded group with its own name and color,
  and inside it copies of just the tracks it uses, with your template's effects and
  faders. The click, the guide, the sections, and the groups you play live from are
  still there once, on top. With busses, a song's drums go to the drums bus, so you
  still have one fader for them.

Both play the same. In a set with a group for each song you can rename a group, color
it or add tracks to it, and syncing keeps that. A new song gets a group, the groups
follow the order of the songs, and a song you take out takes its group along unless
something of yours is in it. Effects on your template's own groups aren't in such a
set, so put them on a bus. A set you built keeps the way it was built, so to change
that press **Build it again**.

In Terminal that's `--layout songs`, with `--busses returns` or `audio` for the busses:

```bash
python3 session_builder.py build "Setlists/Sunday.txt" --layout songs --busses audio
```

### From Planning Center

**Import from Planning Center…** on the Setlist tab makes a setlist from a service plan:
its songs, in order, in the plan's keys.

The first time, it asks for a key of yours. Open Planning Center's
[token page](https://api.planningcenteronline.com/personal_access_tokens), make a new
Personal Access Token and copy its two codes into the app. It sees what your own login
sees. The codes stay in your Mac's Keychain, and **Settings › Planning Center** forgets
them again. The app only reads your plans, so it can't change anything there.

You can connect more than one account, such as one for each church you play at.
**Settings › Planning Center › Add another account…** takes a Client ID and Secret for each
one. There you can also name them, import a plan from one, or disconnect one. In the import
window, **Account** at the top switches between them, and each remembers its own service.

Then pick a plan. For each song the app picks the one in your folders with the same name,
and asks when it isn't sure. What you choose is remembered for the next time. For a song
you have no audio of, choose **New song with click and cues**: it gets the tempo, key and
section order from Planning Center. A plan doesn't say how long a section is, so those get
the usual 4 or 8 bars. Check them with **More › Edit map**. A minor key goes to a major song with
the same notes: a plan in C#m plays a song in E as it is.

Only songs that are linked in Planning Center come in, not items that are only text.

## Practice mixes

**More › Practice mixes…** makes an audio file for every player, with their own part louder, or taken
out so they can play it themselves. On the Songs tab it's for that song, and on the Setlist tab
for every song in the set, with a folder for each player. They're in the keys, tempos and section
order you picked, with the click and cues if you want them.

A player is a group of tracks, such as `KEYS`, or a track without a group. The files are small
M4A files you can send to anybody. Find them in `Practice Mixes`, in the folder your sets go to.
Make them again and they replace the ones from before, but not a file you changed yourself.

## Timecode for lights and video

In the app's **Settings**, pick a frame rate under **Timecode for lights and video**: 24,
25, 29.97 drop or 30. Every set you build or sync from then on has a `TIMECODE` track with
LTC, a sound that lighting and video software reads as a clock.

The first song starts at `01:00:00:00`, the second at `02:00:00:00`, and so on. Each
starts with its count-in. To give a song its own time, type it in the song's **Timecode**
field, or write it in `song.txt` or on a setlist line:

```text
timecode: 05:00:00:00
```

`timecode: 5` means the same, and `timecode: none` leaves the song without. There is no
timecode while only the click loops. In a crossover, the next song's timecode takes over
at its count-in.

Timecode has a bus of its own, a return track named after `TIMECODE`, and never goes to
your main speakers. Pick its output in Settings, or in Ableton on that bus. Until you do,
nothing gets it. If you move the track or the bus yourself, syncing leaves it there. Live
sets can have 12 returns, so a template that already has 12, or none, gets the output on
the `TIMECODE` track instead.

The timecode follows the song's tempo changes: if you slow a song down in Ableton, the
timecode slows down with it. For a changed tempo, set the BPM in the app and sync, and it
is made again at the right speed.

Live can't send MIDI timecode (MTC) by itself. If your gear needs it, put an LTC to MTC
converter on the `TIMECODE` track.

## Voice cues

In the app's **Settings** you can pick another click sound or voice, or use your
own recordings for the click and for any cue. What you replace is kept in
a `Replaced` folder next to it. Sync a setlist you built before to put the new sounds in.

The section cues count like a multitrack's guide does: 1, 2, Intro, 2, 3, 4. How far
they count depends on the time signature, and they leave out a number that the
name would talk over. With a one-bar count-in you get the name and what fits after
it. **Section cues** picks between counting into the song, into every section, or not
at all. A setlist you built before counts too once you sync it.

Cues use your computer's built-in voice. To use your own recordings, put them in
`Cues`, named after the section: `Verse 1.wav`, or `Verse.wav` for every verse.

If you have a pack of clicks and guides, such as MultiTracks' Click and Guide
Samples, put its folder anywhere in this one, or in your
[clicks and cues folder](#the-clicks-and-cues-folder). Its voices and clicks then show
up in Settings. For `Verse 1`, the builder uses the first of these it finds: your
`Verse 1`, the pack's `Verse 1`, your `Verse`, the pack's `Verse`, the computer's
voice.

**Cut cues from** in Settings finds the cues in a song's guide track, or in any
recording you pick. Listen to each, tick the ones you want, correct their names and
save them. They become recordings of your own. Check that your licence lets you use a
guide that way.

If you use the AbleSet Cues plugin to announce sections, set `cues: none` so you
don't hear both.

### The clicks and cues folder

**Settings › Clicks and cues** has one folder for all of this. Pick it once, anywhere on
your Mac, and every folder you work in uses it. The folder with all your MultiTracks songs
is fine too: the app finds the clicks and guides in there. It holds your packs, your own
recordings, your own click and what you cut. Inside it are two folders for what's yours:

- `My Cues` has your recordings, named after what they say: `Verse 1.wav`, `Selah.wav`,
  or `1.wav` for the counts.
- `My Clicks` has `Click 1.wav` for the first beat and `Click 2.wav` for the others.

Everything else in there can be a pack. When you pick the folder, the recordings you
already have in `Cues` and `Sounds` are copied into it, and the old ones stay where
they are. A recording in this folder comes before one in `Cues`.

The app reads the folder again each time it builds, and **Scan again** shows what's new
right away. Files that aren't in a pack and that you haven't named yet are listed too.
**Find its cues** cuts one up: a file called `Count 1-4.wav` becomes `1`, `2`, `3` and
`4`, and one with a single cue in it gets the name of its file.

**Count-ins** plays the counts of every time signature with your own numbers, so you
can hear them before a build.

The folder is kept in `sounds.json` as `library`, and for the next folder you work in,
in the app's own settings.

## Tests

```bash
python3 -m unittest
```
