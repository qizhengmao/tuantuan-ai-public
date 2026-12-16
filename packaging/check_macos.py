"""Verify the two Windows-built flat Installer packages without executing them.

Check XAR metadata and digests, then compare every CPIO file with the
corresponding UNIX-mode ZIP. Useful on machines without Apple's pkgutil.
"""
from __future__ import annotations

import gzip
import hashlib
import io
from pathlib import PurePosixPath
import plistlib
import stat
import struct
import xml.etree.ElementTree as ET
import zipfile
import zlib

import build_macos as build


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def contents(pkg):
    digest = hashlib.sha256
    with pkg.open("rb") as handle:
        magic, header, version, size, expected, algorithm = struct.unpack(">4sHHQQI", handle.read(28))
        require((magic, version, algorithm) == (b"xar!", 1, 3), "Unexpected XAR format")
        handle.seek(header)
        toc = handle.read(size)
        require(digest(toc).digest() == handle.read(32), "TOC mismatch")
        raw = zlib.decompress(toc)
        require(len(raw) == expected, "Invalid table size")
        members = {}
        for entry in ET.fromstring(raw).iter("file"):
            name, data = entry.findtext("name"), entry.find("data")
            require(name in {"Bom", "PackageInfo", "Payload"} and name not in members and data is not None, "Unexpected component")
            handle.seek(header + size + int(data.findtext("offset")))
            raw = handle.read(int(data.findtext("length")))
            require(digest(raw).hexdigest() == data.findtext("archived-checksum"), "Corrupt " + name)
            if data.find("encoding").get("style") == "application/x-gzip":
                raw = zlib.decompress(raw)
            require(len(raw) == int(data.findtext("size")) and
                    digest(raw).hexdigest() == data.findtext("extracted-checksum"), "Invalid " + name)
            members[name] = raw
    require(members["Bom"].startswith(b"BOMStore"), "Invalid bill of materials")
    metadata = ET.fromstring(members["PackageInfo"])
    for name, value in [("identifier", build.LABEL), ("install-location", "/Applications"),
                        ("version", build.VERSION), ("minimumSystemVersion", build.TARGET)]:
        require(metadata.get(name) == value, "Wrong package " + name)
    require(metadata.find("bundle").get("path") == "./" + build.APP_DIR, "Wrong installation path")
    return members["Payload"]


def cpio(data):
    """Read old ASCII CPIO. No path from the archive is ever extracted."""
    with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as archive:
        while True:
            header = archive.read(76)
            require(len(header) == 76 and header.startswith(b"070707"), "Malformed CPIO header")
            mode, length, size = (int(header[18:24], 8), int(header[59:65], 8), int(header[65:76], 8))
            raw = archive.read(length)
            require(raw.endswith(b"\0") and b"\0" not in raw[:-1], "Malformed CPIO name")
            name = raw[:-1].decode("utf-8").removeprefix("./")
            if name == "TRAILER!!!":
                require(not size and not archive.read().strip(b"\0"), "Bad CPIO end")
                break
            path = PurePosixPath(name)
            require(name == "." or (not path.is_absolute() and path.parts[0] == build.APP_DIR
                                     and ".." not in path.parts and "\\" not in name), "Unexpected install path")
            if stat.S_ISDIR(mode):
                require(not size and mode & 0o555 == 0o555, "Inaccessible app directory")
                continue
            require(stat.S_ISREG(mode), "Unexpected link or device")
            blob = archive.read(size)
            require(len(blob) == size, "Truncated payload")
            yield name, mode, blob


def check(arch, slug):
    name = f"TuantuanPublic-{build.VERSION}-macOS-{slug}"
    payload = contents(build.OUT / (name + ".pkg"))
    prefix = build.APP_DIR + "/Contents/"
    app = prefix + "Resources/app/"
    seen, count = set(), 0
    with zipfile.ZipFile(build.OUT / (name + ".zip")) as portable:
        for path, mode, blob in cpio(payload):
            require(path not in seen, "Duplicate file")
            seen.add(path)
            item = portable.getinfo(path)
            require(item.file_size == len(blob) and portable.read(item) == blob, "Different installer and zip: " + path)
            if path == prefix + "MacOS/" + build.EXE:
                require(mode & 0o777 == 0o755 and (item.external_attr >> 16) & 0o777 == 0o755, "Launcher must be 755")
            if path.endswith((".dylib", ".so")) or path == prefix + "MacOS/" + build.EXE:
                target = build.CPU[arch]
                require(struct.unpack_from("<II", build.mach_slice(blob, target)) == (0xfeedfacf, target), "Invalid CPU")
                count += 1
            if path.startswith(app) and path != app + "tools/__init__.py":
                relative = path[len(app):]
                require((build.ROOT / relative).read_bytes() == blob, "Stale module " + relative)
        require(len(seen) == len(portable.namelist()) and seen == set(portable.namelist()), "Incomplete delivery")
        info = plistlib.loads(portable.read(prefix + "Info.plist"))
        require(info["LSUIElement"] and info["CFBundleIdentifier"] == build.LABEL
                and info["CFBundleExecutable"] == build.EXE and info["CFBundleVersion"] == build.VERSION
                and info["LSMinimumSystemVersion"] == build.TARGET, "Invalid bundle")
        for relative in ("mac_app.py", "src/login_start.py", "src/history_transfer.py", "src/self_voice.py",
                         "web/history.js", "web/pet.html", "tools/check_history_runtime.py"):
            require(app + relative in seen, "Missing " + relative)
    print(f"PASS {slug}  {len(seen)} matching files  {count} Mach-O slices  XAR/CPIO/BOM/Info.plist/launcher")


if __name__ == "__main__":
    check("aarch64", "AppleSilicon")
    check("x86_64", "Intel")
