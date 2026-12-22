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
- `BlurMusicModder\blurmusic.py` - the `.blurmusic` pack format: export, checks,
  import. Standard library only, no GUI.
- `BlurMusicModder\pack_dialogs.py` - the Export and Import windows. It must not
  import `main`, which runs as `__main__`.
- `BlurMusicModder\tests\` - unit tests for both.
- `blur-re-main\make_music.py` - audio build pipeline and controller changes.
- `blur-re-main\blurbaf.py` - BAF format, PS-ADPCM encode/decode, wave
  replacement.
- `blur-re-main\music_menu.py` - menu-music modes.
- `blur-re-main\blurpak.py` - 2KAP pak reader.

## Run the tests

```bat
cd BlurMusicModder
python -m unittest discover -s tests
```

They use temporary folders and made-up songs, so no game files, music, or ffmpeg
are needed.

## Music pack format

A `.blurmusic` file is a zip with a `manifest.json` (name, author, options, and
which entry is which song). Rules to keep:

- A pack comes from a stranger. Every name goes through `safe_name`, output paths
  are built by the app (never taken from the zip), only audio files come out, and
  nothing is applied until every file has passed.
- Imports never delete: whatever makes way goes to `Blur_musiques\.removed`.
- No folder paths or personal details in a pack.
- Raise `FORMAT_VERSION` only when an older app would read a new pack wrongly.
  Older apps refuse newer versions with a message asking for an update.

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

## Shuffle rules

Do not reintroduce a build-time track order. Race music must keep Blur's
vanilla `InGameMusicSelectorIndex` draw in `RaceStartScript` and
`InGameLicensedMusicNextTrackScript`. Menu music must keep the vanilla
`MenuMusicSelector` draw in `MenuStartScript`.

- Add-mode menu tracks are appended as extra selector entries; original menu
  loops stay in rotation.
- Replace-mode menu files reuse the four original loop entries, then append any
  extras. Every selector value must have a play case and every custom object
  must be reachable.
- There must be no `InGameMusicShuffleIndex` or other custom shuffle variable in
  the generated controller.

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
3. Verify race tracks are reachable through `InGameMusicSelectorIndex` and that
   `RaceStartScript`/`InGameLicensedMusicNextTrackScript` still draw it; there
   must be no `InGameMusicShuffleIndex`.
4. Test menu add mode and menu replace mode with multiple files. Every
   `MenuMusicSelector` value must have a play case and lead to a custom loop.
5. Replace a start-screen transition clip with a different length and confirm
   the opening starts when that clip ends.
6. Test **Restore Original Music**.
7. If testing packed mode, build, verify all three paks, then test
   **Restore Packed Paks**.
8. Close Blur and the modder before copying or zipping release files.
9. Do not include `%LOCALAPPDATA%` config, logs, game data, or backups in a
   release archive.
10. Export a pack, import it into a copy of the game folder with an empty
    `Blur_musiques`, and build from it.

## Release packaging

1. Update `APP_VERSION` in `BlurMusicModder\main.py` and `CHANGELOG.md`.
2. Keep the two backend copies hash-identical: `blur-re-main\` and
   `BlurMusicModder-GitHub\blur-re-main\`. Run the tests.
3. Rebuild the executable with `build_exe.py` from the GitHub-ready tree.
4. Smoke-test the built exe from `dist\BlurMusicModder\`.
5. Zip the `BlurMusicModder` folder into
   `release\BlurMusicModder-<version>-win64.zip`.
6. Update `release\README.md`, `release\README_FIRST.txt`, and
   `release\SHA256SUMS.txt` with the new filename and SHA-256 checksum.
7. Publish a GitHub Release tagged `v<version>` and attach the zip to it. Do not
   commit the zip (`.gitignore` excludes it). The download links in the READMEs
   point at the latest release, so publish it as a normal release, not a
   pre-release.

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
