# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

binaries = []
datas = [
    ('src/ui/web', 'src/ui/web'),
    ('data', 'data'),
    ('assets/icon.ico', 'assets'),
]
hiddenimports = [
    'webview.platforms.edgechromium',
    'webview.platforms.winforms',
]

for _pkg in ('pythonnet', 'clr_loader', 'webview'):
    binaries += collect_dynamic_libs(_pkg)
    datas += collect_data_files(_pkg)

a = Analysis(
    ['src/main.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='SmartPlanner',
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
    icon=['assets/smartplanner.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='SmartPlanner',
)
