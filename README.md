# Let's Sing 2025 — custom DLC song pack boilerplate

![A karaoke setup: a TV showing scrolling lyrics with a score and a pitch bar, a
PS4 and controller on the table, a microphone beside them, neon music notes and
audio bars in the background.](docs/banner.jpg)

Put your own songs into **Let's Sing 2025** on a jailbroken PS4, by rebuilding
the game's own DLC with different songs in it.

Karaoke charts written in the open **UltraStar** text format go in; a `.pkg` the
console installs comes out. The game is never patched — its microphone handling,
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
| **[docs/USAGE.md](docs/USAGE.md)** | Converting songs — one at a time or a whole library |
| **[docs/PACKAGING.md](docs/PACKAGING.md)** | Turning a pack into an installable `ac.pkg` |
| **[docs/FORMATS.md](docs/FORMATS.md)** | The reverse-engineered file formats |
| **[LEGAL.md](LEGAL.md)** | Scope, licensing, what you need to own |
| **[AGENTS.md](AGENTS.md)** | Machine-oriented entry point for automated agents |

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

Start with <https://github.com/UltraStar-Deluxe/songs> — 39 Creative Commons
songs with audio included, so your first pack uses nothing you cannot lawfully
hold.

## What works, and what is still unknown

| | |
|---|---|
| Converter and formats | verified, 21 self-checks |
| Bulk conversion | 191 charts in one run, 0 failures |
| PKG extract → edit → rebuild → re-extract | contents byte-identical |
| Installed and played on a console | **yes** — song list, previews, audio, lyrics, scoring |
| Songs shipped without a background video | **yes** — they play, on a black background |
| Bink video encoding | **yes** — under Wine, via image sequences |
| What the `segments` "feat" tag does | unresolved, see [FORMATS.md](docs/FORMATS.md) |

Three bugs found the hard way, each now guarded by a test: `ffmpeg` eating the
caller's stdin and silently dropping every other song in a batch; title-derived
ids silently overwriting songs already in a pack; and charts landing octaves
above anything singable because UltraStar scores by pitch class and does not care
which octave a chart is written in.

## Layout

```
letssing.py           the converter and pack manager
test_letssing.py      self-check, run it after touching the converter
build.sh              batch-convert a folder of songs
build.bat             Windows drag-and-drop wrapper, one song
docs/                 see the table above
LEGAL.md              scope, licensing, what you need to own
AGENTS.md             capability manifest for automated agents
```
