#!/usr/bin/env python3
"""
Blur Music Modder - GUI Application
A modern Windows desktop app for creating and installing custom music mods for Blur (2010).
"""

import sys
import os
import json
import logging
import shutil
import struct
import threading
import subprocess
import tempfile
import queue
import time
import zlib
from pathlib import Path
from datetime import datetime

import blurmusic
import pack_dialogs

# ─── Configuration ──────────────────────────────────────────────
APP_NAME = "Blur Music Modder"
APP_VERSION = "1.5.0"
WINDOW_WIDTH = 900
WINDOW_HEIGHT = 700

# The backend (blur-re-main) is normally imported from disk because make_music.py
# derives blur_extracted/, Blur_musiques/ and Blur_test/ from its own __file__.
# The executable also ships a fallback copy inside _internal for standalone use.
REPO_MARKERS = ("make_music.py", "blurbaf.py")

make_music = None
music_menu = None
blurpak = None
REPO_ROOT = None


def exe_dir() -> Path:
    """Folder holding the .exe (frozen) or this script (source run)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def config_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    root = Path(base) if base else Path.home()
    d = root / "BlurMusicModder"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        d = exe_dir()
    return d


CONFIG_PATH = config_dir() / "config.json"
LOG_PATH = config_dir() / "blur_music_modder.log"

log = logging.getLogger("blurmusicmodder")
log.setLevel(logging.DEBUG)
try:
    _file_handler = logging.FileHandler(LOG_PATH, encoding="utf-8")
    _file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(_file_handler)
except OSError:
    pass


# ─── Backend discovery ──────────────────────────────────────────

def is_repo_root(path) -> bool:
    try:
        return all((Path(path) / marker).is_file() for marker in REPO_MARKERS)
    except OSError:
        return False


def load_config() -> dict:
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(**updates) -> None:
    cfg = load_config()
    cfg.update(updates)
    try:
        CONFIG_PATH.write_text(json.dumps(cfg, indent=1, ensure_ascii=False), encoding="utf-8")
    except OSError:
        log.warning("could not write %s", CONFIG_PATH)


def _walk_up(start: Path, levels: int = 6):
    try:
        current = Path(start).resolve()
    except OSError:
        return
    for _ in range(levels):
        yield current
        if current.parent == current:
            return
        current = current.parent


def repo_candidates():
    """Every plausible blur-re-main location, most specific first."""
    seen = set()
    ordered = []

    def emit(candidate):
        try:
            path = Path(candidate)
        except (TypeError, ValueError):
            return
        key = str(path).lower()
        if key in seen:
            return
        seen.add(key)
        ordered.append(path)

    env = os.environ.get("BLUR_MODDER_REPO")
    if env:
        emit(env)

    saved = load_config().get("repo_root")
    if saved:
        emit(saved)

    starts = [exe_dir(), Path.cwd(), Path(__file__).resolve().parent]
    for start in starts:
        for base in _walk_up(start):
            emit(base / "blur-re-main")   # sibling folder, the usual layout
            emit(base)                    # we are already inside blur-re-main

    # Last resort: the copy bundled inside the executable (standalone mode).
    if getattr(sys, "frozen", False) and getattr(sys, "_MEIPASS", None):
        emit(Path(sys._MEIPASS) / "blur-re-main")
    return ordered


def find_repo_root():
    for candidate in repo_candidates():
        if is_repo_root(candidate):
            return candidate
    return None


def load_backend(repo_root) -> None:
    """Import make_music/music_menu straight from the real blur-re-main folder."""
    global make_music, music_menu, blurpak, REPO_ROOT
    import importlib

    REPO_ROOT = Path(repo_root).resolve()
    while str(REPO_ROOT) in sys.path:
        sys.path.remove(str(REPO_ROOT))
    sys.path.insert(0, str(REPO_ROOT))

    # Drop anything that might have been resolved from elsewhere before.
    for name in ("make_music", "music_menu", "blurpak"):
        sys.modules.pop(name, None)

    make_music = importlib.import_module("make_music")
    music_menu = importlib.import_module("music_menu")
    try:
        blurpak = importlib.import_module("blurpak")
    except Exception:
        blurpak = None
        log.warning("blurpak.py unavailable; packed-copy patching is disabled",
                    exc_info=True)
    log.info("backend loaded from %s", REPO_ROOT)


# ─── Game workspace ────────────────────────────────────────────
#
# Two folder layouts exist in the wild:
#   extracted tree : <root>\root_streaming\ingamemusic.baf + <root>\root\audio\dat\*.dat
#   unpacked game  : <root>\audio\ingamemusic.baf       + <root>\audio\dat\*.dat
# make_music only understands the first one, so for the second we build a small
# shim of hardlinks and point make_music.E at it.

SHIM_DIRNAME = ".blur_music_shim"
BACKUP_DIRNAME = ".blur_music_backup"
MUSIC_REL_FILES = ("audio/ingamemusic.baf",
                   "audio/dat/music_controller.dat",
                   "audio/dat/finalsubmix.dat")
MENU_MUSIC_DIRNAME = "_menu_music"
START_MUSIC_DIRNAME = "_start_music"
REMOVED_DIRNAME = ".removed"
RESERVED_MUSIC_DIRS = (MENU_MUSIC_DIRNAME, START_MUSIC_DIRNAME,
                       REMOVED_DIRNAME, "_removed", blurmusic.STAGING_DIR)
START_SLOT_ORDER = ("opening", "press_start", "press_start_fill", "loading")
START_SLOT_LABELS = {
    "opening": "Opening theme (96s loop)",
    "press_start": "Press Start loop (32s original)",
    "press_start_fill": "Transition fill (one-shot)",
    "loading": "Loading screen music (loop)",
}
START_SLOT_SHORT = {
    "opening": "opening theme",
    "press_start": "Press Start loop",
    "press_start_fill": "transition fill",
    "loading": "loading screen music",
}

# A packed Blur install keeps the music in these paks instead of loose files.
PACKED_REL_PATHS = {
    "bank": "cache/root_streaming.pak",
    "rebrn": "rebrn/root.pak",
    "normal": "cache/root.pak",
}
PACKED_BACKUP_NAMES = {
    "bank": "root_streaming.pak.before_music",
    "rebrn": "rebrn_root.pak.before_music",
    "normal": "cache_root.pak.before_music",
}
PACKED_SNAPSHOT_NAMES = {
    "bank": "root_streaming.pak",
    "rebrn": "rebrn_root.pak",
    "normal": "cache_root.pak",
}

WORKSPACE = {}


def game_candidates():
    """Plausible Blur install folders, most specific first."""
    seen = set()
    ordered = []

    def emit(candidate):
        try:
            path = Path(candidate)
        except (TypeError, ValueError):
            return
        key = str(path).lower()
        if key in seen:
            return
        seen.add(key)
        ordered.append(path)

    env = os.environ.get("BLUR_GAME_DIR")
    if env:
        emit(env)

    saved = load_config().get("game_root")
    if saved:
        emit(saved)

    starts = [exe_dir(), Path.cwd()]
    if REPO_ROOT is not None:
        starts.append(Path(REPO_ROOT))
    for start in starts:
        for base in _walk_up(start):
            emit(base)
    return ordered


def is_game_root(path) -> bool:
    try:
        root = Path(path)
        if (root / "audio" / "ingamemusic.baf").is_file():
            return True
        return (root / "root_streaming" / "ingamemusic.baf").is_file()
    except OSError:
        return False


def game_folder_error(path) -> str:
    """Explain why a folder cannot be used as the install target."""
    try:
        root = Path(path)
    except (TypeError, ValueError):
        return "That is not a valid folder."

    packed = any((root / rel).is_file() for rel in (
        "cache/root_streaming.pak",
        "rebrn/root.pak",
        "cache/root.pak",
    ))
    if packed:
        return (
            "That looks like a packed Blur install (Blur REBORN / .pak files).\n\n"
            "Blur Music Modder installs loose files, so it needs an unpacked game "
            "folder with audio\\ingamemusic.baf.\n\n"
            "For a packed copy, select it in the Packed copy row instead. The app "
            "will build into the unpacked game folder and patch the paks after "
            "each build.")

    if not (root / "Blur.exe").is_file():
        return (
            "That folder does not contain Blur.exe.\n\n"
            "Select the folder where Blur is installed.")

    return (
        "No ingamemusic.baf was found in that folder.\n\n"
        "Select an unpacked Blur game folder (the one containing "
        "audio\\ingamemusic.baf or root_streaming\\ingamemusic.baf).")


def packed_paks(path):
    """Return the three music paks used by a packed Blur install."""
    root = Path(path)
    return {key: root / rel for key, rel in PACKED_REL_PATHS.items()}


def is_packed_root(path) -> bool:
    try:
        root = Path(path)
        if not (root / "Blur.exe").is_file():
            return False
        return all(p.is_file() for p in packed_paks(root).values())
    except (OSError, TypeError, ValueError):
        return False


def packed_folder_error(path) -> str:
    """Explain why a folder cannot be used as a packed-copy target."""
    try:
        root = Path(path)
    except (TypeError, ValueError):
        return "That is not a valid folder."

    if (root / "audio" / "ingamemusic.baf").is_file():
        return (
            "That looks like an unpacked Blur folder.\n\n"
            "Use the Game folder row for unpacked installs. The Packed copy row "
            "is for a Blur REBORN / .pak install.")

    if not (root / "Blur.exe").is_file():
        return (
            "That folder does not contain Blur.exe.\n\n"
            "Select the folder where the packed copy of Blur is installed.")

    missing = [rel for rel in PACKED_REL_PATHS.values()
               if not (root / rel).is_file()]
    if missing:
        return (
            "That folder is missing the packed music files:\n\n"
            + "\n".join(f"  {rel}" for rel in missing)
            + "\n\nSelect a packed Blur copy containing cache\\root_streaming.pak, "
              "rebrn\\root.pak, and cache\\root.pak.")

    return "That folder is not a supported packed Blur copy."


def packed_backup_paths(path):
    backup = Path(path) / "blur_music_backup"
    return {key: backup / name for key, name in PACKED_BACKUP_NAMES.items()}


def find_game_root():
    for candidate in game_candidates():
        if is_game_root(candidate):
            return candidate
    return None


def dat_has_music_scripts(path) -> bool:
    """True when this music_controller.dat has the script objects make_music edits."""
    try:
        data = Path(path).read_bytes()
        if data[:4] != b"JBOA":
            return False
        jboa = make_music.Jboa(data)
        offset = bytes(jboa.names).find(b"InGameLicensedMusicPlayScript\x00")
        if offset < 0:
            return False
        return any(word == offset for word in jboa.w)
    except Exception:
        return False


def music_dat_dir(root):
    """The 'dat' folder holding the music controllers, for either layout."""
    root = Path(root)
    for candidate in (root / "audio" / "dat", root / "root" / "audio" / "dat"):
        if (candidate / "music_controller.dat").is_file():
            return candidate
    return None


def menu_music_dir():
    """Reserved folder for custom menu tracks (never listed as a race playlist)."""
    return Path(make_music.MUSIC_DIR) / MENU_MUSIC_DIRNAME


def start_music_dir():
    """Reserved folder holding the four start-screen/loading replacement files."""
    return Path(make_music.MUSIC_DIR) / START_MUSIC_DIRNAME


def start_slot_files():
    """Return {slot: Path or None} for the four start-screen/loading slots.

    Files are named after their slot (opening.mp3, press_start.wav,
    press_start_fill.ogg, loading.flac). The first matching file wins.
    """
    result = {slot: None for slot in START_SLOT_ORDER}
    folder = start_music_dir()
    if not folder.is_dir():
        return result
    for path in audio_files_in(folder):
        slot = path.stem.lower()
        if slot in result and result[slot] is None:
            result[slot] = path
    return result


def set_start_slot_file(slot, source):
    """Copy source into the reserved folder under the slot's fixed name."""
    if slot not in START_SLOT_ORDER:
        raise ValueError(f"Unknown start-screen slot: {slot}")
    source = Path(source)
    if not source.is_file():
        raise FileNotFoundError(f"Audio file not found: {source}")
    if source.suffix.lower() not in make_music.AUDIO_EXT:
        raise ValueError(f"Unsupported audio file type: {source.suffix}")
    folder = start_music_dir()
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{slot}{source.suffix.lower()}"
    try:
        if source.resolve() == dest.resolve():
            return dest
    except OSError:
        pass
    old = [f for f in audio_files_in(folder) if f.stem.lower() == slot]
    move_audio_files(old, folder)
    shutil.copy2(source, dest)
    return dest


def clear_start_slot(slot):
    """Move one slot's file to .removed, restoring the original clip."""
    if slot not in START_SLOT_ORDER:
        raise ValueError(f"Unknown start-screen slot: {slot}")
    folder = start_music_dir()
    old = [f for f in audio_files_in(folder) if f.stem.lower() == slot]
    return move_audio_files(old, folder)


def audio_files_in(folder):
    """Audio files directly inside a playlist folder, sorted by name."""
    folder = Path(folder)
    if not folder.is_dir():
        return []
    return sorted((f for f in folder.iterdir()
                   if f.is_file() and f.suffix.lower() in make_music.AUDIO_EXT),
                  key=lambda p: p.name.lower())


def unique_destination(folder, filename):
    """A path in folder that does not collide with an existing file."""
    folder = Path(folder)
    name = Path(filename).name
    dest = folder / name
    if not dest.exists():
        return dest
    stem, suffix = dest.stem, dest.suffix
    for k in range(2, 1000):
        candidate = folder / f"{stem} ({k}){suffix}"
        if not candidate.exists():
            return candidate
    raise FileExistsError(f"Could not find a free name for {name} in {folder}")


def copy_audio_files(sources, destination):
    """Copy audio files into destination; returns the destination paths."""
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    copied = []
    for source in sources:
        source = Path(source)
        if not source.is_file():
            continue
        try:
            if source.parent.resolve() == destination.resolve():
                copied.append(source)
                continue
        except OSError:
            pass
        dest = unique_destination(destination, source.name)
        shutil.copy2(source, dest)
        copied.append(dest)
    return copied


def removed_dir_for(playlist_dir):
    """Where removed songs are moved (never deleted)."""
    playlist_dir = Path(playlist_dir)
    music_dir = Path(make_music.MUSIC_DIR)
    try:
        is_root = playlist_dir.resolve() == music_dir.resolve()
    except OSError:
        is_root = False
    label = "Loose tracks" if is_root else playlist_dir.name
    return music_dir / REMOVED_DIRNAME / label


def move_audio_files(paths, playlist_dir):
    """Move songs to Blur_musiques\\.removed and return their new paths."""
    destination = removed_dir_for(playlist_dir)
    destination.mkdir(parents=True, exist_ok=True)
    moved = []
    for path in paths:
        path = Path(path)
        if not path.is_file():
            continue
        dest = unique_destination(destination, path.name)
        shutil.move(str(path), str(dest))
        moved.append(dest)
    return moved


def replace_audio_file(old, new):
    """Replace one playlist file with another, moving the old file to .removed."""
    old, new = Path(old), Path(new)
    if old.resolve() == new.resolve():
        return old
    try:
        same_folder = old.parent.resolve() == new.parent.resolve()
    except OSError:
        same_folder = False
    if same_folder:
        move_audio_files([old], old.parent)
        return new
    if old.name.lower() == new.name.lower():
        # Keep the slot name, but preserve the old file in .removed too.
        move_audio_files([old], old.parent)
        shutil.copy2(new, old)
        return old
    dest = unique_destination(old.parent, new.name)
    shutil.copy2(new, dest)
    move_audio_files([old], old.parent)
    return dest


def is_source_root(path) -> bool:
    try:
        if any(part in (SHIM_DIRNAME, BACKUP_DIRNAME) for part in Path(path).parts):
            return False
    except (TypeError, ValueError):
        return False
    dat_dir = music_dat_dir(path)
    return bool(dat_dir and dat_has_music_scripts(dat_dir / "music_controller.dat"))


def source_folder_error(path) -> str:
    """Explain why a folder cannot be used as the pristine data source."""
    dat_dir = music_dat_dir(path)
    if dat_dir is None:
        return (
            "No audio\\dat\\music_controller.dat was found in that folder.\n\n"
            "Select the folder containing the original extracted Blur data.")
    return (
        "That music_controller.dat has no music scripts (it was modified or "
        "truncated).\n\n"
        "Select the original extracted Blur data folder, not a game folder that "
        "has already been modded.")


def source_candidates():
    """Folders that may hold the pristine extracted game data."""
    seen = set()
    ordered = []

    def emit(candidate):
        try:
            path = Path(candidate)
        except (TypeError, ValueError):
            return
        key = str(path).lower()
        if key in seen:
            return
        seen.add(key)
        ordered.append(path)

    env = os.environ.get("BLUR_SOURCE_DIR")
    if env:
        emit(env)

    saved = load_config().get("source_root")
    if saved:
        emit(saved)

    # Extracted trees tend to sit next to the unpacked game folder.
    starts = [exe_dir(), Path.cwd()]
    if REPO_ROOT is not None:
        starts.append(Path(REPO_ROOT))
    for start in starts:
        for base in _walk_up(start):
            emit(base)
            try:
                for child in base.iterdir():
                    if child.is_dir() and child.name not in (SHIM_DIRNAME, BACKUP_DIRNAME):
                        emit(child)
            except OSError:
                pass
    return ordered


def find_source_root(game_root=None):
    """The folder with an intact music_controller.dat (scripts present)."""
    seen = set()
    for candidate in source_candidates():
        key = str(candidate).lower()
        if key in seen:
            continue
        seen.add(key)
        if is_source_root(candidate):
            return candidate
    return None


def _menu_bank_candidates(root, filename):
    root = Path(root)
    for rel in (f"audio/{filename}", f"root_streaming/{filename}",
                f"root/audio/{filename}", filename):
        candidate = root / rel
        if candidate.is_file():
            return candidate
    return None


def _resolve_menu_bank(source_root, game_root, filename):
    """Find a pristine menu bank: source, then the pre-install backup, then the game.

    The game's banks are replaced by the app, so after the first build the
    backup is the only pristine copy when the source extraction does not
    include them.
    """
    source = Path(source_root)
    game = Path(game_root)
    roots = [source]
    try:
        install_root = install_root_for(game)
    except Exception:
        install_root = game
    for base in (game, install_root):
        roots.append(base / BACKUP_DIRNAME / "original")
    roots.append(game)

    seen = set()
    for root in roots:
        try:
            key = str(root.resolve()).lower()
        except OSError:
            key = str(root).lower()
        if key in seen:
            continue
        seen.add(key)
        candidate = _menu_bank_candidates(root, filename)
        if candidate is not None:
            return candidate
    raise FileNotFoundError(
        f"No {filename} found in the source or game folder.\n"
        f"Menu/start-screen music needs the game's audio\\{filename} "
        f"(or root_streaming\\{filename}).")


def resolve_menu_bank(source_root, game_root):
    """Find the pristine streamed menu bank (start-screen opening/press-start)."""
    return _resolve_menu_bank(source_root, game_root, "menumusic.baf")


def resolve_menu_ns_bank(source_root, game_root):
    """Find the pristine non-streamed menu bank (start-screen fill)."""
    return _resolve_menu_bank(source_root, game_root, "menumusic_ns.baf")


def resolve_source_files(source_root, game_root):
    """(bank, controller, submix, menu bank, menu NS bank): dats from the pristine source."""
    source = Path(source_root)
    dat_dir = music_dat_dir(source) or music_dat_dir(game_root)
    if dat_dir is None:
        raise FileNotFoundError(
            "No music_controller.dat found in:\n"
            f"  {source}\n  {Path(game_root)}")

    bank = None
    for root in (source, Path(game_root)):
        for rel in ("audio/ingamemusic.baf", "root_streaming/ingamemusic.baf"):
            candidate = root / rel
            if candidate.is_file():
                bank = candidate
                break
        if bank:
            break
    if bank is None:
        raise FileNotFoundError("No ingamemusic.baf found in the source or game folder.")

    menu_bank = resolve_menu_bank(source, game_root)
    menu_ns_bank = resolve_menu_ns_bank(source, game_root)
    return (bank, dat_dir / "music_controller.dat",
            dat_dir / "finalsubmix.dat", menu_bank, menu_ns_bank)


def _menu_install_for(game_root, install_root, filename):
    """Where a loose menu bank is installed for this game layout."""
    game = Path(game_root)
    for rel in (f"audio/{filename}", f"root_streaming/{filename}",
                f"root/audio/{filename}"):
        candidate = game / rel
        if candidate.is_file():
            return candidate
    if (game / "audio" / "ingamemusic.baf").is_file():
        return game / "audio" / filename
    if (game / "root_streaming" / "ingamemusic.baf").is_file():
        return game / "root_streaming" / filename
    return Path(install_root) / "audio" / filename


def menu_install_for(game_root, install_root):
    """Where the loose streamed menu bank is installed."""
    return _menu_install_for(game_root, install_root, "menumusic.baf")


def menu_ns_install_for(game_root, install_root):
    """Where the loose non-streamed menu bank is installed."""
    return _menu_install_for(game_root, install_root, "menumusic_ns.baf")


def install_root_for(game_root):
    """The folder whose 'audio' subfolder receives the built files."""
    root = Path(game_root)
    if (root / "root" / "audio" / "dat" / "music_controller.dat").is_file():
        return root / "root"
    return root


def prepare_workspace(source_root, game_root):
    """Point make_music at the source data and the install target."""
    global WORKSPACE
    src = Path(source_root).resolve()
    game = Path(game_root).resolve()

    bank, controller, submix, menu_bank, menu_ns_bank = resolve_source_files(src, game)
    missing = [str(p) for p in (bank, controller, submix, menu_bank, menu_ns_bank)
               if not p.is_file()]
    if missing:
        raise FileNotFoundError("Missing music data:\n  " + "\n  ".join(missing))

    if not dat_has_music_scripts(controller):
        raise ValueError(
            f"{controller}\nhas no music scripts (it was modified or truncated).\n"
            "Point the source at your original extracted Blur data.")

    native = (game / "root_streaming" / "ingamemusic.baf").is_file() and \
             (game / "root" / "audio" / "dat" / "music_controller.dat").is_file()
    base = game if native else game / SHIM_DIRNAME

    if not native:
        _link_or_copy(bank, base / "root_streaming" / "ingamemusic.baf")
        _link_or_copy(controller, base / "root" / "audio" / "dat" / "music_controller.dat")
        _link_or_copy(submix, base / "root" / "audio" / "dat" / "finalsubmix.dat")

    # build()/install() take their default arguments at import time, so the
    # output and install folders must also be passed explicitly by the wrappers.
    make_music.E = str(base)
    make_music.CACHE = str(base / "music_cache")
    make_music.OUT = str(base / "mods" / "music" / "files")
    make_music.TEST = str(game)
    # Decouple the playlists folder from where blur-re-main lives (it may be
    # bundled inside the executable); keep it inside the Blur folder.
    make_music.MUSIC_DIR = str(game / "Blur_musiques")

    install_root = install_root_for(game)
    menu_install = menu_install_for(game, install_root)
    menu_ns_install = menu_ns_install_for(game, install_root)

    WORKSPACE = {
        "source_root": src,
        "game_root": game,
        "base": base,
        "install_root": install_root,
        "native": native,
        "bank": bank,
        "controller": controller,
        "menu_bank": menu_bank,
        "menu_ns_bank": menu_ns_bank,
        "menu_install": menu_install,
        "menu_ns_install": menu_ns_install,
    }
    log.info("workspace source=%s game=%s base=%s install=%s menu=%s menu_ns=%s native=%s",
             src, game, base, install_root, menu_install, menu_ns_install, native)
    return WORKSPACE


def _link_or_copy(src, dst):
    """Hardlink when possible (instant, no extra space), else copy."""
    src, dst = Path(src), Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        if dst.exists() and os.path.samefile(src, dst):
            return
    except OSError:
        pass
    try:
        dst.unlink(missing_ok=True)
    except OSError:
        pass
    try:
        os.link(src, dst)
    except OSError:
        log.info("hardlink failed, copying %s", src.name)
        shutil.copyfile(src, dst)


def blur_running() -> bool:
    try:
        out = subprocess.run(["tasklist"], capture_output=True).stdout.lower()
    except OSError:
        return False
    return b"blur.exe" in out or b"blur reborn.exe" in out


def ensure_backup():
    """Copy the original files once, before the first install overwrites them."""
    root = Path(WORKSPACE["install_root"])
    backup = root / BACKUP_DIRNAME / "original"
    saved = []
    for rel in MUSIC_REL_FILES:
        src, dst = root / rel, backup / rel
        if dst.is_file() or not src.is_file():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        saved.append(rel)
    for key, filename in (("menu_install", "menumusic.baf"),
                          ("menu_ns_install", "menumusic_ns.baf")):
        menu_src = Path(WORKSPACE.get(key) or "")
        menu_dst = backup / filename
        if menu_src.is_file() and not menu_dst.is_file():
            menu_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(menu_src, menu_dst)
            saved.append(filename)
    if saved:
        log.info("originals backed up to %s: %s", backup, ", ".join(saved))
    return backup


def build_mod(folders, effects, pcm16):
    """make_music.build with explicit output folder.

    Race and menu tracks use Blur's vanilla selector draws; there is no
    build-time shuffle order to pass.
    """
    return make_music.build([str(f) for f in folders],
                            out=make_music.OUT,
                            effects=effects,
                            pcm16=pcm16)


def build_menu_mod(mode, files, pcm16):
    """Apply the menu-music choice to the controller produced by build_mod()."""
    return make_music.build_menu(
        mode,
        [str(f) for f in files],
        out=make_music.OUT,
        menu_bank=str(WORKSPACE["menu_bank"]),
        controller=str(Path(make_music.OUT) / "audio" / "dat" / "music_controller.dat"),
        pcm16=pcm16)


def build_start_screen_mod(files, pcm16):
    """Apply the four start-screen/loading slots to the built banks/controller."""
    return make_music.build_start_screen(
        {slot: (str(path) if path else None) for slot, path in files.items()},
        out=make_music.OUT,
        menu_bank=str(WORKSPACE["menu_bank"]),
        menu_ns_bank=str(WORKSPACE["menu_ns_bank"]),
        controller=str(Path(make_music.OUT) / "audio" / "dat" / "music_controller.dat"),
        pcm16=pcm16)


def install_mod():
    """Copy the built files into the game, after backing up the originals."""
    if blur_running():
        raise RuntimeError("Blur is running. Close the game, then try again.")
    ensure_backup()
    # The game's menu banks have now been replaced, so future builds should use
    # the pre-install backups unless the source extraction has its own copies.
    WORKSPACE["menu_bank"] = resolve_menu_bank(
        WORKSPACE["source_root"], WORKSPACE["game_root"])
    WORKSPACE["menu_ns_bank"] = resolve_menu_ns_bank(
        WORKSPACE["source_root"], WORKSPACE["game_root"])
    make_music.install(out=make_music.OUT, test=str(WORKSPACE["install_root"]))

    for key, filename in (("menu_install", "menumusic.baf"),
                          ("menu_ns_install", "menumusic_ns.baf")):
        menu_src = Path(make_music.OUT) / "audio" / filename
        menu_dst = Path(WORKSPACE[key])
        if menu_src.is_file():
            menu_dst.parent.mkdir(parents=True, exist_ok=True)
            if not menu_dst.is_file() or menu_src.read_bytes() != menu_dst.read_bytes():
                shutil.copyfile(menu_src, menu_dst)
                print("installed:", menu_dst)
    return WORKSPACE["install_root"]


def restore_originals():
    if blur_running():
        raise RuntimeError("Blur is running. Close the game, then try again.")
    root = Path(WORKSPACE["install_root"])
    backup = root / BACKUP_DIRNAME / "original"
    if not backup.is_dir():
        raise FileNotFoundError(f"No backup found in {backup}")
    restored = []
    for rel in MUSIC_REL_FILES:
        src, dst = backup / rel, root / rel
        if src.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            restored.append(str(rel).replace("\\", "/"))
    for key, filename in (("menu_install", "menumusic.baf"),
                          ("menu_ns_install", "menumusic_ns.baf")):
        menu_src = backup / filename
        if not menu_src.is_file():
            menu_src = backup / "audio" / filename
        menu_dst = Path(WORKSPACE.get(key) or "")
        if menu_src.is_file() and str(menu_dst) not in ("", "."):
            menu_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(menu_src, menu_dst)
            restored.append(str(menu_dst))
    return restored


# ─── Packed-copy pak patching ───────────────────────────────────
#
# A packed install stores the music bank in cache\root_streaming.pak and the
# music controller in both rebrn\root.pak (REBORN) and cache\root.pak (normal
# Blur). The GUI still builds into an unpacked folder, then appends the built
# files to those paks and updates their directory entries.

def game_crc(data):
    """CRC used by Blur pak directory entries."""
    s = 0
    for i in range(0, len(data), 0x8000):
        s = (s + ((~zlib.crc32(data[i:i + 0x8000])) & 0xFFFFFFFF)) & 0xFFFFFFFF
    return s


def chunk_compressed(data, csize=0x10000):
    """Chunked raw-deflate stream used by the controller paks."""
    out = bytearray(struct.pack("<I", csize))
    for i in range(0, len(data), csize):
        co = zlib.compressobj(9, zlib.DEFLATED, -15)
        z = co.compress(data[i:i + csize]) + co.flush()
        out += struct.pack("<I", len(z)) + z
    return bytes(out)


def patch_pak(pak_path, replacements, mode):
    """Append replacements to a 2KAP pak and update its directory entries.

    The pak is patched through a temporary copy. The original is only replaced
    after every replacement has been read back and verified.
    """
    if blurpak is None:
        raise RuntimeError(
            "blurpak.py is unavailable. Reinstall the app or point it at a "
            "blur-re-main folder containing blurpak.py.")
    if mode not in ("chunked", "stored"):
        raise ValueError(f"Unsupported pak mode: {mode}")

    pak_path = Path(pak_path)
    if not pak_path.is_file():
        raise FileNotFoundError(f"Missing pak: {pak_path}")

    p = blurpak.Pak(str(pak_path))
    try:
        entry_info = {e.path.lower(): (i, e)
                      for i, e in enumerate(p.entries)}
        todo = []
        for target, src in replacements:
            key = target.lower()
            if key not in entry_info:
                raise RuntimeError(f"Path not found in {pak_path.name}: {target}")
            i, entry = entry_info[key]
            src = Path(src)
            if not src.is_file():
                raise FileNotFoundError(f"Missing replacement file: {src}")
            data = src.read_bytes()
            todo.append((target, src, i, entry, data))
        pagesize = p.pagesize
        tab_off = p.tab_off
        stride = p.stride
    finally:
        p.f.close()

    tmp = pak_path.with_name(pak_path.name + ".music_tmp")
    print(f"Patching {pak_path.name} ({mode})...")
    try:
        shutil.copy2(pak_path, tmp)
        with open(tmp, "r+b") as f:
            f.seek(0, os.SEEK_END)
            length = f.tell()
            updates = []
            for target, src, i, entry, data in todo:
                pos = (length + pagesize - 1) // pagesize * pagesize
                if pos > length:
                    f.write(b"\0" * (pos - length))
                stored = data if mode == "stored" else chunk_compressed(data)
                f.write(stored)
                length = pos + len(stored)
                entry_off = tab_off + 8 + i * stride
                crc = game_crc(data)
                updates.append((target, entry_off, len(data),
                                pos // pagesize, crc, len(stored)))
                print(f"  appended {target}: {len(data):,} bytes, "
                      f"stored={len(stored):,}, page={pos // pagesize:,}")

            end = (length + pagesize - 1) // pagesize * pagesize
            if end > length:
                f.write(b"\0" * (end - length))

            for target, entry_off, usize, page, crc, zsize in updates:
                f.seek(entry_off + 12)
                f.write(struct.pack("<I", usize))
                f.seek(entry_off + 24)
                f.write(struct.pack("<Q", page))
                f.seek(entry_off + 32)
                f.write(struct.pack("<I", crc))
                f.seek(entry_off + 36)
                f.write(struct.pack("<I", zsize))

        verify = blurpak.Pak(str(tmp))
        try:
            ok = True
            for target, src, i, entry, data in todo:
                match = next((x for x in verify.files
                              if x.path.lower() == target.lower()), None)
                if match is None:
                    print(f"  verify {target}: MISSING")
                    ok = False
                    continue
                got = verify.read(match)
                same = got == data
                print(f"  verify {target}: {'OK' if same else 'MISMATCH'} "
                      f"({len(got):,} bytes)")
                ok = ok and same
        finally:
            verify.f.close()
        if not ok:
            raise RuntimeError(
                f"Verification failed for {pak_path.name}; the original was "
                "left untouched.")
        os.replace(tmp, pak_path)
        print(f"Patched {pak_path.name}: {pak_path.stat().st_size:,} bytes")
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def ensure_packed_backups(packed_root):
    """Create the one-time original-pak backups used by Restore Packed Paks."""
    paks = packed_paks(packed_root)
    backups = packed_backup_paths(packed_root)
    for key, dst in backups.items():
        src = paks[key]
        if dst.is_file() and dst.stat().st_size > 0:
            continue
        if not src.is_file():
            raise FileNotFoundError(f"Missing packed pak: {src}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        print(f"Backing up {src.name} -> {dst}")
        shutil.copy2(src, dst)
        log.info("packed backup: %s", dst)
    return backups


def create_packed_snapshot(packed_root):
    """Cheap pre-patch snapshot (hardlinks where possible) for rollback."""
    paks = packed_paks(packed_root)
    snap_dir = Path(packed_root) / "blur_music_backup" / "gui_before_patch"
    snap_dir.mkdir(parents=True, exist_ok=True)
    snapshot = {}
    for key, src in paks.items():
        dst = snap_dir / PACKED_SNAPSHOT_NAMES[key]
        if not src.is_file():
            raise FileNotFoundError(f"Missing packed pak: {src}")
        try:
            dst.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            os.link(src, dst)
        except OSError:
            shutil.copy2(src, dst)
        snapshot[key] = dst
    return snapshot


def replace_from_backup(backup, target):
    """Replace target with backup through a temporary file."""
    tmp = target.with_name(target.name + ".restore_tmp")
    try:
        shutil.copy2(backup, tmp)
        os.replace(tmp, target)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def restore_packed_copy(packed_root):
    """Restore the three paks from their .before_music backups."""
    if blur_running():
        raise RuntimeError("Blur is running. Close the game, then try again.")
    root = Path(packed_root)
    if not is_packed_root(root):
        raise RuntimeError(packed_folder_error(root))
    paks = packed_paks(root)
    backups = packed_backup_paths(root)
    missing = [str(dst) for dst in backups.values() if not dst.is_file()]
    if missing:
        raise FileNotFoundError(
            "No packed-copy backups were found:\n  " + "\n  ".join(missing))
    restored = []
    for key, src in backups.items():
        if not paks[key].is_file():
            raise FileNotFoundError(f"Missing packed pak: {paks[key]}")
        replace_from_backup(src, paks[key])
        restored.append(str(paks[key]))
        print(f"Restored {paks[key]}")
    log.info("restored packed paks: %s", ", ".join(restored))
    return restored


def patch_packed_copy(packed_root, out_dir=None):
    """Patch the three packed paks from a completed build.

    The banks are stored raw; the two controller paks use chunked deflate.
    Backups are created once, and a pre-patch snapshot is used to roll all
    three paks back if any patch or verification fails.
    """
    if blurpak is None:
        raise RuntimeError(
            "Packed-copy patching is unavailable because blurpak.py was not "
            "found. Reinstall the app or use a blur-re-main folder with "
            "blurpak.py.")
    if blur_running():
        raise RuntimeError("Blur is running. Close the game, then try again.")

    root = Path(packed_root)
    if not is_packed_root(root):
        raise RuntimeError(packed_folder_error(root))

    built = Path(out_dir) if out_dir else Path(make_music.OUT)
    bank = built / "audio" / "ingamemusic.baf"
    menu_bank = built / "audio" / "menumusic.baf"
    menu_ns_bank = built / "audio" / "menumusic_ns.baf"
    controller = built / "audio" / "dat" / "music_controller.dat"
    for path in (bank, menu_bank, menu_ns_bank, controller):
        if not path.is_file():
            raise FileNotFoundError(
                f"Built file not found: {path}\nRun Build & Install first.")

    paks = packed_paks(root)
    ensure_packed_backups(root)
    snapshot = create_packed_snapshot(root)
    patched = []
    try:
        patch_pak(paks["bank"],
                  [(r"\ingamemusic.baf", bank),
                   (r"\menumusic.baf", menu_bank)],
                  "stored")
        patched.append("bank")
        for key in ("rebrn", "normal"):
            patch_pak(paks[key],
                      [(r"\audio\dat\music_controller.dat", controller),
                       (r"\audio\menumusic_ns.baf", menu_ns_bank)],
                      "chunked")
            patched.append(key)
    except Exception as exc:
        print("Packed patch failed; rolling back...")
        rollback_errors = []
        for key, src in paks.items():
            try:
                replace_from_backup(snapshot[key], src)
            except Exception as rollback_exc:
                rollback_errors.append(f"{src}: {rollback_exc}")
        if rollback_errors:
            raise RuntimeError(
                f"{exc}\n\nRollback also failed:\n  " +
                "\n  ".join(rollback_errors)) from exc
        raise RuntimeError(
            f"{exc}\n\nThe packed paks were rolled back to their pre-patch "
            "state.") from exc

    print("Packed copy updated. finalsubmix.dat was left untouched.")
    log.info("patched packed copy: %s", root)
    return [str(paks[key]) for key in ("bank", "rebrn", "normal")]


# ─── GUI toolkit ────────────────────────────────────────────────

import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext

try:
    import customtkinter as ctk
    HAS_CUSTOMTKINTER = True
    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("blue")
except ImportError:
    ctk = None
    HAS_CUSTOMTKINTER = False

# ─── Helper Classes ─────────────────────────────────────────────

class LogQueueHandler:
    """Thread-safe log handler that puts messages in a queue for the GUI."""
    def __init__(self, log_queue):
        self.log_queue = log_queue
    
    def write(self, message):
        if message.strip():
            self.log_queue.put(("log", message.strip()))
    
    def flush(self):
        pass

class RedirectText:
    """Redirect stdout/stderr to queue."""
    def __init__(self, log_queue, stream_type="stdout"):
        self.log_queue = log_queue
        self.stream_type = stream_type
        self.buffer = ""
    
    def write(self, string):
        self.buffer += string
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            if line.strip():
                self.log_queue.put(("log", line.strip()))
    
    def flush(self):
        if self.buffer:
            self.log_queue.put(("log", self.buffer.strip()))
            self.buffer = ""

# ─── Main Application ───────────────────────────────────────────

class BlurMusicModderApp:
    MENU_MODE_LABELS = {
        "keep": "Keep original",
        "add": "Add custom tracks",
        "replace": "Replace menu music",
        "remove": "Remove menu music",
    }

    def __init__(self):
        self.setup_window()
        self.setup_variables()
        self.setup_ui()
        self.log_queue = queue.Queue()
        self.build_thread = None
        self.stop_build = False
        self.scan_playlists()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.process_log_queue()
    
    def setup_window(self):
        if HAS_CUSTOMTKINTER:
            self.root = ctk.CTk()
            self.root.title(f"{APP_NAME} v{APP_VERSION}")
            self.root.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}")
            self.root.minsize(800, 600)
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        else:
            self.root = tk.Tk()
            self.root.title(f"{APP_NAME} v{APP_VERSION}")
            self.root.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}")
            self.root.minsize(800, 600)
            # Dark theme for standard tkinter
            self.root.configure(bg="#1a1a1a")
    
    def setup_variables(self):
        self.selected_folders = []
        self.effects_enabled = True
        self.high_quality = False
        self.packed_root = None
        saved_packed = load_config().get("packed_root")
        if saved_packed:
            try:
                candidate = Path(saved_packed).resolve()
            except (OSError, TypeError, ValueError):
                candidate = None
            if candidate is not None and is_packed_root(candidate):
                self.packed_root = candidate
            else:
                log.warning("ignoring invalid packed_root in config: %s",
                            saved_packed)
        saved_menu = load_config().get("menu_mode", "keep")
        self.menu_mode_key = saved_menu if saved_menu in (
            "keep", "add", "replace", "remove") else "keep"
        self.song_manager = None
        self.start_screen_dialog = None
        self.pack_dialog = None
        self.pack_cancel = None         # set while a music pack job runs
        self.refresh_workspace_paths()

    def refresh_workspace_paths(self):
        """Reload cached paths after prepare_workspace() points at new folders."""
        self.source_root = Path(WORKSPACE["source_root"])
        self.game_root = Path(WORKSPACE["game_root"])
        self.install_root = Path(WORKSPACE["install_root"])
        self.last_selection_file = Path(make_music.MUSIC_DIR) / "last_selection.json"
        self.build_output_dir = Path(make_music.OUT)
        self.test_copy_dir = self.game_root
        self.extracted_dir = Path(make_music.E)
        self.menu_music_dir = menu_music_dir()
        self.start_music_dir = start_music_dir()
        self.menu_install = Path(WORKSPACE["menu_install"])
        self.menu_ns_install = Path(WORKSPACE["menu_ns_install"])

    
    def setup_ui(self):
        # Main container
        if HAS_CUSTOMTKINTER:
            self.main_frame = ctk.CTkFrame(self.root)
            self.main_frame.pack(fill="both", expand=True, padx=10, pady=10)
        else:
            self.main_frame = tk.Frame(self.root, bg="#1a1a1a")
            self.main_frame.pack(fill="both", expand=True, padx=10, pady=10)

        # Grid gives the playlist list the flexible row while keeping the log
        # and status bar visible when the window is short.
        self.main_frame.grid_columnconfigure(0, weight=1)
        self.main_frame.grid_rowconfigure(2, weight=1)
        
        self.create_header()
        self.create_playlist_section()
        self.create_options_section()
        self.create_action_buttons()
        self.create_status_bar()
        self.create_log_section()
    
    def create_header(self):
        header_frame = self.create_frame(self.main_frame)
        header_frame.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        
        title_label = self.create_label(header_frame, 
            f"{APP_NAME} v{APP_VERSION}", 
            font_size=20, bold=True)
        title_label.pack(side="left", padx=10)

        self.export_pack_btn = self.create_button(header_frame, "📤 Export Pack",
            command=self.export_pack_clicked, width=120, height=28)
        self.export_pack_btn.pack(side="right", padx=(8, 10))
        self.import_pack_btn = self.create_button(header_frame, "📥 Import Pack",
            command=self.import_pack_clicked, width=120, height=28)
        self.import_pack_btn.pack(side="right")
        
        subtitle = self.create_label(header_frame,
            "Custom music modding for Blur (2010)",
            font_size=11, color="gray")
        subtitle.pack(side="left", padx=10, pady=(3, 0))

        # Folder pickers. Keep these visible so the app can be pointed at a
        # different Blur install or a different pristine data extraction
        # without editing config.json.
        self.location_frame = self.create_frame(self.main_frame)
        self.location_frame.grid(row=1, column=0, sticky="ew", pady=(0, 6))

        game_row = self.create_frame(self.location_frame)
        game_row.pack(fill="x", padx=10, pady=(0, 1))

        game_caption = self.create_label(game_row, "🎮 Game folder:",
            font_size=10, bold=True)
        game_caption.pack(side="left", padx=(0, 6))

        self.change_game_btn = self.create_button(game_row, "Change...",
            command=self.change_game_folder, width=90, height=24)
        self.change_game_btn.pack(side="right", padx=(8, 0))

        self.game_path_label = self.create_label(game_row, str(self.game_root),
            font_size=10, color="#8ecae6", wraplength=560)
        self.game_path_label.pack(side="left", fill="x", expand=True)
        self.game_path_label.configure(anchor="w")

        source_row = self.create_frame(self.location_frame)
        source_row.pack(fill="x", padx=10)

        source_caption = self.create_label(source_row, "🧩 Source data:",
            font_size=10, bold=True)
        source_caption.pack(side="left", padx=(0, 6))

        self.change_source_btn = self.create_button(source_row, "Change...",
            command=self.change_source_folder, width=90, height=24)
        self.change_source_btn.pack(side="right", padx=(8, 0))

        self.source_path_label = self.create_label(source_row, str(self.source_root),
            font_size=10, color="gray", wraplength=560)
        self.source_path_label.pack(side="left", fill="x", expand=True)
        self.source_path_label.configure(anchor="w")

        packed_row = self.create_frame(self.location_frame)
        packed_row.pack(fill="x", padx=10, pady=(1, 0))

        packed_caption = self.create_label(packed_row, "📦 Packed copy:",
            font_size=10, bold=True)
        packed_caption.pack(side="left", padx=(0, 6))

        self.clear_packed_btn = self.create_button(packed_row, "Clear",
            command=self.clear_packed_folder, width=60, height=24)
        self.clear_packed_btn.pack(side="right", padx=(8, 0))

        self.change_packed_btn = self.create_button(packed_row, "Change...",
            command=self.change_packed_folder, width=90, height=24)
        self.change_packed_btn.pack(side="right", padx=(8, 0))

        self.packed_path_label = self.create_label(packed_row,
            str(self.packed_root) if self.packed_root else "(not set)",
            font_size=10, color="gray", wraplength=540)
        self.packed_path_label.pack(side="left", fill="x", expand=True)
        self.packed_path_label.configure(anchor="w")
    
    def create_playlist_section(self):
        section = self.create_labeled_frame(self.main_frame, "📁 Playlists")
        section.grid(row=2, column=0, sticky="nsew", pady=(0, 8))
        
        # Toolbar
        toolbar = self.create_frame(section)
        toolbar.pack(fill="x", padx=10, pady=3)
        
        self.refresh_btn = self.create_button(toolbar, "🔄 Refresh", 
            command=self.scan_playlists, width=100, height=28)
        self.refresh_btn.pack(side="left", padx=5)
        
        self.add_folder_btn = self.create_button(toolbar, "➕ Add Folder",
            command=self.add_playlist_folder, width=120, height=28)
        self.add_folder_btn.pack(side="left", padx=5)

        self.manage_songs_btn = self.create_button(toolbar, "🎵 Manage Songs",
            command=self.manage_songs, width=140, height=28)
        self.manage_songs_btn.pack(side="left", padx=5)

        self.open_music_dir_btn = self.create_button(toolbar, "📂 Open Music Dir",
            command=self.open_music_directory, width=130, height=28)
        self.open_music_dir_btn.pack(side="left", padx=5)
        
        # Playlist list
        list_frame = self.create_frame(section)
        list_frame.pack(fill="both", expand=True, padx=10, pady=3)
        
        if HAS_CUSTOMTKINTER:
            self.playlist_listbox = ctk.CTkScrollableFrame(list_frame, height=100)
            self.playlist_listbox.pack(fill="both", expand=True)
            # CTkScrollableFrame's internal scrollbar requests 200px by default,
            # which makes the whole window too tall. Cap it to the list height.
            scrollbar = getattr(self.playlist_listbox, "_scrollbar", None)
            if scrollbar is not None:
                try:
                    scrollbar.configure(height=100)
                except Exception:
                    pass
        else:
            # Standard tkinter listbox with scrollbar
            list_container = tk.Frame(list_frame, bg="#1a1a1a")
            list_container.pack(fill="both", expand=True)
            
            scrollbar = tk.Scrollbar(list_container)
            scrollbar.pack(side="right", fill="y")
            
            self.playlist_listbox = tk.Listbox(list_container,
                bg="#2b2b2b", fg="#ffffff", selectbackground="#3b8ed0",
                font=("Consolas", 10), borderwidth=0, highlightthickness=0,
                height=4, yscrollcommand=scrollbar.set)
            self.playlist_listbox.pack(side="left", fill="both", expand=True)
            scrollbar.config(command=self.playlist_listbox.yview)
            
            # Store checkboxes for each item
            self.playlist_vars = {}
            self.playlist_items = []
    
    def create_options_section(self):
        section = self.create_labeled_frame(self.main_frame, "⚙️ Options")
        section.grid(row=3, column=0, sticky="ew", pady=(0, 8))
        
        options_grid = self.create_frame(section)
        options_grid.pack(fill="x", padx=10, pady=(4, 2))
        
        # Effects checkbox
        self.effects_var = self.create_boolean_var(self.effects_enabled)
        self.effects_cb = self.create_checkbox(options_grid, 
            "🎮 Game Effects (duck/muffle)",
            variable=self.effects_var)
        self.effects_cb.grid(row=0, column=0, sticky="w", padx=(10, 12), pady=2)
        
        # High quality checkbox
        self.hq_var = self.create_boolean_var(self.high_quality)
        self.hq_cb = self.create_checkbox(options_grid,
            "🎵 High Quality (PCM16)",
            variable=self.hq_var)
        self.hq_cb.grid(row=0, column=1, sticky="w", padx=12, pady=2)
        
        # Shuffle is always handled by Blur's native menu and race selectors.
        self.shuffle_label = self.create_label(options_grid,
            "🔀 Vanilla shuffle (menu + race)",
            font_size=10, color="gray")
        self.shuffle_label.grid(row=0, column=2, sticky="w", padx=12, pady=2)
        
        # Menu music controls
        menu_label = self.create_label(options_grid, "🎵 Menu music:",
            font_size=11, bold=True)
        menu_label.grid(row=1, column=0, sticky="w", padx=(10, 6), pady=(4, 0))

        self.menu_mode_var = self.create_string_var(
            self.MENU_MODE_LABELS[self.menu_mode_key])
        self.menu_mode_combo = self.create_option_menu(
            options_grid,
            list(self.MENU_MODE_LABELS.values()),
            self.menu_mode_var,
            width=190,
            command=self.on_menu_mode_changed)
        self.menu_mode_combo.grid(row=1, column=1, sticky="w", padx=6, pady=(4, 0))

        self.menu_choose_btn = self.create_button(options_grid,
            "Choose Files...", command=self.choose_menu_files,
            width=120, height=28)
        self.menu_choose_btn.grid(row=1, column=2, sticky="w", padx=6, pady=(4, 0))

        self.menu_open_btn = self.create_button(options_grid,
            "Open Folder", command=self.open_menu_music_directory,
            width=100, height=28)
        self.menu_open_btn.grid(row=1, column=3, sticky="w", padx=6, pady=(4, 0))

        self.menu_status_label = self.create_label(options_grid, "",
            font_size=10, color="gray", wraplength=230)
        self.menu_status_label.grid(row=1, column=4, sticky="w", padx=(6, 10),
                                    pady=(4, 0))
        options_grid.grid_columnconfigure(4, weight=1)

        # Start-screen and loading music (4 independent clips)
        start_label = self.create_label(options_grid, "🎬 Start screen:",
            font_size=11, bold=True)
        start_label.grid(row=2, column=0, sticky="w", padx=(10, 6), pady=(4, 0))

        self.start_screen_btn = self.create_button(options_grid,
            "Customize...", command=self.open_start_screen_dialog,
            width=120, height=28)
        self.start_screen_btn.grid(row=2, column=1, sticky="w", padx=6,
                                   pady=(4, 0))

        self.start_status_label = self.create_label(options_grid, "",
            font_size=10, color="gray", wraplength=430)
        self.start_status_label.grid(row=2, column=2, columnspan=3, sticky="w",
                                     padx=(6, 10), pady=(4, 0))

        # Playlist count info
        info_label = self.create_label(options_grid,
            "💡 Tip: one folder = one playlist; loose files are grouped; "
            "an empty 'original' folder keeps the game tracks.",
            font_size=10, color="gray", wraplength=760)
        info_label.grid(row=3, column=0, columnspan=5, sticky="w", padx=10, pady=(0, 0))
        self._update_menu_controls()
        self.refresh_start_status()
    
    def create_action_buttons(self):
        btn_frame = self.create_frame(self.main_frame)
        btn_frame.grid(row=4, column=0, sticky="ew", pady=(0, 8))
        
        # Build button
        self.build_btn = self.create_button(btn_frame, "🔨 Build & Install",
            command=self.start_build, width=180, height=36,
            font_size=13, bold=True, primary=True)
        self.build_btn.pack(side="left", padx=10, expand=True)
        
        # Rebuild the last selection without choosing folders again.
        self.rebuild_btn = self.create_button(btn_frame, "🔁 Rebuild Last",
            command=self.rebuild_last, width=150, height=36,
            font_size=12)
        self.rebuild_btn.pack(side="left", padx=10, expand=True)
        
        # Open install folder button
        self.open_test_btn = self.create_button(btn_frame, "📂 Open Game Folder",
            command=self.open_test_directory, width=150, height=36,
            font_size=12)
        self.open_test_btn.pack(side="left", padx=10, expand=True)
        
        # Stop button (initially hidden)
        self.stop_btn = self.create_button(btn_frame, "⏹ Stop",
            command=self.stop_build_process, width=100, height=36,
            font_size=12, danger=True)
        # Don't pack initially
    
    def create_log_section(self):
        section = self.create_labeled_frame(self.main_frame, "📋 Build Log")
        section.grid(row=5, column=0, sticky="ew", pady=(0, 8))
        
        if HAS_CUSTOMTKINTER:
            self.log_text = ctk.CTkTextbox(section, height=64,
                font=("Consolas", 10))
            self.log_text.pack(fill="both", expand=True, padx=10, pady=5)
            self.log_text.configure(state="disabled")
        else:
            self.log_text = scrolledtext.ScrolledText(section,
                height=3, bg="#1a1a1a", fg="#ffffff",
                font=("Consolas", 9), borderwidth=0)
            self.log_text.pack(fill="both", expand=True, padx=10, pady=5)
            self.log_text.configure(state="disabled")
        
        # Log controls
        log_controls = self.create_frame(section)
        log_controls.pack(fill="x", padx=10, pady=(0, 5))
        
        self.clear_log_btn = self.create_button(log_controls, "🗑 Clear Log",
            command=self.clear_log, width=100, height=24)
        self.clear_log_btn.pack(side="left", padx=5)
        
        self.save_log_btn = self.create_button(log_controls, "💾 Save Log",
            command=self.save_log, width=100, height=24)
        self.save_log_btn.pack(side="left", padx=5)
        
        self.restore_btn = self.create_button(log_controls, "↩ Restore Original Music",
            command=self.restore_originals_clicked, width=200, height=24)
        self.restore_btn.pack(side="right", padx=5)

        self.restore_packed_btn = self.create_button(log_controls, "↩ Restore Packed Paks",
            command=self.restore_packed_clicked, width=190, height=24)
        self.restore_packed_btn.pack(side="right", padx=5)
    
    def create_status_bar(self):
        self.status_frame = self.create_frame(self.main_frame)
        self.status_frame.grid(row=6, column=0, sticky="ew", pady=(3, 0))
        
        self.status_label = self.create_label(self.status_frame, "",
            font_size=10, color="gray")
        self.status_label.pack(side="left", padx=10)
        
        self.progress_bar = self.create_progress_bar(self.status_frame)
        self.progress_bar.pack(side="right", padx=10, fill="x", expand=True)
        self.progress_bar.set(0)

        self.update_location_labels()
    
    # ─── UI Helper Methods ──────────────────────────────────────
    
    def create_frame(self, parent):
        if HAS_CUSTOMTKINTER:
            return ctk.CTkFrame(parent, fg_color="transparent")
        else:
            return tk.Frame(parent, bg="#1a1a1a")
    
    def create_labeled_frame(self, parent, text):
        if HAS_CUSTOMTKINTER:
            return ctk.CTkFrame(parent)
        else:
            frame = tk.LabelFrame(parent, text=text, bg="#1a1a1a", fg="#ffffff",
                font=("Segoe UI", 10, "bold"), bd=1, labelanchor="n")
            return frame
    
    def create_label(self, parent, text, font_size=12, bold=False, color=None, wraplength=0):
        if HAS_CUSTOMTKINTER:
            return ctk.CTkLabel(parent, text=text, font=("Segoe UI", font_size, "bold" if bold else "normal"),
                text_color=color, wraplength=wraplength)
        else:
            fg = color if color else "#ffffff"
            return tk.Label(parent, text=text, font=("Segoe UI", font_size, "bold" if bold else "normal"),
                bg="#1a1a1a", fg=fg, wraplength=wraplength, justify="left")
    
    def create_button(self, parent, text, command, width=120, height=32,
                      font_size=12, bold=False, primary=False, danger=False):
        if HAS_CUSTOMTKINTER:
            fg_color = ("#3b8ed0", "#1f6aa5") if primary else ("#e74c3c", "#c0392b") if danger else None
            return ctk.CTkButton(parent, text=text, command=command,
                width=width, height=height, font=("Segoe UI", font_size, "bold" if bold else "normal"),
                fg_color=fg_color)
        else:
            bg = "#3b8ed0" if primary else "#e74c3c" if danger else "#3b8ed0"
            btn = tk.Button(parent, text=text, command=command,
                width=width//8, height=height//20,
                font=("Segoe UI", font_size, "bold" if bold else "normal"),
                bg=bg, fg="white", activebackground="#2a7bc8" if primary else "#c0392b" if danger else "#2a7bc8",
                activeforeground="white", borderwidth=0, cursor="hand2")
            return btn
    
    def create_checkbox(self, parent, text, variable):
        if HAS_CUSTOMTKINTER:
            return ctk.CTkCheckBox(parent, text=text, variable=variable,
                font=("Segoe UI", 11))
        else:
            return tk.Checkbutton(parent, text=text, variable=variable,
                bg="#1a1a1a", fg="#ffffff", selectcolor="#2b2b2b",
                activebackground="#1a1a1a", activeforeground="#ffffff",
                font=("Segoe UI", 11))
    
    def create_boolean_var(self, value):
        return tk.BooleanVar(value=value) if not HAS_CUSTOMTKINTER else ctk.BooleanVar(value=value)

    def create_string_var(self, value):
        return tk.StringVar(value=value) if not HAS_CUSTOMTKINTER else ctk.StringVar(value=value)

    def create_option_menu(self, parent, values, variable, width=190, command=None):
        if HAS_CUSTOMTKINTER:
            return ctk.CTkOptionMenu(parent, values=values, variable=variable,
                width=width, command=command)
        combo = ttk.Combobox(parent, values=values, textvariable=variable,
            state="readonly", width=max(10, width // 8))
        if command:
            combo.bind("<<ComboboxSelected>>",
                       lambda event: command(variable.get()))
        return combo

    def create_progress_bar(self, parent):
        if HAS_CUSTOMTKINTER:
            return ctk.CTkProgressBar(parent, width=200)
        else:
            return ttk.Progressbar(parent, mode="indeterminate", length=200)
    
    # ─── Playlist Management ────────────────────────────────────
    
    @staticmethod
    def _track_count(n):
        return f"{n} track" if n == 1 else f"{n} tracks"

    def _playlist_entries(self, music_dir):
        """Return (path, label) pairs: one per subfolder, plus root-level audio files."""
        entries = []
        music_dir = Path(music_dir)

        # Files dropped straight into Blur_musiques are grouped as one playlist.
        loose = audio_files_in(music_dir)
        if loose:
            entries.append((music_dir,
                            f"Loose tracks in Blur_musiques  ({self._track_count(len(loose))})"))

        for item in sorted(music_dir.iterdir()):
            if not item.is_dir() or item.name.lower() in RESERVED_MUSIC_DIRS:
                continue
            files = audio_files_in(item)
            is_original = "original" in item.name.lower() and not files
            count = len(files)
            if is_original:
                label = f"{item.name}  (game tracks)"
            elif count:
                label = f"{item.name}  ({self._track_count(count)})"
            else:
                label = f"{item.name}  (empty)"
            entries.append((item, label))
        return entries

    def scan_playlists(self):
        """Scan MUSIC_DIR for playlist folders and root-level audio files."""
        music_dir = Path(make_music.MUSIC_DIR)
        music_dir.mkdir(parents=True, exist_ok=True)
        entries = self._playlist_entries(music_dir)
        selected = {path for path, var in getattr(self, "playlist_vars", {}).items()
                    if var.get()}

        if HAS_CUSTOMTKINTER:
            # Clear existing widgets
            for widget in self.playlist_listbox.winfo_children():
                widget.destroy()

            self.playlist_vars = {}
            self.playlist_items = []

            for path, label in entries:
                var = ctk.BooleanVar(value=path in selected)
                cb = ctk.CTkCheckBox(self.playlist_listbox, text=f"  {label}",
                    variable=var, font=("Consolas", 11))
                cb.pack(anchor="w", padx=10, pady=2)

                self.playlist_vars[path] = var
                self.playlist_items.append((path, var, cb))
        else:
            # Standard tkinter
            self.playlist_listbox.delete(0, tk.END)
            self.playlist_vars = {}
            self.playlist_items = []

            for path, label in entries:
                self.playlist_listbox.insert(tk.END, f"  {label}")
                var = tk.BooleanVar(value=path in selected)
                self.playlist_vars[path] = var
                self.playlist_items.append((path, var))
    
    def add_playlist_folder(self):
        """Open dialog to create a new playlist folder."""
        music_dir = Path(make_music.MUSIC_DIR)
        music_dir.mkdir(parents=True, exist_ok=True)
        
        if HAS_CUSTOMTKINTER:
            dialog = ctk.CTkInputDialog(text="Enter playlist folder name:", title="New Playlist")
            name = dialog.get_input()
        else:
            from tkinter import simpledialog
            name = simpledialog.askstring("New Playlist", "Enter playlist folder name:")
        
        if name:
            name = name.strip()
            if not name or Path(name).name != name:
                self.show_error("Enter a folder name without path separators.")
                return
            if name.lower() in RESERVED_MUSIC_DIRS:
                self.show_error(
                    f"'{name}' is reserved for the app. Choose another name.")
                return
            folder_path = Path(make_music.MUSIC_DIR) / name
            try:
                folder_path.mkdir(parents=True, exist_ok=False)
                self.log(f"Created playlist folder: {folder_path}")
                self.scan_playlists()
            except FileExistsError:
                self.show_error("Folder already exists!")
            except Exception as e:
                self.show_error(f"Failed to create folder: {e}")
    
    def open_music_directory(self):
        music_dir = Path(make_music.MUSIC_DIR)
        music_dir.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(music_dir)
        elif sys.platform == "darwin":
            subprocess.run(["open", music_dir])
        else:
            subprocess.run(["xdg-open", music_dir])
    
    # ─── Menu Music ─────────────────────────────────────────────

    def _menu_key_from_display(self, value):
        return next((key for key, label in self.MENU_MODE_LABELS.items()
                     if label == value), "keep")

    def on_menu_mode_changed(self, value=None):
        key = self._menu_key_from_display(value or self.menu_mode_var.get())
        self.menu_mode_key = key
        save_config(menu_mode=key)
        self._update_menu_controls()
        self.log(f"Menu music mode: {self.MENU_MODE_LABELS[key]}")

    def _set_widget_state(self, widget, enabled):
        state = "normal" if enabled else "disabled"
        try:
            widget.configure(state=state)
        except Exception:
            try:
                widget.config(state=state)
            except Exception:
                pass

    def _update_menu_controls(self):
        mode = self.menu_mode_key
        text = "Add Files..." if mode == "add" else "Choose Files..."
        self._set_label_text(self.menu_choose_btn, text)
        self._set_widget_state(self.menu_choose_btn, mode in ("add", "replace"))
        self.refresh_menu_status()

    def refresh_menu_status(self):
        if not hasattr(self, "menu_status_label"):
            return
        tracks = self.menu_tracks()
        mode = self.menu_mode_key
        if mode == "keep":
            text = "Original menu music"
        elif mode == "remove":
            text = "Menu loops will be silenced"
        else:
            text = (f"{len(tracks)} custom track(s) in rotation"
                    if tracks else "No custom tracks yet")
        self._set_label_text(self.menu_status_label, text)

    def menu_tracks(self):
        return audio_files_in(menu_music_dir())

    # ─── Start-screen Music ─────────────────────────────────────

    def start_slot_summary(self):
        files = start_slot_files()
        replaced = [slot for slot in START_SLOT_ORDER if files[slot]]
        return files, replaced

    def refresh_start_status(self):
        if not hasattr(self, "start_status_label"):
            return
        _files, replaced = self.start_slot_summary()
        total = len(START_SLOT_ORDER)
        if not replaced:
            text = "Original start-screen and loading music"
        elif len(replaced) == total:
            text = f"All {total} clips replaced"
        else:
            text = (f"{len(replaced)} of {total} clips replaced: "
                    + ", ".join(START_SLOT_SHORT[slot] for slot in replaced))
        self._set_label_text(self.start_status_label, text)

    def open_start_screen_dialog(self):
        if not self._ensure_not_building():
            return
        if self.start_screen_dialog is not None:
            try:
                if self.start_screen_dialog.win.winfo_exists():
                    self.start_screen_dialog.win.lift()
                    self.start_screen_dialog.win.focus_force()
                    return
            except Exception:
                pass
            self.start_screen_dialog = None
        self.start_screen_dialog = StartScreenDialog(self)

    def choose_menu_files(self):
        mode = self.menu_mode_key
        if mode not in ("add", "replace"):
            self.show_info(
                "Switch the menu-music mode to 'Add custom tracks' or "
                "'Replace menu music' before choosing files.")
            return
        menu_dir = menu_music_dir()
        menu_dir.mkdir(parents=True, exist_ok=True)
        filetypes = [("Audio files", "*.mp3 *.wav *.flac *.ogg *.m4a"),
                     ("All files", "*.*")]
        if mode == "replace":
            selected = filedialog.askopenfilenames(
                parent=self.root,
                title="Choose the replacement menu-music tracks",
                initialdir=str(menu_dir),
                filetypes=filetypes)
            if not selected:
                return
            selected = list(dict.fromkeys(Path(path) for path in selected))
            existing = audio_files_in(menu_dir)
            names = "\n".join(path.name for path in selected)
            if existing and not messagebox.askyesno(
                    "Replace menu music",
                    "Replace the current custom menu tracks with:\n"
                    f"{names}\n\n"
                    "Existing files will be moved to "
                    f"{Path(make_music.MUSIC_DIR) / REMOVED_DIRNAME}."):
                return
            copied = copy_audio_files(selected, menu_dir)
            if not copied:
                self.show_error("None of the selected audio files could be copied.")
                return
            keep = set()
            for path in copied:
                try:
                    keep.add(path.resolve())
                except OSError:
                    pass
            moved = []
            for old in existing:
                try:
                    if old.resolve() in keep:
                        continue
                except OSError:
                    pass
                moved += move_audio_files([old], menu_dir)
            self.log(f"Replaced menu music with {len(copied)} track(s).")
            if moved:
                self.log(f"Moved {len(moved)} old menu track(s) to "
                         f"{removed_dir_for(menu_dir)}")
        else:
            selected = filedialog.askopenfilenames(
                parent=self.root,
                title="Add custom menu-music tracks",
                initialdir=str(menu_dir),
                filetypes=filetypes)
            if not selected:
                return
            copied = copy_audio_files([Path(p) for p in selected], menu_dir)
            self.log(f"Added {len(copied)} custom menu track(s).")
        self.refresh_menu_status()
        self.scan_playlists()

    def open_menu_music_directory(self):
        target = menu_music_dir()
        target.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(target)
        elif sys.platform == "darwin":
            subprocess.run(["open", str(target)])
        else:
            subprocess.run(["xdg-open", str(target)])

    def validate_menu_selection(self):
        mode = self.menu_mode_key
        if mode not in ("add", "replace"):
            return mode, []
        tracks = self.menu_tracks()
        if not tracks:
            self.show_error(
                "No custom menu-music tracks were found.\n\n"
                f"Use 'Choose Files...' or put audio files in:\n{menu_music_dir()}")
            return None
        if len(tracks) > 28:
            self.show_error(
                "At most 28 custom menu-music tracks can be used.\n\n"
                f"Remove some files from:\n{menu_music_dir()}")
            return None
        return mode, tracks

    def manage_songs(self):
        if not self._ensure_not_building():
            return
        if not self._playlist_entries(Path(make_music.MUSIC_DIR)):
            self.show_info(
                "No playlists were found.\n\n"
                "Drop audio files into Blur_musiques, create a playlist folder, "
                "or add the empty 'original' folder.")
            return
        if self.song_manager is not None:
            try:
                if self.song_manager.win.winfo_exists():
                    self.song_manager.win.lift()
                    self.song_manager.win.focus_force()
                    return
            except Exception:
                pass
            self.song_manager = None
        self.song_manager = SongManagerDialog(self)

    def open_test_directory(self):
        target = self.install_root
        if target.exists():
            if sys.platform == "win32":
                os.startfile(target)
            elif sys.platform == "darwin":
                subprocess.run(["open", target])
            else:
                subprocess.run(["xdg-open", target])
        else:
            self.show_error(f"Folder not found:\n{target}")

    # ─── Music Packs (.blurmusic) ───────────────────────────────

    def _pack_window_open(self):
        if self.pack_dialog is not None:
            try:
                if self.pack_dialog.win.winfo_exists():
                    self.pack_dialog.win.lift()
                    self.pack_dialog.win.focus_force()
                    return True
            except Exception:
                pass
            self.pack_dialog = None
        return False

    def _last_built_folders(self):
        try:
            last = json.loads(self.last_selection_file.read_text(encoding="utf-8"))
            return {Path(folder) for folder in last.get("folders", [])}
        except (OSError, ValueError, TypeError, AttributeError):
            return set()

    def _playlist_choices(self):
        """Playlists that can be shared, ticked like the current setup."""
        music_dir = Path(make_music.MUSIC_DIR)
        music_dir.mkdir(parents=True, exist_ok=True)
        found = []
        for path, label in self._playlist_entries(music_dir):
            files = audio_files_in(path)
            game_tracks = path != music_dir and "original" in path.name.lower()
            if files or game_tracks:
                found.append((path, label, files))
        paths = {path for path, _label, _files in found}
        # What is ticked now; failing that, the last build; failing that, all.
        ticked = ((set(self.get_selected_folders()) & paths)
                  or (self._last_built_folders() & paths) or paths)
        return [pack_dialogs.PlaylistChoice(
                    path, label, len(files), sum(f.stat().st_size for f in files),
                    path in ticked)
                for path, label, files in found]

    def _build_pack_source(self, choices):
        """Turn the export window's ticks and the app's settings into a pack."""
        music_dir = Path(make_music.MUSIC_DIR)
        playlists = []
        for path in choices["playlists"]:
            files = audio_files_in(path)
            if path == music_dir:
                playlists.append(blurmusic.Playlist("Loose tracks", files, loose=True))
            else:
                playlists.append(blurmusic.Playlist(
                    path.name, files,
                    game_tracks=not files and "original" in path.name.lower()))
        menu = None
        if choices["menu"]:
            mode = self.menu_mode_key
            menu = (mode, self.menu_tracks() if mode in ("add", "replace") else [])
        return blurmusic.PackSource(
            name=choices["name"], author=choices["author"],
            effects=self.effects_var.get(), high_quality=self.hq_var.get(),
            playlists=playlists, menu=menu,
            start=start_slot_files() if choices["start"] else None)

    def export_pack_clicked(self):
        if not self._ensure_not_building() or self._pack_window_open():
            return
        mode = self.menu_mode_key
        menu_files = self.menu_tracks() if mode in ("add", "replace") else []
        start_files = [path for path in start_slot_files().values() if path]
        self.pack_dialog = pack_dialogs.ExportPackDialog(
            self.root,
            playlists=self._playlist_choices(),
            menu_label=self.MENU_MODE_LABELS[mode],
            menu_count=len(menu_files),
            menu_size=sum(f.stat().st_size for f in menu_files),
            menu_enabled=mode == "remove" or bool(menu_files),
            start_count=len(start_files),
            start_size=sum(f.stat().st_size for f in start_files),
            default_name="My Blur music",
            on_export=self._on_export_choices)

    def _on_export_choices(self, choices, window):
        """Ask where to save. False keeps the export window open."""
        name = choices["name"] or "My Blur music"
        options = {
            "parent": window, "title": "Save music pack",
            "defaultextension": blurmusic.EXTENSION,
            "filetypes": [("Blur music pack", "*" + blurmusic.EXTENSION)],
            "initialfile": (blurmusic.safe_name(name, 80) or "My Blur music")
                           + blurmusic.EXTENSION,
        }
        folder = load_config().get("pack_dir")
        if folder and Path(folder).is_dir():
            options["initialdir"] = folder
        destination = filedialog.asksaveasfilename(**options)
        if not destination:
            return False
        destination = Path(destination)
        choices = dict(choices, name=choices["name"] or destination.stem)
        self._start_export(self._build_pack_source(choices), destination)
        return True

    def _start_export(self, source, destination):
        destination = Path(destination)
        self.log(f"Exporting a music pack to {destination}")

        def job(progress, cancel):
            return blurmusic.export_pack(source, destination, app_version=APP_VERSION,
                                         progress=progress, cancel=cancel)

        def done(path):
            save_config(pack_dir=str(path.parent))
            size = blurmusic.format_size(path.stat().st_size)
            self.log(f"Music pack saved ({size}): {path}")
            self.show_info(f"Music pack saved ({size}):\n{path}\n\n"
                           "Share this file. Others load it with Import Pack.")

        self._run_pack_job("Exporting", job, done)

    def import_pack_clicked(self):
        if not self._ensure_not_building() or self._pack_window_open():
            return
        options = {
            "parent": self.root, "title": "Import a music pack",
            "filetypes": [("Blur music pack", "*" + blurmusic.EXTENSION),
                          ("All files", "*.*")],
        }
        folder = load_config().get("pack_dir")
        if folder and Path(folder).is_dir():
            options["initialdir"] = folder
        selected = filedialog.askopenfilename(**options)
        if not selected:
            return
        try:
            info = blurmusic.read_pack(selected)
        except blurmusic.PackError as exc:
            log.warning("could not read pack %s", selected, exc_info=True)
            self.show_error(str(exc))
            return
        save_config(pack_dir=str(Path(selected).parent))
        self.pack_dialog = pack_dialogs.ImportPackDialog(
            self.root, info=info, menu_labels=self.MENU_MODE_LABELS,
            on_import=lambda choices: self._start_import(info, choices))

    def _start_import(self, info, choices):
        self.log(f"Importing music pack '{info.name}' from {info.path}")
        if not any(choices[part] for part in ("playlists", "menu", "start")):
            self._apply_import(blurmusic.ImportResult(), info, choices)   # settings only
            return

        def job(progress, cancel):
            return blurmusic.import_pack(
                info, make_music.MUSIC_DIR, move_aside=move_audio_files,
                playlists=choices["playlists"], menu=choices["menu"],
                start=choices["start"], progress=progress, cancel=cancel)

        self._run_pack_job("Importing", job,
                           lambda result: self._apply_import(result, info, choices))

    def _apply_import(self, result, info, choices):
        """Show the imported setup in the window, ready for Build & Install."""
        self.scan_playlists()
        if result.playlist_dirs:
            wanted = set(result.playlist_dirs)
            for path, var in self.playlist_vars.items():
                var.set(path in wanted)
            self.log("Ticked playlists: "
                     + ", ".join(path.name for path in result.playlist_dirs))
        if result.menu_mode:
            self.menu_mode_key = result.menu_mode
            self.menu_mode_var.set(self.MENU_MODE_LABELS[result.menu_mode])
            save_config(menu_mode=result.menu_mode)
            self._update_menu_controls()
            self.log(f"Menu music: {self.MENU_MODE_LABELS[result.menu_mode]}")
        if choices["options"]:
            self.effects_var.set(info.effects)
            self.hq_var.set(info.high_quality)
            self.log(f"Effects: {'ON' if info.effects else 'OFF'}, "
                     f"High Quality: {'ON' if info.high_quality else 'OFF'}")
        self.refresh_menu_status()
        self.refresh_start_status()
        if result.start_replaced or result.start_cleared:
            self.log(f"Start screen: {result.start_replaced} clip(s) from the pack, "
                     f"{result.start_cleared} back to original")
        if result.moved:
            self.log(f"Moved {len(result.moved)} of your previous file(s) to "
                     f"{Path(make_music.MUSIC_DIR) / REMOVED_DIRNAME}")
        self.show_info(f"Imported '{info.name}'.\n\n"
                       "Click Build & Install to put it in the game.")

    def _run_pack_job(self, label, job, on_done):
        """Run an export or import on a worker thread, with progress and Stop."""
        cancel = threading.Event()
        self.pack_cancel = cancel
        self.stop_build = False
        self.set_build_state(False)
        self.show_stop_button()
        self.progress_bar.stop()            # real progress, not the spinner
        self._set_progress(0)
        self.update_status(f"{label}...")
        shown = [-1]

        def progress(done, total, name):
            percent = done * 100 // total if total else 100
            if percent != shown[0]:
                shown[0] = percent
                self.log_queue.put(
                    ("progress", (percent / 100, f"{label} {percent}%  {name}")))

        def worker():
            status, outcome = "Ready.", None
            try:
                outcome = ("pack_done", (on_done, job(progress, cancel)))
            except blurmusic.PackCancelled:
                status = f"{label} cancelled."
                outcome = ("log", status)
            except blurmusic.PackError as exc:
                log.warning("%s failed", label, exc_info=True)
                status = f"{label} failed."
                outcome = ("pack_error", str(exc))
            except Exception as exc:
                log.exception("%s failed", label)
                status = f"{label} failed."
                outcome = ("pack_error", f"{label} failed:\n{exc}")
            finally:
                self.log_queue.put(("done", status))    # re-enable the window first
                if outcome:
                    self.log_queue.put(outcome)

        # Stored as the build thread so every "is a build running?" guard applies.
        self.build_thread = threading.Thread(target=worker, daemon=True)
        self.build_thread.start()

    def _set_progress(self, fraction):
        if HAS_CUSTOMTKINTER:
            self.progress_bar.set(fraction)
        else:
            self.progress_bar.config(mode="determinate", value=fraction * 100)

    def on_close(self):
        """Stop a running pack job first, so no half-written file is left."""
        if self.pack_cancel is not None:
            self.pack_cancel.set()
            self.build_thread.join(timeout=10)
        self.root.destroy()

    # ─── Folder Selection ───────────────────────────────────────

    def _build_running(self):
        return bool(self.build_thread and self.build_thread.is_alive())

    def _ensure_not_building(self):
        if self._build_running():
            self.show_warning(
                "A build or music pack job is running. Wait for it to finish first.")
            return False
        return True

    def _choose_directory(self, title, initial=None):
        options = {"parent": self.root, "title": title}
        try:
            if initial and Path(initial).is_dir():
                options["initialdir"] = str(initial)
            selected = filedialog.askdirectory(**options)
        except Exception as exc:
            log.exception("folder picker failed")
            self.show_error(f"Could not open the folder picker:\n{exc}")
            return None
        return Path(selected).resolve() if selected else None

    def _ask_source_folder(self):
        """Pick and validate a pristine data folder; retry once after a bad pick."""
        for _ in range(2):
            selected = self._choose_directory(
                "Select the pristine Blur data folder (it contains audio\\dat)",
                self.source_root)
            if selected is None:
                return None
            if is_source_root(selected):
                return selected
            self.show_error(source_folder_error(selected))
        return None

    def _source_for_new_game(self, new_game):
        """Keep the current source if it is valid, otherwise ask for one."""
        for candidate in (self.source_root, new_game):
            if candidate and is_source_root(candidate):
                return Path(candidate).resolve()

        found = find_source_root(new_game)
        if found is not None:
            return Path(found).resolve()

        self.show_info(
            "That game folder's music data has no pristine music scripts.\n\n"
            "Select the folder containing your original extracted Blur data "
            "(it contains audio\\dat\\music_controller.dat).")
        return self._ask_source_folder()

    def change_game_folder(self):
        """Let the user point the app at a different Blur installation."""
        if not self._ensure_not_building():
            return

        selected = self._choose_directory(
            "Select your Blur game folder (it contains Blur.exe and audio\\ingamemusic.baf)",
            self.game_root)
        if selected is None:
            return
        if selected == self.game_root:
            self.log(f"Game folder unchanged: {selected}")
            return
        if not is_game_root(selected):
            self.show_error(game_folder_error(selected))
            return

        source = self._source_for_new_game(selected)
        if source is None:
            return

        try:
            prepare_workspace(source, selected)
        except Exception as exc:
            log.exception("could not switch game folder to %s", selected)
            self.show_error(
                f"Could not use that game folder:\n\n{exc}\n\n"
                f"Source: {source}\nGame:   {selected}")
            return

        save_config(game_root=str(selected), source_root=str(source))
        self.refresh_workspace_paths()
        try:
            Path(make_music.MUSIC_DIR).mkdir(parents=True, exist_ok=True)
        except OSError:
            log.warning("could not create %s", make_music.MUSIC_DIR)
        self.update_location_labels()
        self.scan_playlists()
        self.log(f"Game folder changed to: {selected}")
        self.log(f"Source folder: {source}")
        self.log(f"Playlists now live in: {make_music.MUSIC_DIR}")
        self.update_status(f"Game folder: {selected.name}")

    def change_source_folder(self):
        """Let the user point the app at a different pristine data extraction."""
        if not self._ensure_not_building():
            return

        selected = self._choose_directory(
            "Select the pristine Blur data folder (it contains audio\\dat)",
            self.source_root)
        if selected is None:
            return
        if selected == self.source_root:
            self.log(f"Source folder unchanged: {selected}")
            return
        if not is_source_root(selected):
            self.show_error(source_folder_error(selected))
            return

        try:
            prepare_workspace(selected, self.game_root)
        except Exception as exc:
            log.exception("could not switch source folder to %s", selected)
            self.show_error(
                f"Could not use that source folder:\n\n{exc}\n\n"
                f"Source: {selected}\nGame:   {self.game_root}")
            return

        save_config(source_root=str(selected))
        self.refresh_workspace_paths()
        self.update_location_labels()
        self.scan_playlists()
        self.log(f"Source folder changed to: {selected}")
        self.update_status(f"Source folder: {selected.name}")

    def _packed_ready(self):
        """Return False and explain if the selected packed copy cannot be used."""
        if not self.packed_root:
            return True
        if not is_packed_root(self.packed_root):
            self.show_error(packed_folder_error(self.packed_root))
            return False
        if blurpak is None:
            self.show_error(
                "Packed-copy patching requires blurpak.py from blur-re-main.\n\n"
                "Reinstall the app or select a blur-re-main folder that contains "
                "blurpak.py.")
            return False
        return True

    def change_packed_folder(self):
        """Select a packed Blur copy that will be patched after each build."""
        if not self._ensure_not_building():
            return

        selected = self._choose_directory(
            "Select a packed Blur copy (it contains cache\\root_streaming.pak "
            "and rebrn\\root.pak)",
            self.packed_root or self.game_root)
        if selected is None:
            return
        if selected == self.packed_root:
            self.log(f"Packed copy unchanged: {selected}")
            return
        if not is_packed_root(selected):
            self.show_error(packed_folder_error(selected))
            return
        if blurpak is None:
            self.show_error(
                "Packed-copy patching requires blurpak.py from blur-re-main.\n\n"
                "Reinstall the app or select a blur-re-main folder that contains "
                "blurpak.py.")
            return

        save_config(packed_root=str(selected))
        self.packed_root = selected
        self.update_location_labels()
        self.log(f"Packed copy set to: {selected}")
        self.log("It will be patched automatically after Build & Install.")
        self.update_status(f"Packed copy: {selected.name}")

    def clear_packed_folder(self):
        """Stop patching a packed copy without touching its files."""
        if not self._ensure_not_building():
            return
        if not self.packed_root:
            return
        save_config(packed_root=None)
        self.packed_root = None
        self.update_location_labels()
        self.log("Packed copy cleared. Builds will only install into the game folder.")
        self.update_status("Ready.")

    def restore_packed_clicked(self):
        """Restore the three paks from their .before_music backups."""
        if not self._ensure_not_building():
            return
        if not self.packed_root:
            self.show_error(
                "No packed copy is selected. Use the Packed copy row first.")
            return
        if not messagebox.askyesno(
                "Restore packed paks",
                f"Restore the original music paks in:\n{self.packed_root}\n\n"
                "This overwrites the music in that packed copy. Continue?"):
            return
        try:
            restored = restore_packed_copy(self.packed_root)
            self.log("Restored packed paks: " + ", ".join(restored))
            self.show_info("Packed copy restored.")
        except Exception as exc:
            log.exception("packed restore failed")
            self.show_error(str(exc))

    def restore_originals_clicked(self):
        if not messagebox.askyesno(
                "Restore original music",
                "Replace the modded music files with the backups made before the first install?"):
            return
        try:
            restored = restore_originals()
            self.log("Restored: " + ", ".join(restored))
            self.show_info("Original music restored.")
        except Exception as exc:
            log.exception("restore failed")
            self.show_error(str(exc))
    
    def get_selected_folders(self):
        """Return list of selected playlist folder paths."""
        selected = []
        for item, var in self.playlist_vars.items():
            if var.get():
                selected.append(item)
        return selected
    
    # ─── Build Process ──────────────────────────────────────────
    
    def start_build(self):
        selected = self.get_selected_folders()
        if not selected:
            self.show_error("Please select at least one playlist folder!")
            return
        if not self._packed_ready():
            return
        menu_choice = self.validate_menu_selection()
        if menu_choice is None:
            return
        menu_mode, menu_files = menu_choice
        start_files, start_replaced = self.start_slot_summary()

        # Disable buttons during build
        self.set_build_state(False)
        self.stop_build = False
        self.show_stop_button()
        self.clear_log()
        self.log("=" * 60)
        self.log(f"Starting build at {datetime.now().strftime('%H:%M:%S')}")
        self.log(f"Selected playlists: {[p.name for p in self.get_selected_folders()]}")
        self.log(f"Effects: {'ON' if self.effects_var.get() else 'OFF'}")
        self.log(f"High Quality: {'ON' if self.hq_var.get() else 'OFF'}")
        self.log("Shuffle: vanilla menu + race selectors")
        self.log(f"Menu music: {self.MENU_MODE_LABELS[menu_mode]}"
                 + (f" ({len(menu_files)} track(s))" if menu_files else ""))
        self.log("Start screen/loading: "
                 + (f"{len(start_replaced)} of {len(START_SLOT_ORDER)} clips replaced ("
                    + ", ".join(START_SLOT_SHORT[s] for s in start_replaced) + ")"
                    if start_replaced else "original clips"))
        self.log(f"Data source: {self.source_root}")
        self.log(f"Install target: {self.install_root}")
        if self.packed_root:
            self.log(f"Packed copy: {self.packed_root} (auto-patch)")
        self.log("=" * 60)
        
        self.progress_bar.start()
        self.update_status("Building...")
        
        # Run build in background thread
        self.build_thread = threading.Thread(target=self.run_build,
            args=(self.get_selected_folders(),
                  self.effects_var.get(),
                  self.hq_var.get(),
                  menu_mode,
                  menu_files,
                  start_files),
            daemon=True)
        self.build_thread.start()

    def run_build(self, folders, effects, hq, menu_mode, menu_files,
                  start_files):
        """Run the build process in background thread."""
        old_stdout = sys.stdout
        old_stderr = sys.stderr
        packed_error = None
        try:
            # Redirect stdout/stderr
            sys.stdout = RedirectText(self.log_queue, "stdout")
            sys.stderr = RedirectText(self.log_queue, "stderr")

            result = build_mod(folders=folders, effects=effects, pcm16=hq)
            menu_result = build_menu_mod(menu_mode, menu_files, hq)
            start_result = build_start_screen_mod(start_files, hq)
            sys.stdout.flush()
            sys.stderr.flush()

            install_root = install_mod()
            packed_error = None
            if not self.stop_build and self.packed_root:
                try:
                    patch_packed_copy(self.packed_root)
                except Exception as exc:
                    packed_error = exc
                    log.exception("packed copy patch failed")

            if not self.stop_build:
                try:
                    self.last_selection_file.write_text(json.dumps({
                        "folders": [str(f) for f in folders],
                        "effects": effects,
                        "high_quality": hq,
                        "menu_mode": menu_mode,
                        "menu_files": [str(f) for f in menu_files],
                        "start_files": {slot: (str(path) if path else None)
                                        for slot, path in start_files.items()},
                    }, indent=1, ensure_ascii=False), encoding="utf-8")
                except OSError:
                    log.warning("could not save selection to %s", self.last_selection_file)

                self.log_queue.put(("success", f"\nBuild completed: {result}"))
                self.log_queue.put(("success", menu_result))
                self.log_queue.put(("success", start_result))
                self.log_queue.put(("success", f"Installed into {install_root}"))
                if self.packed_root:
                    if packed_error is None:
                        self.log_queue.put((
                            "success",
                            f"Patched packed copy: {self.packed_root}"))
                    else:
                        self.log_queue.put((
                            "error",
                            f"\nPacked copy patch failed: {packed_error}"))
                        self.log_queue.put((
                            "log",
                            "The unpacked install succeeded, but the packed "
                            "copy was not updated."))
            else:
                self.log_queue.put(("log", "\nBuild stopped by user"))

        except BaseException as e:
            log.exception("build failed")
            self.log_queue.put(("error", f"\nBuild failed: {e}"))
            import traceback
            self.log_queue.put(("log", traceback.format_exc()))
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr
            self.log_queue.put(("done", "Packed patch failed." if packed_error else None))
    
    def stop_build_process(self):
        if self.pack_cancel is not None:
            # The worker reports back when it has cleaned up.
            self.pack_cancel.set()
            self.log("⏹ Cancelling...")
            return
        self.stop_build = True
        self.log("⏹ Stopping build...")
        self.set_build_state(True)
        self.hide_stop_button()
        self.progress_bar.stop()
        self.update_status("Build stopped")
    
    def rebuild_last(self):
        """Rebuild and reinstall the last selection without choosing folders again."""
        if not self.last_selection_file.exists():
            self.show_error("No previous selection to rebuild!")
            return
        try:
            last = json.load(open(self.last_selection_file, encoding="utf-8"))
        except (OSError, ValueError) as exc:
            self.show_error(f"Could not read the previous selection:\n{exc}")
            return
        menu_mode = last.get("menu_mode", "keep")
        if menu_mode in ("add", "replace") and not self.menu_tracks():
            self.show_error(
                "The previous build used custom menu music, but no custom "
                f"menu tracks are present now.\n\n{menu_music_dir()}")
            return
        if not self._packed_ready():
            return

        self.set_build_state(False)
        self.stop_build = False
        self.show_stop_button()
        self.clear_log()
        self.log("Rebuilding the last selection...")
        if self.packed_root:
            self.log(f"Packed copy: {self.packed_root} (auto-patch)")

        self.build_thread = threading.Thread(target=self.run_rebuild, daemon=True)
        self.build_thread.start()

    def run_rebuild(self):
        old_stdout = sys.stdout
        old_stderr = sys.stderr
        packed_error = None
        try:
            sys.stdout = RedirectText(self.log_queue, "stdout")
            sys.stderr = RedirectText(self.log_queue, "stderr")

            last = json.load(open(self.last_selection_file, encoding="utf-8"))
            self.log("Rebuilding the last selection...")
            build_mod(last["folders"],
                      effects=last.get("effects", True),
                      pcm16=last.get("high_quality", False))
            menu_mode = last.get("menu_mode", "keep")
            menu_files = self.menu_tracks()
            menu_result = build_menu_mod(
                menu_mode, menu_files, last.get("high_quality", False))
            start_files, _start_replaced = self.start_slot_summary()
            start_result = build_start_screen_mod(
                start_files, last.get("high_quality", False))
            sys.stdout.flush()
            sys.stderr.flush()
            install_root = install_mod()
            packed_error = None
            if not self.stop_build and self.packed_root:
                try:
                    patch_packed_copy(self.packed_root)
                except Exception as exc:
                    packed_error = exc
                    log.exception("packed copy patch failed")

            if not self.stop_build:
                self.log_queue.put(("success", f"Rebuilt and installed into {install_root}"))
                self.log_queue.put(("success", menu_result))
                self.log_queue.put(("success", start_result))
                if self.packed_root:
                    if packed_error is None:
                        self.log_queue.put((
                            "success",
                            f"Patched packed copy: {self.packed_root}"))
                    else:
                        self.log_queue.put((
                            "error",
                            f"\nPacked copy patch failed: {packed_error}"))
                        self.log_queue.put((
                            "log",
                            "The unpacked install succeeded, but the packed "
                            "copy was not updated."))

        except BaseException as e:
            log.exception("rebuild failed")
            self.log_queue.put(("error", f"\nRebuild failed: {e}"))
            import traceback
            self.log_queue.put(("log", traceback.format_exc()))
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr
            self.log_queue.put(("done", "Packed patch failed." if packed_error else None))
    
    def set_build_state(self, enabled):
        """Enable/disable buttons during build."""
        state = "normal" if enabled else "disabled"
        for btn in [self.build_btn, self.rebuild_btn, self.open_test_btn,
                    self.refresh_btn, self.add_folder_btn,
                    self.manage_songs_btn, self.open_music_dir_btn,
                    self.change_game_btn, self.change_source_btn,
                    self.change_packed_btn, self.clear_packed_btn,
                    self.restore_btn, self.restore_packed_btn,
                    self.menu_choose_btn, self.menu_open_btn,
                    self.start_screen_btn, self.export_pack_btn,
                    self.import_pack_btn]:
            if HAS_CUSTOMTKINTER:
                btn.configure(state=state)
            else:
                btn.config(state=state)
        if HAS_CUSTOMTKINTER:
            self.menu_mode_combo.configure(state=state)
        else:
            self.menu_mode_combo.config(state="readonly" if enabled else "disabled")
        if enabled:
            self._update_menu_controls()
    
    def show_stop_button(self):
        self.build_btn.pack_forget()
        self.rebuild_btn.pack_forget()
        self.open_test_btn.pack_forget()
        self.stop_btn.pack(side="left", padx=10, expand=True)
        self.progress_bar.start()
    
    def hide_stop_button(self):
        self.stop_btn.pack_forget()
        self.build_btn.pack(side="left", padx=10, expand=True)
        self.rebuild_btn.pack(side="left", padx=10, expand=True)
        self.open_test_btn.pack(side="left", padx=10, expand=True)
        self.progress_bar.stop()
    
    # ─── Log Handling ───────────────────────────────────────────
    
    def process_log_queue(self):
        """Process log messages from queue."""
        try:
            while True:
                msg_type, message = self.log_queue.get_nowait()
                if msg_type == "log":
                    self.append_log(message)
                elif msg_type == "success":
                    self.append_log(message, "success")
                elif msg_type == "error":
                    self.append_log(message, "error")
                elif msg_type == "progress":
                    fraction, text = message
                    self._set_progress(fraction)
                    self.update_status(text)
                elif msg_type == "pack_done":
                    callback, result = message
                    try:
                        callback(result)
                    except Exception as exc:
                        log.exception("could not finish the music pack job")
                        self.show_error(str(exc))
                elif msg_type == "pack_error":
                    self.append_log(message, "error")
                    self.show_error(message)
                elif msg_type == "done":
                    if self.pack_cancel is not None:
                        self.pack_cancel = None
                        self._set_progress(0)
                    self.set_build_state(True)
                    self.hide_stop_button()
                    if self.stop_build:
                        self.update_status("Stopped.")
                    elif message:
                        self.update_status(message)
                    else:
                        self.update_status("Ready.")
        except queue.Empty:
            pass
        
        self.root.after(100, self.process_log_queue)
    
    def append_log(self, message, level="info"):
        if HAS_CUSTOMTKINTER:
            self.log_text.configure(state="normal")
            self.log_text.insert("end", f"{message}\n")
            self.log_text.configure(state="disabled")
            self.log_text.see("end")
        else:
            self.log_text.configure(state="normal")
            self.log_text.insert(tk.END, f"{message}\n")
            self.log_text.configure(state="disabled")
            self.log_text.see(tk.END)
    
    def log(self, message):
        self.append_log(f"[{datetime.now().strftime('%H:%M:%S')}] {message}")
    
    def clear_log(self):
        if HAS_CUSTOMTKINTER:
            self.log_text.configure(state="normal")
            self.log_text.delete("1.0", "end")
            self.log_text.configure(state="disabled")
        else:
            self.log_text.configure(state="normal")
            self.log_text.delete(1.0, tk.END)
            self.log_text.configure(state="disabled")
    
    def save_log(self):
        """Save log to file."""
        log_content = ""
        if HAS_CUSTOMTKINTER:
            log_content = self.log_text.get("1.0", "end")
        else:
            log_content = self.log_text.get(1.0, tk.END)
        
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        log_file = Path.home() / f"blur_music_modder_log_{timestamp}.txt"
        log_file.write_text(log_content, encoding="utf-8")
        self.log(f"Log saved to {log_file}")
        self.show_info(f"Log saved to {log_file}")
    
    # ─── Status & Dialogs ───────────────────────────────────────
    
    def _set_label_text(self, label, text):
        try:
            label.configure(text=text)
        except Exception:
            label.config(text=text)

    def update_location_labels(self):
        self._set_label_text(self.game_path_label, str(self.game_root))
        self._set_label_text(self.source_path_label, str(self.source_root))
        self._set_label_text(self.packed_path_label,
            str(self.packed_root) if self.packed_root else "(not set)")
        self._set_label_text(self.status_label,
            f"Data: {self.source_root.name}  →  Install: {self.install_root}")
        self.refresh_menu_status()

    def update_status(self, message):
        if HAS_CUSTOMTKINTER:
            self.status_label.configure(text=message)
        else:
            self.status_label.config(text=message)
    
    def show_error(self, message):
        messagebox.showerror("Error", message)
    
    def show_info(self, message):
        messagebox.showinfo("Info", message)
    
    def show_warning(self, message):
        messagebox.showwarning("Warning", message)
    
    def run(self):
        self.root.mainloop()


class StartScreenDialog:
    """Four-slot editor for the start-screen and loading music."""

    def __init__(self, app):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.title("Start Screen and Loading Music")
        self.win.geometry("780x470")
        self.win.minsize(680, 430)
        self.win.configure(bg="#1a1a1a")
        self.win.transient(app.root)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        header = tk.Label(
            self.win, text="Replace the start-screen and loading clips",
            bg="#1a1a1a", fg="#ffffff", font=("Segoe UI", 13, "bold"),
            anchor="w")
        header.pack(fill="x", padx=14, pady=(14, 4))
        note = tk.Label(
            self.win,
            text="Each slot is optional. Clear restores the original clip. "
                 "A custom Press Start loop is played once in full, followed by "
                 "the transition fill and then the opening theme. The loading "
                 "slot replaces the loop heard while a race loads.",
            bg="#1a1a1a", fg="gray", font=("Segoe UI", 9),
            anchor="w", justify="left", wraplength=740)
        note.pack(fill="x", padx=14, pady=(0, 10))

        grid = tk.Frame(self.win, bg="#1a1a1a")
        grid.pack(fill="both", expand=True, padx=14, pady=(0, 8))
        grid.grid_columnconfigure(1, weight=1)
        self.rows = {}
        for row, slot in enumerate(START_SLOT_ORDER):
            label = tk.Label(
                grid, text=START_SLOT_LABELS[slot], bg="#1a1a1a",
                fg="#ffffff", font=("Segoe UI", 10, "bold"), anchor="w")
            label.grid(row=row, column=0, sticky="w", pady=6, padx=(0, 12))

            status = tk.Label(
                grid, text="Original", bg="#1a1a1a", fg="#8ecae6",
                font=("Consolas", 10), anchor="w")
            status.grid(row=row, column=1, sticky="ew", pady=6)

            choose = self._button(
                grid, "Choose...", lambda s=slot: self.choose(s))
            choose.grid(row=row, column=2, padx=(8, 0), pady=6)

            clear = self._button(
                grid, "Clear", lambda s=slot: self.clear(s), secondary=True)
            clear.grid(row=row, column=3, padx=(8, 0), pady=6)
            self.rows[slot] = {"status": status, "clear": clear}

        footer = tk.Frame(self.win, bg="#1a1a1a")
        footer.pack(fill="x", padx=14, pady=(0, 14))
        open_btn = self._button(
            footer, "📂 Open Folder", self.open_folder, secondary=True)
        open_btn.pack(side="left")
        close_btn = self._button(footer, "Close", self.close)
        close_btn.pack(side="right")

        self.refresh()
        self.win.grab_set()

    def _button(self, parent, text, command, secondary=False):
        return tk.Button(
            parent, text=text, command=command,
            bg="#3b8ed0" if secondary else "#2a7bc8",
            fg="white", activebackground="#2a7bc8",
            activeforeground="white", borderwidth=0,
            font=("Segoe UI", 10), padx=10, pady=5, cursor="hand2")

    def refresh(self):
        files = start_slot_files()
        for slot, row in self.rows.items():
            path = files[slot]
            text = path.name if path else "Original"
            if len(text) > 64:
                text = text[:61] + "..."
            row["status"].config(text=text)
            row["clear"].config(state="normal" if path else "disabled")
        self.app.refresh_start_status()

    def choose(self, slot):
        folder = start_music_dir()
        folder.mkdir(parents=True, exist_ok=True)
        selected = filedialog.askopenfilename(
            parent=self.win,
            title=f"Choose the {START_SLOT_SHORT[slot]} audio file",
            initialdir=str(folder),
            filetypes=[("Audio files", "*.mp3 *.wav *.flac *.ogg *.m4a"),
                       ("All files", "*.*")])
        if not selected:
            return
        try:
            dest = set_start_slot_file(slot, Path(selected))
        except Exception as exc:
            log.exception("start-screen file selection failed")
            self.app.show_error(f"Could not use that audio file:\n{exc}")
            return
        self.app.log(f"Start screen: {START_SLOT_SHORT[slot]} = {dest.name}")
        self.refresh()

    def clear(self, slot):
        path = start_slot_files().get(slot)
        if not path:
            return
        if not messagebox.askyesno(
                "Restore original clip",
                f"Restore the original {START_SLOT_SHORT[slot]}?\n\n"
                f"{path.name} will be moved to "
                f"{Path(make_music.MUSIC_DIR) / REMOVED_DIRNAME}.",
                parent=self.win):
            return
        try:
            moved = clear_start_slot(slot)
        except Exception as exc:
            log.exception("start-screen clear failed")
            self.app.show_error(f"Could not restore the original clip:\n{exc}")
            return
        self.app.log(f"Start screen: restored original {START_SLOT_SHORT[slot]}"
                     + (f" (moved {moved[0].name})" if moved else ""))
        self.refresh()

    def open_folder(self):
        target = start_music_dir()
        target.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(target)
        elif sys.platform == "darwin":
            subprocess.run(["open", str(target)])
        else:
            subprocess.run(["xdg-open", str(target)])

    def close(self):
        try:
            self.win.grab_release()
        except Exception:
            pass
        self.win.destroy()
        self.app.start_screen_dialog = None


class SongManagerDialog:
    """Small playlist file manager: add, replace, or remove songs."""

    def __init__(self, app):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.title("Manage Playlist Songs")
        self.win.geometry("700x540")
        self.win.minsize(600, 420)
        self.win.configure(bg="#1a1a1a")
        self.win.transient(app.root)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        music_dir = Path(make_music.MUSIC_DIR)
        self.music_dir = music_dir
        self.entries = app._playlist_entries(music_dir)
        self.path_by_label = {}
        labels = []
        for path, _label in self.entries:
            if path.resolve() == music_dir.resolve():
                label = "Loose tracks in Blur_musiques"
            elif "original" in path.name.lower() and not audio_files_in(path):
                label = f"{path.name}  (original game tracks)"
            else:
                label = path.name
            if label in self.path_by_label:
                label = f"{label}  [{path}]"
            self.path_by_label[label] = path
            labels.append(label)

        top = tk.Frame(self.win, bg="#1a1a1a")
        top.pack(fill="x", padx=12, pady=(12, 6))
        tk.Label(top, text="Playlist:", bg="#1a1a1a", fg="#ffffff",
                 font=("Segoe UI", 11, "bold")).pack(side="left", padx=(0, 8))
        self.playlist_var = tk.StringVar(value=labels[0] if labels else "")
        self.combo = ttk.Combobox(top, values=labels, textvariable=self.playlist_var,
                                  state="readonly", width=48)
        self.combo.pack(side="left", fill="x", expand=True)
        self.combo.bind("<<ComboboxSelected>>", lambda event: self.refresh_tracks())

        list_frame = tk.Frame(self.win, bg="#1a1a1a")
        list_frame.pack(fill="both", expand=True, padx=12, pady=6)
        scrollbar = tk.Scrollbar(list_frame)
        scrollbar.pack(side="right", fill="y")
        self.listbox = tk.Listbox(
            list_frame, selectmode="extended", bg="#2b2b2b", fg="#ffffff",
            selectbackground="#3b8ed0", font=("Consolas", 10), borderwidth=0,
            highlightthickness=0, yscrollcommand=scrollbar.set)
        self.listbox.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=self.listbox.yview)

        self.count_label = tk.Label(self.win, text="", bg="#1a1a1a",
                                    fg="#8ecae6", font=("Segoe UI", 10, "bold"),
                                    anchor="w")
        self.count_label.pack(fill="x", padx=12)
        self.note_label = tk.Label(
            self.win,
            text="Removed songs are moved to Blur_musiques\\.removed, not deleted.",
            bg="#1a1a1a", fg="gray", font=("Segoe UI", 9), anchor="w",
            justify="left", wraplength=660)
        self.note_label.pack(fill="x", padx=12, pady=(0, 6))

        buttons = tk.Frame(self.win, bg="#1a1a1a")
        buttons.pack(fill="x", padx=12, pady=(0, 12))
        self.add_btn = self._button(buttons, "➕ Add Files...", self.add_files)
        self.replace_btn = self._button(buttons, "🔁 Replace Selected...",
                                        self.replace_selected)
        self.remove_btn = self._button(buttons, "🗑 Remove Selected",
                                       self.remove_selected)
        self.open_btn = self._button(buttons, "📂 Open Folder", self.open_folder)
        self.close_btn = self._button(buttons, "Close", self.close)
        for btn in (self.add_btn, self.replace_btn, self.remove_btn,
                    self.open_btn):
            btn.pack(side="left", padx=(0, 6))
        self.close_btn.pack(side="right")

        self.refresh_tracks()
        self.win.grab_set()

    def _button(self, parent, text, command):
        return tk.Button(parent, text=text, command=command, bg="#3b8ed0",
                         fg="white", activebackground="#2a7bc8",
                         activeforeground="white", borderwidth=0,
                         font=("Segoe UI", 10), padx=10, pady=5,
                         cursor="hand2")

    def _state(self, widget, enabled):
        widget.config(state="normal" if enabled else "disabled")

    def current_path(self):
        return self.path_by_label.get(self.playlist_var.get())

    def refresh_tracks(self):
        path = self.current_path()
        self.listbox.delete(0, tk.END)
        files = audio_files_in(path) if path else []
        for f in files:
            self.listbox.insert(tk.END, f.name)
        self.count_label.config(
            text=f"{len(files)} track(s) in {path.name if path else 'playlist'}")
        special = bool(path and path.resolve() != self.music_dir.resolve()
                       and "original" in path.name.lower() and not files)
        if special:
            self.note_label.config(
                text="This is the special original-tracks playlist. It represents "
                     "the game's 23 race tracks and is not edited here. Create a "
                     "normal playlist to add custom songs.")
        elif path and "original" in path.name.lower():
            self.note_label.config(
                text="This folder is named 'original' but contains audio files, "
                     "so the build uses these files instead of the game's tracks.")
        else:
            self.note_label.config(
                text="Removed songs are moved to Blur_musiques\\.removed, not deleted.")
        self._state(self.add_btn, not special)
        self._state(self.replace_btn, not special)
        self._state(self.remove_btn, not special)

    def selected_paths(self):
        path = self.current_path()
        files = audio_files_in(path) if path else []
        return [files[i] for i in self.listbox.curselection() if i < len(files)]

    def add_files(self):
        path = self.current_path()
        if not path:
            return
        selected = filedialog.askopenfilenames(
            parent=self.win, title="Add audio files to this playlist",
            initialdir=str(path),
            filetypes=[("Audio files", "*.mp3 *.wav *.flac *.ogg *.m4a"),
                       ("All files", "*.*")])
        if not selected:
            return
        copied = copy_audio_files([Path(p) for p in selected], path)
        self.app.log(f"Added {len(copied)} song(s) to {path.name}.")
        self.refresh_tracks()
        self.app.scan_playlists()

    def replace_selected(self):
        selected = self.selected_paths()
        if len(selected) != 1:
            self.app.show_warning("Select exactly one song to replace.")
            return
        old = selected[0]
        new = filedialog.askopenfilename(
            parent=self.win, title=f"Replace {old.name}",
            initialdir=str(old.parent),
            filetypes=[("Audio files", "*.mp3 *.wav *.flac *.ogg *.m4a"),
                       ("All files", "*.*")])
        if not new:
            return
        if not messagebox.askyesno(
                "Replace song",
                f"Replace:\n{old.name}\n\nwith:\n{Path(new).name}\n\n"
                "The old file will be moved to Blur_musiques\\.removed.",
                parent=self.win):
            return
        try:
            dest = replace_audio_file(old, Path(new))
            self.app.log(f"Replaced {old.name} with {dest.name}.")
        except Exception as exc:
            log.exception("song replace failed")
            self.app.show_error(f"Could not replace the song:\n{exc}")
            return
        self.refresh_tracks()
        self.app.scan_playlists()

    def remove_selected(self):
        selected = self.selected_paths()
        if not selected:
            self.app.show_warning("Select one or more songs to remove.")
            return
        names = "\n".join(f"  {p.name}" for p in selected)
        if not messagebox.askyesno(
                "Remove songs",
                f"Remove these songs from the playlist?\n\n{names}\n\n"
                "They will be moved to Blur_musiques\\.removed, not deleted.",
                parent=self.win):
            return
        path = self.current_path()
        try:
            moved = move_audio_files(selected, path)
            self.app.log(f"Removed {len(moved)} song(s) to {removed_dir_for(path)}.")
        except Exception as exc:
            log.exception("song remove failed")
            self.app.show_error(f"Could not remove the songs:\n{exc}")
            return
        self.refresh_tracks()
        self.app.scan_playlists()

    def open_folder(self):
        path = self.current_path()
        if not path:
            return
        if sys.platform == "win32":
            os.startfile(path)
        elif sys.platform == "darwin":
            subprocess.run(["open", str(path)])
        else:
            subprocess.run(["xdg-open", str(path)])

    def close(self):
        try:
            self.win.grab_release()
        except Exception:
            pass
        self.win.destroy()
        self.app.song_manager = None


# ─── Entry Point ────────────────────────────────────────────────

def dialog_error(title, message):
    """Show an error box even before the main window exists."""
    log.error("%s: %s", title, message.replace("\n", " | "))
    try:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(title, message)
        root.destroy()
        return
    except Exception:
        log.exception("tkinter dialog failed")
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, message, title, 0x10)
    except Exception:
        pass


def ask_repo_root():
    """Let the user point at their blur-re-main folder; remember the choice."""
    try:
        root = tk.Tk()
        root.withdraw()
        selected = filedialog.askdirectory(
            title="Locate the blur-re-main folder (it contains make_music.py)")
        root.destroy()
    except Exception:
        log.exception("folder picker failed")
        return None

    if not selected:
        return None
    for candidate in (Path(selected), Path(selected) / "blur-re-main"):
        if is_repo_root(candidate):
            save_config(repo_root=str(candidate))
            return candidate
    dialog_error(
        "Invalid folder",
        "That folder does not contain make_music.py and blurbaf.py.\n\n"
        "Pick the blur-re-main folder that ships with the Blur unpacking tools.")
    return None


def ask_game_root():
    """Let the user point at their Blur install; remember the choice."""
    try:
        root = tk.Tk()
        root.withdraw()
        selected = filedialog.askdirectory(
            title="Locate your Blur game folder (it contains Blur.exe)")
        root.destroy()
    except Exception:
        log.exception("folder picker failed")
        return None

    if not selected:
        return None
    if is_game_root(selected):
        save_config(game_root=str(Path(selected)))
        return Path(selected)
    dialog_error("Invalid game folder", game_folder_error(selected))
    return None


def ask_source_root():
    """Ask for the extracted data folder holding the pristine dats."""
    try:
        root = tk.Tk()
        root.withdraw()
        selected = filedialog.askdirectory(
            title="Locate your extracted Blur data (the folder containing audio\\dat)")
        root.destroy()
    except Exception:
        log.exception("folder picker failed")
        return None

    if not selected:
        return None
    if is_source_root(selected):
        save_config(source_root=str(Path(selected)))
        return Path(selected)
    dialog_error("Invalid data folder", source_folder_error(selected))
    return None


def run_selftest():
    """Check the bundled parts work: the audio encoder and music packs."""
    try:
        import numpy as np
        import blurbaf
        # The same PS-ADPCM path the build uses: proves numpy/numba/blurbaf work.
        pcm = (np.sin(np.arange(48000) * 0.05) * 2000).astype("<i2").reshape(-1, 2)
        data = blurbaf.encode_psx(pcm)
        log.info("selftest ok: encoded %d bytes of PS-ADPCM", len(data))

        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            song = temp / "tone.wav"
            song.write_bytes(b"RIFF\0\0\0\0WAVE" + pcm.tobytes())
            pack = blurmusic.export_pack(
                blurmusic.PackSource("selftest",
                                     playlists=[blurmusic.Playlist("Test", [song])]),
                temp / ("selftest" + blurmusic.EXTENSION), app_version=APP_VERSION)
            result = blurmusic.import_pack(blurmusic.read_pack(pack), temp / "music",
                                           move_aside=lambda paths, folder: [])
            if (result.playlist_dirs[0] / song.name).read_bytes() != song.read_bytes():
                raise RuntimeError("the music pack round trip changed a song")
        log.info("selftest ok: music pack round trip")
        return 0
    except Exception:
        log.exception("selftest failed")
        return 1


def main():
    log.info("starting %s %s (frozen=%s)", APP_NAME, APP_VERSION, getattr(sys, "frozen", False))

    missing = []
    for module in ("numpy", "numba"):
        try:
            __import__(module)
        except Exception as exc:            # numba can fail on a broken install, not just ImportError
            log.warning("dependency %s unavailable: %s", module, exc)
            missing.append(module)

    if missing:
        dialog_error(
            "Missing dependencies",
            "These Python packages are required but could not be loaded:\n\n"
            + "\n".join(f"  • {m}" for m in missing)
            + "\n\nIf you run the executable this should never happen — please report it.\n"
              "If you run from source: pip install " + " ".join(missing))
        return 1

    repo = find_repo_root()
    if repo is None:
        repo = ask_repo_root()
    if repo is None:
        dialog_error(
            "Music tools not found",
            "Could not find the blur-re-main folder (make_music.py, blurbaf.py).\n\n"
            "Put BlurMusicModder next to blur-re-main, or set the BLUR_MODDER_REPO "
            "environment variable to its path.\n\n"
            f"Log file: {LOG_PATH}")
        return 1

    try:
        load_backend(repo)
    except Exception as exc:
        log.exception("backend import failed")
        dialog_error(
            "Could not load the music tools",
            f"Importing make_music from\n{repo}\nfailed:\n\n{type(exc).__name__}: {exc}\n\n"
            f"Log file: {LOG_PATH}")
        return 1

    game = find_game_root()
    if game is None:
        game = ask_game_root()
    if game is None:
        dialog_error(
            "Blur folder not found",
            "Could not find your Blur install (audio\\ingamemusic.baf).\n\n"
            "Put BlurMusicModder inside your Blur folder, or set the BLUR_GAME_DIR "
            "environment variable to it.\n\n"
            f"Log file: {LOG_PATH}")
        return 1

    save_config(game_root=str(game))

    source = find_source_root(game)
    if source is None:
        source = ask_source_root()
    if source is None:
        dialog_error(
            "Original Blur data not found",
            "Could not find an intact music_controller.dat (the one with music scripts).\n\n"
            "Your game folder's copy has been modified and no longer contains the scripts "
            "the tool needs.\n\n"
            "Point the tool at the folder you extracted the original game data into, or set "
            "BLUR_SOURCE_DIR.\n\n"
            f"Log file: {LOG_PATH}")
        return 1

    save_config(source_root=str(source))
    try:
        prepare_workspace(source, game)
    except Exception as exc:
        log.exception("workspace preparation failed")
        dialog_error(
            "Music data problem",
            f"{exc}\n\n"
            f"Source: {source}\nGame:   {game}\n\n"
            f"Log file: {LOG_PATH}")
        return 1

    # Playlists live inside the Blur folder; created on demand.
    try:
        Path(make_music.MUSIC_DIR).mkdir(parents=True, exist_ok=True)
    except OSError:
        log.warning("could not create %s", make_music.MUSIC_DIR)

    if "--selftest" in sys.argv:
        return run_selftest()

    try:
        app = BlurMusicModderApp()
        app.run()
    except Exception as exc:
        log.exception("unhandled GUI error")
        dialog_error("Blur Music Modder crashed",
                     f"{type(exc).__name__}: {exc}\n\nLog file: {LOG_PATH}")
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException as exc:
        log.exception("fatal error")
        dialog_error("Blur Music Modder crashed",
                     f"{type(exc).__name__}: {exc}\n\nLog file: {LOG_PATH}")
        sys.exit(1)