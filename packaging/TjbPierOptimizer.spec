# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir 打包配置：顶推临时支墩设计优化软件。

构建（在项目根目录执行）：
    python -m PyInstaller --noconfirm --clean ^
        --distpath C:\\Temp\\tjb_build\\dist --workpath C:\\Temp\\tjb_build\\build ^
        packaging/TjbPierOptimizer.spec

注意：解释器必须位于**无中文路径**。PyQt5 的 QLibraryInfo 在中文路径下会把
插件目录返回成 ``E:/00_??/...``，PyInstaller 的 Qt hook 因此找不到 qwindows.dll。
若开发用虚拟环境含中文（如 E:\\00_工作\\...\\.venv），先整体复制到
``C:\\Temp\\tjb_build\\venv`` 再用该副本的 python.exe 构建。

只读资源按仓库原有层级放到 _internal/，与 src.runtime_paths.resource_path()
的取法一致；运行产物由 src.runtime_paths.data_dir() 落到 exe 同级 data/。
"""
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent
ENTRY = ROOT / "src" / "CoordinateGeneration" / "main.py"
ICON = Path(SPECPATH) / "app.ico"

CG = ROOT / "src" / "CoordinateGeneration"
MO = ROOT / "src" / "midas_opt"

datas = [
    (str(CG / "ui_theme.qss"), "src/CoordinateGeneration"),
    (str(CG / "assets"), "src/CoordinateGeneration/assets"),
    (str(MO / "launch_population_viewer.html"), "src/midas_opt"),
    (str(MO / "launch_stage_viewer.html"), "src/midas_opt"),
    (str(ROOT / "models"), "models"),
]

hiddenimports = [
    # main.py::_MockSideWorker 在线程内动态导入，需显式收入
    "scripts.mock_a_side",
    # src 包与 Qt 相关子模块
    "src.runtime_paths",
    "PyQt5.QtCore",
    "PyQt5.QtGui",
    "PyQt5.QtWidgets",
    "PyQt5.sip",
]

a = Analysis(
    [str(ENTRY)],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter", "matplotlib", "pytest", "PyQt5.QtWebEngineWidgets",
        "PyQt5.QtWebEngineCore", "PyQt5.QtQml", "PyQt5.QtQuick",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="TjbPierOptimizer",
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
    icon=str(ICON) if ICON.is_file() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="TjbPierOptimizer",
)
