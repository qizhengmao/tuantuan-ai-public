"""Build a self-contained macOS .app, Installer package and portable ZIP.

From Windows, install uv and ziglang 0.14.1 and run with --prepare. On Mac
the native Apple tools (clang and pkgbuild) are used if present. Inputs
are an explicit app allowlist, verified CPython and target-only wheels.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
from urllib.request import urlopen, Request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "output/packaging-cache"
OUT = ROOT / "release"
RUNTIMES = {
    "aarch64": "608715a9847420a9928bdf8d2fb8138b85fdd688880a5f957c25513160597255",
    "x86_64": "c6383b7e07bfda82bde259e716b1a66b57e794601bc883c4a60a14d5685fa995",
}
CPU = {"aarch64": 0x0100000C, "x86_64": 0x01000007}
VERSION = "0.3.0"
LABEL = "com.qizhengmao.tuantuan.public"
TITLE = "团团 AI 公开版"
APP_DIR = TITLE + ".app"
EXE = "Tuantuan"
TARGET = "14.0"
PKGTOOL_SHA = "46a40db8f91302b002746340ed29f79cb1b4ea189faaf1ad61c7b7a785cea249"
SOURCES = """reader_api database_source native_reader __init__ agent_clients ai_service_api ai_services analyze app_branding chat_library
chat_retention chat config contracts display_names events followup_api
followups history_api history_sync history_transfer identity image_conversion importers
live_alerts live_csv live_notifications live_pipeline live_stream llm login_start
memory multimodal ocr_geometry parse person_assistant pet_desktop pet_reminders
pet_settings quick_drafts recall_archive reply_options reply_voice report_binding retention
self_voice translate""".split()
WEB = """reader.html reader.js reader.css reader-core.js companions.css companions.js daily.css daily.js draft-sessions.js history.css history.js
idle-ling.webp idle-tuan.webp index.html look-ling.webp look-tuan.webp pet-diagnostics.js pet-icon.svg
pet.css pet.html pet.js stretch-ling.webp stretch-tuan.webp vendor/element-plus.css
vendor/element-plus.LICENSE vendor/element-plus.min.js vendor/lucide.js vendor/lucide.LICENSE
vendor/manifest.json vendor/vue.global.prod.js vendor/vue.LICENSE""".split()


def run(*args, env=None, capture=False):
    return subprocess.run(list(map(str, args)), cwd=ROOT, env=env, check=True,
                          stdout=subprocess.PIPE if capture else None).stdout


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def obtain(name, url, expected, download):
    dest=WORK/name
    if not dest.is_file() and download:
        pending=dest.with_suffix(dest.suffix+".part")
        with urlopen(Request(url,headers={"User-Agent":"tuantuan-builder"}),timeout=120) as src, pending.open("wb") as out:
            shutil.copyfileobj(src,out)
        if sha(pending)!=expected:
            raise RuntimeError("Checksum mismatch for "+name)
        pending.replace(dest)
    if not dest.is_file() or sha(dest)!=expected:
        raise RuntimeError("Need verified "+name+" (run with --prepare)")
    return dest


def packages_tool(download):
    if sys.platform!="win32":
        return shutil.which("macospkg")
    name="macospkg_0.7.3_windows_amd64.zip"
    url="https://github.com/deploymenttheory/go-macos-pkg/releases/download/v0.7.3/"+name
    with zipfile.ZipFile(obtain(name,url,PKGTOOL_SHA,download)) as bundle:
        path=WORK/"macospkg.exe"
        binary=bundle.read("macospkg.exe")
        if not path.is_file() or path.read_bytes()!=binary:
            path.write_bytes(binary)
    return path


def download_runtime(arch, download):
    name=f"cpython-3.12.16+20261215-{arch}-apple-darwin-install_only_stripped.tar.gz"
    url="https://github.com/astral-sh/python-build-standalone/releases/download/20261215/"+name.replace("+","%2B")
    return obtain(name,url,RUNTIMES[arch],download)


def dependencies(arch, download):
    target=WORK/("wheels-"+arch)
    if download:
        uv=shutil.which("uv") or WORK/"build-tools/bin/uv.exe"
        # proxy-tools has only a pure Python source distribution. Build that
        # one platform-independent wheel explicitly; refuse all native sdists.
        run(sys.executable,"-m","pip","wheel","--no-deps","proxy-tools==0.1.0","-w",WORK/"common")
        env={**os.environ,"MACOSX_DEPLOYMENT_TARGET":TARGET,"UV_CACHE_DIR":str(WORK/"uv-cache")}
        run(uv,"pip","install","--python-version","3.12","--python-platform",arch+"-apple-darwin",
            "--target",target,"--no-build","--link-mode","copy","--find-links",WORK/"common",
            "-r","packaging/requirements-macos.txt",env=env)
    if not (target/"AppKit/__init__.py").is_file():
        raise RuntimeError("Need macOS wheels (run with --prepare)")
    return target


def launcher(arch, destination):
    target=arch+"-macos."+TARGET
    src=ROOT/"packaging/macos_main.c"
    rpath="-Wl,-rpath,@executable_path/../Resources/runtime/lib"
    if sys.platform=="darwin":
        run("clang","-arch","arm64" if arch=="aarch64" else arch,"-mmacosx-version-min="+TARGET,
            "-Os",src,"-o",destination,rpath)
    else:
        zig=shutil.which("zig") or WORK/"zig-build/ziglang/zig.exe"
        compiler=[zig] if Path(zig).is_file() else [sys.executable,"-m","ziglang"]
        env={**os.environ,"ZIG_LOCAL_CACHE_DIR":str(WORK/"zig-local"),"ZIG_GLOBAL_CACHE_DIR":str(WORK/"zig-global")}
        run(*compiler,"cc","-target",target,"-Os",src,"-o",destination,rpath,env=env)
    destination.chmod(0o755)


def put(path, contents):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_bytes(contents)
    path.chmod(0o644)


def app_files(res):
    from PIL import Image
    app=res/"app"
    files=["web_app.py","mac_app.py","THIRD_PARTY.md","licenses/SQLCipher.txt","licenses/sqlcipher3.txt","config.example.yaml","tools/check_history_runtime.py","assets/pet-icon.png",
           *("src/"+s+".py" for s in SOURCES),*("web/"+s for s in WEB)]
    for name in files:
        source=ROOT/name
        if source.is_symlink() or not source.resolve().is_relative_to(ROOT):
            raise RuntimeError("Unexpected source link")
        put(app/name,source.read_bytes())
    put(app/"tools/__init__.py",b"")
    with Image.open(app/"assets/pet-icon.png") as icon:
        icon.convert("RGBA").resize((1024,1024),Image.Resampling.LANCZOS).save(res/"Tuantuan.icns",format="ICNS")


def runtime_files(res,archive,wheels):
    runtime=res/"runtime"
    with tarfile.open(archive,"r:gz") as tar:
        for member in tar:
            name=member.name
            if not member.isfile() or not name.startswith("python/lib/"):
                continue
            if "/site-packages/" in name or name.endswith((".tbd.in",".pyc")):
                continue
            relative=PurePosixPath(name).relative_to("python")
            if ".." in relative.parts or "\\" in name:
                raise RuntimeError("Invalid archive path")
            put(runtime/relative,tar.extractfile(member).read())
    dest=runtime/"lib/python3.12/site-packages"
    for source in sorted(wheels.rglob("*")):
        relative=source.relative_to(wheels)
        if not source.is_file() or relative.parts[0] in {"bin",".lock"} or "__pycache__" in relative.parts:
            continue
        if relative.parts[0] in {"Vision","CoreML"} or relative.parts[0].lower().startswith(("pyobjc_framework_vision-", "pyobjc_framework_coreml-")):
            continue
        if source.suffix.lower() in {".dll",".pyc",".exe",".pyd"} or source.name in {"direct_url.json","uv_cache.json"}:
            continue
        if "tests" in relative.parts and relative.parts[0] in {"numpy","pandas"}:
            continue
        if source.is_symlink() or not source.resolve().is_relative_to(wheels.resolve()):
            raise RuntimeError("Unexpected dependency link")
        put(dest/relative,source.read_bytes())


def mach_slice(raw, target):
    if raw[:4] in (b"\xca\xfe\xba\xbe",b"\xca\xfe\xba\xbf"):
        big=raw[3]==191
        count=struct.unpack_from(">I",raw,4)[0]
        for i in range(count):
            cpu,_,offset,size=struct.unpack_from(">IIQQ" if big else ">IIII",raw,8+i*(32 if big else 20))
            if cpu==target:
                return raw[offset:offset+size]
        raise ValueError("missing architecture in universal binary")
    return raw


def audit_macho(path,arch):
    data=mach_slice(path.read_bytes(),CPU[arch])
    magic,cpu,_,_,count=struct.unpack_from("<IIIII",data,0)
    if (magic,cpu)!=(0xfeedfacf,CPU[arch]):
        raise ValueError("wrong CPU or format: "+path.name)
    offset=32
    signed=False
    for _ in range(count):
        cmd,length=struct.unpack_from("<II",data,offset)
        if cmd==0x1d:
            signed=True
        if cmd==0x32:
            platform,minimum=struct.unpack_from("<II",data,offset+8)
            if platform!=1 or minimum>14<<16:
                raise ValueError(f"Incompatible minimum OS in {path.name}: {platform}/{minimum:#x}")
        if cmd in (0xc,0x80000018,0x8000001f):
            start=struct.unpack_from("<I",data,offset+8)[0]
            dependency=data[offset+start:offset+length].split(b"\0")[0].decode()
            if not dependency.startswith(("/usr/lib/","/System/Library/","@loader_path/","@rpath/","@executable_path/")):
                raise ValueError(f"Unbundled load path in {path.name}")
        offset+=length
    if arch=="aarch64" and not signed:
        raise ValueError("unsigned Apple Silicon binary: "+path.name)


def validate(root,arch):
    app=root/APP_DIR/"Contents"
    resources=app/"Resources"
    binaries=0
    for path in app.rglob("*"):
        if not path.is_file():
            continue
        rel=path.relative_to(app)
        if path.suffix in {".exe",".dll",".pyd",".db",".sqlite",".sqlite3",".p12",".key",".csv"} or path.name in {
                "all_keys.json",".env","config.yaml","services.json","auth.json"}:
            raise RuntimeError("Unexpected private or platform-specific file: "+str(rel))
        if path.suffix in (".dylib",".so") or path.name==EXE:
            audit_macho(path,arch)
            binaries+=1
        if path.suffix==".py" and path.is_relative_to(resources/"app"):
            compile(path.read_bytes(),str(rel),"exec")
    lib=resources/"runtime/lib/python3.12"
    for required in ["encodings/__init__.py","LICENSE.txt","site-packages/webview/platforms/cocoa.py",
        "site-packages/AppKit/__init__.py","site-packages/Security/__init__.py","site-packages/webview/js/api.js",
        "site-packages/PIL/Image.py","site-packages/pandas/__init__.py","site-packages/uvicorn/__init__.py",
        "site-packages/fastapi/__init__.py","site-packages/ApplicationServices/__init__.py",
        "site-packages/sqlcipher3/__init__.py","site-packages/objc/__init__.py","site-packages/certifi/cacert.pem"]:
        if not (lib/required).is_file():
            raise RuntimeError("Missing "+required)
    if not list((lib/"site-packages/sqlcipher3").glob("_sqlite3*.so")):
        raise RuntimeError("Missing SQLCipher driver")
    if not (lib.parent/"libpython3.12.dylib").is_file() or binaries<100:
        raise RuntimeError("Missing runtime")
    info=plistlib.loads((app/"Info.plist").read_bytes())
    if info["CFBundleExecutable"]!=EXE or not (app/"MacOS"/EXE).is_file():
        raise RuntimeError("Incorrect entry")
    print("audited",arch,binaries,"Mach-O slices",flush=True)


def bundle(root,arch,download):
    app=root/APP_DIR/"Contents"
    mac=app/"MacOS"
    mac.mkdir(parents=True)
    resources=app/"Resources"
    info={"CFBundleIdentifier":LABEL,"CFBundleName":TITLE,"CFBundleDisplayName":TITLE,"CFBundleVersion":VERSION,
          "CFBundleShortVersionString":VERSION,"CFBundlePackageType":"APPL","CFBundleExecutable":EXE,
          "CFBundleDevelopmentRegion":"zh_CN","CFBundleInfoDictionaryVersion":"6.0","LSUIElement":True,
          "CFBundleIconFile":"Tuantuan.icns","LSMinimumSystemVersion":TARGET,"NSHighResolutionCapable":True,
          "NSAppTransportSecurity":{"NSAllowsLocalNetworking":True}}
    put(app/"Info.plist",plistlib.dumps(info))
    launcher(arch,mac/EXE)
    app_files(resources)
    runtime_files(resources,download_runtime(arch,download),dependencies(arch,download))
    validate(root,arch)
    if sys.platform=="darwin":
        run("/usr/bin/codesign","--force","--sign","-","--timestamp=none",root/APP_DIR)
        run("/usr/bin/codesign","--verify",root/APP_DIR)


def zipped(root, path):
    with zipfile.ZipFile(path,"w",compression=zipfile.ZIP_DEFLATED,compresslevel=5) as z:
        for file in sorted(root.rglob("*")):
            if not file.is_file():
                continue
            info=zipfile.ZipInfo(file.relative_to(root).as_posix(),(2026,12,16,0,0,0))
            info.create_system=3
            info.external_attr=(0o100755 if file.name==EXE else 0o100644)<<16
            info.compress_type=zipfile.ZIP_DEFLATED
            z.writestr(info,file.read_bytes())
    with zipfile.ZipFile(path) as z:
        if z.testzip() or not z.getinfo(APP_DIR+"/Contents/MacOS/"+EXE).external_attr>>16 & 0o111:
            raise RuntimeError("ZIP verification failed")


def package(root, path, download):
    args=["--identifier",LABEL,"--version",VERSION,"--install-location","/Applications"]
    if sys.platform=="darwin":
        run("/usr/bin/pkgbuild","--root",root,*args,path)
        run("/usr/sbin/pkgutil","--payload-files",path,capture=True)
    else:
        tool=packages_tool(download)
        if not tool:
            raise RuntimeError("macospkg unavailable")
        run(tool,"build",root,path,*args,"--min-os-version",TARGET,"--executable",r"/Contents/MacOS/Tuantuan$")
        listing=run(tool,"list","-l",path,capture=True).decode()
        entry=next((s for s in listing.splitlines() if s.endswith("/Contents/MacOS/Tuantuan")),"")
        if not entry or not ("rwx" in entry or "755" in entry):
            raise RuntimeError("Launcher not executable in Installer: "+entry)
        if not all(name in listing for name in ("Resources/app/mac_app.py","Resources/app/web/history.js","libpython3.12.dylib")):
            raise RuntimeError("Mac package contents incomplete")
        (WORK/(path.stem+".contents.txt")).write_text(listing,encoding="utf-8")


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--arch",choices=[*CPU,"both"],default="both")
    parser.add_argument("--prepare",action="store_true",help="download the pinned runtime, installer tool and dependencies")
    parser.add_argument("--no-zip",action="store_true")
    args=parser.parse_args()
    OUT.mkdir(exist_ok=True)
    WORK.mkdir(exist_ok=True,parents=True)
    run(sys.executable,"tools/update_pet_assets.py","--check")
    for arch in (CPU if args.arch=="both" else [args.arch]):
        slug="AppleSilicon" if arch=="aarch64" else "Intel"
        name="TuantuanPublic-"+VERSION+"-macOS-"+slug
        with tempfile.TemporaryDirectory(dir=WORK,prefix="bundle-") as temp:
            tmp=Path(temp)
            root=tmp/"payload"
            bundle(root,arch,args.prepare)
            package(root,tmp/(name+".pkg"),args.prepare)
            if not args.no_zip:
                zipped(root,tmp/(name+".zip"))
            for file in tmp.glob(name+".*"):
                dest=OUT/file.name
                file.replace(dest)
                print(dest.name,dest.stat().st_size,sha(dest),flush=True)


if __name__=="__main__":
    main()
