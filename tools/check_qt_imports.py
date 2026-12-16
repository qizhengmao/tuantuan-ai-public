"""Import-only diagnostic for the frozen renderer; no windows or application."""
import importlib
import json
from pathlib import Path
import sys
import traceback

results = {}
for module in ("PySide6", "shiboken6", "PySide6.QtCore", "PySide6.QtWidgets", "PySide6.QtWebEngineWidgets", "qtpy.QtWebEngineWidgets"):
    try:
        loaded = importlib.import_module(module)
        results[module] = {"ok": True, "file": str(getattr(loaded, "__file__", ""))}
    except Exception:
        results[module] = {"ok": False, "error": traceback.format_exc()}
Path(sys.argv[1]).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
import psutil
results["loaded_runtime_libraries"] = [item.path for item in psutil.Process().memory_maps()
    if any(part in Path(item.path).name.lower() for part in ("vcruntime", "msvcp", "qt6core", "shiboken", "pyside"))]
Path(sys.argv[1]).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
