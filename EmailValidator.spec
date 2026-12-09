# -*- mode: python ; coding: utf-8 -*-

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

project = Path(SPECPATH)
icon_ico = project / "assets" / "icon.ico"
icon_icns = project / "assets" / "icon.icns"

datas = [(str(project / "web"), "web")]
binaries = []
hiddenimports = collect_submodules("dns") + ["validator"]

for package in ("webview", "proxy_tools"):
    try:
        collected = collect_all(package)
        datas += collected[0]
        binaries += collected[1]
        hiddenimports += collected[2]
    except Exception:
        pass

if sys.platform == "darwin":
    hiddenimports += ["webview.platforms.cocoa"]
elif sys.platform == "win32":
    hiddenimports += ["webview.platforms.edgechromium"]
else:
    hiddenimports += ["webview.platforms.gtk", "webview.platforms.qt"]

icon = str(icon_icns if sys.platform == "darwin" and icon_icns.exists() else icon_ico)
icon_arg = icon if Path(icon).exists() else None
splash_png = project / "assets" / "splash.png"

a = Analysis(
    ["app.py"],
    pathex=[str(project)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

if sys.platform == "win32":
    splash = None
    if splash_png.exists():
        splash = Splash(
            str(splash_png),
            binaries=a.binaries,
            datas=a.datas,
            text_pos=None,
            always_on_top=True,
        )
    exe_args = [pyz, a.scripts]
    if splash is not None:
        exe_args.append(splash)
    exe_args.extend([a.binaries, a.datas])
    if splash is not None:
        exe_args.append(splash.binaries)
    exe = EXE(
        *exe_args,
        [],
        name="EmailValidator",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=True,
        console=False,
        disable_windowed_traceback=False,
        icon=icon_arg,
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="EmailValidator",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=True,
        console=False,
        disable_windowed_traceback=False,
        icon=icon_arg,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        name="EmailValidator",
    )
    if sys.platform == "darwin":
        app = BUNDLE(
            coll,
            name="Email Validator.app",
            icon=str(icon_icns) if icon_icns.exists() else None,
            bundle_identifier="com.emailvalidator.app",
            info_plist={
                "CFBundleName": "Email Validator",
                "CFBundleDisplayName": "Email Validator",
                "NSHighResolutionCapable": True,
                "CFBundleShortVersionString": "1.0.0",
            },
        )
