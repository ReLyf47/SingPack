# Building and installing `ac.pkg`

Verified end to end on macOS against a retail Let's Sing 2025 French song pack:
extracted, songs added, rebuilt, re-extracted, contents compared byte for byte.
The largest pack built this way held 216 songs at 2.4 GB. Steps 6 and 7 —
installing and playing — have not been run.

**This does not need Windows.** LibOrbisPkg ships `PkgTool.Core` for macOS and
Linux and it both extracts and builds. Only optional Bink video encoding needs a
Windows binary, and that runs under Wine — see [TOOLING.md](TOOLING.md).

Read [LEGAL.md](../LEGAL.md) first. In short: own the game, own the music, keep
the result to yourself.

## Why rebuild the French pack instead of making a new one

The game mounts DLC by entitlement label. Whether it enumerates every installed
add-on or matches a fixed list of labels is unknown (see
[FORMATS.md](FORMATS.md#open-question)). Reusing the label the game already
mounts — `LS2025FRADLC0000` — makes the question irrelevant.

The cost is that your pack *replaces* the French songs unless you keep them. The
procedure below extracts the retail pack first, so you append to it.

## 1. Back up the retail pack

With the console on and GoldHEN's FTP server running:

```bash
curl -C - --retry 3 -o ac-original.pkg \
  "ftp://192.168.1.94:2121/user/addcont/CUSA46879/LS2025FRADLC0000/ac.pkg"
```

> **Check the size.** A dropped FTP connection makes `curl` exit 0 on a truncated
> file — this happened during development, stopping at 654 MB of 1318 MB while
> reporting success. Compare against the size the console reports, and re-run the
> command above to resume if it is short. `-C -` continues rather than restarting.

Keep this file. Reinstalling it is how you undo everything.

## 2. Extract it

`pkg_makegp4` unpacks the contents **and** writes the `Project.gp4` needed to
build it again:

```bash
./PkgTool.Core pkg_makegp4 --passcode 00000000000000000000000000000000 \
  ac-original.pkg extracted
```

The passcode is 32 zero characters. You can confirm it afterwards: the generated
`Project.gp4` records the one it used.

You get `name.txt`, `songs_fr.json`, `param.sfx`, `sce_sys/`, `Songs/` with its
seven subfolders, and `Project.gp4`.

Sanity-check the package first if you like — `pkg_validate ac-original.pkg`
prints one `[OK]` per hash and signature.

## 3. Add your songs

Point the converter at the extracted folder so new songs land beside the retail
ones and get appended to the existing catalog:

```bash
python3 letssing.py add "Queen - Bohemian Rhapsody/song.txt" --pack extracted \
    --gender Men --genre Rock --difficulty Hard
```

For a whole library, `./build.sh <songs-dir> extracted` loops over every
subdirectory, preferring `[MULTI]` charts and passing `--no-video`.

> **Ids are derived from the title, and they collide.** Kyo's "Dernière danse"
> produces the same id as the retail pack's own entry. `add` refuses rather than
> overwrite, naming what is already there; pass `--replace` if you mean it, or
> `--id` to file the new song under another name. Two such collisions turned up
> in a 191-song batch.

Then check the pack:

```bash
python3 letssing.py check extracted
```

`check` reports a missing `.bk2` as a problem. If you are shipping without
background video that is expected — read the list, confirm nothing else is wrong,
and carry on. It also flags a leftover `_stage/` folder, which must be deleted
before packaging: it holds Bink input, not pack content.

## 4. Refresh the project file

`pkg_build` packages **exactly** the files `Project.gp4` lists. A song added in
step 3 is silently left out of the PKG unless the list is rewritten:

```bash
python3 letssing.py gp4 extracted
```

This preserves the existing `content_id`, passcode and timestamps, and skips
`_stage/` and the project file itself. It prints the file count — check it grew
by six per song added without video, seven with.

## 5. Rebuild

```bash
./PkgTool.Core pkg_build extracted/Project.gp4 rebuilt
./PkgTool.Core pkg_validate rebuilt/*.pkg
```

Output is `rebuilt/EP3617-CUSA46879_00-LS2025FRADLC0000.pkg`. Validation should
print 25 `[OK]` lines and nothing else.

The rebuilt file will not be the same size as the original even with no changes —
PFS block layout differs. That is expected.

To convince yourself the songs really made it in, extract the result and look:

```bash
./PkgTool.Core pkg_extract --passcode 00000000000000000000000000000000 \
  rebuilt/*.pkg verify
ls verify/uroot/Songs/vxla/
```

Note the `uroot/` prefix — `pkg_extract` unpacks the outer filesystem, so the
song folders sit one level below where you might expect.

## 6. Install — not yet verified

Copy the PKG to a USB drive, or push it to `/user/data/pkg/` over FTP, which is
where the GoldHEN package installer looks:

```bash
curl -T rebuilt/EP3617-CUSA46879_00-LS2025FRADLC0000.pkg \
  "ftp://192.168.1.94:2121/user/data/pkg/mypack.pkg"
```

Expect roughly 700 KB/s, so around an hour for a 2.4 GB pack. Verify the size on
the console afterwards — FTP transfers here have been seen to truncate while
still reporting success.

Make sure the console has room for the package **and** its installation at the
same time: the existing add-on is not freed until the new one lands. Budget twice
the pack size, and delete the PKG from `/user/data/pkg/` once installed.

Then run the GoldHEN package installer from the home screen. If the console
refuses to install over the existing add-on, delete the DLC first from
*Settings → Storage → Applications → Let's Sing 2025 → Add-ons*.

## 7. Verify in game

Launch the game and open song select. Your songs should appear alongside the
retail French ones. Check in this order, since each failure points somewhere
different:

| Symptom | Look at |
|---|---|
| Song missing from the list | catalog entry, or the pack was not mounted |
| Song listed but will not start | a missing file — run `letssing.py check` |
| Lyrics drift from the music | `#GAP` in the UltraStar file |
| Lyrics in time but pitch bar wrong | pitch mapping, see [FORMATS.md](FORMATS.md) |
| Words run together | syllable spacing, see [FORMATS.md](FORMATS.md#syllable-spacing) |
| Black background | `.bk2` missing or not Bink 2 |
| Half your songs absent | `gp4` was not re-run after adding them |
| A song replaced by another | id collision — check the catalog for duplicates |

**Whether a song works at all without a `.bk2` is the open question.** Every
retail song has one: 15 of 15 in the base game, 25 of 25 in the French DLC. That
is not proof one is required, but there is no counter-example either. A pack
mixing songs with and without video answers it in a single install.

To inspect what the game actually mounted, leave it on the song select screen and
browse
`/mnt/sandbox/pfsmnt/EP3617-CUSA46879_00-LS2025FRADLC0000-ac/` over FTP.

## Rolling back

Delete the add-on from the console's storage settings and reinstall the `ac.pkg`
you kept in step 1. The base game is never touched by any of this.
