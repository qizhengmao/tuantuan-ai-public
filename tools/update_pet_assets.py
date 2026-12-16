"""Version the exact bytes shipped to persistent WebView and Qt caches."""
import argparse
from hashlib import sha256
from pathlib import Path
import re

WEB = Path(__file__).resolve().parents[1] / "web"
HTML = WEB / "pet.html"


def version(match):
    name = match[1]
    return f'/static/{name}?v={sha256((WEB / name).read_bytes()).hexdigest()[:16]}'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    text = HTML.read_text(encoding="utf-8")
    updated = re.sub(r'/static/([\w./-]+\.(?:js|css|svg|webp))(?:\?v=[\da-f]+)?(?=")', version, text)
    if args.check:
        if updated != text:
            raise SystemExit("Run python tools/update_pet_assets.py")
    else:
        HTML.write_text(updated, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
