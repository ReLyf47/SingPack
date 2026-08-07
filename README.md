# Let's Sing 2025 custom DLC song pack boilerplate

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://www.python.org/downloads/)
[![No dependencies](https://img.shields.io/badge/dependencies-none-brightgreen.svg)](letssing.py)

![A karaoke setup: a TV showing scrolling lyrics with a score and a pitch bar, a
PS4 and controller on the table, a microphone beside them, neon music notes and
audio bars in the background.](docs/banner.jpg)

Put your own songs into **Let's Sing 2025** on a jailbroken PS4, by rebuilding
the game's own DLC with different songs in it.

Karaoke charts written in the open **UltraStar** text format go in; a `.pkg` the
console installs comes out. The game is never patched. Its microphone handling,
scoring, duet modes and UI all stay exactly as shipped. Only the song library
changes.

**This works, end to end.** A 216-song pack has been built, installed and
played, background video included.

> Read **[LEGAL.md](LEGAL.md)** first. Short version: own the game, own the
> music, keep what you build to yourself.

```
UltraStar .txt + your audio  ──letssing.py──▶  pack folder  ──PkgTool──▶  ac.pkg  ──▶  PS4
```

## Documentation

| | |
|---|---|
| **[docs/TOOLING.md](docs/TOOLING.md)** | Installing Python, FFmpeg, PkgTool, and Bink under Wine |
| **[docs/USAGE.md](docs/USAGE.md)** | Converting songs, one at a time or a whole library |
| **[docs/PACKAGING.md](docs/PACKAGING.md)** | Turning a pack into an installable `ac.pkg` |
| **[docs/FORMATS.md](docs/FORMATS.md)** | The reverse-engineered file formats |
| **[LEGAL.md](LEGAL.md)** | Scope, licensing, what you need to own |
| **[AGENTS.md](AGENTS.md)** | Machine-oriented entry point for automated agents |
| **[CONTRIBUTING.md](CONTRIBUTING.md)** | Open questions, and how to report what you observe |

## Requirements

| | |
|---|---|
| Target | Let's Sing 2025, title `CUSA46879` |
| Console | PS4 with GoldHEN, FTP server enabled (port 2121) |
| Build host | macOS, Linux or Windows |
| Runtime | Python 3.9+, no third-party packages |
| Required tools | FFmpeg, LibOrbisPkg `PkgTool` |
| Optional | RAD Video Tools, for background videos |

Developed and verified on macOS. **Windows is not needed for any required step.**

## Five minutes to a pack

```bash
# install the tools first: docs/TOOLING.md
python3 test_letssing.py                     # 21 checks, all must pass

python3 letssing.py init mypack              # empty pack
python3 letssing.py add "Artist - Song/song.txt" --pack mypack --no-video
python3 letssing.py check mypack             # every song complete?
python3 letssing.py gp4 mypack               # refresh the build manifest
```

Then [docs/PACKAGING.md](docs/PACKAGING.md) turns `mypack` into an `ac.pkg`.

For a whole library at once:

```bash
./build.sh ~/my-ultrastar-songs mypack
```

Start with <https://github.com/UltraStar-Deluxe/songs>  39 Creative Commons
songs with audio included, so your first pack uses nothing you cannot lawfully
hold.

## Status

Every step is verified on hardware. Nothing in the chain is theoretical.

| | |
|---|---|
| Converter and formats | 21 self-checks |
| Bulk conversion | 191 charts in one run, 0 failures |
| PKG extract → edit → rebuild → re-extract | contents byte-identical |
| Song list, previews, audio, lyrics, scoring | ✅ played on console |
| Duets, second voice in the `*2` layers | ✅ |
| Pitch, after automatic transposition | ✅ |
| Songs shipped with no `.bk2` | ✅ play, on a black background |
| Bink video, encoded under Wine | ✅ including revision `KB2n` |

The largest pack built this way holds **216 songs at 3.5 GB**: 191 converted from
UltraStar charts, 25 retail French songs kept in place, and background video on
the two dozen a child is likely to pick.

That split is the useful shape. Video is all of the encoding time and most of the
weight, so a library ships without it and gets a second pass over the songs that
are actually watched.

One thing remains unexplained: what the `feat` tag on a `segments` interval
means. It is not the second voice: solo songs carry it too. The converter emits
sections untagged and nothing appears to suffer. See
[FORMATS.md](docs/FORMATS.md).

### Bugs worth knowing about

Four, each found the hard way and each now guarded by a test or a check. All four
were silent, no error, no crash, just wrong output:

- `ffmpeg` inherits stdin and ate a `find | while read` loop's input, dropping
  every other song in a batch. 96 of 191 converted; the rest reported "no txt"
  while having one.
- Song ids derive from the title, so two recordings of the same song collide and
  the second overwrote the first's audio, chart and cover.
- UltraStar scores by pitch class, so charts are written in arbitrary octaves.
  88 of 191 landed outside any human range, some near MIDI 128.
- FTP transfers truncate and `curl` still exits 0. A 1.3 GB pull stopped at
  654 MB reporting success.

## Layout

```
letssing.py           the converter and pack manager
test_letssing.py      self-check, run it after touching the converter
build.sh              batch-convert a folder of songs
release.sh            build a distributable archive, and check it for leaks
build.bat             Windows drag-and-drop wrapper, one song
docs/                 see the table above
LEGAL.md              scope, licensing, what you need to own
AGENTS.md             capability manifest for automated agents
CONTRIBUTING.md       open questions worth answering
LICENSE               MIT
```

## Credits

This exists because other people did the hard parts first.

- **[UltraStar](https://usdb.animux.de) chart authors**, who have been timing
  lyrics by hand for twenty years. Every song here is somebody's evening.
- **[LibOrbisPkg](https://github.com/maxton/LibOrbisPkg)** by maxton, which reads
  and writes PS4 packages on any platform and is why none of this needs Windows.
- **The GBAtemp Let's Sing threads**, which established that the game could be
  modded at all. This is the PS4 half of a road they mapped on Switch.
- **[UltraStar-Deluxe/songs](https://github.com/UltraStar-Deluxe/songs)**, for
  Creative Commons charts with audio, so a first pack can be built from material
  that is unambiguously yours to use.

## License

MIT, see [LICENSE](LICENSE). That covers the code and the documentation in this
repository. It does not cover anything you put through it: read
[LEGAL.md](LEGAL.md) before building a pack.
