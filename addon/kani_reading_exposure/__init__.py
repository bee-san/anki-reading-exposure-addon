import sys

if "aqt" in sys.modules:
    try:
        from .src.anki_plugin import register

        register()
    except Exception as exc:  # pragma: no cover - Anki surfaces import failures in its add-on console.
        print(f"Kani Reading Exposure failed to load: {exc}")
