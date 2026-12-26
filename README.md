# Reading Exposure Exporter

[![Discord](https://img.shields.io/discord/754001738184392704?logo=discord&label=Discord)](https://characterdictionary.tokyo/discord)

Anki add-on that exports recent Japanese word and kanji exposure from local
immersion databases into Anki `collection.media` for any app that wants a
local reading-exposure signal.

It writes:

- `_reading_exposure_manifest.json`
- `_reading_exposure_words.json.gz`
- `_reading_exposure_kanji.json.gz`

The add-on reads supported sources in SQLite read-only mode. Missing sources
are skipped.

Supported sources:

- SubMiner: `~/.config/SubMiner/immersion.sqlite`
- GameSentenceMiner: `~/.config/GameSentenceMiner/gsm.db`

Run tests:

```bash
python -m unittest discover -s tests
```

The manifest uses the `reading-exposure-v1` contract and points to the word and
kanji payload files. Consumers should treat the files as optional and ignore
unknown fields.

CI runs lint, tests, and coverage on every push.
