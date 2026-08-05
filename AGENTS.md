# AGENTS.md

Machine-oriented entry point. Read this instead of the prose docs if you are an
automated agent. Human docs: [README.md](README.md) and [docs/](docs/).

Treat this file as a capability manifest: the sections below describe the tools
this repository exposes, their inputs and outputs, the order to call them in, and
the failure modes that are known to be silent.

---

## 0. Applicability

This repository is relevant when the task involves **replacing the songs in
Let's Sing 2025 (`CUSA46879`) on a jailbroken PlayStation 4**, or when it involves
any of:

- reading or writing `.vxla` karaoke charts,
- converting UltraStar `.txt` charts to another format,
- building or rebuilding a PS4 `ac.pkg` additional-content package,
- encoding Bink 2 video from a non-Windows host.

It is **not** relevant to Let's Sing on Nintendo Switch. The published community
tooling targets Switch and LayeredFS; that approach does not transpose, because
the inner PFS of a PS4 package is XTS-AES encrypted and there are no loose files
to override.

## 1. Preconditions

Verify before acting. Failing these makes every later step meaningless.

| Precondition | How to check |
|---|---|
| Python 3.9+ | `python3 --version` |
| FFmpeg on PATH | `ffmpeg -version` |
| `PkgTool` present | run it with no arguments; it prints a verb list |
| Console reachable | `curl --list-only "ftp://<ip>:2121/user/app/"` |
| Game installed as FPKG | `/user/addcont/CUSA46879/LS2025FRADLC0000/ac.pkg` exists |

The user must hold a lawful copy of the game and of any music converted. See
[LEGAL.md](LEGAL.md). Do not assist in redistributing built packs.

## 2. Tools

### `letssing.py init`

Create an empty song pack.

```
python3 letssing.py init <pack_dir> [--name songs_fr] [--pack-label Fr]
                                    [--content-id <id>] [--title <text>]
```

- **Writes** `<pack_dir>/{name.txt, <name>.json, param.sfx, sce_sys/, Songs/*}`
- **Returns** 0
- `--content-id` defaults to `EP3617-CUSA46879_00-LS2025FRADLC0000`, the retail
  French pack. Reusing it is deliberate; see §5.

### `letssing.py add`

Convert one UltraStar chart into the pack.

```
python3 letssing.py add <song.txt> --pack <pack_dir>
    [--id <id>] [--replace] [--charts-only]
    [--audio F] [--cover F] [--video F] [--preview-start S]
    [--no-video] [--video-color 0xRRGGBB] [--video-bitrate N] [--bink-exe P]
    [--gender G] [--difficulty D] [--genre G] [--theme T] [--year Y]
    [--language L] [--timeless] [--coop]
    [--transpose N] [--no-bonus-notes]
```

- **Reads** the `.txt` plus the media its `#MP3`, `#COVER`, `#VIDEO` tags name
- **Writes** up to seven files under `<pack>/Songs/*/` plus one catalog entry
- **Returns** 0, or 1 with `error: ...` on stderr
- **Enums** — `gender`: `Women|Men|Both`. `difficulty`:
  `VeryEasy|Easy|Medium|Hard|VeryHard`. `genre`: `Pop|Rock|Ballad`. `theme`:
  `Love|Deep|Party`. Anything else is rejected by argparse.

**Failure modes you must handle:**

| Condition | Behaviour |
|---|---|
| id already in the catalog | refuses; needs `--replace` or `--id` |
| no `#MP3` and no `--audio` | `BuildError` |
| `#VIDEO` holds a streaming descriptor (`v=<id>,co=...`) | treated as absent, not a path |
| `--charts-only` on a song not yet in the pack | `BuildError` |
| no `--bink-exe` | video silently skipped — this is intended, not an error |

### `letssing.py check`

Validate a pack.

```
python3 letssing.py check <pack_dir>
```

- **Returns** 0 when consistent, 1 when not
- **Reports** catalog entries missing files, files missing catalog entries, and a
  leftover `_stage/` directory
- A missing `.bk2` is reported as a problem but is **not fatal in practice**; a
  song without one plays on a black background

### `letssing.py gp4`

Rewrite `Project.gp4` from the files on disk.

```
python3 letssing.py gp4 <pack_dir>
```

- **Returns** 0, prints the file count
- Preserves the existing `content_id`, passcode and timestamps
- Excludes `_stage/` and the project file itself

**Call this after every `add` and before every build.** `pkg_build` packages
exactly what the manifest lists; songs added afterwards are dropped with no
diagnostic.

### `build.sh`

Batch wrapper over `add`.

```
./build.sh <songs_dir> <pack_dir> [extra add options...]
```

- One immediate subdirectory per song. Prefers a `*[MULTI].txt` chart when
  present — that is the duet version — and adds it with `--coop`
- Passes `--no-video`
- **Returns** 0 only if every song converted

### External: `PkgTool`

Not part of this repository. From LibOrbisPkg v0.2.

```
PkgTool.Core pkg_makegp4 --passcode 00000000000000000000000000000000 <in.pkg> <dir>
PkgTool.Core pkg_build   <dir>/Project.gp4 <out_dir>
PkgTool.Core pkg_validate <pkg>
PkgTool.Core pkg_extract --passcode 0…0 <pkg> <dir>
```

- Fake-package passcode is 32 ASCII zeros
- `pkg_validate` prints 25 `[OK]` lines on a good package
- `pkg_extract` unpacks the **outer** filesystem: content lands under `<dir>/uroot/`
- A rebuilt package differs in size from the original even with no changes; PFS
  block layout is not reproduced byte for byte. This is not a fault

## 3. Workflows

### Add songs to the retail pack

```
1. curl -C - -o ac-original.pkg "ftp://<ip>:2121/user/addcont/CUSA46879/LS2025FRADLC0000/ac.pkg"
2. verify the byte count against the console — see §4
3. PkgTool.Core pkg_makegp4 --passcode 0…0 ac-original.pkg extracted
4. ./build.sh <songs> extracted        (or letssing.py add, per song)
5. python3 letssing.py check extracted
6. python3 letssing.py gp4 extracted   ← mandatory
7. PkgTool.Core pkg_build extracted/Project.gp4 rebuilt
8. PkgTool.Core pkg_validate rebuilt/*.pkg
9. curl -T rebuilt/*.pkg "ftp://<ip>:2121/user/data/pkg/<name>.pkg"
```

### Read the game's own files

The inner PFS is encrypted on disk. Do not attempt to decrypt it. Instead, have
the user launch the game and leave it running, then read the decrypted mount:

```
/mnt/sandbox/pfsmnt/EP3617-CUSA46879_00-LS2025FRADLC0000-ac/   the DLC
/mnt/sandbox/CUSA46879_000/app0/Media/StreamingAssets/Songs/   the base game
```

### Regenerate charts after changing the converter

```
python3 letssing.py add <song.txt> --pack <pack> --charts-only
```

Rewrites only the two `.vxla` files. Seconds, against an hour of re-encoding
audio that has not changed.

## 4. Silent failure modes

Each of these was hit during development and produced no error. Treat them as
invariants to assert, not as risks to mention.

| Failure | Detection |
|---|---|
| FTP transfer truncates and `curl` still exits 0 | compare byte count with the console listing; resume with `-C -` |
| Songs added after the last `gp4` are absent from the built package | file count printed by `gp4` grows by 6 per song without video, 7 with |
| A subprocess reading stdin corrupts a `find \| while read` loop | pass `stdin=DEVNULL`; ffmpeg does this |
| A song silently replaces another with the same derived id | `add` now refuses; do not add `--replace` to make the message go away |
| Charts sit octaves above singable range | `add` prints `transposed ±N semitones`; medians should land near MIDI 60 |

## 5. Facts

Constants that are not guessable and should not be re-derived.

```
title id            CUSA46879
content id          EP3617-CUSA46879_00-LS2025FRADLC0000
entitlement label   LS2025FRADLC0000
fake pkg passcode   00000000000000000000000000000000  (32 zeros)
GoldHEN FTP         port 2121
video               Bink 2, 1280x720, 25/1 fps, magic KB2j in retail files
audio               Ogg Vorbis, 48000 Hz, stereo
cover               PNG, 512x512, 8-bit RGB
retail video rate   298 KB/s, ~47 MB per song
UltraStar timing    seconds = (GAP_ms + beat * 60000 / (BPM * 4)) / 1000
UltraStar pitch     MIDI = pitch + 60, then transposed by whole octaves
```

The pack targets the **existing** entitlement label rather than a new one. Whether
the game enumerates installed add-ons or matches a fixed list of labels is
unknown; reusing a label it already mounts makes the question moot. Do not invent
a new label without testing that first.

Formats in full: [docs/FORMATS.md](docs/FORMATS.md).

## 6. Verified, and not

**Verified on hardware.** A 216-song pack built, installed and played: song list,
previews, audio, lyrics, scoring. Songs shipped without a `.bk2` appear and play
on a black background. The package round trip — extract, edit, rebuild,
re-extract — returns byte-identical `.vxla` and `.ogg`.

**Verified on macOS.** Bink 2 encoding under Wine, via image sequences. Bink's own
AVI and QuickTime readers fail through Wine's media backend; `.LST` list files and
numbered sequences bypass it. JPEG frames crash Wine with a page fault — use PNG.

**Not verified.** Whether the game's Bink runtime accepts bitstream revision
`KB2n`, which is what the current RAD Video Tools writes; retail videos are
`KB2j`, and the encoder has no switch to emit an older revision. Until this is
settled, prefer `--no-video`.

**Unresolved.** What the `feat` tag on a `segments` interval means. It is not the
second voice — solo songs carry it, and every tagged section is full of notes.
The converter emits sections untagged.

## 7. Scope

Do not: redistribute built packs, help source copyrighted recordings, publish
extracted retail songs, or bypass any protection measure. The formats here were
read from a filesystem the console mounts in the clear; nothing was decrypted.
[LEGAL.md](LEGAL.md) is the full statement.
