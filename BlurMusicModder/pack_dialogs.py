"""The Export and Import windows for .blurmusic packs.

They only show data and report what was ticked; the app does the work.
"""

import tkinter as tk
from dataclasses import dataclass
from pathlib import Path

from blurmusic import format_size

BG = "#1a1a1a"
FG = "#ffffff"
MUTED = "#9a9a9a"
INFO = "#8ecae6"
WARNING = "#e0a030"
GITHUB_FILE_LIMIT = 2 * 1024 ** 3      # largest file a GitHub release accepts


@dataclass
class PlaylistChoice:
    path: Path
    label: str
    count: int
    size: int
    checked: bool


def _px(widget, size):
    """A size drawn for a 100% screen, in this screen's pixels.

    Fonts grow with the Windows display scaling, so the windows must too.
    """
    return int(size * max(1.0, widget.winfo_fpixels("1i") / 96))


def _songs(count):
    return "1 song" if count == 1 else f"{count} songs"


def _label(parent, text, size=10, bold=False, color=FG, **pack):
    widget = tk.Label(parent, text=text, bg=BG, fg=color, anchor="w", justify="left",
                      wraplength=_px(parent, 520),
                      font=("Segoe UI", size, "bold" if bold else "normal"))
    widget.pack(fill="x", **pack)
    return widget


def _tick(parent, text, variable, command, enabled=True):
    widget = tk.Checkbutton(
        parent, text=text, variable=variable, command=command, bg=BG, fg=FG,
        selectcolor="#2b2b2b", activebackground=BG, activeforeground=FG,
        disabledforeground=MUTED, font=("Segoe UI", 10), anchor="w",
        justify="left", wraplength=_px(parent, 490),
        state="normal" if enabled else "disabled")
    widget.pack(fill="x", anchor="w")
    return widget


def _button(parent, text, command, primary=True):
    return tk.Button(parent, text=text, command=command,
                     bg="#2a7bc8" if primary else "#3b3b3b", fg="white",
                     activebackground="#3b8ed0", activeforeground="white",
                     borderwidth=0, font=("Segoe UI", 10), padx=14, pady=5,
                     cursor="hand2")


class _Dialog:
    def __init__(self, parent, title):
        self.win = tk.Toplevel(parent)
        self.win.title(title)
        self.win.configure(bg=BG, padx=14, pady=12)
        self.win.transient(parent)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.win.bind("<Escape>", lambda event: self.close())

    def grab(self):
        try:
            self.win.grab_set()
        except tk.TclError:
            pass                    # the main window is not on screen

    def close(self):
        try:
            self.win.grab_release()
        except tk.TclError:
            pass
        self.win.destroy()


class ExportPackDialog(_Dialog):
    """Pick what goes into the pack. on_export(choices, window) returns False
    to keep this window open (the save dialog was cancelled)."""

    def __init__(self, parent, *, playlists, menu_label, menu_count, menu_size,
                 menu_enabled, start_count, start_size, default_name, on_export):
        super().__init__(parent, "Export music pack")
        self.on_export = on_export
        self.menu_count, self.menu_size = menu_count, menu_size
        self.start_count, self.start_size = start_count, start_size
        win = self.win

        _label(win, "Export a music pack", size=13, bold=True)
        _label(win, "Everything ticked goes into one .blurmusic file, songs included, "
                    "so anyone can load it with Import Pack. Only share music you "
                    "have the right to share.", color=MUTED, pady=(2, 8))

        form = tk.Frame(win, bg=BG)
        form.pack(fill="x")
        form.grid_columnconfigure(1, weight=1)
        self.name_var = tk.StringVar(win, value=default_name)
        self.author_var = tk.StringVar(win)
        fields = (("Pack name", self.name_var), ("Your name (optional)", self.author_var))
        for row, (text, variable) in enumerate(fields):
            tk.Label(form, text=text, bg=BG, fg=FG, font=("Segoe UI", 10)).grid(
                row=row, column=0, sticky="w", padx=(0, 10), pady=2)
            tk.Entry(form, textvariable=variable, bg="#2b2b2b", fg=FG,
                     insertbackground=FG, relief="flat",
                     font=("Segoe UI", 10)).grid(row=row, column=1, sticky="ew", pady=2)

        # Packed from the bottom up, so the playlist list takes what is left
        # and the buttons never drop off a small window.
        buttons = tk.Frame(win, bg=BG)
        buttons.pack(side="bottom", fill="x", pady=(10, 0))
        self.export_btn = _button(buttons, "Export...", self.export)
        self.export_btn.pack(side="right")
        _button(buttons, "Cancel", self.close, primary=False).pack(side="right", padx=(0, 8))
        self.size_label = _label(win, "", bold=True, color=INFO, side="bottom")
        _label(win, "Your game-effects and quality settings are included.",
               color=MUTED, side="bottom", pady=(6, 2))

        extras = tk.Frame(win, bg=BG)
        extras.pack(side="bottom", fill="x", pady=(8, 0))
        self.menu_var = tk.BooleanVar(win, value=menu_enabled)
        if not menu_enabled:
            menu_text = "Menu music: nothing custom to share"
        elif menu_count:
            menu_text = (f"Menu music: {menu_label} "
                         f"({_songs(menu_count)}, {format_size(menu_size)})")
        else:
            menu_text = f"Menu music: {menu_label}"
        _tick(extras, menu_text, self.menu_var, self.update_size, enabled=menu_enabled)
        self.start_var = tk.BooleanVar(win, value=start_count > 0)
        start_text = (f"Start screen and loading: {start_count} of 4 clips replaced "
                      f"({format_size(start_size)})" if start_count
                      else "Start screen and loading: nothing custom to share")
        _tick(extras, start_text, self.start_var, self.update_size, enabled=start_count > 0)

        _label(win, "Playlists", bold=True, pady=(10, 2))
        area = self._scroll_area(win)
        self.rows = []
        for choice in playlists:
            variable = tk.BooleanVar(win, value=choice.checked)
            size = f"  ·  {format_size(choice.size)}" if choice.count else ""
            _tick(area, f"{choice.label}{size}", variable, self.update_size)
            self.rows.append((choice, variable))
        if not playlists:
            _label(area, "No playlists yet.", color=MUTED)

        self.update_size()
        height = min(_px(win, 580), win.winfo_screenheight() - 100)
        win.geometry(f"{_px(win, 560)}x{height}")
        win.minsize(_px(win, 520), min(_px(win, 500), height))
        self.grab()

    def _scroll_area(self, parent):
        outer = tk.Frame(parent, bg=BG)
        outer.pack(fill="both", expand=True)
        canvas = tk.Canvas(outer, bg=BG, highlightthickness=0, height=100)
        bar = tk.Scrollbar(outer, command=canvas.yview)
        inner = tk.Frame(canvas, bg=BG)
        window = canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda event: canvas.configure(
            scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(
            window, width=event.width))
        canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        self.win.bind("<MouseWheel>", lambda event: canvas.yview_scroll(
            -1 if event.delta > 0 else 1, "units"))
        return inner

    def update_size(self):
        ticked = [choice for choice, variable in self.rows if variable.get()]
        count = sum(choice.count for choice in ticked)
        size = sum(choice.size for choice in ticked)
        if self.menu_var.get():
            count, size = count + self.menu_count, size + self.menu_size
        if self.start_var.get():
            count, size = count + self.start_count, size + self.start_size

        anything = bool(ticked) or self.menu_var.get() or self.start_var.get()
        if not anything:
            text, color = "Nothing is ticked.", MUTED
        elif size >= GITHUB_FILE_LIMIT:
            text = (f"About {format_size(size)} ({_songs(count)}). Too big for a "
                    "GitHub release file (2 GB limit).")
            color = WARNING
        else:
            text, color = f"About {format_size(size)} ({_songs(count)}).", INFO
        self.size_label.config(text=text, fg=color)
        self.export_btn.config(state="normal" if anything else "disabled")

    def export(self):
        choices = {
            "name": self.name_var.get().strip(),
            "author": self.author_var.get().strip(),
            "playlists": [c.path for c, variable in self.rows if variable.get()],
            "menu": self.menu_var.get(),
            "start": self.start_var.get(),
        }
        if self.on_export(choices, self.win):
            self.close()


class ImportPackDialog(_Dialog):
    """Show what a pack holds. on_import(choices) gets the ticked parts."""

    def __init__(self, parent, *, info, menu_labels, on_import):
        super().__init__(parent, "Import music pack")
        self.on_import = on_import
        self.parts = {}
        win = self.win

        _label(win, info.name, size=13, bold=True)
        details = [f"by {info.author}"] if info.author else []
        if info.created:
            details.append(f"made {info.created}")
        details.append(format_size(sum(t.size for t in info.tracks())))
        _label(win, "  ·  ".join(details), color=MUTED, pady=(0, 10))

        if info.playlists:
            names = []
            for playlist in info.playlists:
                name = info.name if playlist.loose else playlist.name
                what = (_songs(len(playlist.tracks)) if playlist.tracks
                        else "the game's own tracks")
                names.append(f"{name} ({what})")
            if len(names) > 8:
                names[8:] = [f"and {len(names) - 8} more"]
            self._part("playlists", "Playlists: " + ", ".join(names))
        if info.menu:
            mode, songs = info.menu
            count = f" ({_songs(len(songs))})" if songs else ""
            self._part("menu", f"Menu music: {menu_labels.get(mode, mode)}{count}")
        if info.start:
            count = sum(1 for track in info.start.values() if track)
            self._part("start", "Start screen and loading: " + (
                f"{count} custom clip{'' if count == 1 else 's'}" if count
                else "back to the original clips"))
        self._part("options", "Settings: game effects "
                   f"{'on' if info.effects else 'off'}, high quality "
                   f"{'on' if info.high_quality else 'off'}")

        _label(win, "Your own playlists are not changed. Menu songs and start clips "
                    "you already have move to Blur_musiques\\.removed.",
               color=MUTED, pady=(10, 0))
        buttons = tk.Frame(win, bg=BG)
        buttons.pack(fill="x", pady=(12, 0))
        self.import_btn = _button(buttons, "Import", self.import_now)
        self.import_btn.pack(side="right")
        _button(buttons, "Cancel", self.close, primary=False).pack(side="right", padx=(0, 8))
        win.minsize(_px(win, 480), 0)
        self.grab()

    def _part(self, key, text):
        variable = tk.BooleanVar(self.win, value=True)
        _tick(self.win, text, variable, self.update_button)
        self.parts[key] = variable

    def update_button(self):
        ticked = any(variable.get() for variable in self.parts.values())
        self.import_btn.config(state="normal" if ticked else "disabled")

    def import_now(self):
        choices = {key: key in self.parts and self.parts[key].get()
                   for key in ("playlists", "menu", "start", "options")}
        if not any(choices.values()):
            return
        self.close()
        self.on_import(choices)
