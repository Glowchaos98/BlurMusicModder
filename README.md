# Blur Music Modder

A Windows desktop app that replaces Blur's race and menu music with your own tracks and installs it straight into the game.

![Blur](https://img.shields.io/badge/Blur-2010-blue)
![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-blue)
![License](https://img.shields.io/badge/License-MIT-green)

> **Download:** get `BlurMusicModder-1.5.0-win64.zip` from the [latest release](../../releases/latest). Extract the whole archive and run `BlurMusicModder.exe`. See [release/README.md](release/README.md) for the SHA-256 checksum and run notes. The source code and build scripts are in this repository for anyone who wants to test changes or modify the tool.

This repository does **not** contain Blur game files or copyrighted music. You need your own legal copy of Blur and an extracted source folder.

## Features

- **Simple GUI** - pick playlist folders, click once, done.
- **Folder pickers** - change the game folder, pristine data folder, and optional packed copy from the window; no config editing.
- **Playlist folders** - every subfolder is a playlist; select several to combine them.
- **Music packs** - export your music setup, songs included, to one `.blurmusic` file, and load packs other people made.
- **Manage Songs** - add, replace, or remove individual songs in a playlist. Removed songs are moved to `.removed`, not deleted.
- **Menu music control** - keep the original menu loop, add custom looping tracks, replace the rotation with one or more custom tracks, or remove menu music entirely.
- **Start-screen and loading music control** - replace the four clips independently: opening theme, Press Start loop, transition fill, and loading-screen loop.
- **Automatic backup** - the modified game files (including both menu banks) are copied before the first install.
- **Packed-copy auto-patch** - select a Blur REBORN / `.pak` copy and its music paks are patched after every build.
- **Restore buttons** - put the original loose files or packed paks back at any time.
- **Vanilla selector shuffle** - Blur's own menu and race selectors randomly pick from the custom tracks; no custom shuffle order is baked into the build.
- **Game effects toggle** - keep Blur's ducking/muffle/nitro filters (recommended) or strip them.
- **Quality option** - normal PS-ADPCM (game format) or uncompressed PCM16.
- **Standalone executable** - no Python install needed to run the app.

## Requirements

| Requirement | Details |
|---|---|
| Windows 10/11 (64-bit) | |
| Blur (2010) installed | The app writes into an unpacked game folder. |
| Extracted original game data | A folder containing `audio\dat\music_controller.dat` with the original (unmodified) music scripts, and ideally `audio\menumusic.baf` plus `audio\menumusic_ns.baf`. See below. |
| **ffmpeg** | Must be on `PATH` (or at a standard location). Used to decode and normalise every track. |
| Python 3.10+ | Only needed to run from source or rebuild the exe. |
| Optional: packed Blur copy | A Blur REBORN / `.pak` install to patch automatically after each build. |

### Why three folders?

The app reads from a **source** folder, writes to the **game** folder, and can also update an optional **packed copy**:

- **Source** - a clean extraction of the original Blur data. It must contain `audio\dat\music_controller.dat` with the original music scripts; include `audio\menumusic.baf` and `audio\menumusic_ns.baf` too if you want menu/start-screen restores to come from the source. The app never modifies it.
- **Game** - your unpacked Blur installation (the folder with `Blur.exe` and `audio\ingamemusic.baf`). Builds are installed here as loose files.
- **Packed copy** - optional. A Blur REBORN / `.pak` install containing `cache\root_streaming.pak`, `rebrn\root.pak`, and `cache\root.pak`. After each build, the app patches those paks from the built files.

Keeping source and game separate means every build starts from pristine data, so repeated builds can't corrupt the scripts. A typical layout looks like:

```
Source       : C:\Blur\extracted-data
Game         : C:\Games\Blur
Packed copy  : C:\Games\Blur REBORN
```

The app remembers your chosen folders in `%LOCALAPPDATA%\BlurMusicModder\config.json`. Use the **Change...** buttons next to **Game folder**, **Source data**, and **Packed copy** at the top of the window to switch folders. A game folder must be an unpacked install containing `Blur.exe` and `audio\ingamemusic.baf` (or `root_streaming\ingamemusic.baf`). The **Packed copy** row is the one that accepts a `.pak` install; it is rejected in the Game folder row with an explanation.

### Packed game (Blur REBORN / .pak installs)

The app can patch a packed copy automatically. Select the packed folder in the **Packed copy** row, then use **Build & Install** as normal. After the unpacked install succeeds, the app:

- replaces `\ingamemusic.baf` and `\menumusic.baf` in `cache\root_streaming.pak`;
- replaces the controller and `\audio\menumusic_ns.baf` in `rebrn\root.pak` (REBORN);
- replaces the controller and `\audio\menumusic_ns.baf` in `cache\root.pak` (normal Blur);
- verifies every replacement by reading it back from the pak.

The first patch creates backups in `<packed>\blur_music_backup`:

```
root_streaming.pak.before_music
rebrn_root.pak.before_music
cache_root.pak.before_music
```

Use **Restore Packed Paks** to put them back. The app leaves `finalsubmix.dat` untouched in packed mode, which matches the tested setup. If Map Builder rebuilds `rebrn\root.pak`, re-run **Build & Install** to patch the new controller again.

## Quick Start

1. Install **ffmpeg** and make sure `ffmpeg -version` works in a terminal.
2. Run `BlurMusicModder.exe`.
3. On first launch, point the app at your unpacked game folder and your extracted-data folder if it cannot find them automatically. You can change either folder later with the **Change...** buttons at the top of the window.
4. Optional: if you also use a packed Blur copy (Blur REBORN), click **Change...** next to **Packed copy** and select that folder. It will be patched automatically after each build.
5. Open the music directory (`<game>\Blur_musiques`), create a folder per playlist, and drop your audio files in it. Use **Manage Songs** to add, replace, or remove songs later.
6. Optional: put custom menu tracks in `_menu_music` and choose a menu-music mode.
7. Optional: click **Start screen > Customize...** to replace any of the four start-screen/loading clips.
8. Select the playlists in the app and click **Build & Install**. To use a shared setup instead, click **Import Pack** first.
9. Close Blur if it is running, then start the game.

## Playlists

Playlists live in `<game>\Blur_musiques`. The **Open Music Dir** button opens it.

```
Blur_musiques\
├── My Rock Playlist\
│   ├── track1.mp3
│   ├── track2.flac
│   └── track3.ogg
├── Electronic\
│   └── song.m4a
└── original\              <- empty folder = keep the 23 original tracks
```

- Supported formats: `.mp3`, `.wav`, `.flac`, `.ogg`, `.m4a`.
- One folder = one playlist; selecting several merges them.
- Audio files placed **directly** in `Blur_musiques` (not in a subfolder) appear as a single "Loose tracks" playlist.
- Name a folder `original` (empty) to mix the game's own 23 tracks into the selection.
- There is a limit of 32 tracks per group; selecting more splits them across groups automatically.

### Manage Songs

Select a playlist, then click **Manage Songs** to edit its files without leaving the app:

- **Add Files...** copies one or more audio files into the selected playlist.
- **Replace Selected...** swaps one song for another. The old file is moved to `.removed`.
- **Remove Selected** moves the selected songs to `.removed`.

Removed songs are kept under:

```
<game>\Blur_musiques\.removed\<playlist name>\
```

The special empty `original` playlist represents the game's own tracks and is not edited by the song manager.

## Menu music

Custom menu music lives in the reserved folder:

```
<game>\Blur_musiques\_menu_music\
```

Use the **Menu music** row in **Options**:

| Mode | What it does |
|---|---|
| **Keep original** | Leaves the original menu loop alone. This is the default. |
| **Add custom tracks** | Appends your files as extra entries in Blur's `MenuMusicSelector`, keeping the original menu music in rotation. |
| **Replace menu music** | Replaces the four original menu-loop entries with your custom files and appends any extras, so the menu rotates only custom tracks. |
| **Remove menu music** | Silences the menu loops. Race-finish cues are left alone. |

**Choose Files...** copies tracks into `_menu_music`; **Open Folder** opens it. Up to 28 custom menu tracks can be used. Both custom modes feed the vanilla `MenuMusicSelector`, so `MenuStartScript` draws one entry at random each time the menu starts. The menu bank is rebuilt on every build, so switching back to **Keep original** restores the pristine menu music. If your source extraction has no `menumusic.baf`, the app uses the game's bank for the first build and keeps the pre-install backup as the pristine copy for later builds.

The menu-music modes only affect the main menu rotation. The start-screen and loading clips are controlled separately below.

## Start-screen and loading music

The start screen and race loading screens use four separate slots. Replace any of them from **Options > Start screen > Customize...**:

| Slot | Original clip | Length | Behaviour |
|---|---|---|---|
| Opening theme | `menu_opening` | 96 s | loops when the transition fill ends |
| Press Start loop | `menu_press_start` | 32 s | starts/stops on the vanilla Press Start events |
| Transition fill | `menu_press_start_fill` | file length | one-shot transition; the opening waits for its full duration |
| Loading screen music | `menu_loading` | original loop | loops while a race or level is loading |

Each slot is optional and independent:

- **Choose...** copies the selected file into `<game>\Blur_musiques\_start_music` as `opening.*`, `press_start.*`, `press_start_fill.*`, or `loading.*`.
- **Clear** moves that file to `.removed` and restores the original clip for that slot.
- **Open Folder** opens `_start_music`. You can also drop files there manually, using those exact names.
- Start-screen loop timing is kept vanilla: the original `PressStartPlayScript`, `SyncPointScript`, `StartDelay` (0.8 s), and `menu_press_start`/`menu_press_start_fill` handshake are not rewritten. `menu_timing` stays at its vanilla 2 seconds unless a custom transition fill needs a longer or shorter fill-to-opening interval.
- Replacing a clip changes its audio content only. A custom **Press Start loop** still starts and stops on the vanilla sync points.
- When a custom **Transition fill** is present, the app resizes the silent `menu_timing` sync track to that clip's length. The opening theme therefore starts exactly when the transition audio ends, whether it is shorter or longer than the original 2-second fill. With no custom fill, the vanilla 2-second timing is kept.
- Start-screen loop onset remains vanilla in both cases; only the fill-to-opening interval follows the transition clip length.
- The **Loading screen music** slot replaces the `menu_loading` wave used by `MenuLoadingLoop`. Menu replace/remove modes do not touch it.
- In **High Quality** mode the opening and Press Start slots use PCM16. The transition fill and loading clip always stay PS-ADPCM because PCM16 is silent for their sound-object types.

Both menu banks are rebuilt on every build, so clearing a slot restores the original start-screen or loading audio. The loading clip travels in `menumusic_ns.baf`, which is also patched into both controller paks for a packed copy.

## Music packs (.blurmusic)

A `.blurmusic` file holds a whole music setup, songs included, so you can pass it
around and anyone with this app can load it. **Export Pack** and **Import Pack**
are at the top right of the window.

A pack can hold:

- the playlists you tick;
- your custom menu songs and the menu-music mode;
- your start-screen and loading clips;
- the **Game Effects** and **High Quality** settings.

It holds no game files, no folder paths, and no personal details apart from the
pack name and the author name you type. The songs keep their file names and tags.

### Export a pack

1. Set the app up the way you want to share it.
2. Click **Export Pack**.
3. Name the pack, add your name if you like, and tick what to include. The
   playlists you have ticked (otherwise those from your last build) are already
   selected, and the window shows the total size.
4. Click **Export...** and choose where to save.

A pack contains the songs themselves, so only share music you have the right to
share. A large collection makes a large file: the window warns you above 2 GB,
which is more than a GitHub release accepts for one file.

### Import a pack

1. Click **Import Pack** and choose the `.blurmusic` file.
2. Untick anything you do not want.
3. Click **Import**, then **Build & Install**.

What an import changes:

- **Playlists** arrive as their own folders in `Blur_musiques` and are ticked for
  you. Your own playlists are left alone: if you have a different folder with the
  same name, the new one gets a number, such as `Rock (2)`. Songs the author kept
  directly in `Blur_musiques` arrive in a folder named after the pack.
- **Menu music** takes the pack's mode. With **Add** or **Replace**, the pack's
  menu songs take the place of yours.
- **Start screen** ends up as the author had it, so a slot they left original goes
  back to the original clip. A pack without custom clips does not touch yours.
- Menu songs and clips that make way are moved to `Blur_musiques\.removed`, not
  deleted.

A pack from someone else is treated as untrusted. Only audio files come out of
it, only into `Blur_musiques`, and nothing changes unless every file in it passes
the check.

## Options

- **Game Effects** - keeps Blur's in-race filters (power-up ducking, wreck muffle, nitro low-pass). Leave it on for the normal game feel.
- **High Quality** - uncompressed PCM16 instead of PS-ADPCM. About 4x larger, no codec loss. Use it if you hear artefacts.
- **Shuffle** - always on through Blur's native selectors. Race music is redrawn when a race starts and when a track ends; menu music is redrawn when the menu starts.
- **Menu music** - choose Keep original, Add custom tracks, Replace menu music, or Remove menu music.
- **Start screen** - click **Customize...** to replace any of the four start-screen/loading clips independently.

## What Build & Install does

1. Decodes each track with ffmpeg to 48 kHz stereo and normalises it to -9 LUFS.
2. Encodes it to PS-ADPCM (Blur's codec 7). Encoded files are cached, so rebuilding is fast.
3. Appends the new tracks to `audio\ingamemusic.baf`.
4. Rebuilds `audio\dat\music_controller.dat` and feeds race tracks into Blur's vanilla `InGameMusicSelectorIndex` draw. The menu build below adds custom tracks to `MenuMusicSelector`.
5. Rebuilds `audio\dat\finalsubmix.dat` (wreck/perk/nitro filters).
6. Applies the menu-music mode and writes `audio\menumusic.baf`.
7. Applies the four start-screen/loading slots and writes `audio\menumusic.baf` plus `audio\menumusic_ns.baf`.
8. Copies the built files into the game folder, after backing up the originals.
9. If a **Packed copy** is selected, patches and verifies its three music paks.

**Rebuild Last** repeats the last build and install without reselecting folders. The game still chooses the next track at runtime through its vanilla selectors, so there is no build-time shuffle order to regenerate.

## Backup and restore

Before the first install, the originals are copied to:

```
<game>\.blur_music_backup\original\audio\ingamemusic.baf
<game>\.blur_music_backup\original\audio\dat\music_controller.dat
<game>\.blur_music_backup\original\audio\dat\finalsubmix.dat
<game>\.blur_music_backup\original\menumusic.baf
<game>\.blur_music_backup\original\menumusic_ns.baf
```

Click **Restore Original Music** to copy them back. The backup is only created if it does not already exist, so it always holds the pre-mod state.

For a packed copy, the first patch creates:

```
<packed>\blur_music_backup\root_streaming.pak.before_music
<packed>\blur_music_backup\rebrn_root.pak.before_music
<packed>\blur_music_backup\cache_root.pak.before_music
```

Click **Restore Packed Paks** to put those back. A pre-patch snapshot is also kept in `blur_music_backup\gui_before_patch` so a failed multi-pak patch can roll all three paks back automatically.

Builds use a working folder at `<game>\.blur_music_shim` (temporary links, encoded cache, build output). It is recreated automatically and can be deleted safely when the app is closed.

## Standalone behaviour

The exe bundles the backend music modules (`make_music.py`, `blurbaf.py`, `music_menu.py`, `blurpak.py`) inside `_internal\blur-re-main`, so it works on its own.

If a `blur-re-main` folder is present next to the exe or one level above it, that copy is used instead - handy for testing changes to the backend without rebuilding.

## Troubleshooting

| Problem | Fix |
|---|---|
| App does not start | Check `%LOCALAPPDATA%\BlurMusicModder\blur_music_modder.log`. |
| "ffmpeg not found" / conversion fails | Install ffmpeg and add its `bin` folder to `PATH`, then restart the app. |
| Wrong game or source folder | Click **Change...** next to **Game folder** or **Source data** at the top of the app. No config editing is needed. |
| Packed copy not detected | The **Packed copy** row needs `Blur.exe`, `cache\root_streaming.pak`, `rebrn\root.pak`, and `cache\root.pak`. Use the **Game folder** row for an unpacked install. |
| Packed patch failed | The app rolls the paks back. Check that Blur is closed and the packed folder is writable, then click **Build & Install** again. |
| Map Builder overwrote the REBORN controller | Run **Build & Install** again; the app re-patches `rebrn\root.pak` from the built controller. |
| "Blur is running" | Close the game before installing or restoring. Both `Blur.exe` and `Blur REBORN.exe` are checked. |
| Build says the source has no music scripts | Point the source at an untouched extraction. A `music_controller.dat` that was already rebuilt by another tool can be unusable. |
| No playlists listed | Add folders with audio files inside `<game>\Blur_musiques` and press **Refresh**. |
| Song was removed by mistake | Open `<game>\Blur_musiques\.removed\<playlist>` and move it back. |
| Menu music mode says no custom tracks | Use **Choose Files...** or put audio files in `<game>\Blur_musiques\_menu_music`. |
| Menu music did not change in the packed copy | Run **Build & Install** again; the packed patch includes `\menumusic.baf` in `cache\root_streaming.pak`. |
| Start-screen or loading clip did not change | Open **Start screen > Customize...** and check that the slot shows the file name. Files must be named `opening.*`, `press_start.*`, `press_start_fill.*`, or `loading.*` in `_start_music`. |
| Start-screen changes missing in the packed copy | Run **Build & Install** again; the patch now updates `\audio\menumusic_ns.baf` in both controller paks as well as `\menumusic.baf` in `root_streaming.pak`. |
| Music sounds wrong or too quiet | Rebuild with **High Quality** enabled, and check that each source file plays correctly. |
| Imported a pack but the game sounds the same | Importing only fills in your music folders and settings. Click **Build & Install**. |
| "That .blurmusic file is damaged or incomplete" | Download or copy the file again. |
| "This pack was made by a newer version" | Update Blur Music Modder, then import it again. |
| Want the original music back | Click **Restore Original Music** for loose files or **Restore Packed Paks** for a packed copy. |

Environment variables can override detection:

- `BLUR_GAME_DIR` - game folder
- `BLUR_SOURCE_DIR` - pristine data folder
- `BLUR_MODDER_REPO` - `blur-re-main` folder

## Repository layout

```
BlurMusicModder-GitHub\
├── BlurMusicModder\        GUI source and PyInstaller build scripts
│   ├── main.py
│   ├── blurmusic.py        .blurmusic pack format
│   ├── pack_dialogs.py     Export and Import windows
│   ├── tests\
│   ├── icon.ico
│   ├── build_exe.py
│   ├── build.bat
│   ├── run.bat
│   └── requirements.txt
├── blur-re-main\           Music backend used by the GUI
│   ├── make_music.py
│   ├── music_menu.py
│   ├── blurbaf.py
│   └── blurpak.py
├── release\                Run notes and checksum (the zip is on the Releases page)
├── CONTRIBUTING.md         Development and release notes
└── LICENSE
```

`BlurMusicModder\run.bat` expects the backend one level above, so keep the
two folders side by side. `BlurMusicModder\build_exe.py` bundles the four
backend modules automatically for standalone use.

## Building from source

Run the GUI directly:

```bat
cd BlurMusicModder
python -m pip install -r requirements.txt
python main.py
```

Or use `run.bat`, which installs missing Python dependencies and starts the GUI.

Run the tests (no game files or music needed):

```bat
cd BlurMusicModder
python -m unittest discover -s tests
```

To rebuild the standalone executable:

```bat
cd BlurMusicModder
python build_exe.py
```

Output: `BlurMusicModder\dist\BlurMusicModder\BlurMusicModder.exe` plus the
`_internal\` runtime folder. Distribute the whole `dist\BlurMusicModder` folder.

`build_exe.py` bundles customtkinter's theme assets, walks the music modules'
imports so nothing (such as `wave`) is missing, and ships the backend `.py`
files as data. The backend can also be developed live: if a `blur-re-main`
folder is next to the exe, the exe loads that copy instead of the bundled one.

See [CONTRIBUTING.md](CONTRIBUTING.md) for backend architecture, test workflow,
and release packaging.

## Technical details

- **Audio format**: PS-ADPCM (codec 7), 48 kHz stereo.
- **Encoder**: `blurbaf.encode_psx()`, Numba-accelerated, matches the game's decoder.
- **Modified files** (unpacked install):

| File | Purpose |
|---|---|
| `audio\ingamemusic.baf` | Race music bank; new tracks appended |
| `audio\menumusic.baf` | Menu/start-screen bank; custom menu loops and opening/Press Start clips appended |
| `audio\menumusic_ns.baf` | Non-streamed menu bank; transition fill and loading-screen loop (custom content replaces the waves in place) |
| `audio\dat\music_controller.dat` | JBOA graph: track objects, mixers, selectors, scripts, menu and start-screen loop objects |
| `audio\dat\finalsubmix.dat` | Wreck muffle, perk ducking, nitro low-pass |

- **Modified files** (packed copy, when selected):

| Pak entry | Pak | Mode |
|---|---|---|
| `\ingamemusic.baf` | `cache\root_streaming.pak` | stored |
| `\menumusic.baf` | `cache\root_streaming.pak` | stored |
| `\audio\dat\music_controller.dat` | `rebrn\root.pak` | chunked deflate |
| `\audio\menumusic_ns.baf` | `rebrn\root.pak` | chunked deflate |
| `\audio\dat\music_controller.dat` | `cache\root.pak` | chunked deflate |
| `\audio\menumusic_ns.baf` | `cache\root.pak` | chunked deflate |

The packed mode keeps the original `finalsubmix.dat`, appends the replacement data to each pak, and updates the directory entry (size, page, CRC, compressed size). Every replacement is read back and compared before the original pak is replaced.

## Credits

- **blur-re-main** - reverse-engineering tools and Python modules by the Blur modding community.
- **blurbaf** - PS-ADPCM encoder/decoder and BAF handling.
- **CustomTkinter**, **Numba**, **NumPy**.

## Disclaimer

This tool modifies game files. It backs up what it replaces, but you use it at your own risk. Do not run it on a game you cannot reinstall.

Blur and its assets belong to their respective owners. This project is an
unofficial fan tool and is not affiliated with or endorsed by the game's
rights holders. No game files or copyrighted music are distributed here.

## License

The Blur Music Modder source code is released under the MIT License. See
[LICENSE](LICENSE). Third-party Python packages retain their own licenses.
