"""Approved local application artwork, shared by source and frozen builds."""
from pathlib import Path
import sys

APP_TITLE = "团团 AI · 聊天桌宠"


def app_icon_path() -> Path:
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
    return root / "assets" / "pet-icon.ico"
