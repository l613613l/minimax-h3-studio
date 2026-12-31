# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['D:/Users/21251/Documents/deepseek-harness/default-workspace/tela-h3/studio/studio.py'],
    pathex=[],
    binaries=[],
    datas=[('D:/Users/21251/Documents/deepseek-harness/default-workspace/tela-h3/studio/assets/banner_raw.png', 'studio/assets'), ('D:/Users/21251/Documents/deepseek-harness/default-workspace/tela-h3/studio/assets/app.ico', 'studio/assets'), ('D:/Users/21251/Documents/deepseek-harness/default-workspace/tela-h3/studio/assets/art/art_banner.png', 'studio/assets/art'), ('D:/Users/21251/Documents/deepseek-harness/default-workspace/tela-h3/studio/assets/art/art_garden.png', 'studio/assets/art'), ('D:/Users/21251/Documents/deepseek-harness/default-workspace/tela-h3/studio/assets/art/art_meadow.png', 'studio/assets/art'), ('D:/Users/21251/Documents/deepseek-harness/default-workspace/tela-h3/studio/assets/art/art_city.png', 'studio/assets/art')],
    hiddenimports=[],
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
    a.binaries,
    a.datas,
    [],
    name='MiniMax-H3 Studio',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['D:/Users/21251/Documents/deepseek-harness/default-workspace/tela-h3/studio/assets/app.ico'],
)
