"""Export/Import inside the app: real app, hidden window, sandboxed config.

No game files are needed: the app is pointed at an empty temporary folder.
"""

import importlib
import json
import os
import shutil
import sys
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

APP_DIR = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(APP_DIR), str(Path(__file__).resolve().parent)]

import blurmusic  # noqa: E402
from test_blurmusic import song  # noqa: E402

app = None          # the main module
ui = None           # one application window for all tests
_temp = None


def setUpModule():
    global app, ui, _temp
    _temp = Path(tempfile.mkdtemp(prefix="bmm-test-"))
    # main.py picks its config and log folder at import time.
    with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(_temp / "appdata")}):
        app = importlib.import_module("main")
    if _temp not in Path(app.CONFIG_PATH).parents:
        raise unittest.SkipTest("main was already imported; not touching the real config")
    app.load_backend(APP_DIR.parent / "blur-re-main")
    point_app_at(_temp / "start")
    try:
        ui = app.BlurMusicModderApp()
    except tk.TclError as exc:
        raise unittest.SkipTest(f"no display: {exc}")
    ui.root.withdraw()


def tearDownModule():
    if ui is not None:
        ui.root.destroy()
    if app is not None:
        for handler in list(app.log.handlers):
            handler.close()
            app.log.removeHandler(handler)
    shutil.rmtree(_temp, ignore_errors=True)


def point_app_at(game):
    music = game / "Blur_musiques"
    music.mkdir(parents=True, exist_ok=True)
    app.make_music.MUSIC_DIR = str(music)
    app.make_music.OUT = str(game / "out")
    app.make_music.E = str(game / "base")
    app.WORKSPACE.clear()
    app.WORKSPACE.update(
        source_root=game, game_root=game, install_root=game,
        menu_install=game / "audio" / "menumusic.baf",
        menu_ns_install=game / "audio" / "menumusic_ns.baf")
    return music


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


class AppTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(dir=_temp))
        self.music = self.use_game("game")
        self.errors, self.infos = [], []
        ui.show_error = ui.show_warning = self.errors.append
        ui.show_info = self.infos.append
        ui.pack_dialog = None
        self.addCleanup(self.close_dialog)

    def use_game(self, name):
        """Switch the app to a fresh game folder with default settings."""
        music = point_app_at(self.tmp / name)
        ui.refresh_workspace_paths()
        ui.effects_var.set(True)
        ui.hq_var.set(False)
        ui.menu_mode_key = "keep"
        ui.menu_mode_var.set(ui.MENU_MODE_LABELS["keep"])
        ui.playlist_vars = {}
        ui.scan_playlists()
        return music

    def close_dialog(self):
        if ui.pack_dialog is not None and ui.pack_dialog.win.winfo_exists():
            ui.pack_dialog.close()
        ui.pack_dialog = None

    def tick(self, *names):
        for path, var in ui.playlist_vars.items():
            var.set(path.name in names)

    def ticked(self):
        return sorted(path.name for path, var in ui.playlist_vars.items() if var.get())

    def finish_job(self):
        def working():
            return ui.build_thread is not None and ui.build_thread.is_alive()

        deadline = time.monotonic() + 30
        while working() or ui.pack_cancel is not None or not ui.log_queue.empty():
            ui.root.update()
            time.sleep(0.01)
            self.assertLess(time.monotonic(), deadline, "the job did not finish")
        ui.root.update()

    def test_app_and_pack_format_agree_on_the_rules(self):
        self.assertEqual(app.START_SLOT_ORDER, blurmusic.START_SLOTS)
        self.assertEqual(app.make_music.AUDIO_EXT, blurmusic.AUDIO_EXT)
        self.assertEqual(set(ui.MENU_MODE_LABELS), set(blurmusic.MENU_MODES))
        self.assertLessEqual(set(blurmusic.RESERVED_DIRS), set(app.RESERVED_MUSIC_DIRS))

    def test_export_then_import_through_the_windows(self):
        song(self.music / "a.mp3")
        song(self.music / "Rock" / "c.flac")
        song(self.music / "Pop" / "p.mp3")
        song(self.music / "_menu_music" / "m1.mp3")
        song(self.music / "_start_music" / "opening.mp3")
        (self.music / "original").mkdir()
        ui.scan_playlists()
        self.tick("Blur_musiques", "Rock", "original")
        ui.menu_mode_key = "add"
        ui.effects_var.set(False)
        ui.hq_var.set(True)
        pack = self.tmp / "night.blurmusic"

        ui.export_pack_btn.invoke()
        dialog = ui.pack_dialog
        self.assertIn("4 songs", dialog.size_label.cget("text"))
        dialog.name_var.set("Night Drive")
        dialog.author_var.set("Sam")
        with mock.patch.object(app.filedialog, "asksaveasfilename", return_value=""):
            dialog.export()
        self.assertTrue(dialog.win.winfo_exists(), "cancelling the save keeps the window")
        self.assertIsNone(ui.pack_cancel)
        with mock.patch.object(app.filedialog, "asksaveasfilename", return_value=str(pack)):
            dialog.export()
        self.assertFalse(dialog.win.winfo_exists())
        self.finish_job()
        self.assertEqual(self.errors, [])

        info = blurmusic.read_pack(pack)
        self.assertEqual((info.name, info.author), ("Night Drive", "Sam"))
        self.assertEqual((info.effects, info.high_quality, info.menu[0]), (False, True, "add"))
        self.assertEqual(sorted(p.name for p in info.playlists), ["Loose tracks", "Rock", "original"])
        self.assertIsNotNone(info.start["opening"])

        theirs = self.use_game("recipient")
        song(theirs / "Mine" / "x.mp3")
        ui.scan_playlists()
        self.tick("Mine")
        with mock.patch.object(app.filedialog, "askopenfilename", return_value=str(pack)):
            ui.import_pack_btn.invoke()
        ui.pack_dialog.import_now()
        self.finish_job()

        self.assertEqual(self.errors, [])
        self.assertEqual(self.ticked(), ["Night Drive", "Rock", "original"])
        self.assertTrue((theirs / "Night Drive" / "a.mp3").is_file())
        self.assertTrue((theirs / "Mine" / "x.mp3").is_file())
        self.assertEqual(ui.menu_mode_key, "add")
        self.assertEqual(ui.menu_mode_var.get(), ui.MENU_MODE_LABELS["add"])
        self.assertEqual(app.load_config()["menu_mode"], "add")
        self.assertEqual((ui.effects_var.get(), ui.hq_var.get()), (False, True))
        self.assertIn("1 of 4", ui.start_status_label.cget("text"))
        self.assertIn("Build & Install", self.infos[-1])
        for button in (ui.build_btn, ui.export_pack_btn, ui.import_pack_btn):
            self.assertEqual(str(button.cget("state")), "normal")

    def test_export_ticks_follow_the_last_build_then_everything(self):
        song(self.music / "a.mp3")
        song(self.music / "Rock" / "c.flac")
        song(self.music / "Pop" / "p.mp3")
        (self.music / "Empty").mkdir()
        ui.scan_playlists()

        def checked():
            return sorted(c.path.name for c in ui._playlist_choices() if c.checked)

        self.assertEqual(checked(), ["Blur_musiques", "Pop", "Rock"])
        self.assertNotIn("Empty", [c.path.name for c in ui._playlist_choices()])
        ui.last_selection_file.write_text(
            json.dumps({"folders": [str(self.music / "Rock")]}), encoding="utf-8")
        self.assertEqual(checked(), ["Rock"])
        self.tick("Pop")
        self.assertEqual(checked(), ["Pop"])

    def test_import_window_offers_only_what_the_pack_has(self):
        pack = self.tmp / "s.blurmusic"
        opening = song(self.tmp / "src" / "opening.mp3")
        blurmusic.export_pack(
            blurmusic.PackSource("Starts", effects=False, start={"opening": opening}), pack)
        with mock.patch.object(app.filedialog, "askopenfilename", return_value=str(pack)):
            ui.import_pack_clicked()
        dialog = ui.pack_dialog
        self.assertEqual(sorted(dialog.parts), ["options", "start"])
        dialog.parts["start"].set(False)
        dialog.import_now()
        self.finish_job()
        self.assertEqual(self.errors, [])
        self.assertFalse((self.music / "_start_music").exists())
        self.assertFalse(ui.effects_var.get())

    def test_export_window_keeps_room_for_playlists_at_150_percent_scaling(self):
        for name in "ABCDEF":
            song(self.music / name / "s.mp3")
        ui.scan_playlists()
        before = ui.root.tk.call("tk", "scaling")
        ui.root.tk.call("tk", "scaling", 2.0)       # 144 DPI: "150%" in Windows
        self.addCleanup(ui.root.tk.call, "tk", "scaling", before)

        ui.export_pack_clicked()
        window = ui.pack_dialog.win
        window.attributes("-alpha", 0.0)            # measure it without showing it
        window.transient("")                        # the hidden main window would hide it
        window.update()

        canvas = next(w for w in descendants(window) if isinstance(w, tk.Canvas))
        rows = canvas.winfo_children()[0].winfo_children()
        self.assertGreaterEqual(canvas.winfo_height(),
                                sum(row.winfo_reqheight() for row in rows[:3]))

    def test_selftest_covers_the_encoder_and_a_pack_round_trip(self):
        with self.assertLogs(app.log, "INFO") as logs:
            self.assertEqual(app.run_selftest(), 0)
        output = "\n".join(logs.output)
        self.assertIn("PS-ADPCM", output)
        self.assertIn("music pack round trip", output)

    def test_unreadable_pack_shows_an_error_and_no_window(self):
        bad = self.tmp / "bad.blurmusic"
        bad.write_bytes(b"nope")
        with mock.patch.object(app.filedialog, "askopenfilename", return_value=str(bad)):
            ui.import_pack_clicked()
        self.assertIsNone(ui.pack_dialog)
        self.assertIn("damaged", self.errors[-1])

    def test_stop_cancels_a_pack_job(self):
        def job(progress, cancel):
            while not cancel.is_set():
                time.sleep(0.01)
            raise blurmusic.PackCancelled()

        finished = []
        ui._run_pack_job("Exporting", job, finished.append)
        ui.root.update()
        self.assertEqual(str(ui.export_pack_btn.cget("state")), "disabled")
        ui.stop_btn.invoke()
        self.finish_job()
        self.assertEqual(str(ui.export_pack_btn.cget("state")), "normal")
        self.assertEqual(finished, [])
        self.assertIn("cancelled", ui.status_label.cget("text"))

    def test_closing_the_app_stops_an_export_and_leaves_no_part_file(self):
        track = song(self.music / "Rock" / "c.flac")
        dest = self.tmp / "x.blurmusic"
        source = blurmusic.PackSource("x", playlists=[blurmusic.Playlist("Rock", [track])])
        real_check = blurmusic._check

        def slow_check(cancel):
            time.sleep(0.05)
            real_check(cancel)

        with mock.patch.object(blurmusic, "CHUNK", 16), \
                mock.patch.object(blurmusic, "_check", slow_check), \
                mock.patch.object(ui.root, "destroy") as destroy:
            ui._start_export(source, dest)
            ui.on_close()
            destroy.assert_called_once()
            self.assertFalse(ui.build_thread.is_alive())
        self.finish_job()
        self.assertEqual(list(self.tmp.glob("x.blurmusic*")), [])


if __name__ == "__main__":
    unittest.main()
