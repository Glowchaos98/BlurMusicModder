# Changelog

## 1.5.0 - 2026-12-22

- Added music packs. **Export Pack** saves the ticked playlists, custom menu
  music, start-screen and loading clips, and the effects and quality settings
  into one `.blurmusic` file, songs included. **Import Pack** loads one.
- Imported playlists arrive as new folders and are ticked, ready for
  **Build & Install**. Menu songs and clips that a pack replaces are moved to
  `.removed`, not deleted.
- A pack is checked before anything changes: only audio files are unpacked, only
  into `Blur_musiques`, and a damaged pack changes nothing.
- Exporting and importing show real progress and can be stopped.
- The `--selftest` check now also round-trips a music pack.
- Added unit tests in `BlurMusicModder\tests`, run by the GitHub workflow.
- The Windows build is now downloaded from the Releases page; the zip is no
  longer part of the repository.

## 1.4.1 - 2026-12-05

- Race music now always uses Blur's vanilla controller selector draw
  (`InGameMusicSelectorIndex`) instead of a build-time precomputed shuffle
  order.
- Menu music add and replace modes both feed the vanilla `MenuMusicSelector`;
  `MenuStartScript` draws a random entry each time the menu starts.
- Menu replace mode now accepts multiple tracks and puts all of them in the
  vanilla menu rotation instead of using only the first file.
- Replaced the Shuffle Mode checkbox with an always-on vanilla-shuffle label.
  The old Reshuffle Only button is now **Rebuild Last** and no longer creates a
  custom shuffle order.
- Added build-time checks that every menu selector value has a playable case
  and that custom menu objects are reachable from `MenuStartScript`.

## 1.4.0 - 2026-12-02

- Added a one-click customizable start-screen music flow: opening theme,
  Press Start loop, transition fill, and loading loop.
- Kept the vanilla start-screen loop timing (scripts, `StartDelay`, and
  loop/sync handshake) so the Press Start music starts like the retail game.
- The transition-to-opening interval now follows the transition clip length:
  the silent `menu_timing` sync track is resized to the fill duration, so the
  opening theme starts when the custom fill ends.
- Added packed-copy patching for Blur REBORN and normal `.pak` installs, with
  read-back verification and automatic rollback on failure.
- Added menu-music modes, playlist management, backups, restore buttons, and
  standalone PyInstaller packaging.
- Added the GitHub-ready source tree, MIT license, portable Windows release
  archive, contributor notes, and a Windows Actions build workflow.

## Earlier

- Initial GUI and backend builds used during development. See the repository
  history for details.
