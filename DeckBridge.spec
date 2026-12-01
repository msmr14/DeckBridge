# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller specification for DeckBridge (Windows x64 & Linux/SteamOS x64)."""

import ctypes.util
import os
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

IS_WIN = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")

datas = [
    ("DeckBridge.ico", "."),
    ("DeckBridge_logo.png", "."),
    ("deckbridge.png", "."),
    ("deckbridge.desktop", "."),
    ("Assets", "Assets"),
]
datas += collect_data_files("qfluentwidgets")
datas += collect_data_files("qframelesswindow")

binaries = []
hiddenimports = [
    *collect_submodules("deckbridge"),
    *collect_submodules("qfluentwidgets"),
    *collect_submodules("qframelesswindow"),
    "PyQt6.QtSvg",
    "vdf",
]

# On Linux, bundle Qt6 xcb-cursor and xcb-util helpers missing on SteamOS / minimal distros
if IS_LINUX:
    _linux_required_libs = [
        "xcb-cursor",
        "xcb-util",
        "xcb-image",
        "xcb-keysyms",
        "xcb-render-util",
        "xcb-icccm",
        "xcb-shape",
        "xcb-xkb",
        "xcb-xfixes",
        "xcb-sync",
        "xcb-randr",
        "xkbcommon",
        "xkbcommon-x11",
    ]
    _search_dirs = [
        "/usr/lib/x86_64-linux-gnu",
        "/lib/x86_64-linux-gnu",
        "/usr/lib64",
        "/usr/lib",
    ]
    for lib_short in _linux_required_libs:
        so_name = ctypes.util.find_library(lib_short)
        if not so_name:
            continue
        for sdir in _search_dirs:
            cand = os.path.join(sdir, so_name)
            if os.path.isfile(cand):
                binaries.append((os.path.realpath(cand), "."))
                break

excludes = [
    "PyQt6.QtWebEngineCore",
    "PyQt6.QtWebEngineWidgets",
    "PyQt6.QtWebEngineQuick",
    "PyQt6.QtQml",
    "PyQt6.QtQuick",
    "PyQt6.QtQuickWidgets",
    "PyQt6.QtMultimedia",
    "PyQt6.QtMultimediaWidgets",
    "PyQt6.QtSql",
    "PyQt6.Qt3DCore",
    "PyQt6.Qt3DRender",
    "PyQt6.QtBluetooth",
    "PyQt6.QtDesigner",
    "PyQt6.QtHelp",
    "PyQt6.QtNfc",
    "PyQt6.QtPositioning",
    "PyQt6.QtSensors",
    "PyQt6.QtSerialPort",
    "PyQt6.QtTest",
    "tkinter",
    "pytest",
    "unittest",
]

a = Analysis(
    ["steam_syncer_gui.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

# On Linux, exclude host-provided GPU/Mesa/C++ runtime libs per AppImage best practices.
# Bundling libstdc++.so.6 or libGL/libEGL breaks Mesa/radeonsi drivers on SteamOS & Arch.
if IS_LINUX:
    _linux_host_lib_prefixes = (
        "libc.so",
        "libm.so",
        "libdl.so",
        "libpthread.so",
        "librt.so",
        "libresolv.so",
        "libstdc++.so",
        "libgcc_s.so",
        "libgl.so",
        "libegl.so",
        "libglx.so",
        "libgldispatch.so",
        "libdrm.so",
        "libgbm.so",
        "libx11.so",
        "libxcb.so.1",
        "libwayland-client.so",
        "libwayland-egl.so",
        "libwayland-cursor.so",
        "libfontconfig.so",
        "libfreetype.so",
        "libharfbuzz.so",
        "libexpat.so",
        "libasound.so",
        "libnss_",
    )
    a.binaries = [
        entry
        for entry in a.binaries
        if not os.path.basename(entry[0]).lower().startswith(_linux_host_lib_prefixes)
    ]

pyz = PYZ(a.pure)

version_res = "version_info.txt" if IS_WIN and os.path.isfile("version_info.txt") else None
icon_file = "DeckBridge.ico" if IS_WIN and os.path.isfile("DeckBridge.ico") else None

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="DeckBridge",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon_file,
    version=version_res,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="DeckBridge",
)
