# Contributing

Issues and pull requests welcome, particularly on the things this project still
does not know.

## Open questions

Answering any of these is worth more than a feature:

- **What does the `feat` tag on a `segments` interval do?** It is not the second
  voice. Solo songs carry it, and every tagged section is full of notes rather
  than being an instrumental break. See
  [docs/FORMATS.md](docs/FORMATS.md#what-segments-is-not).
- **Does the game enumerate installed DLC, or match a fixed list of entitlement
  labels?** This project sidesteps the question by reusing a label the game
  already mounts. Answering it would allow packs that add songs rather than
  replacing them.
- **Do other Let's Sing versions use the same formats?** Everything here was read
  from Let's Sing 2025 on PS4.

## Before you open a pull request

```bash
python3 test_letssing.py
```

All checks must pass. If you change how a chart is rendered, add a check that
fails when the change is wrong: the tests exist because three separate bugs in
this converter produced silently wrong output rather than an error.

Keep to the standard library. No third-party Python packages, so that the tool
runs anywhere Python does.

## What is useful in a bug report

The `.txt` chart that triggered it, if you can share one, plus what the game did.
Charts vary enormously in quality and encoding, and most parser bugs have come
from real files doing something the format documentation does not mention.

**Do not attach game files, packages, or music.** See [LEGAL.md](LEGAL.md).

## Reporting what you observe on hardware

Findings are as valuable as code. If you test something this project lists as
unverified, say so in an issue and it goes into the docs with your observation
credited. The reverse also holds: if something documented here does not match
what your console does, that is a bug in the documentation.
