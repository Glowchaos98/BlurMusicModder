#!/usr/bin/env python3
"""
Build script for Blur Music Modder executable.
Creates a standalone Windows .exe using PyInstaller.

Important: the blur-re-main folder is used from disk when available, because
make_music.py derives blur_extracted/, Blur_musiques/ and Blur_test/ from its own
__file__. A fallback copy is bundled inside _internal for standalone use.
"""

import sys
import os
import ast
import subprocess
import shutil
import importlib.util
from pathlib import Path

# ─── Configuration ──────────────────────────────────────────────

PROJECT_DIR = Path(__file__).parent
MAIN_SCRIPT = PROJECT_DIR / "main.py"
REPO_DIR = PROJECT_DIR.parent / "blur-re-main"
OUTPUT_DIR = PROJECT_DIR / "dist"
BUILD_DIR = PROJECT_DIR / "build"
SPEC_FILE = PROJECT_DIR / "BlurMusicModder.spec"
EXE_NAME = "BlurMusicModder"

# ─── Build Functions ────────────────────────────────────────────

def clean_build_dirs():
    """Remove previous build artifacts."""
    for dir_path in [OUTPUT_DIR, BUILD_DIR]:
        if dir_path.exists():
            print(f"Cleaning {dir_path}...")
            shutil.rmtree(dir_path)
    if SPEC_FILE.exists():
        SPEC_FILE.unlink()


def _repo_import_graph(repo_dir, roots=("make_music", "music_menu", "blurpak")):
    """Walk the music modules' imports.

    Returns (local module paths, external module names). make_music is imported
    at runtime, so PyInstaller's static analysis never sees its imports (that is
    how `wave` went missing).
    """
    repo_dir = Path(repo_dir)
    if not repo_dir.is_dir():
        return [], []

    local_files = {p.stem: p for p in repo_dir.glob("*.py")}
    pending = [r for r in roots if r in local_files]
    visited = []
    external = set()

    while pending:
        name = pending.pop()
        if name in visited:
            continue
        visited.append(name)
        try:
            tree = ast.parse(local_files[name].read_text(encoding="utf-8", errors="replace"))
        except (SyntaxError, OSError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules = [node.module]
            else:
                continue
            for module in modules:
                top = module.split(".")[0]
                if top in local_files:
                    pending.append(top)
                else:
                    external.add(top)

    usable = []
    for name in sorted(external):
        if name in sys.builtin_module_names:
            continue
        try:
            if importlib.util.find_spec(name) is None:
                continue
        except (ImportError, ValueError):
            continue
        usable.append(name)
    return [local_files[n] for n in visited], usable


def collect_repo_imports(repo_dir, roots=("make_music", "music_menu", "blurpak")):
    """External modules to freeze alongside the GUI."""
    return _repo_import_graph(repo_dir, roots)[1]


def collect_repo_modules(repo_dir, roots=("make_music", "music_menu", "blurpak")):
    """The blur-re-main .py files bundled as a fallback (standalone mode)."""
    return _repo_import_graph(repo_dir, roots)[0]


def create_spec_file():
    """Create the PyInstaller spec file."""

    extra_imports = collect_repo_imports(REPO_DIR)
    repo_datas = [(str(p), "blur-re-main") for p in collect_repo_modules(REPO_DIR)]
    print(f"Backend imports bundled: {', '.join(extra_imports)}")
    print(f"Standalone backend files: {', '.join(Path(src).name for src, _ in repo_datas)}")

    spec_content = f'''# -*- mode: python ; coding: utf-8 -*-

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

# customtkinter ships JSON themes and a font; without them set_default_color_theme() fails.
# The blur-re-main modules are shipped as plain files: they are imported from real
# files so make_music's __file__-relative paths and numba's disk cache still work.
datas = collect_data_files('customtkinter') + {repo_datas!r}

# numba / llvmlite load native libraries dynamically.
binaries = collect_dynamic_libs('llvmlite') + collect_dynamic_libs('numba')

hiddenimports = {extra_imports!r} + [
    'numpy',
    'numba',
    'llvmlite',
    'customtkinter',
    'tkinter',
    'tkinter.filedialog',
    'tkinter.messagebox',
    'tkinter.scrolledtext',
    'tkinter.ttk',
] + collect_submodules('customtkinter')

a = Analysis(
    [{str(MAIN_SCRIPT)!r}],
    pathex=[{str(PROJECT_DIR)!r}],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={{}},
    runtime_hooks=[],
    excludes=[
        'matplotlib',
        'pandas',
        'scipy',
        'PIL',
        'cv2',
        'torch',
        'tensorflow',
        'IPython',
        'jupyter',
        'pytest',
        'setuptools',
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name={EXE_NAME!r},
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
    icon={str(PROJECT_DIR / "icon.ico")!r},
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name={EXE_NAME!r},
)
'''

    SPEC_FILE.write_text(spec_content, encoding="utf-8")
    print(f"Created spec file: {SPEC_FILE}")


def run_pyinstaller():
    """Run PyInstaller with the spec file."""
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--clean",
        "--noconfirm",
        str(SPEC_FILE),
    ]

    print("Running PyInstaller...")
    print(f"Command: {' '.join(cmd)}")

    result = subprocess.run(cmd, cwd=PROJECT_DIR)
    return result.returncode == 0


def verify_build():
    """Verify the build produced the expected files."""
    app_dir = OUTPUT_DIR / EXE_NAME
    exe_path = app_dir / f"{EXE_NAME}.exe"
    internal = app_dir / "_internal"

    if exe_path.exists():
        size_mb = exe_path.stat().st_size / (1024 * 1024)
        print("Build successful!")
        print(f"   Executable: {exe_path}")
        print(f"   Size: {size_mb:.1f} MB")
        if not internal.exists():
            print("   WARNING: _internal folder missing")
            return False
        if not (internal / "customtkinter").exists():
            print("   WARNING: customtkinter assets missing")
            return False
        return True

    print("Build failed - executable not found")
    return False


def main():
    print("=" * 60)
    print("Blur Music Modder - Build Script")
    print("=" * 60)

    try:
        import PyInstaller
        print(f"PyInstaller version: {PyInstaller.__version__}")
    except ImportError:
        print("PyInstaller not found. Installing...")
        subprocess.run([sys.executable, "-m", "pip", "install", "pyinstaller"], check=True)

    if not MAIN_SCRIPT.exists():
        print(f"Main script not found: {MAIN_SCRIPT}")
        return 1

    if not (PROJECT_DIR / "icon.ico").exists():
        print(f"icon.ico not found in {PROJECT_DIR}")
        return 1

    if not REPO_DIR.exists():
        print(f"WARNING: {REPO_DIR} not found - the exe will ask for it at startup.")

    print(f"Project dir: {PROJECT_DIR}")
    print(f"Main script: {MAIN_SCRIPT}")
    print(f"Output dir: {OUTPUT_DIR}")

    clean_build_dirs()
    create_spec_file()

    if not run_pyinstaller():
        print("PyInstaller failed")
        return 1

    if not verify_build():
        return 1

    print()
    print("=" * 60)
    print("Build completed successfully!")
    print(f"Executable: {OUTPUT_DIR / EXE_NAME / (EXE_NAME + '.exe')}")
    print()
    print("Distribute the whole folder:")
    print(f"   {OUTPUT_DIR / EXE_NAME}")
    print()
    print("Standalone: the music modules are bundled. If a blur-re-main folder is")
    print("present next to the exe (or one level up) that copy is used instead.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
