from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata


project_root = Path(SPECPATH).parent
webview_datas, webview_binaries, webview_hidden = collect_all("webview")
crypto_datas, crypto_binaries, crypto_hidden = collect_all("Crypto")

datas = [
    (str(project_root / "THIRD_PARTY.md"), "."),
    (str(project_root / "licenses"), "licenses"),
    (str(project_root / "assets"), "assets"),
    (str(project_root / "web"), "web"),
    (str(project_root / "config.example.yaml"), "."),
]
for relative in (
    "check_history_runtime.py",
    "multimodal_windows.ps1",
    "multimodal_asr.py",
    "requirements-asr.txt",
):
    source = project_root / "tools" / relative
    datas.append((str(source), str(Path("tools") / Path(relative).parent)))

ffmpeg = project_root / "tools/ffmpeg.exe"
if ffmpeg.is_file():
    datas.append((str(ffmpeg), "tools"))

hiddenimports = sorted(
    set(
        [
            "web_app",
            "sqlcipher3",
            "sqlcipher3._sqlite3",
            "zstandard",
            "pysilk",
            "winrt.windows.applicationmodel",
            "winrt.windows.foundation",
            "winrt.windows.foundation.collections",
            "winrt.windows.ui.notifications",
            "winrt.windows.ui.notifications.management",
        ]
        + webview_hidden
        + crypto_hidden
        + collect_submodules("uvicorn")
    )
)

a = Analysis(
    [str(project_root / "desktop_app.py")],
    pathex=[str(project_root)],
    binaries=webview_binaries + crypto_binaries,
    datas=datas + webview_datas + crypto_datas + copy_metadata("sqlcipher3"),
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "cursor_sdk",
        "IPython",
        "adbc_driver_manager",
        "boto3",
        "botocore",
        "fsspec",
        "gevent",
        "lxml",
        "matplotlib",
        "notebook",
        "numba",
        "openpyxl",
        "pyarrow",
        "pytest",
        "scipy",
        "sklearn",
        "sqlalchemy",
        "tables",
        "xarray",
    ],
    noarchive=False,
    optimize=1,
)
# Qt on Windows imports the operating system's unversioned ICU API. Build-host
# PATH may contain Poppler/Conda's incompatible icuuc.dll (version-suffixed
# exports). Never shadow Windows ICU with that unrelated renderer dependency.
a.binaries = [entry for entry in a.binaries if entry[0].lower() not in {"icuuc.dll", "icudt78.dll"}]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="工作台",
    icon=str(project_root / "assets/pet-icon.ico"),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="工作台",
)
