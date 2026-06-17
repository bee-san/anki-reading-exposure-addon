from __future__ import annotations

import os
from pathlib import Path

from anki.collection import Collection
from aqt import mw
from aqt.operations import QueryOp
from aqt.qt import QAction, QMenu, qconnect
from aqt.utils import showInfo, tooltip

from .exposure import KANJI_FILE, LEGACY_KANI_FILES, MANIFEST_FILE, WORDS_FILE, export_reading_exposure


def register() -> None:
    add_menu()
    try:
        from anki.hooks import addHook

        addHook("profileLoaded", on_profile_loaded)
    except Exception:
        pass


def add_menu() -> None:
    menu = QMenu("Reading Exposure Exporter", mw)
    mw.form.menuTools.addMenu(menu)

    export_action = QAction("Generate exposure cache", mw)
    qconnect(export_action.triggered, export_media_files)
    menu.addAction(export_action)

    delete_action = QAction("Delete exposure files", mw)
    qconnect(delete_action.triggered, delete_media_files)
    menu.addAction(delete_action)


def on_profile_loaded() -> None:
    config = addon_config()
    if bool(config.get("run_on_profile_loaded", False)):
        export_media_files()


def export_media_files() -> None:
    op = QueryOp(parent=mw, op=lambda col: export_background(col), success=export_succeeded)
    op.with_progress(label="Generating reading exposure...")
    op.failure(export_failed)
    op.run_in_background()


def export_background(col: Collection) -> dict:
    media_dir = Path(col.media.dir())
    return export_reading_exposure(media_dir, addon_config())


def export_succeeded(manifest: dict) -> None:
    message = (
        "Reading exposure exported: "
        f"{manifest.get('totalWords', 0)} words, {manifest.get('totalKanji', 0)} kanji."
    )
    tooltip(
        message,
        period=4000,
    )


def export_failed(exc: Exception) -> None:
    tooltip(f"Reading exposure export failed: {exc}", period=6000)


def delete_media_files() -> None:
    col = mw.col
    if not col:
        showInfo("No collection is open.")
        return
    media_dir = Path(col.media.dir())
    removed = []
    for filename in (MANIFEST_FILE, WORDS_FILE, KANJI_FILE, *LEGACY_KANI_FILES):
        path = media_dir / filename
        if path.exists():
            os.remove(path)
            removed.append(filename)
    showInfo(f"Deleted {len(removed)} reading exposure file(s).")


def addon_config() -> dict:
    return mw.addonManager.getConfig(__name__) or {}
