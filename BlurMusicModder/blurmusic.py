"""The .blurmusic music-pack format: one zip holding the songs and a manifest.

A pack is made to be passed around, so reading one treats every name, size and
file in it as untrusted: output paths are built here from cleaned-up names, only
audio files come out, and nothing is applied until every file has passed.

Standard library only; no GUI and no game files needed.
"""

import datetime
import filecmp
import json
import os
import shutil
import struct
import unicodedata
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path

EXTENSION = ".blurmusic"
FORMAT_ID = "blurmusic"
FORMAT_VERSION = 1

AUDIO_EXT = (".mp3", ".wav", ".flac", ".ogg", ".m4a")
START_SLOTS = ("opening", "press_start", "press_start_fill", "loading")
MENU_MODES = ("keep", "add", "replace", "remove")
MENU_MAX_TRACKS = 28

# Folders inside Blur_musiques that are not playlists.
MENU_DIR = "_menu_music"
START_DIR = "_start_music"
REMOVED_DIR = ".removed"
STAGING_DIR = ".importing"
RESERVED_DIRS = (MENU_DIR, START_DIR, REMOVED_DIR, "_removed", STAGING_DIR)

MANIFEST = "manifest.json"
MAX_MANIFEST_BYTES = 2 * 1024 * 1024
MAX_PLAYLISTS = 500
MAX_TRACKS = 5000
MAX_FILE_NAME = 120
MAX_FOLDER_NAME = 80
CHUNK = 1024 * 1024
SPARE_BYTES = 64 * 1024 * 1024       # left free on the drive after a copy

DAMAGED = "That .blurmusic file is damaged or incomplete."
NOT_A_PACK = "That file is not a Blur music pack."

# Everything zipfile can throw at a broken or hostile file.
_BROKEN_ZIP = (zipfile.BadZipFile, zlib.error, struct.error, KeyError, ValueError,
               OverflowError, RuntimeError, EOFError)

_DEVICE_NAMES = {"con", "prn", "aux", "nul",
                 *(f"com{n}" for n in range(1, 10)),
                 *(f"lpt{n}" for n in range(1, 10))}


class PackError(Exception):
    """Something the user needs to read."""


class PackCancelled(Exception):
    """The user pressed Stop."""


# ─── What goes into a pack, and what comes out ──────────────────

@dataclass
class Playlist:
    name: str
    files: list
    game_tracks: bool = False   # an empty "original" folder: the game's own songs
    loose: bool = False         # songs sitting directly in Blur_musiques


@dataclass
class PackSource:
    """Everything to export."""
    name: str
    author: str = ""
    effects: bool = True
    high_quality: bool = False
    playlists: list = field(default_factory=list)
    menu: tuple = None          # (mode, [files]), or None to leave it out
    start: dict = None          # {slot: file or None}, or None to leave it out


@dataclass
class PackTrack:
    name: str                   # safe to use as a file name
    entry: str                  # member of the zip
    size: int


@dataclass
class PackPlaylist:
    name: str
    tracks: list
    game_tracks: bool = False
    loose: bool = False


@dataclass
class PackInfo:
    """A checked pack, described without unpacking any song."""
    path: Path
    name: str
    author: str
    created: str
    app_version: str
    effects: bool
    high_quality: bool
    playlists: list
    menu: tuple = None          # (mode, [PackTrack])
    start: dict = None          # {slot: PackTrack or None}

    def tracks(self, playlists=True, menu=True, start=True):
        found = []
        if playlists:
            found += [t for p in self.playlists for t in p.tracks]
        if menu and self.menu:
            found += self.menu[1]
        if start and self.start:
            found += [t for t in self.start.values() if t]
        return found


@dataclass
class ImportResult:
    playlist_dirs: list = field(default_factory=list)
    menu_mode: str = None       # None when the menu part was not imported
    menu_tracks: int = 0
    start_replaced: int = 0
    start_cleared: int = 0
    moved: list = field(default_factory=list)   # now in .removed


# ─── Small helpers ──────────────────────────────────────────────

def safe_name(name, max_len):
    """A file or folder name that is safe on Windows, or "" if nothing is left.

    Only the last path part is kept, so a name can never climb out of a folder.
    """
    if not isinstance(name, str):
        return ""
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in name
                   if c not in '<>:"|?*' and unicodedata.category(c) not in ("Cc", "Cs"))
    name = name.strip().rstrip(". ")
    if not name:
        return ""
    if name.split(".")[0].strip().lower() in _DEVICE_NAMES:
        name = "_" + name
    if len(name) > max_len:
        stem, ext = os.path.splitext(name)
        if len(ext) > 10:
            stem, ext = name, ""
        name = stem[:max_len - len(ext)].rstrip(". ") + ext
    return name


def looks_like_audio(head):
    """Whether these first bytes start an MP3, AAC, WAV, FLAC, Ogg or MP4 file."""
    if head[4:8] == b"ftyp":
        return True
    if head[:4] in (b"RIFF", b"RF64", b"BW64"):
        return head[8:12] == b"WAVE"
    data = head.lstrip(b"\x00")     # some MP3s are zero-padded at the front
    if data.startswith((b"ID3", b"OggS", b"fLaC")):
        return True
    return len(data) > 1 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0


def format_size(size):
    if size >= 1024 ** 3:
        return f"{size / 1024 ** 3:.1f} GB"
    if size >= 1024 ** 2:
        return f"{size / 1024 ** 2:.0f} MB"
    return f"{size / 1024:.0f} KB"


def _clean_text(value, limit=100):
    if not isinstance(value, str):
        return ""
    return "".join(c for c in value
                   if unicodedata.category(c) not in ("Cc", "Cs")).strip()[:limit]


def _unique(name, taken):
    """name, or "name (2)"..., not yet in taken (Windows ignores case)."""
    stem, ext = os.path.splitext(name)
    candidate, number = name, 2
    while candidate.lower() in taken:
        candidate = f"{stem} ({number}){ext}"
        number += 1
    taken.add(candidate.lower())
    return candidate


def _audio_in(folder):
    if not folder.is_dir():
        return []
    return sorted((f for f in folder.iterdir()
                   if f.is_file() and f.suffix.lower() in AUDIO_EXT),
                  key=lambda p: p.name.lower())


def _check(cancel):
    if cancel is not None and cancel.is_set():
        raise PackCancelled()


def _need_space(folder, size):
    folder = Path(folder)
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    free = shutil.disk_usage(folder).free
    if free < size + SPARE_BYTES:
        raise PackError(
            f"Not enough free space: this needs {format_size(size)} and the drive "
            f"has {format_size(free)} free.")


# ─── Export ─────────────────────────────────────────────────────

def _plan_export(source):
    """The manifest, plus the (manifest record, file) pairs to copy into the zip."""
    files = []

    def add(folder, paths):
        records, taken = [], set()
        for path in map(Path, paths):
            if not path.is_file():
                raise PackError(f"This song is missing:\n{path}")
            name = safe_name(path.name, MAX_FILE_NAME)
            if os.path.splitext(name)[1].lower() not in AUDIO_EXT:
                raise PackError(f"Not a supported audio file:\n{path.name}")
            name = _unique(name, taken)
            record = {"name": name, "entry": f"{folder}/{name}"}
            records.append(record)
            files.append((record, path))
        return records

    playlists = []
    for playlist in source.playlists:
        if playlist.files or playlist.game_tracks:
            songs = [] if playlist.game_tracks else playlist.files
            playlists.append({
                "name": _clean_text(playlist.name),
                "game_tracks": playlist.game_tracks,
                "loose": playlist.loose,
                "tracks": add(f"playlists/{len(playlists):02d}", songs)})

    menu = None
    if source.menu:
        mode, paths = source.menu
        if mode not in MENU_MODES:
            raise ValueError(f"Unknown menu music mode: {mode}")
        if mode not in ("add", "replace"):
            paths = []
        elif not paths:
            raise PackError("There are no custom menu songs to share.")
        elif len(paths) > MENU_MAX_TRACKS:
            raise PackError(f"At most {MENU_MAX_TRACKS} menu songs can be shared.")
        menu = {"mode": mode, "tracks": add("menu", paths)}

    start = None
    if source.start and any(source.start.values()):
        unknown = set(source.start) - set(START_SLOTS)
        if unknown:
            raise ValueError("Unknown start-screen slot(s): " + ", ".join(sorted(unknown)))
        start = dict.fromkeys(START_SLOTS)
        for slot in START_SLOTS:
            if source.start.get(slot):
                record = add("start", [source.start[slot]])[0]
                record["name"] = slot + Path(source.start[slot]).suffix.lower()
                record["entry"] = f"start/{record['name']}"
                start[slot] = record

    if not playlists and menu is None and start is None:
        raise PackError("Tick at least one thing to export.")

    manifest = {
        "format": FORMAT_ID,
        "format_version": FORMAT_VERSION,
        "app_version": "",
        "created": datetime.date.today().isoformat(),
        "name": _clean_text(source.name),
        "author": _clean_text(source.author),
        "options": {"effects": bool(source.effects),
                    "high_quality": bool(source.high_quality)},
        "playlists": playlists,
        "menu": menu,
        "start_screen": start,
    }
    return manifest, files


def export_pack(source, destination, *, app_version="", progress=None, cancel=None):
    """Write source to destination. An existing file is only replaced on success.

    progress(done_bytes, total_bytes, song_name) is called as the songs are
    copied; cancel is anything with is_set().
    """
    destination = Path(destination)
    manifest, files = _plan_export(source)
    manifest["app_version"] = app_version
    total = sum(path.stat().st_size for _record, path in files)
    _need_space(destination.parent, total)

    part = destination.with_name(destination.name + ".part")
    done = 0
    try:
        with zipfile.ZipFile(part, "w") as zf:
            for record, path in files:
                info = zipfile.ZipInfo(record["entry"])     # no file dates
                # WAV is the only format here that still compresses.
                info.compress_type = (zipfile.ZIP_DEFLATED
                                      if path.suffix.lower() == ".wav"
                                      else zipfile.ZIP_STORED)
                info.file_size = path.stat().st_size        # lets zip64 kick in
                record["size"] = 0
                with open(path, "rb") as src, zf.open(info, "w") as out:
                    while True:
                        _check(cancel)
                        chunk = src.read(CHUNK)
                        if not chunk:
                            break
                        out.write(chunk)
                        record["size"] += len(chunk)
                        done += len(chunk)
                        if progress:
                            progress(done, total, path.name)
            zf.writestr(MANIFEST, json.dumps(manifest, indent=1, ensure_ascii=False))
        os.replace(part, destination)
    except OSError as exc:
        raise PackError(f"Could not write the pack:\n{exc}") from exc
    finally:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
    return destination


# ─── Reading ────────────────────────────────────────────────────

def _expect(value, kind):
    if not isinstance(value, kind):
        raise PackError(DAMAGED)
    return value


def read_pack(path):
    """Check a pack and describe what is inside, without unpacking any song."""
    path = Path(path)
    try:
        with zipfile.ZipFile(path) as zf:
            members = {info.filename: info for info in zf.infolist()}
            if MANIFEST not in members:
                raise PackError(NOT_A_PACK)
            if members[MANIFEST].file_size > MAX_MANIFEST_BYTES:
                raise PackError(DAMAGED)
            data = json.loads(zf.read(MANIFEST).decode("utf-8"))
    except OSError as exc:
        raise PackError(f"Could not open the pack:\n{exc}") from exc
    except _BROKEN_ZIP as exc:
        raise PackError(DAMAGED) from exc

    if not isinstance(data, dict) or data.get("format") != FORMAT_ID:
        raise PackError(NOT_A_PACK)
    version = data.get("format_version")
    if type(version) is not int or version < 1:
        raise PackError(DAMAGED)
    if version > FORMAT_VERSION:
        raise PackError("This pack was made by a newer version of Blur Music Modder.\n"
                        "Update the app to import it.")

    count = 0

    def track(record, taken):
        nonlocal count
        _expect(record, dict)
        given = _expect(record.get("name"), str)
        name = safe_name(given, MAX_FILE_NAME)
        if os.path.splitext(name)[1].lower() not in AUDIO_EXT:
            raise PackError("The pack contains a file that is not a supported audio "
                            f"file:\n{given[:MAX_FILE_NAME]}")
        entry = _expect(record.get("entry"), str)
        member = members.get(entry)
        count += 1
        if (count > MAX_TRACKS or member is None
                or member.file_size != record.get("size")
                or member.flag_bits & 0x1       # encrypted
                or member.compress_type not in (zipfile.ZIP_STORED,
                                                zipfile.ZIP_DEFLATED)):
            raise PackError(DAMAGED)
        return PackTrack(_unique(name, taken), entry, member.file_size)

    records = _expect(data.get("playlists", []), list)
    if len(records) > MAX_PLAYLISTS:
        raise PackError(DAMAGED)
    playlists = []
    for record in records:
        _expect(record, dict)
        game = record.get("game_tracks") is True
        taken = set()
        songs = [] if game else [track(r, taken)
                                 for r in _expect(record.get("tracks", []), list)]
        if songs or game:
            playlists.append(PackPlaylist(
                _clean_text(_expect(record.get("name"), str)), songs, game,
                record.get("loose") is True))

    menu = None
    if data.get("menu") is not None:
        record = _expect(data["menu"], dict)
        mode = record.get("mode")
        if mode not in MENU_MODES:
            raise PackError(DAMAGED)
        songs = []
        if mode in ("add", "replace"):
            taken = set()
            songs = [track(r, taken) for r in _expect(record.get("tracks"), list)]
            if not 1 <= len(songs) <= MENU_MAX_TRACKS:
                raise PackError(DAMAGED)
        menu = (mode, songs)

    start = None
    if data.get("start_screen") is not None:
        record = _expect(data["start_screen"], dict)
        start = dict.fromkeys(START_SLOTS)
        for slot in START_SLOTS:
            if record.get(slot) is not None:
                song = track(record[slot], set())
                ext = os.path.splitext(song.name)[1].lower()
                start[slot] = PackTrack(slot + ext, song.entry, song.size)

    if not playlists and menu is None and not (start and any(start.values())):
        raise PackError("That pack is empty.")

    options = _expect(data.get("options", {}), dict)
    return PackInfo(
        path=path,
        name=_clean_text(data.get("name")) or path.stem,
        author=_clean_text(data.get("author")),
        created=_clean_text(data.get("created"), 20),
        app_version=_clean_text(data.get("app_version"), 20),
        effects=options.get("effects", True) is not False,
        high_quality=options.get("high_quality", False) is True,
        playlists=playlists, menu=menu, start=start)


# ─── Import ─────────────────────────────────────────────────────

def _unpack(info, tracks, staging, progress, cancel):
    """Copy the songs into staging, checking each. Returns {id(track): file}."""
    staged, done = {}, 0
    total = sum(t.size for t in tracks)
    try:
        with zipfile.ZipFile(info.path) as zf:
            for number, track in enumerate(tracks):
                folder = staging / f"{number:05d}"
                folder.mkdir(parents=True)
                target = folder / track.name
                checked = False
                with zf.open(track.entry) as src, open(target, "wb") as out:
                    while True:
                        _check(cancel)
                        chunk = src.read(CHUNK)
                        if not chunk:
                            break
                        if not checked:
                            checked = looks_like_audio(chunk)
                            if not checked:
                                break
                        out.write(chunk)
                        done += len(chunk)
                        if progress:
                            progress(done, total, track.name)
                if not checked:
                    raise PackError(f"{track.name} in this pack is not a real audio "
                                    "file, so nothing was imported.")
                staged[id(track)] = target
    except _BROKEN_ZIP as exc:
        raise PackError(f"{DAMAGED}\nNothing was imported.") from exc
    except OSError as exc:
        raise PackError(f"Could not unpack the songs:\n{exc}") from exc
    return staged


def _same_songs(folder, incoming):
    """Whether folder holds exactly these songs: same names, same bytes."""
    present = {p.name.lower(): p for p in _audio_in(folder)}
    return (present.keys() == incoming.keys()
            and all(filecmp.cmp(present[k], incoming[k], shallow=False) for k in present))


def _add_playlist(info, playlist, staged, music_dir):
    """The folder now holding this playlist: a new one, or an identical one."""
    if playlist.game_tracks:
        base = safe_name(playlist.name, MAX_FOLDER_NAME)
        if "original" not in base.lower():
            base = "original"
    else:
        wanted = info.name if playlist.loose else playlist.name
        base = safe_name(wanted, MAX_FOLDER_NAME) or "Imported playlist"
    if base.lower() in RESERVED_DIRS:
        base = f"Imported {base}"

    incoming = {t.name.lower(): staged[id(t)] for t in playlist.tracks}
    name, number = base, 2
    while True:
        folder = music_dir / name
        if not folder.exists():
            folder.mkdir(parents=True)
            for track in playlist.tracks:
                os.replace(staged[id(track)], folder / track.name)
            return folder
        if folder.is_dir() and _same_songs(folder, incoming):
            return folder
        name, number = f"{base} ({number})", number + 1


def _apply(info, staged, music_dir, move_aside, playlists, menu, start):
    result = ImportResult()

    def put_away(paths, folder):
        if paths:
            result.moved.extend(move_aside(paths, folder))

    # The parts that replace something go first: if a file is locked (playing
    # somewhere), the import stops before adding anything else.
    if menu and info.menu is not None:
        mode, songs = info.menu
        result.menu_mode, result.menu_tracks = mode, len(songs)
        if songs:
            folder = music_dir / MENU_DIR
            folder.mkdir(parents=True, exist_ok=True)
            incoming = {t.name.lower(): staged[id(t)] for t in songs}
            keep = {p.name.lower() for p in _audio_in(folder)
                    if p.name.lower() in incoming
                    and filecmp.cmp(p, incoming[p.name.lower()], shallow=False)}
            put_away([p for p in _audio_in(folder) if p.name.lower() not in keep], folder)
            for track in songs:
                if track.name.lower() not in keep:
                    os.replace(staged[id(track)], folder / track.name)

    if start and info.start is not None:
        folder = music_dir / START_DIR
        for slot, track in info.start.items():
            current = [p for p in _audio_in(folder) if p.stem.lower() == slot]
            if track is None:           # the pack uses the original clip
                if current:
                    put_away(current, folder)
                    result.start_cleared += 1
                continue
            result.start_replaced += 1
            if (len(current) == 1 and current[0].name.lower() == track.name.lower()
                    and filecmp.cmp(current[0], staged[id(track)], shallow=False)):
                continue
            put_away(current, folder)
            folder.mkdir(parents=True, exist_ok=True)
            os.replace(staged[id(track)], folder / track.name)

    if playlists:
        for playlist in info.playlists:
            result.playlist_dirs.append(_add_playlist(info, playlist, staged, music_dir))
    return result


def import_pack(info, music_dir, *, move_aside, playlists=True, menu=True, start=True,
                progress=None, cancel=None):
    """Unpack a checked pack into music_dir (Blur_musiques).

    Nothing changes unless every song is good. Playlists arrive as their own
    folders; a folder of yours with the same name but other songs is left
    alone. Menu songs and start-screen clips replace the current ones, which
    move_aside(paths, folder) puts away (never deletes). Once applying starts,
    cancel is ignored.
    """
    music_dir = Path(music_dir)
    if not ((playlists and info.playlists) or (menu and info.menu is not None)
            or (start and info.start is not None)):
        raise PackError("Nothing is ticked to import.")
    wanted = info.tracks(playlists, menu, start)
    _need_space(music_dir, sum(t.size for t in wanted))

    staging = music_dir / STAGING_DIR
    shutil.rmtree(staging, ignore_errors=True)      # left by an interrupted import
    try:
        staged = _unpack(info, wanted, staging, progress, cancel)
        try:
            music_dir.mkdir(parents=True, exist_ok=True)
            return _apply(info, staged, music_dir, move_aside, playlists, menu, start)
        except OSError as exc:
            raise PackError(
                f"The import stopped part-way:\n{exc}\n\nAnything it had already "
                f"replaced is in Blur_musiques\\{REMOVED_DIR}.") from exc
    finally:
        shutil.rmtree(staging, ignore_errors=True)
