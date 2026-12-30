# Scope, licensing and legal position

Not legal advice. This page states what the project is, what it contains, and
what it expects of whoever uses it, so that anyone can judge their own situation.
If your circumstances differ from the assumptions below, they are your
responsibility.

## What this project is

Research into an undocumented file format, and a tool that writes it.

The goal is interoperability: making karaoke charts authored in the open
**UltraStar** text format usable by a program that reads a different, private
format. Nothing here modifies, patches or circumvents the game itself. The game
reads its own DLC exactly as shipped; only the contents of that DLC change.

## What this repository contains

- Python source, written from scratch, MIT licensed. See [LICENSE](LICENSE).
- Documentation of file layouts observed on a running system.
- No game code, no game assets, no audio, no video, no lyrics, no note charts.
- No copy of any third-party tool.
- No keys, no signing material, no circumvention code.

`.gitignore` deliberately excludes `*.pkg`, `*.bk2`, `*.ogg` and the pack
directories, so build output cannot be committed by accident.

## How the formats were determined

By observing a legitimately obtained, running system: the PlayStation 4 mounts
each package's filesystem in the clear while the software runs, and the files
were read from that mount. No encryption was broken, no protection measure was
circumvented, no code was decompiled.

In the European Union, observing and studying a program to determine the ideas
and principles behind it is expressly permitted (Directive 2009/24/EC, art. 5(3);
in France, Code de la propriété intellectuelle art. L122-6-1 III), as is
reproduction for interoperability under the conditions of art. 6 of the same
directive (art. L122-6-1 IV). This project relies on the former: reading data
files, not decompiling code. Other jurisdictions differ.

## What using it requires of you

You are expected to hold a lawful copy of everything you put in, and to keep the
result to yourself:

- **The game.** A copy of Let's Sing 2025 you acquired lawfully.
- **The music.** UltraStar charts carry timings and lyrics, never recordings. You
  supply the audio, from music you own.
- **The console.** Modifying hardware you own is generally lawful in the EU;
  running unsigned code will breach the platform holder's terms of service, may
  void your warranty, and may get the console or account banned. That is between
  you and them.
- **Bink.** Bink is proprietary, licensed software from RAD Game Tools / Epic.
  Desktop builds run the independent [Mobipeg](https://github.com/quatric/mobipeg)
  fork of FFmpeg, including its AGPLv3 Bink 2 codec. They include the codec
  source archive, build script and license notices. They contain no RAD binaries.
  Use of a separately installed RAD encoder with the CLI is subject to RAD's terms.

**Do not redistribute the packs you build.** A finished pack contains commercial
recordings and, if you built on the retail DLC, the publisher's own songs and
charts. Sharing it is straightforward copyright infringement regardless of
anything else on this page. Keep it on your own console.

## The banner image

`docs/banner.jpg` is an illustration made for this repository. It is not a
screenshot of the game and contains none of its artwork, interface or text. The
hardware it depicts is generic and stylised; see the affiliation note below.

## Affiliation

Not affiliated with, endorsed by, or connected to Voxler, Ravenscourt, THQ
Nordic, Sony Interactive Entertainment, RAD Game Tools or Epic Games. All
trademarks belong to their respective owners. "Let's Sing" is used only to
identify the software the format belongs to.

## Takedown

If a rights holder believes something here exceeds the above, open an issue and
it will be removed or amended.
