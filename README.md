# Let's Sing 2025 — custom DLC song pack boilerplate

Turn UltraStar karaoke songs into a **Let's Sing 2025** song pack you can install
on a jailbroken PS4.

The retail game ships its songs as ordinary DLC. This repo rebuilds that DLC with
your own songs in it, so you keep the game's microphone handling, scoring, duet
modes and UI — you only swap the song library.

Everything here was reverse-engineered from the retail French song pack
(`EP3617-CUSA46879_00-LS2025FRADLC0000`). No file format is encrypted or
checksummed: `.vxla` note charts are plain XML, the song catalog is plain JSON.
See [docs/FORMATS.md](docs/FORMATS.md).

```
UltraStar .txt + audio  ──letssing.py──▶  song pack folder  ──LibOrbisPkg──▶  ac.pkg  ──▶  PS4
```

## Requirements

| | |
|---|---|
| Target | Let's Sing 2025, title `CUSA46879`, installed as FPKG |
| Console | PS4 with GoldHEN, FTP server enabled (port 2121) |
| Build host | Windows (RAD Video Tools and LibOrbisPkg are Windows-only) |
| Runtime | Python 3.9+, no third-party packages |
| Tools | FFmpeg, RAD Video Tools, LibOrbisPkg — see [docs/WINDOWS.md](docs/WINDOWS.md) |

## Start here

1. Install Python, FFmpeg and LibOrbisPkg — [docs/WINDOWS.md](docs/WINDOWS.md).
   Add RAD Video Tools if you want real background videos.
2. Clone this repo, then `python test_letssing.py`. Seventeen checks must pass;
   if they do, the converter works and every remaining problem is a tooling one.
3. Clone <https://github.com/UltraStar-Deluxe/songs> for Creative Commons test
   songs with audio included — about 580 MB.
4. Convert one of them (Quickstart below) and confirm the seven files appear.
5. Encode the staged video to Bink —
   [docs/WINDOWS.md](docs/WINDOWS.md#rad-video-tools-bink-2). **Needs Windows and
   has never been tested.**
6. Back up the retail DLC, add your song, rebuild —
   [docs/PACKAGING.md](docs/PACKAGING.md). Verified on macOS end to end.
7. Install on the console and check it in game. **Not yet done by anyone.**

Everything except Bink encoding and the final install has been run and verified.
Note that steps 1–6 do **not** require Windows: LibOrbisPkg ships a macOS and
Linux build of `PkgTool`, and it both extracts and builds packages.

## Quickstart

```bat
:: 1. create an empty pack that reuses the French DLC's content id
python letssing.py init mypack

:: 2. add songs, one UltraStar .txt at a time
python letssing.py add "songs\Queen - Bohemian Rhapsody\song.txt" --pack mypack ^
    --gender Men --genre Rock --difficulty Hard

:: 3. verify every song has all seven files and a catalog entry
python letssing.py check mypack

:: 4. refresh the packaging manifest so the new songs are actually included
python letssing.py gp4 mypack
```

On Windows you can also **drag an UltraStar `.txt` onto `build.bat`** — it runs
step 2 against the `mypack` folder with default metadata.

Then package `mypack` into an installable `ac.pkg`:
see [docs/PACKAGING.md](docs/PACKAGING.md).

## What a song is made of

`letssing.py add` produces seven files per song, named after a derived song id
(`Dernière Danse` → `DerniereDanse`):

| Path | Format | From |
|---|---|---|
| `Songs/audio/<id>.ogg` | Vorbis, 48 kHz stereo | `#MP3` |
| `Songs/audio_preview/<id>_preview.ogg` | 30 s excerpt | `#MP3` |
| `Songs/beats/<id>.json` | beat grid + spectrum config | `#BPM` |
| `Songs/covers/<id>.png` | 512×512 RGB | `#COVER` |
| `Songs/videos/<id>.bk2` | Bink 2, 1280×720, 25 fps | `#VIDEO` or a solid colour |
| `Songs/vxla/<id>.vxla` | note chart, XML | note lines |
| `Songs/vxla_feat/<id>_feat.vxla` | second voice | copy of the above |

plus one entry appended to the catalog (`songs_fr.json` by default).

The two `.vxla` files are different documents, not copies: `vxla/` is the solo
chart, `vxla_feat/` drops its `practice` layer and adds `pages2` / `lyrics2` /
`notes2_full` for a second singer.

**Duets** are handled: a chart split with `P1` / `P2` markers puts the first voice
in the usual layers and the second in the `*2` layers of the `_feat` file. Pass
`--coop` so the catalog advertises it. Bracketed markers in the title are dropped,
so `Eté 90 [DUET]` is listed as `Eté 90`.

**Songs with no second voice get empty `*2` layers**, which is what the retail
packs do — the first voice is never duplicated into them.

### Size

The Bink video is about 50 MB per song and everything else is about 5 MB. With no
`#VIDEO` the script renders a solid-colour background instead, which keeps a song
near 5 MB — 200 songs in 1 GB rather than 11 GB. Pass `--video-color` to pick the
colour, or `--video` to supply your own clip.

## Metadata

The catalog fields are closed enumerations. `letssing.py add` validates them:

| Field | Values |
|---|---|
| `gender` | `Women` `Men` `Both` |
| `difficulty` | `VeryEasy` `Easy` `Medium` `Hard` `VeryHard` |
| `genre` | `Pop` `Rock` `Ballad` |
| `theme` | `Love` `Deep` `Party` |
| `timeless` | `--timeless` sets it |
| `coopfriendly` | `--coop` sets it |

`year` and `language` come from `#YEAR` and `#LANGUAGE` when present.

## Where to get songs

For testing, <https://github.com/UltraStar-Deluxe/songs> is the best starting
point: 39 songs under Creative Commons licences, audio and cover art included, so
you can build a working pack without touching anything you would not be allowed to
redistribute.

For a real library:

- <https://usdb.animux.de> — the large UltraStar database (account required)
- <https://ultrastar-es.org>

These distribute note charts only. UltraStar text files contain timings, pitches
and lyrics — never the music. You supply the audio.

Bonus notes come from the chart, so how many a song has depends on whoever wrote
it. The Creative Commons charts are sparse (5% of notes in the demo song) while
retail Let's Sing charts run 37–60%. Nothing is broken if a converted song feels
stingy with bonus points; the source chart simply marked few golden notes.

## Layout

```
letssing.py           the converter and pack manager
test_letssing.py      self-check, run it after touching the converter
build.bat             Windows drag-and-drop wrapper
docs/FORMATS.md       reverse-engineered file formats
docs/WINDOWS.md       toolchain setup
docs/PACKAGING.md     building and installing ac.pkg
```

Run the self-check with:

```bat
python test_letssing.py
```

## Status

| | |
|---|---|
| Converter and formats | verified, 17 self-checks |
| PKG extract → edit → rebuild → re-extract | verified on macOS, contents byte-identical |
| Bink video encoding | **untested**, Windows only |
| Installing and playing on a console | **untested** |

The round trip was verified by extracting a retail pack, adding a Creative
Commons song, rebuilding, extracting the result and comparing: 26 songs in the
catalog, `.vxla` and `.ogg` identical byte for byte, `pkg_validate` clean.

## Legal

For adding your own music to a game you own, on a console you own. Do not
redistribute packs containing copyrighted recordings, and do not redistribute
the retail songs extracted from official DLC.
