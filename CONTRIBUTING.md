# Contributing

Thanks for testing and improving Blur Music Modder.

## What you need

- Windows 10/11 (64-bit)
- Python 3.10+ for source builds
- `ffmpeg` on `PATH`
- Your own legal Blur installation and an untouched extracted source folder
- Optional: a packed Blur REBORN installation for pak-patch testing

Do not commit game files, extracted game data, music files, paks, backups, or
logs. The `.gitignore` already excludes the usual names.

## Run from source

```bat
cd BlurMusicModder
python -m pip install -r requirements.txt
python main.py
```

`run.bat` does the same and installs missing dependencies. The GUI expects the
backend at `..\blur-re-main`, so keep the repository layout intact.

## Project layout

- `BlurMusicModder\main.py` - Tk/CustomTkinter GUI, workspace detection,
  install/restore workflow, packed-pak patching.
- `blur-re-main\make_music.py` - audio build pipeline and controller changes.
- `blur-re-main\blurbaf.py` - BAF format, PS-ADPCM encode/decode, wave
  replacement.
- `blur-re-main\music_menu.py` - menu-music modes.
- `blur-re-main\blurpak.py` - 2KAP pak reader.

## Start-screen timing rules

These are deliberate and should not be "simplified" without testing:

1. Keep the vanilla `PressStartPlayScript`, `SyncPointScript`, and `StartDelay`
   (0.8 s). This preserves the retail start-screen loop onset.
2. Do not combine the Press Start loop and transition fill into one wave.
3. When a custom transition fill is supplied, resize the silent `menu_timing`
   wave to the exact fill duration. This makes the opening start when the fill
   ends.
4. With no custom fill, keep `menu_timing` at the vanilla 2.0 s.
5. `MenuOpeningLoop` may point at a custom opening wave; keep it looped.

The current default is vanilla Press Start loop/fill timing with a custom
opening, but the transition fill can be replaced and drives the following
opening delay automatically.

## Build the executable

```bat
cd BlurMusicModder
python build_exe.py
```

The build script creates `dist\BlurMusicModder\`. Distribute the entire folder,
not just the `.exe`. It bundles the backend modules under
`_internal\blur-re-main`, so the app works without a separate source tree.

## Testing checklist

Before opening a pull request or publishing a release:

1. Launch the GUI and confirm both Game and Source folders are detected.
2. Build a small playlist and check the game starts with the modified music.
3. Replace a start-screen transition clip with a different length and confirm
   the opening starts when that clip ends.
4. Test **Restore Original Music**.
5. If testing packed mode, build, verify all three paks, then test
   **Restore Packed Paks**.
6. Close Blur and the modder before copying or zipping release files.
7. Do not include `%LOCALAPPDATA%` config, logs, game data, or backups in a
   release archive.

## Release packaging

1. Update `APP_VERSION` in `BlurMusicModder\main.py` and `CHANGELOG.md`.
2. Rebuild the executable with `build_exe.py`.
3. Smoke-test the built exe from `dist\BlurMusicModder\`.
4. Zip the `BlurMusicModder` folder into
   `release\BlurMusicModder-<version>-win64.zip`.
5. Add the SHA-256 checksum to `release\README.md`.
6. The prepared archive is in `release/` for local sharing. For GitHub, attach
   it as a Release asset if you prefer not to commit the ~57 MB zip to the
   source history; `.gitignore` allows either approach.

## Code style

- Keep changes focused and match the existing Python style.
- Prefer standard library plus the existing NumPy/Numba/CustomTkinter stack.
- Back up game files before writing.
- Never silently overwrite a pak: patch a temporary copy, read it back, then
  replace the original.
- Add comments only where the file-format or game-timing reasoning is not
  obvious.

## License

By contributing, you agree that your changes are licensed under the project's
MIT License.
