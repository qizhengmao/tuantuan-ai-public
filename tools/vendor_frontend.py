"""Reproduce offline browser dependencies from pinned npm archives.

Run explicitly with ``python tools/vendor_frontend.py``; normal application
startup never downloads assets. Only named files are read from each archive.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
from pathlib import Path
import tarfile
import urllib.request


PACKAGES = (
    (
        "vue", "3.5.13",
        "wmeiSMxkZCSc+PM2w2VRsOYAZC8GdipNFRTsLSfodVqI9mbejKeXEGr8SckuLnrQPGe3oJN5c3K0vpoU9q/wCQ==",
        {"dist/vue.global.prod.js": "vue.global.prod.js", "LICENSE": "vue.LICENSE"},
    ),
    (
        "element-plus", "2.9.3",
        "6tSLp5XytDS4TMZ0P3aGZnr7MXTagfNycepNfIDitd9IgwM9y01+Ssu6mglNi8RiXYhek6LBWNOd/cvpIO12+w==",
        {"dist/index.full.min.js": "element-plus.min.js", "dist/index.css": "element-plus.css"},
    ),
    (
        "lucide", "0.468.0",
        "UFbgwji/ZnAV7iTTE4jujyTV7J95AILKyATDUrqOJrMcUGfXvGjw3c1mcuHZUX2oJfkrAGU9KoxkrLQk2jjtiA==",
        {"dist/umd/lucide.js": "lucide.js", "LICENSE": "lucide.LICENSE"},
    ),
)


def main() -> None:
    destination = Path(__file__).resolve().parent.parent / "web" / "vendor"
    destination.mkdir(parents=True, exist_ok=True)
    manifest = []
    for name, version, integrity, files in PACKAGES:
        url = f"https://registry.npmjs.org/{name}/-/{name}-{version}.tgz"
        with urllib.request.urlopen(url, timeout=60) as response:
            content = response.read()
        actual = base64.b64encode(hashlib.sha512(content).digest()).decode("ascii")
        if actual != integrity:
            raise ValueError(f"Integrity mismatch for {name}@{version}")
        checksums = {}
        with tarfile.open(fileobj=io.BytesIO(content), mode="r:gz") as archive:
            for source, output in files.items():
                member = archive.extractfile(f"package/{source}")
                if member is None:
                    raise ValueError(f"Missing {source} in {name}@{version}")
                data = member.read()
                (destination / output).write_bytes(data)
                checksums[output] = hashlib.sha256(data).hexdigest()
        if name == "element-plus":
            # This release's npm archive omits its upstream license file.
            with urllib.request.urlopen(
                f"https://raw.githubusercontent.com/element-plus/element-plus/{version}/LICENSE", timeout=30
            ) as response:
                license_data = response.read()
            license_hash = hashlib.sha256(license_data).hexdigest()
            if license_hash != "0790118bb4d66681db1d63181f72ef68e632d632f6db0373ef87cf328561af27":
                raise ValueError("Element Plus license checksum mismatch")
            (destination / "element-plus.LICENSE").write_bytes(license_data)
            checksums["element-plus.LICENSE"] = license_hash
        manifest.append({"name": name, "version": version, "source": url,
                         "integrity": f"sha512-{integrity}", "sha256": checksums})
        print(f"Vendored {name}@{version}: {len(files)} files")
    (destination / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
