from __future__ import annotations

import gzip
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from addon.reading_exposure_exporter.src.exposure import (
    KANJI_FILE,
    MANIFEST_FILE,
    WORDS_FILE,
    SourceConfig,
    collect_exposure,
    export_reading_exposure,
    query_gsm,
    query_subminer,
)


class ExposureExportTest(unittest.TestCase):
    def test_query_subminer_counts_cumulative_windows(self) -> None:
        now = 2_000_000.0
        db_path = create_subminer_db(now)

        words, kanji = query_subminer(db_path, now)

        word = one(row for row in words if row["word"] == "読む")
        self.assertEqual(2, word["totalCount"])
        self.assertEqual(1, word["last7DaysCount"])
        self.assertEqual(2, word["last14DaysCount"])
        self.assertEqual(2, word["last31DaysCount"])
        self.assertEqual(int((now - 2 * 86_400) * 1000), word["lastSeenAtMillis"])
        kanji_row = one(row for row in kanji if row["kanji"] == "読")
        self.assertEqual(3, kanji_row["totalCount"])

    def test_query_gsm_counts_line_occurrences(self) -> None:
        now = 2_000_000.0
        db_path = create_gsm_db(now)

        words, kanji = query_gsm(db_path, now)

        self.assertEqual(1, len(words))
        self.assertEqual("見る", words[0]["word"])
        self.assertEqual(2, words[0]["totalCount"])
        self.assertEqual(1, words[0]["last7DaysCount"])
        self.assertEqual(1, words[0]["last14DaysCount"])
        self.assertEqual(2, words[0]["last31DaysCount"])
        self.assertEqual(1, len(kanji))
        self.assertEqual("見", kanji[0]["kanji"])

    def test_collect_exposure_merges_sources_and_records_missing_sources(self) -> None:
        now = 2_000_000.0
        subminer = create_subminer_db(now)
        missing = Path(tempfile.mkdtemp()) / "missing.db"

        exposure = collect_exposure(
            [
                SourceConfig("subminer", subminer, True),
                SourceConfig("gsm", missing, True),
            ],
            now,
        )

        self.assertIn(("読む", "よむ"), exposure["words"])
        statuses = {source["name"]: source["status"] for source in exposure["sources"]}
        self.assertEqual("ok", statuses["subminer"])
        self.assertEqual("missing", statuses["gsm"])

    def test_collect_exposure_reports_schema_errors(self) -> None:
        now = 2_000_000.0
        broken = create_empty_db("immersion.sqlite")

        exposure = collect_exposure([SourceConfig("subminer", broken, True)], now)

        statuses = {source["name"]: source["status"] for source in exposure["sources"]}
        self.assertTrue(statuses["subminer"].startswith("schema-error: missing required tables:"))
        self.assertIn("imm_words", statuses["subminer"])
        self.assertEqual({}, exposure["words"])
        self.assertEqual({}, exposure["kanji"])

    def test_export_writes_manifest_and_gzipped_payloads(self) -> None:
        now = time.time()
        db_path = create_subminer_db(now)
        media_dir = Path(tempfile.mkdtemp())

        manifest = export_reading_exposure(
            media_dir,
            {
                "include_subminer": True,
                "include_gsm": False,
                "subminer_db_path": str(db_path),
            },
            now,
        )

        self.assertEqual(1, manifest["schemaVersion"])
        self.assertEqual("reading-exposure-v1", manifest["contract"])
        self.assertTrue((media_dir / MANIFEST_FILE).exists())
        words = read_gzip_json(media_dir / WORDS_FILE)
        kanji = read_gzip_json(media_dir / KANJI_FILE)
        self.assertEqual("読む", words["words"][0]["word"])
        self.assertEqual("読", kanji["kanji"][0]["kanji"])

    def test_export_tolerates_invalid_limits_and_string_booleans(self) -> None:
        now = time.time()
        db_path = create_subminer_db(now)
        media_dir = Path(tempfile.mkdtemp())

        manifest = export_reading_exposure(
            media_dir,
            {
                "include_subminer": True,
                "include_gsm": "false",
                "subminer_db_path": str(db_path),
                "max_words": "not-a-number",
                "max_kanji": "not-a-number",
            },
            now,
        )

        statuses = {source["name"]: source["status"] for source in manifest["sources"]}
        self.assertEqual("disabled", statuses["gsm"])
        self.assertEqual(1, manifest["totalWords"])
        self.assertEqual(1, manifest["totalKanji"])


def create_subminer_db(now: float) -> Path:
    path = Path(tempfile.mkdtemp()) / "immersion.sqlite"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE imm_words(id INTEGER PRIMARY KEY, word TEXT, reading TEXT);
        CREATE TABLE imm_word_line_occurrences(line_id INTEGER, word_id INTEGER, occurrence_count INTEGER);
        CREATE TABLE imm_kanji(id INTEGER PRIMARY KEY, kanji TEXT);
        CREATE TABLE imm_kanji_line_occurrences(line_id INTEGER, kanji_id INTEGER, occurrence_count INTEGER);
        CREATE TABLE imm_subtitle_lines(line_id INTEGER PRIMARY KEY, CREATED_DATE INTEGER);
        """
    )
    recent_ms = int((now - 2 * 86_400) * 1000)
    older_ms = int((now - 10 * 86_400) * 1000)
    conn.executemany("INSERT INTO imm_subtitle_lines VALUES (?, ?)", [(1, recent_ms), (2, older_ms)])
    conn.execute("INSERT INTO imm_words VALUES (1, '読む', 'よむ')")
    conn.executemany("INSERT INTO imm_word_line_occurrences VALUES (?, 1, ?)", [(1, 1), (2, 1)])
    conn.execute("INSERT INTO imm_kanji VALUES (1, '読')")
    conn.executemany("INSERT INTO imm_kanji_line_occurrences VALUES (?, 1, ?)", [(1, 2), (2, 1)])
    conn.commit()
    conn.close()
    return path


def create_empty_db(name: str) -> Path:
    path = Path(tempfile.mkdtemp()) / name
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE placeholder(id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()
    return path


def create_gsm_db(now: float) -> Path:
    path = Path(tempfile.mkdtemp()) / "gsm.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE words(id INTEGER PRIMARY KEY, word TEXT, reading TEXT);
        CREATE TABLE word_occurrences(id INTEGER PRIMARY KEY, word_id TEXT, line_id TEXT);
        CREATE TABLE kanji(id INTEGER PRIMARY KEY, character TEXT);
        CREATE TABLE kanji_occurrences(id INTEGER PRIMARY KEY, kanji_id TEXT, line_id TEXT);
        CREATE TABLE game_lines(id TEXT PRIMARY KEY, timestamp REAL);
        """
    )
    conn.executemany("INSERT INTO game_lines VALUES (?, ?)", [("a", now - 3 * 86_400), ("b", now - 20 * 86_400)])
    conn.execute("INSERT INTO words VALUES (1, '見る', 'みる')")
    conn.executemany("INSERT INTO word_occurrences VALUES (?, 1, ?)", [(1, "a"), (2, "b")])
    conn.execute("INSERT INTO kanji VALUES (1, '見')")
    conn.executemany("INSERT INTO kanji_occurrences VALUES (?, 1, ?)", [(1, "a"), (2, "b")])
    conn.commit()
    conn.close()
    return path


def read_gzip_json(path: Path) -> dict:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return json.load(handle)


def one(values):
    found = list(values)
    if len(found) != 1:
        raise AssertionError(f"Expected one value, got {found!r}")
    return found[0]


if __name__ == "__main__":
    unittest.main()
