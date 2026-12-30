# Let's Sing 2025 file formats

Reverse-engineered from the retail French song pack on a PS4 running GoldHEN,
title `CUSA46879`, publisher code `EP3617`. The game is a Unity build.

## Getting at the files yourself

PKG contents are not readable on disk: the inner PFS is XTS-AES encrypted, so
`/user/addcont/CUSA46879/LS2025FRADLC0000/ac.pkg` is opaque. You do not need to
break that. **While the game is running the PS4 mounts every PFS decrypted**, and
GoldHEN's FTP server exposes the mount:

```
/mnt/sandbox/pfsmnt/EP3617-CUSA46879_00-LS2025FRADLC0000-ac/   the DLC
/mnt/sandbox/CUSA46879_000/app0/                               the base game
```

Launch the game, leave it on the song select screen, and browse over FTP on port
2121. Base game songs live at `app0/Media/StreamingAssets/Songs/` in the same
layout, minus covers.

## Song pack layout

```
name.txt          pack name, e.g. "songs_fr" -- picks the catalog filename
songs_fr.json     song catalog
param.sfx         Unity-generated PKG parameters
sce_sys/
Songs/
  audio/<id>.ogg                  Vorbis, 48000 Hz, stereo, ~2-3 MB
  audio_preview/<id>_preview.ogg  ~30 s, ~300 KB
  beats/<id>.json                 beat grid and spectrum analysis config
  covers/<id>.png                 512x512, 8-bit RGB
  videos/<id>.bk2                 Bink 2, 1280x720, 25 fps, ~50 MB
  vxla/<id>.vxla                  note chart
  vxla_feat/<id>_feat.vxla        second voice for duets and featurings
```

Every folder holds exactly one file per song, keyed on the same id. Ids are the
title in PascalCase with accents and punctuation stripped: `Dernière Danse` →
`DerniereDanse`, `C'est la Vie (MIK)` → `CEstLaVieMIK`.

## Catalog: `<name>.json`

Plain JSON, UTF-8:

```json
{
    "name": "Fr",
    "songs": [
        {
            "id": "Impala",
            "artist": "Adèle Castillon",
            "title": "Impala",
            "gender": "Women",
            "year": 2023,
            "timeless": "",
            "genre": "Pop",
            "theme": "Love",
            "difficulty": "VeryEasy",
            "coopfriendly": "Coop"
        }
    ]
}
```

Observed value sets across the 25 retail French songs:

| Field | Values |
|---|---|
| `gender` | `Women` `Men` `Both` |
| `difficulty` | `VeryEasy` `Easy` `Medium` `Hard` `VeryHard` |
| `genre` | `Pop` `Rock` `Ballad` |
| `theme` | `Love` `Deep` `Party` |
| `timeless` | `Timeless` or empty |
| `coopfriendly` | `Coop` or empty |

Other packs may use values not in this list; these are what one pack happened to
contain, not the game's full enumeration.

## The `.vxla` note chart

Plain XML. CRLF line endings, tab indentation, every timestamp in seconds with
exactly three decimals. Apostrophes are left unescaped in attribute values.

```xml
<?xml version="1.0" encoding="UTF-8"?>

<AnnotationFile version="3.0">
	<IntervalLayer datatype="STRING" name="segments">
		<Interval t1="0.000" t2="31.910" value="feat" />
	</IntervalLayer>

	<IntervalLayer datatype="STRING" name="lyrics">
		<Interval t1="8.143" t2="8.418" value="Dans " />
	</IntervalLayer>

	<IntervalLayer datatype="STRING" name="notes_full">
		<Interval t1="8.143" t2="8.418" value="#p62#.Dans" />
		<Interval t1="8.418" t2="8.680" value="#p62#.mon#h" />
	</IntervalLayer>
</AnnotationFile>
```

### Layers

| Name | Content |
|---|---|
| `segments` | tiles the song; value `feat` marks the second voice's parts, otherwise empty |
| `practice` | region offered in practice mode |
| `pages` | one interval per displayed lyric line, tiling the whole song from 0 |
| `lyrics` | one interval per syllable, see the spacing rule below |
| `notes_full` | one interval per scored note, see below |
| `language` | one interval spanning the song, e.g. `french` |

### Syllable spacing

The two formats mark word boundaries in opposite places, and getting this wrong
runs every word of a song together.

- **UltraStar** puts a *leading* space on the syllable that starts a new word.
  Some writers use a trailing space on the syllable that ends one instead.
- **Let's Sing** only ever uses a *trailing* space, and never puts one on the
  last syllable of a displayed line.

Measured over the retail French pack: 0 leading spaces in 355 syllables, and 0
trailing spaces across 60 line endings. `render_lyrics` in `letssing.py`
normalises either input convention onto this one. A standalone `~` or `\~`
holds the previous syllable. Within a page, the lyric interval extends across
those pitches while `notes_full` keeps every scored note.

### `notes_full` values

```
#p<MIDI>#.<syllable>[#h]
```

- `<MIDI>` is the absolute MIDI note number.
- `<syllable>` is the lyric with trailing whitespace stripped.
- `#h` marks the note as a **bonus note**: the lyric is highlighted and hitting it
  scores extra. This is the same idea as UltraStar's golden notes. Between 37% and
  60% of notes carry it in retail packs, so the game is generous with them.
- Freestyle notes carry `-` as their syllable and have no entry in the `lyrics`
  layer.

### Mapping from UltraStar

UltraStar note lines are `<kind> <startBeat> <lengthBeat> <pitch> <text>`, where an
UltraStar beat is a sixteenth note and `#GAP` offsets beat 0 within the audio:

```
seconds = (GAP_ms + beat * 60000 / (BPM * 4)) / 1000
MIDI    = ultrastar_pitch + 60          # UltraStar pitch 0 is middle C
```

| UltraStar | Let's Sing |
|---|---|
| `:` normal | plain note |
| `*` golden | note with `#h` |
| `R` rap | plain note |
| `G` golden rap | note with `#h` |
| `F` freestyle | `#p<MIDI>#.-`, omitted from `lyrics` |
| `-` line break | boundary between two `pages` intervals |
| `P1` / `P2` | see duets below |

Other UltraStar tags worth knowing: `#END` gives the song end in milliseconds and
is used in preference to the last note; `#VIDEO` sometimes holds a streaming
descriptor such as `v=Y1sWOW23md0,co=...,bg=...` rather than a filename, in which
case there is no local video to convert.

### The two charts per song

`vxla/` and `vxla_feat/` are **not the same document with different contents**. They carry different layer sets.

| | `vxla/<id>.vxla` | `vxla_feat/<id>_feat.vxla` |
|---|---|---|
| `practice` | yes | no |
| `pages` `lyrics` `notes_full` | first voice | first voice, identical |
| `pages2` `lyrics2` `notes2_full` | absent | second voice |

The second voice lives in the `*2` layers of the `_feat` file, not in a separate
file. **When a song has no second voice those three layers are present and
empty**. Retail packs never duplicate the first voice into them.

Verified on the retail pack: `PopcornSale_feat.vxla` is 87 bytes larger than
`PopcornSale.vxla`, the difference being exactly the dropped `practice` layer and
three empty `*2` layers. `CEstLaVieMIK_feat.vxla` is 33 KB larger and its `*2`
layers hold 256 notes against the first voice's 533, so a second voice *adds*
material rather than splitting what the first voice sings.

Layer order within a file is not significant: two retail `_feat` files list the
`*2` layers in different orders.

An UltraStar duet chart splits its notes with `P1` and `P2` marker lines, which
map onto the first voice and the `*2` layers respectively.

### What `segments` is not

`segments` tiles the song into sections, 9 to 17 of them each covering several
lyric lines, and tags some of them `feat`. **It is not the second voice.** Solo
songs carry `feat` sections too: `PopcornSale` has three despite empty `*2`
layers, and every tagged section is full of notes rather than being an
instrumental break.

What earns a section that tag is unresolved. `letssing.py` emits one untagged
section spanning the song, which is a valid shape, since untagged sections are the
majority in retail files, but it means a converted song will not reproduce
whatever behaviour the tag drives.

## `beats/<id>.json`

```json
{
 "song": "AmourPlastique",
 "spectrumBands": [{"startIndex": 0, "endIndex": 18, "mainIndex": 7}, ...],
 "spectrumIndexSelection": [4, 7, 10, 16, 18],
 "bpm": [{"startTime": 0, "value": 120}],
 "beats": [0.21, 0.76, 1.733, 2.72, ...]
}
```

`bpm` is the musical tempo, not UltraStar's sixteenth-note figure, and `beats` are
quarter-note positions. In retail files the beats come from an onset detector and
are slightly irregular; `spectrumBands` are three per-song FFT bands over 512 bins.

Both drive background visuals only. `letssing.py` emits a regular beat grid and a
generic band split, which is why the visualiser may react less tightly than on a
retail song. If that ever matters, replace `build_beats`.

## `videos/<id>.bk2`

Bink 2, magic `KB2j`. Header is little-endian after the 4-byte magic:

| Offset | Field |
|---|---|
| 0x00 | magic `KB2j` |
| 0x04 | file size minus 8 |
| 0x08 | frame count |
| 0x0C | largest frame size |
| 0x14 | width |
| 0x18 | height |
| 0x1C | fps numerator |
| 0x20 | fps denominator |

Retail songs are 1280×720 at 25/1 fps, with the frame count matching the song
length exactly (4213 frames = 168.52 s for a chart ending at `t2="168.520"`).

## `param.sfx`

Unity's PS4 param file, plain XML. `CATEGORY` is `ac` for additional content and
`CONTENT_ID` must match the PKG being built:

```xml
<param key="CATEGORY">ac</param>
<param key="CONTENT_ID">EP3617-CUSA46879_00-LS2025FRADLC0000</param>
<param key="TITLE_ID">CUSA46879</param>
```

## Open question

Whether the game enumerates installed DLC dynamically or matches a hardcoded list
of entitlement labels is **not known**. This repo sidesteps it by reusing the
existing `LS2025FRADLC0000` label rather than inventing a new one, that label is
already mounted, so it works either way. If you want a genuinely additional pack
rather than a replacement, that question has to be answered first.
