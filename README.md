# Kani Reading Exposure

Anki add-on that exports recent Japanese word and kanji exposure from local
immersion databases into Anki `collection.media` for Kani / Kanji Anki.

It writes:

- `_kani_reading_exposure_manifest.json`
- `_kani_reading_exposure_words.json.gz`
- `_kani_reading_exposure_kanji.json.gz`

The add-on reads supported sources in SQLite read-only mode. Missing sources
are skipped.

Supported sources:

- SubMiner: `~/.config/SubMiner/immersion.sqlite`
- GameSentenceMiner: `~/.config/GameSentenceMiner/gsm.db`

Run tests:

```bash
python -m unittest discover -s tests
```

CI runs lint, tests, and coverage on every push. The SonarQube job runs when
the private repository has a `SONAR_TOKEN` Actions secret.
