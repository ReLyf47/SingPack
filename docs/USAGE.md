# Converting songs

Assumes the tools from [TOOLING.md](TOOLING.md) are installed. When your pack is
ready, [PACKAGING.md](PACKAGING.md) turns it into an installable `ac.pkg`.

## The four commands

```bash
python3 letssing.py init  <pack>              # create an empty pack
python3 letssing.py add   <song.txt> --pack <pack>   # convert one song into it
python3 letssing.py check <pack>              # is every song complete?
python3 letssing.py gp4   <pack>              # refresh the build manifest
```

`gp4` is not optional. `pkg_build` packages exactly the files the manifest lists,
so songs added after the last `gp4` run are silently left out of the `.pkg`.

## A whole library at once

```bash
./build.sh ~/my-ultrastar-songs mypack
```

Every immediate subdirectory of the source is expected to hold one `.txt` plus
its media. Where a folder carries a `[MULTI]` chart that one wins: it is the
duet version, with the `P1` / `P2` split the game can use, and it is added with
`--coop`.

`build.sh` passes `--no-video`. See [below](#background-video) for why.

On Windows you can drag a single `.txt` onto `build.bat`.

## What a song becomes

Up to seven files, named after an id derived from the title
(`Dernière Danse` → `DerniereDanse`):

| Path | Format | Source |
|---|---|---|
| `Songs/audio/<id>.ogg` | Vorbis, 48 kHz stereo | `#MP3` |
| `Songs/audio_preview/<id>_preview.ogg` | 30 s excerpt | `#MP3` |
| `Songs/beats/<id>.json` | beat grid + spectrum config | `#BPM` |
| `Songs/covers/<id>.png` | 512×512 RGB | `#COVER` |
| `Songs/videos/<id>.bk2` | Bink 2, 1280×720, 25 fps | `#VIDEO`, or skipped |
| `Songs/vxla/<id>.vxla` | solo chart, XML | note lines |
| `Songs/vxla_feat/<id>_feat.vxla` | duet-capable chart, XML | note lines |

plus one entry in the catalog (`songs_fr.json` by default).

## Metadata

The catalog fields are closed sets and `add` validates them:

| Flag | Values | Default |
|---|---|---|
| `--gender` | `Women` `Men` `Both` | `Both` |
| `--difficulty` | `VeryEasy` `Easy` `Medium` `Hard` `VeryHard` | `Medium` |
| `--genre` | `Pop` `Rock` `Ballad` | `Pop` |
| `--theme` | `Love` `Deep` `Party` | `Love` |
| `--timeless` | flag | off |
| `--coop` | flag | off |

`year` and `language` come from `#YEAR` and `#LANGUAGE` when the chart has them.

## Pitch: charts are transposed automatically

UltraStar scores by pitch class, so the octave a chart is written in is arbitrary
and authors do not agree. Left alone, 88 of 191 real charts landed outside any
human range, some around MIDI 128, three octaves above anything a voice
produces. Let's Sing draws an absolute pitch bar, so this matters.

`add` moves a chart by whole octaves, which is musically neutral here, and prints
what it did:

```
[Africa] Toto - Africa  (234.0s)
    transposed -72 semitones into singing range
```

**Charts already sitting in a singable band are left alone.** A low male part is
not an error to be centred away.

Override with `--transpose <semitones>`; `--transpose 0` disables the correction
entirely.

## Duets

A chart split with `P1` / `P2` markers puts the first voice in the usual layers
and the second in the `*2` layers of the `_feat` file. Pass `--coop` so the
catalog advertises it.

Both voices always take the same transposition, or they would end up in different
keys.

A song with no second voice gets empty `*2` layers, which is what the retail packs
do. The first voice is never duplicated into them.

Bracketed markers in the title are dropped, so `Eté 90 [DUET]` is listed as
`Eté 90`.

> **A chart can only contain what its author wrote.** Several SingStar-derived
> Disney charts transcribe one character's lines only; the other parts are simply
> absent from the source file and no converter can invent them.

## Background video

Confirmed on a console: **a song with no `.bk2` appears in the list and plays
normally, on a black background.** Lyrics, pitch bar and scoring are unaffected.

That matters because video is most of a song's weight and all of its encoding
time. Pass `--bink-exe` to get one, leave it out and the song ships without.

| | Per song | 200 songs |
|---|---|---|
| `--no-video` | ~5 MB | ~1 GB |
| `--video-bitrate 100000` | ~22 MB | ~4 GB |
| `--video-bitrate 300000`, retail quality | ~50 MB | ~10 GB |

**Encoding is the expensive part**, not the size: around ten minutes a song under
Wine with two running in parallel, so a 200-song library is most of a day. See
[TOOLING.md](TOOLING.md#rad-video-tools-optional-for-background-videos) for what
governs that.

The practical shape, and what this pack does: `--no-video` for the library, then
a second pass with `--video-only --video-bitrate 300000` over the handful of
songs that actually get watched. Twenty songs is a couple of hours rather than
twenty.

## Ids collide, and `add` stops when they do

Ids come from the title, so two different recordings of the same song produce the
same one. Adding Kyo's "Dernière danse" to a pack that already has the retail
entry would overwrite its audio, chart and cover.

`add` refuses, naming what is already there:

```
error: DerniereDanse is already in this pack (Kyo, Coeur de Pirate - Dernière Danse).
Pass --replace to overwrite it, or --id to give this song another name.
```

Two such collisions turned up in a 191-song batch.

## Fixing charts without re-encoding audio

`--charts-only` rewrites just the two `.vxla` files for a song already in the
pack, leaving audio, preview and cover untouched. Regenerating 191 charts after a
converter fix takes seconds this way instead of an hour.

```bash
python3 letssing.py add "Artist - Song/song.txt" --pack mypack --charts-only
```

## Where charts come from

For testing, <https://github.com/UltraStar-Deluxe/songs>  39 songs under Creative
Commons licences, audio and cover art included.

For a real library, <https://usdb.animux.de> (account required) or
<https://ultrastar-es.org>. **These distribute note charts only**, timings,
pitches and lyrics, never recordings. You supply the audio, from music you own.
See [LEGAL.md](../LEGAL.md).

Charts are read as UTF-8 or CP1252, whichever decodes; plenty of real files are
the latter.

Bonus notes come from the chart, so how many a song has depends on whoever wrote
it. Creative Commons charts are sparse, 5% of notes in the demo song, while
retail Let's Sing charts run 37-60%. A converted song feeling stingy with bonus
points is the source chart's doing, not a conversion fault.

## When something looks wrong in game

| Symptom | Look at |
|---|---|
| Song missing from the list | catalog entry, or `gp4` was not re-run before building |
| Song listed but will not start | a missing file, run `check` |
| Lyrics drift from the music | `#GAP` in the chart |
| Notes far above or below the pitch bar | transposition, see `--transpose` |
| Words run together | syllable spacing, see [FORMATS.md](FORMATS.md#syllable-spacing) |
| Black background | expected without a `.bk2` |
| A song replaced by another | id collision, check the catalog for duplicates |
| Only one singer's lines | the source chart has no `P1` / `P2` split |
