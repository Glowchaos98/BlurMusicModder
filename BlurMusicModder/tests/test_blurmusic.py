"""Tests for the .blurmusic pack format (standard library only, no game needed)."""

import json
import sys
import tempfile
import threading
import unittest
import zipfile
from collections import namedtuple
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import blurmusic  # noqa: E402

HEADERS = {
    ".mp3": b"ID3\x03\x00\x00\x00\x00\x00\x00",
    ".wav": b"RIFF\x24\x00\x00\x00WAVEfmt ",
    ".ogg": b"OggS\x00\x02",
    ".flac": b"fLaC\x00\x00\x00\x22",
    ".m4a": b"\x00\x00\x00\x20ftypM4A ",
}


def audio(label, ext=".mp3"):
    return HEADERS[ext] + label.encode("utf-8") * 50


def song(path, label=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(audio(label or path.name, path.suffix.lower()))
    return path


def mover(music_dir):
    """Stand-in for the app's move_audio_files (move into .removed, never delete)."""
    def move_aside(paths, folder):
        target = Path(music_dir) / ".removed" / Path(folder).name
        target.mkdir(parents=True, exist_ok=True)
        moved = []
        for path in paths:
            dest = target / Path(path).name
            number = 2
            while dest.exists():
                dest = target / f"{Path(path).stem} ({number}){Path(path).suffix}"
                number += 1
            Path(path).replace(dest)
            moved.append(dest)
        return moved
    return move_aside


def tree(root):
    """Every folder and file below root, with file contents."""
    root = Path(root)
    if not root.exists():
        return {}
    return {p.relative_to(root).as_posix(): (None if p.is_dir() else p.read_bytes())
            for p in sorted(root.rglob("*"))}


def manifest(**fields):
    data = {"format": "blurmusic", "format_version": 1, "name": "Crafted",
            "author": "", "options": {}, "playlists": [], "menu": None,
            "start_screen": None}
    data.update(fields)
    return data


def entry(name, data, path=None):
    return {"name": name, "entry": path or name, "size": len(data)}


def craft(path, data, files):
    """A hand-made pack, for hostile and broken input."""
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
        zf.writestr("manifest.json", data if isinstance(data, str) else json.dumps(data))
    return Path(path)


def one_song_pack(path, name, content=None, playlist="P"):
    content = audio("x") if content is None else content
    return craft(path, manifest(playlists=[{
        "name": playlist, "tracks": [entry(name, content, "f/1")]}]), {"f/1": content})


class PackTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.sharer = self.tmp / "sharer" / "Blur_musiques"
        self.mine = self.tmp / "recipient" / "game" / "Blur_musiques"
        self.pack = self.tmp / "night.blurmusic"

    def build_source(self, **overrides):
        s = self.sharer
        files = dict(
            a=song(s / "a.mp3"), b=song(s / "b.ogg"), c=song(s / "Rock" / "c.flac"),
            m1=song(s / "_menu_music" / "m1.mp3"), m2=song(s / "_menu_music" / "m2.wav"),
            opening=song(s / "_start_music" / "opening.mp3"),
            loading=song(s / "_start_music" / "loading.m4a"))
        (s / "original").mkdir(exist_ok=True)
        fields = dict(
            name="Night Drive", author="Sam", effects=False, high_quality=True,
            playlists=[
                blurmusic.Playlist("Loose tracks", [files["a"], files["b"]], loose=True),
                blurmusic.Playlist("Rock", [files["c"]]),
                blurmusic.Playlist("original", [], game_tracks=True)],
            menu=("add", [files["m1"], files["m2"]]),
            start={"opening": files["opening"], "press_start": None,
                   "press_start_fill": None, "loading": files["loading"]})
        fields.update(overrides)
        return blurmusic.PackSource(**fields), files

    def export(self, **overrides):
        source, files = self.build_source(**overrides)
        blurmusic.export_pack(source, self.pack, app_version="1.5.0")
        return files

    def bring_in(self, pack=None, **parts):
        info = blurmusic.read_pack(pack or self.pack)
        return blurmusic.import_pack(info, self.mine, move_aside=mover(self.mine), **parts)

    def assert_pack_error(self, call, *words):
        with self.assertRaises(blurmusic.PackError) as caught:
            call()
        for word in words:
            self.assertIn(word.lower(), str(caught.exception).lower())

    # ─── the round trip ─────────────────────────────────────────

    def test_round_trip_recreates_playlists_menu_and_start_clips(self):
        source, files = self.build_source()
        calls = []
        blurmusic.export_pack(source, self.pack, app_version="1.5.0",
                              progress=lambda done, total, label: calls.append((done, total)))
        total = sum(p.stat().st_size for p in files.values())
        self.assertEqual(calls[-1], (total, total))

        info = blurmusic.read_pack(self.pack)
        self.assertEqual((info.name, info.author, info.app_version), ("Night Drive", "Sam", "1.5.0"))
        self.assertEqual((info.effects, info.high_quality), (False, True))
        self.assertEqual([p.name for p in info.playlists], ["Loose tracks", "Rock", "original"])
        self.assertEqual(info.menu[0], "add")
        self.assertEqual(sum(t.size for t in info.tracks()), total)

        result = self.bring_in()
        expected = {
            "Night Drive/a.mp3": files["a"], "Night Drive/b.ogg": files["b"],
            "Rock/c.flac": files["c"], "_menu_music/m1.mp3": files["m1"],
            "_menu_music/m2.wav": files["m2"], "_start_music/opening.mp3": files["opening"],
            "_start_music/loading.m4a": files["loading"]}
        got = tree(self.mine)
        for relative, original in expected.items():
            self.assertEqual(got[relative], original.read_bytes(), relative)
        self.assertEqual(sorted(k for k, v in got.items() if v is None),
                         ["Night Drive", "Rock", "_menu_music", "_start_music", "original"])
        self.assertEqual(result.playlist_dirs,
                         [self.mine / "Night Drive", self.mine / "Rock", self.mine / "original"])
        self.assertEqual((result.menu_mode, result.menu_tracks), ("add", 2))
        self.assertEqual((result.start_replaced, result.start_cleared, result.moved), (2, 0, []))

    def test_pack_holds_no_source_paths(self):
        self.export()
        with zipfile.ZipFile(self.pack) as zf:
            text = zf.read("manifest.json").decode("utf-8") + "\n".join(zf.namelist())
        self.assertNotIn(self.tmp.name, text)
        self.assertNotIn("Blur_musiques", text)
        self.assertNotIn("\\", "\n".join(n for n in text.splitlines() if "/" in n))

    def test_same_name_with_other_songs_gets_numbered_folder(self):
        files = self.export()
        mine = song(self.mine / "Rock" / "mine.mp3")
        result = self.bring_in()
        self.assertEqual(tree(self.mine / "Rock"), {"mine.mp3": mine.read_bytes()})
        self.assertEqual(tree(self.mine / "Rock (2)"), {"c.flac": files["c"].read_bytes()})
        self.assertIn(self.mine / "Rock (2)", result.playlist_dirs)

    def test_importing_twice_reuses_folders_and_moves_nothing(self):
        self.export()
        first = self.bring_in()
        before = tree(self.mine)
        second = self.bring_in()
        self.assertEqual(second.playlist_dirs, first.playlist_dirs)
        self.assertEqual(second.moved, [])
        self.assertEqual(tree(self.mine), before)

    def test_menu_and_start_clips_replace_yours_and_keep_them(self):
        files = self.export(
            menu=("add", [song(self.sharer / "_menu_music" / "m1.mp3")]),
            start={"opening": song(self.sharer / "_start_music" / "opening.mp3"),
                   "press_start": None, "press_start_fill": None, "loading": None})
        song(self.mine / "_menu_music" / "old.mp3")
        song(self.mine / "_start_music" / "opening.wav")
        song(self.mine / "_start_music" / "press_start.mp3")
        result = self.bring_in()
        self.assertEqual(sorted(tree(self.mine / "_menu_music")), ["m1.mp3"])
        self.assertEqual(tree(self.mine / "_start_music"),
                         {"opening.mp3": files["opening"].read_bytes()})
        removed = self.mine / ".removed"
        self.assertTrue((removed / "_menu_music" / "old.mp3").is_file())
        self.assertTrue((removed / "_start_music" / "opening.wav").is_file())
        self.assertTrue((removed / "_start_music" / "press_start.mp3").is_file())
        self.assertEqual((result.start_replaced, result.start_cleared, len(result.moved)),
                         (1, 1, 3))

    def test_menu_modes_without_songs_keep_your_menu_songs(self):
        self.export(menu=("remove", []))
        song(self.mine / "_menu_music" / "old.mp3")
        result = self.bring_in()
        self.assertEqual(result.menu_mode, "remove")
        self.assertEqual(sorted(tree(self.mine / "_menu_music")), ["old.mp3"])

    def test_unselected_parts_are_left_alone(self):
        self.export()
        song(self.mine / "_menu_music" / "old.mp3")
        song(self.mine / "_start_music" / "press_start.mp3")
        menu, start = tree(self.mine / "_menu_music"), tree(self.mine / "_start_music")
        result = self.bring_in(menu=False, start=False)
        self.assertIsNone(result.menu_mode)
        self.assertEqual(tree(self.mine / "_menu_music"), menu)
        self.assertEqual(tree(self.mine / "_start_music"), start)
        self.assertTrue((self.mine / "Rock" / "c.flac").is_file())

        other = self.tmp / "other"
        info = blurmusic.read_pack(self.pack)
        result = blurmusic.import_pack(info, other, move_aside=mover(other), playlists=False)
        self.assertEqual(result.playlist_dirs, [])
        self.assertEqual(sorted(p.name for p in other.iterdir()), ["_menu_music", "_start_music"])

    # ─── hostile and broken input ───────────────────────────────

    def test_pack_cannot_write_outside_the_music_folder(self):
        data = audio("evil")
        pack = craft(self.pack, manifest(
            playlists=[{"name": "..\\..\\x", "tracks": [
                entry("..\\..\\evil.mp3", data, "../evil.mp3"),
                entry("C:\\evil.mp3", data, "C:/evil.mp3")]}],
            menu={"mode": "add", "tracks": [entry("../../menu.mp3", data, "/menu.mp3")]}),
            {"../evil.mp3": data, "C:/evil.mp3": data, "/menu.mp3": data})
        self.bring_in(pack)
        self.assertEqual(sorted(tree(self.mine)), [
            "_menu_music", "_menu_music/menu.mp3", "x", "x/evil (2).mp3", "x/evil.mp3"])
        outside = [p for p in self.tmp.rglob("*.mp3") if self.mine not in p.parents]
        self.assertEqual(outside, [])

    def test_reserved_and_windows_unsafe_names(self):
        self.assertEqual(blurmusic.safe_name("CON.mp3", 120), "_CON.mp3")
        self.assertEqual(blurmusic.safe_name('a<b>:c?"*|.mp3', 120), "abc.mp3")
        self.assertEqual(blurmusic.safe_name("trail . . ", 120), "trail")
        self.assertEqual(blurmusic.safe_name("..", 120), "")
        self.assertEqual(blurmusic.safe_name("『BLUR』.mp3", 120), "『BLUR』.mp3")
        long = blurmusic.safe_name("a" * 300 + ".mp3", 120)
        self.assertEqual((len(long), long[-4:]), (120, ".mp3"))

        data = audio("u")
        pack = craft(self.pack, manifest(playlists=[
            {"name": "_menu_music", "tracks": [entry("『BLUR』.mp3", data, "f/1")]},
            {"name": "Twin", "tracks": [entry("one.mp3", data, "f/1")]},
            {"name": "Twin", "tracks": [entry("two.mp3", data, "f/1")]}]), {"f/1": data})
        self.bring_in(pack)
        self.assertEqual(sorted(k for k in tree(self.mine) if k.endswith(".mp3")),
                         ["Imported _menu_music/『BLUR』.mp3", "Twin (2)/two.mp3", "Twin/one.mp3"])

    def test_non_audio_is_rejected_and_nothing_changes(self):
        self.assert_pack_error(
            lambda: blurmusic.read_pack(one_song_pack(self.pack, "evil.exe")), "evil.exe")

        song(self.mine / "mine.mp3")
        before = tree(self.mine)
        good, bad = audio("good"), b"#EXTM3U\nhttp://example.invalid/x\n"
        pack = craft(self.pack, manifest(playlists=[{"name": "P", "tracks": [
            entry("good.mp3", good, "f/1"), entry("bad.mp3", bad, "f/2")]}]),
            {"f/1": good, "f/2": bad})
        self.assert_pack_error(lambda: self.bring_in(pack), "bad.mp3")
        self.assertEqual(tree(self.mine), before)

    def test_damaged_and_foreign_files_are_explained(self):
        junk = self.tmp / "junk.blurmusic"
        junk.write_bytes(b"not a zip at all" * 100)
        self.assert_pack_error(lambda: blurmusic.read_pack(junk), "damaged")

        self.export()
        half = self.tmp / "half.blurmusic"
        half.write_bytes(self.pack.read_bytes()[: self.pack.stat().st_size // 2])
        self.assert_pack_error(lambda: blurmusic.read_pack(half), "damaged")

        no_manifest = self.tmp / "plain.zip"
        with zipfile.ZipFile(no_manifest, "w") as zf:
            zf.writestr("a.mp3", audio("a"))
        self.assert_pack_error(lambda: blurmusic.read_pack(no_manifest), "music pack")

        for data, word in ((manifest(format="other"), "music pack"),
                           (manifest(format_version=2), "newer"),
                           ("{not json", "damaged"),
                           (manifest(playlists="nope"), "damaged"),
                           (manifest(), "empty")):
            self.assert_pack_error(
                lambda: blurmusic.read_pack(craft(junk, data, {})), word)

        missing = manifest(playlists=[{"name": "P", "tracks": [entry("a.mp3", b"123", "gone")]}])
        self.assert_pack_error(lambda: blurmusic.read_pack(craft(junk, missing, {})), "damaged")

        # one flipped byte inside a stored song: caught by the checksum, nothing applied
        raw = bytearray(self.pack.read_bytes())
        raw[raw.index(b"a.mp3a.mp3") + 3] ^= 0xFF
        flipped = self.tmp / "flipped.blurmusic"
        flipped.write_bytes(bytes(raw))
        song(self.mine / "mine.mp3")
        before = tree(self.mine)
        self.assert_pack_error(lambda: self.bring_in(flipped), "damaged")
        self.assertEqual(tree(self.mine), before)

    def test_broken_song_header_is_explained(self):
        # Found by fuzzing: the list at the end of the zip is fine, but the
        # header in front of the song itself holds a name that is not UTF-8.
        data = audio("h")
        pack = craft(self.pack, manifest(playlists=[
            {"name": "P", "tracks": [entry("h.mp3", data, "f/é")]}]), {"f/é": data})
        raw = pack.read_bytes().replace("f/é".encode("utf-8"), b"f/\xff\xff", 1)
        pack.write_bytes(raw)
        self.assert_pack_error(lambda: self.bring_in(pack), "damaged")
        self.assertEqual(tree(self.mine), {})

    # ─── cancel, disk space, locked files, limits ───────────────

    def test_cancelled_export_leaves_no_file(self):
        source, _files = self.build_source()
        self.pack.write_bytes(b"previous export")
        cancel = threading.Event()
        with self.assertRaises(blurmusic.PackCancelled):
            blurmusic.export_pack(source, self.pack, cancel=cancel,
                                  progress=lambda *args: cancel.set())
        self.assertEqual(self.pack.read_bytes(), b"previous export")
        self.assertEqual([p.name for p in self.tmp.iterdir() if p.is_file()], [self.pack.name])

    def test_cancelled_import_changes_nothing(self):
        self.export()
        song(self.mine / "_menu_music" / "old.mp3")
        before = tree(self.mine)
        cancel = threading.Event()
        info = blurmusic.read_pack(self.pack)
        with self.assertRaises(blurmusic.PackCancelled):
            blurmusic.import_pack(info, self.mine, move_aside=mover(self.mine), cancel=cancel,
                                  progress=lambda *args: cancel.set())
        self.assertEqual(tree(self.mine), before)

    def test_no_space_is_refused_before_writing(self):
        self.export()
        source, _files = self.build_source()
        usage = namedtuple("usage", "total used free")(100, 90, 10)
        info = blurmusic.read_pack(self.pack)
        song(self.mine / "mine.mp3")
        before = tree(self.mine)
        with mock.patch.object(blurmusic.shutil, "disk_usage", return_value=usage):
            other = self.tmp / "other.blurmusic"
            self.assert_pack_error(lambda: blurmusic.export_pack(source, other), "space")
            self.assert_pack_error(
                lambda: blurmusic.import_pack(info, self.mine, move_aside=mover(self.mine)),
                "space")
        self.assertFalse(other.exists())
        self.assertEqual(tree(self.mine), before)

    def test_locked_file_error_mentions_removed_folder(self):
        self.export()
        song(self.mine / "_menu_music" / "old.mp3")

        def locked(paths, folder):
            raise PermissionError("the file is open in another program")

        info = blurmusic.read_pack(self.pack)
        self.assert_pack_error(
            lambda: blurmusic.import_pack(info, self.mine, move_aside=locked),
            ".removed", "open in another program")
        self.assertFalse((self.mine / ".importing").exists())
        self.assertTrue((self.mine / "_menu_music" / "old.mp3").is_file())

    def test_limits_and_empty_exports_are_refused(self):
        menu = [song(self.sharer / "_menu_music" / f"{n}.mp3") for n in range(29)]
        for source in (blurmusic.PackSource("p", menu=("add", menu)),
                       blurmusic.PackSource("p", menu=("replace", [])),
                       blurmusic.PackSource("p"),
                       blurmusic.PackSource("p", playlists=[blurmusic.Playlist("empty", [])]),
                       blurmusic.PackSource("p", playlists=[
                           blurmusic.Playlist("gone", [self.sharer / "missing.mp3"])])):
            self.assert_pack_error(lambda: blurmusic.export_pack(source, self.pack))
        self.assertFalse(self.pack.exists())

    def test_audio_headers(self):
        frame = b"\xff\xfb\x90\x64" + b"\x00" * 32
        for good in (*HEADERS.values(), frame, b"\x00" * 600 + frame, b"\xff\xf1\x50\x80"):
            self.assertTrue(blurmusic.looks_like_audio(good), good[:12])
        for bad in (b"#EXTM3U\n", b"MZ\x90\x00", b"", b"RIFF\x00\x00\x00\x00AVI ",
                    b"<?xml version='1.0'?>", b"ffconcat version 1.0"):
            self.assertFalse(blurmusic.looks_like_audio(bad), bad[:12])


if __name__ == "__main__":
    unittest.main()
