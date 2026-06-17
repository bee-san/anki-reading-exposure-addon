from __future__ import annotations

import gzip
import json
import os
import sqlite3
import tempfile
import time
from contextlib import closing, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

MANIFEST_FILE = "_reading_exposure_manifest.json"
WORDS_FILE = "_reading_exposure_words.json.gz"
KANJI_FILE = "_reading_exposure_kanji.json.gz"
LEGACY_KANI_FILES = (
    "_kani_reading_exposure_manifest.json",
    "_kani_reading_exposure_words.json.gz",
    "_kani_reading_exposure_kanji.json.gz",
)
SCHEMA_VERSION = 1
DAY_SECONDS = 86_400


class SourceSchemaError(sqlite3.Error):
    """Raised when a known source database does not match its expected schema."""


@dataclass
class ExposureBucket:
    total_count: int = 0
    last_7_days_count: int = 0
    last_14_days_count: int = 0
    last_31_days_count: int = 0
    last_seen_at_millis: int = 0
    source_counts: dict[str, int] = field(default_factory=dict)

    def add(
        self,
        source: str,
        total_count: int,
        last_7_days_count: int,
        last_14_days_count: int,
        last_31_days_count: int,
        last_seen_at_millis: int,
    ) -> None:
        total = max(0, int(total_count or 0))
        self.total_count += total
        self.last_7_days_count += max(0, int(last_7_days_count or 0))
        self.last_14_days_count += max(0, int(last_14_days_count or 0))
        self.last_31_days_count += max(0, int(last_31_days_count or 0))
        self.last_seen_at_millis = max(self.last_seen_at_millis, max(0, int(last_seen_at_millis or 0)))
        self.source_counts[source] = self.source_counts.get(source, 0) + total


@dataclass(frozen=True)
class SourceConfig:
    name: str
    path: Path
    enabled: bool


def default_sources(config: dict[str, Any]) -> list[SourceConfig]:
    return [
        SourceConfig(
            "subminer",
            Path(os.path.expanduser(str(config.get("subminer_db_path", "~/.config/SubMiner/immersion.sqlite")))),
            config_bool(config, "include_subminer", True),
        ),
        SourceConfig(
            "gsm",
            Path(os.path.expanduser(str(config.get("gsm_db_path", "~/.config/GameSentenceMiner/gsm.db")))),
            config_bool(config, "include_gsm", True),
        ),
    ]


def export_reading_exposure(
    media_dir: Path | str,
    config: dict[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    config = config or {}
    generated_at_seconds = time.time() if now is None else now
    exposure = collect_exposure(default_sources(config), generated_at_seconds)
    max_words = config_int(config, "max_words", 50_000, minimum=0)
    max_kanji = config_int(config, "max_kanji", 10_000, minimum=0)
    words = exposure_words(exposure["words"], max_words)
    kanji = exposure_kanji(exposure["kanji"], max_kanji)
    manifest = {
        "schemaVersion": SCHEMA_VERSION,
        "contract": "reading-exposure-v1",
        "producer": "reading-exposure-exporter",
        "generatedAt": generated_at_seconds,
        "generatedAtMillis": int(generated_at_seconds * 1000),
        "windowsDays": [7, 14, 31],
        "wordFile": WORDS_FILE,
        "kanjiFile": KANJI_FILE,
        "totalWords": len(words),
        "totalKanji": len(kanji),
        "sources": exposure["sources"],
    }
    target_dir = Path(media_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_gzip_json(target_dir / WORDS_FILE, {"schemaVersion": SCHEMA_VERSION, "words": words})
    atomic_write_gzip_json(target_dir / KANJI_FILE, {"schemaVersion": SCHEMA_VERSION, "kanji": kanji})
    atomic_write_json(target_dir / MANIFEST_FILE, manifest)
    return manifest


def collect_exposure(sources: list[SourceConfig], now: float) -> dict[str, Any]:
    words: dict[tuple[str, str], ExposureBucket] = {}
    kanji: dict[str, ExposureBucket] = {}
    summaries = []
    for source in sources:
        if not source.enabled:
            summaries.append(
                {"name": source.name, "path": str(source.path), "status": "disabled", "words": 0, "kanji": 0}
            )
            continue
        if not source.path.exists():
            summaries.append(
                {"name": source.name, "path": str(source.path), "status": "missing", "words": 0, "kanji": 0}
            )
            continue
        try:
            source_words, source_kanji = query_source(source, now)
        except SourceSchemaError as exc:
            summaries.append(
                {
                    "name": source.name,
                    "path": str(source.path),
                    "status": f"schema-error: {exc}",
                    "words": 0,
                    "kanji": 0,
                }
            )
            continue
        except sqlite3.Error as exc:
            summaries.append(
                {"name": source.name, "path": str(source.path), "status": f"error: {exc}", "words": 0, "kanji": 0}
            )
            continue
        merge_word_rows(words, source.name, source_words)
        merge_kanji_rows(kanji, source.name, source_kanji)
        summaries.append(
            {
                "name": source.name,
                "path": str(source.path),
                "status": "ok",
                "words": len(source_words),
                "kanji": len(source_kanji),
            }
        )
    return {"words": words, "kanji": kanji, "sources": summaries}


def query_source(source: SourceConfig, now: float) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if source.name == "subminer":
        return query_subminer(source.path, now)
    if source.name == "gsm":
        return query_gsm(source.path, now)
    raise SourceSchemaError(f"unsupported source: {source.name}")


def query_subminer(path: Path, now: float) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    cutoffs = millisecond_cutoffs(now)
    with closing(read_only_connection(path)) as conn:
        required = {
            "imm_words",
            "imm_word_line_occurrences",
            "imm_kanji",
            "imm_kanji_line_occurrences",
            "imm_subtitle_lines",
        }
        require_tables(conn, required)
        words = rows_as_dicts(
            conn,
            """
            SELECT w.word AS word,
                   COALESCE(w.reading, '') AS reading,
                   SUM(o.occurrence_count) AS totalCount,
                   SUM(CASE WHEN l.CREATED_DATE >= ? THEN o.occurrence_count ELSE 0 END) AS last7DaysCount,
                   SUM(CASE WHEN l.CREATED_DATE >= ? THEN o.occurrence_count ELSE 0 END) AS last14DaysCount,
                   SUM(CASE WHEN l.CREATED_DATE >= ? THEN o.occurrence_count ELSE 0 END) AS last31DaysCount,
                   MAX(l.CREATED_DATE) AS lastSeenAtMillis
            FROM imm_words w
            JOIN imm_word_line_occurrences o ON o.word_id = w.id
            JOIN imm_subtitle_lines l ON l.line_id = o.line_id
            GROUP BY w.id, w.word, w.reading
            """,
            (cutoffs[7], cutoffs[14], cutoffs[31]),
        )
        kanji = rows_as_dicts(
            conn,
            """
            SELECT k.kanji AS kanji,
                   SUM(o.occurrence_count) AS totalCount,
                   SUM(CASE WHEN l.CREATED_DATE >= ? THEN o.occurrence_count ELSE 0 END) AS last7DaysCount,
                   SUM(CASE WHEN l.CREATED_DATE >= ? THEN o.occurrence_count ELSE 0 END) AS last14DaysCount,
                   SUM(CASE WHEN l.CREATED_DATE >= ? THEN o.occurrence_count ELSE 0 END) AS last31DaysCount,
                   MAX(l.CREATED_DATE) AS lastSeenAtMillis
            FROM imm_kanji k
            JOIN imm_kanji_line_occurrences o ON o.kanji_id = k.id
            JOIN imm_subtitle_lines l ON l.line_id = o.line_id
            GROUP BY k.id, k.kanji
            """,
            (cutoffs[7], cutoffs[14], cutoffs[31]),
        )
    return words, kanji


def query_gsm(path: Path, now: float) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    cutoffs = second_cutoffs(now)
    with closing(read_only_connection(path)) as conn:
        required = {"words", "word_occurrences", "kanji", "kanji_occurrences", "game_lines"}
        require_tables(conn, required)
        words = rows_as_dicts(
            conn,
            """
            SELECT w.word AS word,
                   COALESCE(w.reading, '') AS reading,
                   COUNT(*) AS totalCount,
                   SUM(CASE WHEN gl.timestamp >= ? THEN 1 ELSE 0 END) AS last7DaysCount,
                   SUM(CASE WHEN gl.timestamp >= ? THEN 1 ELSE 0 END) AS last14DaysCount,
                   SUM(CASE WHEN gl.timestamp >= ? THEN 1 ELSE 0 END) AS last31DaysCount,
                   CAST(MAX(gl.timestamp) * 1000 AS INTEGER) AS lastSeenAtMillis
            FROM words w
            JOIN word_occurrences o ON CAST(o.word_id AS INTEGER) = w.id
            JOIN game_lines gl ON gl.id = o.line_id
            GROUP BY w.id, w.word, w.reading
            """,
            (cutoffs[7], cutoffs[14], cutoffs[31]),
        )
        kanji = rows_as_dicts(
            conn,
            """
            SELECT k.character AS kanji,
                   COUNT(*) AS totalCount,
                   SUM(CASE WHEN gl.timestamp >= ? THEN 1 ELSE 0 END) AS last7DaysCount,
                   SUM(CASE WHEN gl.timestamp >= ? THEN 1 ELSE 0 END) AS last14DaysCount,
                   SUM(CASE WHEN gl.timestamp >= ? THEN 1 ELSE 0 END) AS last31DaysCount,
                   CAST(MAX(gl.timestamp) * 1000 AS INTEGER) AS lastSeenAtMillis
            FROM kanji k
            JOIN kanji_occurrences o ON CAST(o.kanji_id AS INTEGER) = k.id
            JOIN game_lines gl ON gl.id = o.line_id
            GROUP BY k.id, k.character
            """,
            (cutoffs[7], cutoffs[14], cutoffs[31]),
        )
    return words, kanji


def merge_word_rows(target: dict[tuple[str, str], ExposureBucket], source: str, rows: list[dict[str, Any]]) -> None:
    for row in rows:
        word = str(row.get("word") or "")
        if not word:
            continue
        key = (word, str(row.get("reading") or ""))
        add_row(target.setdefault(key, ExposureBucket()), source, row)


def merge_kanji_rows(target: dict[str, ExposureBucket], source: str, rows: list[dict[str, Any]]) -> None:
    for row in rows:
        kanji = str(row.get("kanji") or "")
        if not kanji:
            continue
        add_row(target.setdefault(kanji, ExposureBucket()), source, row)


def add_row(bucket: ExposureBucket, source: str, row: dict[str, Any]) -> None:
    bucket.add(
        source,
        int(row.get("totalCount") or 0),
        int(row.get("last7DaysCount") or 0),
        int(row.get("last14DaysCount") or 0),
        int(row.get("last31DaysCount") or 0),
        int(row.get("lastSeenAtMillis") or 0),
    )


def exposure_words(rows: dict[tuple[str, str], ExposureBucket], limit: int) -> list[dict[str, Any]]:
    out = [
        {
            "word": word,
            "reading": reading,
            **bucket_payload(bucket),
        }
        for (word, reading), bucket in rows.items()
    ]
    return sorted(out, key=exposure_sort_key)[: max(0, limit)]


def exposure_kanji(rows: dict[str, ExposureBucket], limit: int) -> list[dict[str, Any]]:
    out = [{"kanji": kanji, **bucket_payload(bucket)} for kanji, bucket in rows.items()]
    return sorted(out, key=exposure_sort_key)[: max(0, limit)]


def bucket_payload(bucket: ExposureBucket) -> dict[str, Any]:
    return {
        "totalCount": bucket.total_count,
        "last7DaysCount": bucket.last_7_days_count,
        "last14DaysCount": bucket.last_14_days_count,
        "last31DaysCount": bucket.last_31_days_count,
        "lastSeenAtMillis": bucket.last_seen_at_millis,
        "sourceCounts": dict(sorted(bucket.source_counts.items())),
    }


def exposure_sort_key(row: dict[str, Any]) -> tuple[int, int, int, int, str]:
    label = str(row.get("kanji") or row.get("word") or "")
    return (
        -int(row.get("last7DaysCount") or 0),
        -int(row.get("last31DaysCount") or 0),
        -int(row.get("totalCount") or 0),
        -int(row.get("lastSeenAtMillis") or 0),
        label,
    )


def read_only_connection(path: Path) -> sqlite3.Connection:
    uri = f"file:{quote(str(path), safe='/')}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def config_bool(config: dict[str, Any], key: str, default: bool) -> bool:
    value = config.get(key, default)
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    return bool(value)


def config_int(config: dict[str, Any], key: str, default: int, minimum: int) -> int:
    try:
        value = int(config.get(key, default))
    except (TypeError, ValueError):
        value = default
    return max(minimum, value)


def require_tables(conn: sqlite3.Connection, names: set[str]) -> None:
    missing = missing_tables(conn, names)
    if missing:
        raise SourceSchemaError("missing required tables: " + ", ".join(sorted(missing)))


def missing_tables(conn: sqlite3.Connection, names: set[str]) -> set[str]:
    ordered = tuple(sorted(names))
    if not ordered:
        return set()
    placeholders = ",".join("?" for _ in ordered)
    rows = conn.execute(f"SELECT name FROM sqlite_master WHERE type='table' AND name IN ({placeholders})", ordered)
    return set(ordered) - {row[0] for row in rows.fetchall()}


def rows_as_dicts(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def second_cutoffs(now: float) -> dict[int, float]:
    return {days: now - days * DAY_SECONDS for days in (7, 14, 31)}


def millisecond_cutoffs(now: float) -> dict[int, int]:
    return {days: int(value * 1000) for days, value in second_cutoffs(now).items()}


def atomic_write_json(path: Path, value: dict[str, Any]) -> None:
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
            json.dump(value, tmp, ensure_ascii=False, indent=2, sort_keys=True)
            tmp.write("\n")
            temp_name = tmp.name
        os.replace(temp_name, path)
    except Exception:
        if temp_name is not None:
            with suppress(FileNotFoundError):
                os.unlink(temp_name)
        raise


def atomic_write_gzip_json(path: Path, value: dict[str, Any]) -> None:
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile("wb", dir=path.parent, delete=False) as raw:
            temp_name = raw.name
            with gzip.GzipFile(fileobj=raw, mode="wb") as zipped:
                zipped.write(
                    json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
                )
        os.replace(temp_name, path)
    except Exception:
        if temp_name is not None:
            with suppress(FileNotFoundError):
                os.unlink(temp_name)
        raise
