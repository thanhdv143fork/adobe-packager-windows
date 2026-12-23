"""
Adobe Packager GUI: download Adobe CC offline packages and build a Set-up.exe installer.

Run: python gui.py
"""

import dataclasses
import os
import queue
import re
import sys
import threading
import time
import traceback
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk
import requests

from core import products as P
from core import setupexe as S
from core.build import BuildOptions, Selection, run_build
from core.catalog import (PLATFORMS, URL_VERSIONS, Context, app_products, downloadable_versions,
                          get_products, language_choices, os_ui_language)
from core.common import Cancelled, CancelToken, PackagerError, Reporter

APP_TITLE = "Adobe Packager"
EXTRA_COMPONENTS = ["LIBS", "KFNT"]  # Creative Cloud Libraries, Adobe Fonts (download only)
CACHE_DIR = os.path.join(os.environ.get("LOCALAPPDATA", str(Path.home())), "AdobePackager", "cache")
AUTO_SETUP = "Automatic (recommended)"
BROWSE_SETUP = "Browse for Set-up.exe..."

# ---- look & feel: Segoe UI (Roboto, customtkinter's default, is not installed on Windows)
FONT = "Segoe UI Variable Text" if sys.getwindowsversion().build >= 22000 else "Segoe UI"  # Win11 / Win10
ctk.ThemeManager.theme["CTkFont"]["family"] = FONT
ctk.ThemeManager.theme["CTkFont"]["size"] = 14

BG = ("#f3f3f3", "#1c1c1c")
SIDEBAR = ("#e9e9e9", "#232323")
CARD = ("#ffffff", "#2b2b2b")
BORDER = ("#e0e0e0", "#3a3a3a")
TEXT = ("#1a1a1a", "#f0f0f0")
MUTED = ("#6b6b6b", "#a0a0a0")
ACCENT = ("#1f6aa5", "#3b8ed0")
NEUTRAL = ("#ececec", "#363636")
NEUTRAL_HOVER = ("#dedede", "#424242")


def font(size=14, weight="normal"):
    return ctk.CTkFont(family=FONT, size=size, weight=weight)


def fmt_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{int(n)} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def card(parent, **kw):
    return ctk.CTkFrame(parent, fg_color=CARD, corner_radius=10, border_width=1, border_color=BORDER, **kw)


def label(parent, text="", size=14, weight="normal", muted=False, **kw):
    return ctk.CTkLabel(parent, text=text, font=font(size, weight), text_color=MUTED if muted else TEXT,
                        anchor="w", justify="left", **kw)


def ghost_button(parent, text, command, **kw):
    return ctk.CTkButton(parent, text=text, command=command, fg_color="transparent", border_width=1,
                         border_color=BORDER, text_color=TEXT, hover_color=NEUTRAL_HOVER, font=font(13),
                         height=34, **kw)


def primary_button(parent, text, command, **kw):
    return ctk.CTkButton(parent, text=text, command=command, font=font(14, "bold"), height=36,
                         fg_color=ACCENT, **kw)


def menu(parent, variable, values, command=None, width=160):
    return ctk.CTkOptionMenu(parent, variable=variable, values=values, command=command, width=width,
                             height=32, fg_color=NEUTRAL, button_color=NEUTRAL, button_hover_color=NEUTRAL_HOVER,
                             text_color=TEXT, font=font(13), dropdown_font=font(13), dynamic_resizing=False)


class QueueReporter(Reporter):
    """Forwards core events to the UI thread through a queue."""

    def __init__(self, q: queue.Queue):
        self.q = q

    def log(self, msg):
        self.q.put(("log", msg))

    def stage(self, text):
        self.q.put(("stage", text))

    def file_start(self, name, total):
        self.q.put(("file_start", name, total))

    def file_progress(self, done):
        self.q.put(("file_progress", done))

    def file_end(self):
        self.q.put(("file_end",))

    def overall(self, done, total):
        self.q.put(("overall", done, total))

    def warn(self, msg):
        self.q.put(("log", f"Warning: {msg}"))
        self.q.put(("warn", msg))


class App(ctk.CTk):
    STEPS = [("Products", "Pick apps and versions"),
             ("Installer", "Packaging options"),
             ("Build", "Download and create")]

    def __init__(self):
        super().__init__(fg_color=BG)
        self.title(APP_TITLE)
        self.geometry("1100x720")
        self.minsize(960, 640)

        self.q: queue.Queue = queue.Queue()
        self.reporter = QueueReporter(self.q)
        self.allProducts: dict = {}
        self.ctx: Context | None = None
        self.selected: dict[str, dict] = {}
        self.setups: list[dict] = [{**s, "ok": True, "reason": "checking..."} for s in S.bundled_setups()]
        self.custom_setup: str | None = None
        self.custom_setup_ver = ""
        self.cancel: CancelToken | None = None
        self.busy = False
        self.file_total = self.file_done = 0
        self.file_name = ""
        self.speed_mark = (time.monotonic(), 0)
        self.catalog_req = 0          # id of the latest catalog request; older results are ignored
        self.catalog_loading = False
        self.lang_auto = True         # language follows the selection until the user picks one

        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self._build_sidebar()
        self.main = ctk.CTkFrame(self, fg_color="transparent")
        self.main.grid(row=0, column=1, sticky="nsew", padx=28, pady=24)
        self.main.grid_columnconfigure(0, weight=1)
        self.main.grid_rowconfigure(1, weight=1)

        self.page_title = label(self.main, size=24, weight="bold")
        self.page_title.grid(row=0, column=0, sticky="w")
        self.pages = [self._build_products_page(), self._build_installer_page(), self._build_build_page()]
        self.show_step(0)

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._poll)
        self.load_catalog()

    # ================================================================== layout

    def _build_sidebar(self):
        side = ctk.CTkFrame(self, fg_color=SIDEBAR, corner_radius=0, width=240)
        side.grid(row=0, column=0, sticky="nsw")
        side.grid_propagate(False)
        label(side, APP_TITLE, size=18, weight="bold").pack(anchor="w", padx=22, pady=(26, 0))
        label(side, "Offline installer builder", size=12, muted=True).pack(anchor="w", padx=22, pady=(0, 26))

        self.step_widgets = []
        for i, (title, desc) in enumerate(self.STEPS):
            row = ctk.CTkFrame(side, fg_color="transparent", corner_radius=8, cursor="hand2")
            row.pack(fill="x", padx=12, pady=2)
            num = ctk.CTkLabel(row, text=str(i + 1), width=28, height=28, corner_radius=14,
                               font=font(13, "bold"))
            num.grid(row=0, column=0, rowspan=2, padx=(10, 12), pady=10)
            t = label(row, title, size=14, weight="bold")
            t.grid(row=0, column=1, sticky="sw", padx=(0, 14), pady=(10, 0))
            d = label(row, desc, size=12, muted=True)
            d.grid(row=1, column=1, sticky="nw", padx=(0, 14), pady=(0, 10))
            for w in (row, num, t, d):
                w.bind("<Button-1>", lambda _e, s=i: self.show_step(s))
            self.step_widgets.append((row, num))

        self.side_status = label(side, "", size=12, muted=True, wraplength=190)
        self.side_status.pack(side="bottom", anchor="w", padx=22, pady=20)

    def show_step(self, i):
        if self.busy and i != 2:
            return
        for page in self.pages:
            page.grid_forget()
        self.pages[i].grid(row=1, column=0, sticky="nsew", pady=(16, 0))
        self.page_title.configure(text=self.STEPS[i][0])
        for j, (row, num) in enumerate(self.step_widgets):
            active = j == i
            row.configure(fg_color=CARD if active else "transparent")
            num.configure(fg_color=ACCENT if active else NEUTRAL, text_color="#ffffff" if active else TEXT)
        if i == 2:
            self._refresh_summary()

    def _footer(self, page, back=None, next_text=None, next_cmd=None):
        bar = ctk.CTkFrame(page, fg_color="transparent")
        bar.grid(row=99, column=0, columnspan=2, sticky="ew", pady=(16, 0))
        if back is not None:
            ghost_button(bar, "Back", lambda: self.show_step(back), width=90).pack(side="left")
        if next_text:
            btn = primary_button(bar, next_text, next_cmd, width=130)
            btn.pack(side="right")
            return bar, btn
        return bar, None

    # ------------------------------------------------------------------ page 1

    def _build_products_page(self):
        page = ctk.CTkFrame(self.main, fg_color="transparent")
        page.grid_columnconfigure(0, weight=3)
        page.grid_columnconfigure(1, weight=2)
        page.grid_rowconfigure(1, weight=1)

        top = ctk.CTkFrame(page, fg_color="transparent")
        top.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        self.search_entry = ctk.CTkEntry(top, placeholder_text="Search products", height=36, width=320,
                                         font=font(14), border_color=BORDER, fg_color=CARD)
        self.search_entry.bind("<KeyRelease>", lambda _: self._filter_products())
        self.search_entry.pack(side="left")
        self.reload_btn = ghost_button(top, "Reload", self.load_catalog, width=80)
        self.reload_btn.pack(side="right")
        self.platform_var = ctk.StringVar(value="win64")
        self.platform_menu = menu(top, self.platform_var, list(PLATFORMS), lambda _: self.load_catalog(), width=110)
        self.platform_menu.pack(side="right", padx=(0, 8))
        self.catalog_status = label(top, "Loading catalog...", size=12, muted=True)
        self.catalog_status.pack(side="right", padx=12)

        left = card(page)
        left.grid(row=1, column=0, sticky="nsew", padx=(0, 8))
        left.grid_rowconfigure(1, weight=1)
        left.grid_columnconfigure(0, weight=1)
        label(left, "All products", size=13, weight="bold").grid(row=0, column=0, sticky="w", padx=16, pady=(12, 4))
        self.product_list = ctk.CTkScrollableFrame(left, fg_color="transparent")
        self.product_list.grid(row=1, column=0, sticky="nsew", padx=6, pady=(0, 8))
        self.product_list.grid_columnconfigure(0, weight=1)
        self.product_rows: dict[str, ctk.CTkFrame] = {}

        right = card(page)
        right.grid(row=1, column=1, sticky="nsew", padx=(8, 0))
        right.grid_rowconfigure(1, weight=1)
        right.grid_columnconfigure(0, weight=1)
        self.sel_title = label(right, "Selected", size=13, weight="bold")
        self.sel_title.grid(row=0, column=0, sticky="w", padx=16, pady=(12, 4))
        self.sel_frame = ctk.CTkScrollableFrame(right, fg_color="transparent")
        self.sel_frame.grid(row=1, column=0, sticky="nsew", padx=6)
        self.sel_frame.grid_columnconfigure(0, weight=1)

        lang = ctk.CTkFrame(right, fg_color="transparent")
        lang.grid(row=2, column=0, sticky="ew", padx=16, pady=(8, 14))
        label(lang, "Language", size=13, weight="bold").pack(anchor="w")
        self.lang_var = ctk.StringVar(value="all")
        self.lang_box = ctk.CTkComboBox(lang, variable=self.lang_var, values=["all"], height=32, font=font(13),
                                        dropdown_font=font(13), border_color=BORDER, button_color=NEUTRAL,
                                        button_hover_color=NEUTRAL_HOVER, fg_color=CARD,
                                        command=lambda _: setattr(self, "lang_auto", False))
        self.lang_box.bind("<KeyRelease>", lambda _: setattr(self, "lang_auto", False))
        self.lang_box.pack(fill="x", pady=(4, 2))
        label(lang, "Type several separated by commas, e.g. en_US,fr_FR", size=11, muted=True).pack(anchor="w")

        self._footer(page, next_text="Next", next_cmd=lambda: self.show_step(1))
        return page

    # ------------------------------------------------------------------ page 2

    def _build_installer_page(self):
        outer = ctk.CTkFrame(self.main, fg_color="transparent")
        outer.grid_columnconfigure(0, weight=1)
        outer.grid_rowconfigure(0, weight=1)
        page = ctk.CTkScrollableFrame(outer, fg_color="transparent")
        page.grid(row=0, column=0, sticky="nsew")
        page.grid_columnconfigure(0, weight=1)

        c = card(page)
        c.grid(row=0, column=0, sticky="ew")
        c.grid_columnconfigure(1, weight=1)
        self.build_var = ctk.BooleanVar(value=True)
        ctk.CTkSwitch(c, text="Create an installer", variable=self.build_var, font=font(14, "bold"),
                      command=self._refresh_installer).grid(row=0, column=0, columnspan=2, sticky="w",
                                                            padx=18, pady=(16, 2))
        label(c, "Adds Set-up.exe and the Creative Cloud packages it needs. Turn off to only download.",
              size=12, muted=True).grid(row=1, column=0, columnspan=2, sticky="w", padx=18, pady=(0, 12))

        self.inst_body = ctk.CTkFrame(c, fg_color="transparent")
        self.inst_body.grid(row=2, column=0, columnspan=2, sticky="ew", padx=18, pady=(0, 16))
        self.inst_body.grid_columnconfigure(1, weight=1)
        label(self.inst_body, "Set-up.exe", size=13, weight="bold").grid(row=0, column=0, sticky="nw",
                                                                          padx=(0, 24), pady=6)
        box = ctk.CTkFrame(self.inst_body, fg_color="transparent")
        box.grid(row=0, column=1, sticky="w", pady=6)
        self.setup_var = ctk.StringVar(value=AUTO_SETUP)
        self.setup_menu = menu(box, self.setup_var, [AUTO_SETUP], self._on_setup_choice, width=380)
        self.setup_menu.pack(anchor="w")
        self.setup_info = label(box, "Checking which versions Adobe still supports...", size=12, muted=True)
        self.setup_info.pack(anchor="w", pady=(4, 0))

        label(self.inst_body, "Type", size=13, weight="bold").grid(row=1, column=0, sticky="nw",
                                                                    padx=(0, 24), pady=(14, 6))
        box = ctk.CTkFrame(self.inst_body, fg_color="transparent")
        box.grid(row=1, column=1, sticky="w", pady=(14, 6))
        self.mode_var = ctk.StringVar(value="Auto")
        ctk.CTkSegmentedButton(box, values=["Auto", "Single product", "Suite"], variable=self.mode_var,
                               font=font(13), height=32, selected_color=ACCENT, unselected_color=NEUTRAL,
                               unselected_hover_color=NEUTRAL_HOVER, text_color=TEXT,
                               command=lambda _: self._refresh_installer()).pack(anchor="w")
        self.mode_hint = label(box, "", size=12, muted=True)
        self.mode_hint.pack(anchor="w", pady=(4, 8))
        self.single_row = ctk.CTkFrame(box, fg_color="transparent")
        label(self.single_row, "Product", size=13).pack(side="left")
        self.driver_var = ctk.StringVar(value="")
        self.driver_menu = menu(self.single_row, self.driver_var, [""], width=180)
        self.driver_menu.pack(side="left", padx=10)
        self.suite_row = ctk.CTkFrame(box, fg_color="transparent")
        label(self.suite_row, "Name", size=13).pack(side="left")
        self.suite_name = ctk.StringVar(value="Adobe Creative Cloud")
        ctk.CTkEntry(self.suite_row, textvariable=self.suite_name, width=240, height=32, font=font(13),
                     border_color=BORDER, fg_color=CARD).pack(side="left", padx=10)
        label(self.suite_row, "Version", size=13).pack(side="left")
        self.suite_ver = ctk.StringVar(value="1.0")
        ctk.CTkEntry(self.suite_row, textvariable=self.suite_ver, width=70, height=32, font=font(13),
                     border_color=BORDER, fg_color=CARD).pack(side="left", padx=10)

        c2 = card(page)
        c2.grid(row=1, column=0, sticky="ew", pady=(12, 0))
        self.skip_var = ctk.BooleanVar(value=True)
        ctk.CTkSwitch(c2, text="Resume downloads", variable=self.skip_var, font=font(14, "bold")).pack(
            anchor="w", padx=18, pady=(16, 2))
        label(c2, "Files that are already complete are not downloaded again.", size=12, muted=True).pack(
            anchor="w", padx=18, pady=(0, 16))

        self.adv_btn = ctk.CTkButton(page, text="Show advanced options", command=self._toggle_advanced,
                                     fg_color="transparent", hover_color=NEUTRAL_HOVER, text_color=ACCENT,
                                     font=font(13), width=10, anchor="w")
        self.adv_btn.grid(row=2, column=0, sticky="w", pady=(10, 0))
        self.adv = card(page)
        self.adv.grid_columnconfigure(1, weight=1)
        rows = []
        self.urlver_var = ctk.StringVar(value="6")
        rows.append(("Catalog version", menu(self.adv, self.urlver_var, URL_VERSIONS, lambda _: self.load_catalog())))
        self.auth_entry = ctk.CTkEntry(self.adv, show="•", width=320, height=32, border_color=BORDER, fg_color=CARD)
        self.auth_entry.bind("<Return>", lambda _: self._auth_changed())
        self.auth_entry.bind("<FocusOut>", lambda _: self._auth_changed())
        self.loaded_auth = ""
        rows.append(("Bearer token", self.auth_entry))
        self.accc_entry = ctk.CTkEntry(self.adv, width=180, height=32, placeholder_text="same as Set-up.exe",
                                       font=font(13), border_color=BORDER, fg_color=CARD)
        rows.append(("ACCC version", self.accc_entry))
        for r, (name, widget) in enumerate(rows):
            label(self.adv, name, size=13).grid(row=r, column=0, sticky="w", padx=(18, 24), pady=(12 if r == 0 else 4, 4))
            widget.grid(row=r, column=1, sticky="w", pady=(12 if r == 0 else 4, 4))
        self.icons_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(self.adv, text="Download product icons", variable=self.icons_var, font=font(13),
                        checkbox_width=20, checkbox_height=20).grid(
            row=len(rows), column=0, columnspan=2, sticky="w", padx=18, pady=(6, 14))

        self._footer(outer, back=0, next_text="Next", next_cmd=lambda: self.show_step(2))
        self._refresh_installer()
        return outer

    # ------------------------------------------------------------------ page 3

    def _build_build_page(self):
        page = ctk.CTkFrame(self.main, fg_color="transparent")
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(3, weight=1)

        c = card(page)
        c.grid(row=0, column=0, sticky="ew")
        c.grid_columnconfigure(1, weight=1)
        label(c, "Save to", size=13, weight="bold").grid(row=0, column=0, sticky="w", padx=(18, 24), pady=(16, 6))
        out = ctk.CTkFrame(c, fg_color="transparent")
        out.grid(row=0, column=1, sticky="ew", padx=(0, 18), pady=(16, 6))
        self.out_var = ctk.StringVar(value=str(Path.home() / "AdobeInstaller"))
        ctk.CTkEntry(out, textvariable=self.out_var, height=34, font=font(13), border_color=BORDER,
                     fg_color=CARD).pack(side="left", fill="x", expand=True)
        ghost_button(out, "Browse", self._browse_out, width=80).pack(side="left", padx=(8, 0))
        self.summary_rows = {}
        for r, key in enumerate(["Products", "Language", "Installer"], start=1):
            label(c, key, size=13, weight="bold").grid(row=r, column=0, sticky="nw", padx=(18, 24), pady=3)
            v = label(c, "", size=13, wraplength=620)
            v.grid(row=r, column=1, sticky="w", padx=(0, 18), pady=3)
            self.summary_rows[key] = v
        self.summary_rows["Installer"].grid_configure(pady=(3, 16))

        p = card(page)
        p.grid(row=1, column=0, sticky="ew", pady=(12, 0))
        p.grid_columnconfigure(0, weight=1)
        head = ctk.CTkFrame(p, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=18, pady=(16, 6))
        self.overall_label = label(head, "Ready", size=14, weight="bold")
        self.overall_label.pack(side="left")
        self.percent_label = label(head, "", size=14, weight="bold")
        self.percent_label.pack(side="right")
        self.overall_bar = ctk.CTkProgressBar(p, height=10, progress_color=ACCENT, fg_color=NEUTRAL)
        self.overall_bar.set(0)
        self.overall_bar.grid(row=1, column=0, sticky="ew", padx=18)
        self.file_label = label(p, "Press Start to begin.", size=12, muted=True)
        self.file_label.grid(row=2, column=0, sticky="w", padx=18, pady=(6, 16))

        self.log_btn = ctk.CTkButton(page, text="Show details", command=self._toggle_log, fg_color="transparent",
                                     hover_color=NEUTRAL_HOVER, text_color=ACCENT, font=font(13), width=10,
                                     anchor="w")
        self.log_btn.grid(row=2, column=0, sticky="w", pady=(8, 0))
        self.log_box = ctk.CTkTextbox(page, font=ctk.CTkFont(family="Consolas", size=12), fg_color=CARD,
                                      border_width=1, border_color=BORDER, corner_radius=10)
        self.log_box.configure(state="disabled")

        bar, self.start_btn = self._footer(page, back=1, next_text="Start", next_cmd=self._start_or_cancel)
        self.open_btn = ghost_button(bar, "Open folder", self._open_out, width=110)
        self.open_btn.pack(side="right", padx=8)
        return page

    # ================================================================== helpers

    def _run_bg(self, fn, *args):
        def wrap():
            try:
                fn(*args)
            except Cancelled:
                self.q.put(("cancelled",))
            except PackagerError as e:
                self.q.put(("error", str(e)))
            except Exception as e:  # unexpected: show the traceback in the log
                self.q.put(("log", traceback.format_exc()))
                self.q.put(("error", f"Unexpected error: {e}"))
        threading.Thread(target=wrap, daemon=True).start()

    def _log(self, msg: str):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", msg.rstrip() + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _toggle_log(self):
        if self.log_box.winfo_ismapped():
            self.log_box.grid_forget()
            self.log_btn.configure(text="Show details")
        else:
            self.log_box.grid(row=3, column=0, sticky="nsew", pady=(4, 0))
            self.log_btn.configure(text="Hide details")

    def _toggle_advanced(self):
        if self.adv.winfo_ismapped():
            self.adv.grid_forget()
            self.adv_btn.configure(text="Show advanced options")
        else:
            self.adv.grid(row=3, column=0, sticky="ew", pady=(4, 0))
            self.adv_btn.configure(text="Hide advanced options")

    def _browse_out(self):
        d = filedialog.askdirectory(initialdir=self.out_var.get() or None)
        if d:
            self.out_var.set(os.path.normpath(d))

    def _open_out(self):
        d = self.out_var.get()
        if os.path.isdir(d):
            os.startfile(d)

    # ================================================================== catalog

    def _auth_changed(self):
        if self.auth_entry.get().strip() != self.loaded_auth:
            self.load_catalog()

    def load_catalog(self):
        if self.busy:
            return
        self.catalog_req += 1
        req, self.catalog_loading = self.catalog_req, True
        self.catalog_status.configure(text="Loading catalog...")
        self.loaded_auth = self.auth_entry.get().strip()
        self.setups = [{**x, "ok": True, "reason": "checking..."} for x in S.bundled_setups()]
        self._on_setup_choice(self.setup_var.get())
        ctx = Context(product_dir="", url_ver=self.urlver_var.get(), platform=self.platform_var.get(),
                      auth=self.loaded_auth or None)

        def work():
            try:
                self.q.put(("catalog", req, ctx, get_products(ctx)))
            except PackagerError as e:
                self.q.put(("catalog_error", req, str(e)))
        self._run_bg(work)
        # Set-up versions and their Creative Cloud packages depend on the platform
        self._run_bg(self._check_setups, ctx.platform)

    def _on_catalog(self, req, ctx, allProducts):
        if req != self.catalog_req:
            return  # a newer request was made meanwhile
        self.catalog_loading = False
        self.ctx, self.allProducts = ctx, allProducts
        for w in self.product_list.winfo_children():
            w.destroy()
        self.product_rows.clear()
        apps = app_products(allProducts)
        for sap in EXTRA_COMPONENTS:
            if sap in allProducts and downloadable_versions(allProducts[sap]):
                apps[sap] = f"{allProducts[sap]['displayName']} (component)"
        # keep selections that still exist, with this catalog's versions
        kept = {}
        for sap, info in self.selected.items():
            if sap not in apps:
                continue
            versions = [v["productVersion"] for v in downloadable_versions(allProducts[sap])]
            info["versions"] = versions
            if info["version"].get() not in versions:
                info["version"].set(versions[0])
            kept[sap] = info
            if sap == "APRO":
                self._load_acrobat(sap)
        self.selected = kept
        for sap, name in sorted(apps.items(), key=lambda kv: kv[1].lower()):
            row = ctk.CTkFrame(self.product_list, fg_color="transparent", corner_radius=6)
            row.grid_columnconfigure(0, weight=1)
            var = ctk.BooleanVar(value=sap in self.selected)
            ctk.CTkCheckBox(row, text=name, variable=var, font=font(14), checkbox_width=20, checkbox_height=20,
                            corner_radius=5, border_width=2, text_color=TEXT,
                            command=lambda s=sap, v=var: self._toggle_product(s, v.get())).grid(
                row=0, column=0, sticky="w", padx=8, pady=5)
            label(row, sap, size=12, muted=True).grid(row=0, column=1, sticky="e", padx=10)
            row.search_text = f"{name} {sap}".lower()
            row.var = var
            self.product_rows[sap] = row
        self._filter_products()
        self._render_selected()
        self.catalog_status.configure(text=f"{len(apps)} products")

    def _filter_products(self):
        term = self.search_entry.get().strip().lower()
        r = 0
        for row in self.product_rows.values():
            if not term or term in row.search_text:
                row.grid(row=r, column=0, sticky="ew")
                r += 1
            else:
                row.grid_forget()

    def _toggle_product(self, sap, on):
        if on:
            versions = [v["productVersion"] for v in downloadable_versions(self.allProducts[sap])]
            self.selected[sap] = {"version": ctk.StringVar(value=versions[0]), "versions": versions,
                                  "asset": ctk.StringVar(value="Loading..."), "assets": []}
            if sap == "APRO":
                self._load_acrobat(sap)
        else:
            self.selected.pop(sap, None)
        self._render_selected()

    def _unselect(self, sap):
        if sap in self.product_rows:
            self.product_rows[sap].var.set(False)
        self._toggle_product(sap, False)

    def _render_selected(self):
        for w in self.sel_frame.winfo_children():
            w.destroy()
        self.sel_title.configure(text=f"Selected ({len(self.selected)})" if self.selected else "Selected")
        if not self.selected:
            label(self.sel_frame, "Tick the products you want on the left.", size=13, muted=True).grid(
                row=0, column=0, sticky="w", padx=10, pady=8)
        for i, (sap, info) in enumerate(self.selected.items()):
            row = ctk.CTkFrame(self.sel_frame, fg_color=NEUTRAL, corner_radius=8)
            row.grid(row=i, column=0, sticky="ew", pady=4, padx=4)
            row.grid_columnconfigure(0, weight=1)
            label(row, self.allProducts[sap]["displayName"], size=13, weight="bold").grid(
                row=0, column=0, sticky="w", padx=12, pady=(8, 0))
            ctk.CTkButton(row, text="✕", width=26, height=26, fg_color="transparent", hover_color=NEUTRAL_HOVER,
                          text_color=MUTED, font=font(12), command=lambda s=sap: self._unselect(s)).grid(
                row=0, column=1, sticky="ne", padx=4, pady=4)
            opts = ctk.CTkFrame(row, fg_color="transparent")
            opts.grid(row=1, column=0, columnspan=2, sticky="w", padx=12, pady=(2, 10))
            label(opts, "Version", size=12, muted=True).pack(side="left")
            m = menu(opts, info["version"], info["versions"], lambda _v, s=sap: self._on_version(s), width=130)
            m.configure(fg_color=CARD, button_color=CARD)
            m.pack(side="left", padx=(8, 0))
            if sap == "APRO":
                names = [self._asset_label(a) for a in info["assets"]] or [info["asset"].get()]
                m2 = menu(opts, info["asset"], names, width=170)
                m2.configure(fg_color=CARD, button_color=CARD)
                m2.pack(side="left", padx=(8, 0))
        self._refresh_languages()
        self._refresh_installer()

    def _on_version(self, sap):
        if sap == "APRO":
            self._load_acrobat(sap)
        self._refresh_languages()

    @staticmethod
    def _asset_label(a):
        return "Full installer" if a["baseVersion"] is None else f"Update for {a['baseVersion']}"

    def _load_acrobat(self, sap):
        info = self.selected[sap]
        info["assets"], ctx, version = [], self.ctx, info["version"].get()
        info["asset"].set("Loading...")
        prodInfo = self.allProducts[sap]["versions"][version]
        ctx = dataclasses.replace(ctx, session=requests.Session())  # sessions are not thread-safe

        def work():
            try:
                self.q.put(("acrobat", sap, version, P.acrobat_assets(ctx, prodInfo)))
            except PackagerError as e:
                self.q.put(("acrobat", sap, version, []))
                self.q.put(("log", f"Acrobat downloads unavailable: {e}"))
        self._run_bg(work)

    def _on_acrobat(self, sap, version, assets):
        info = self.selected.get(sap)
        if info and info["version"].get() == version:
            info["assets"] = assets
            info["asset"].set(self._asset_label(P.full_installer(assets)) if assets else "Unavailable")
            self._render_selected()

    def _refresh_languages(self):
        langs = set()
        for sap, info in self.selected.items():
            langs.update(language_choices(
                self.allProducts[sap]["versions"][info["version"].get()]["supportedLanguages"]))
        self.lang_box.configure(values=sorted(langs) or ["all"])
        chosen = {lg.strip() for lg in self.lang_var.get().split(",") if lg.strip()}
        if self.lang_auto or not chosen or not chosen <= (langs | {"all"}):
            osl = os_ui_language()
            self.lang_var.set(osl if osl in langs else "all")
            self.lang_auto = True

    # ================================================================== installer

    def _check_setups(self, platform):
        self.q.put(("setups", platform, S.evaluate_setups(requests.Session(), S.bundled_setups(), platform)))

    def _setup_label(self, s):
        return s["version"] if s["ok"] else f"{s['version']}  (unavailable)"

    def _on_setups(self, platform, evaluated):
        if platform != self.platform_var.get():
            return  # result for a platform that is no longer selected
        self.setups = evaluated
        labels = [AUTO_SETUP] + [self._setup_label(s) for s in evaluated]
        if self.custom_setup:
            labels.append(self.custom_setup)
        self.setup_menu.configure(values=labels + [BROWSE_SETUP])
        self._on_setup_choice(self.setup_var.get())

    def _on_setup_choice(self, choice):
        if choice == BROWSE_SETUP:
            f = filedialog.askopenfilename(filetypes=[("Set-up.exe", "*.exe")])
            try:
                v = S.read_pe_version(f) if f else None
            except PackagerError as e:
                messagebox.showerror(APP_TITLE, str(e))
                v = None
            if not v:
                self.setup_var.set(AUTO_SETUP)
                return self._on_setup_choice(AUTO_SETUP)
            self.custom_setup = os.path.normpath(f)
            self.custom_setup_ver = v
            self._on_setups(self.platform_var.get(), self.setups)
            self.setup_var.set(self.custom_setup)
            self.setup_info.configure(text=f"Version {v}. Its Creative Cloud packages are downloaded from Adobe.")
            return
        s = self._resolve_setup(choice)
        if choice == AUTO_SETUP:
            if s:
                txt = f"Uses {s['version']}, the newest version Adobe still provides packages for."
            elif any(x["reason"] == "checking..." for x in self.setups):
                txt = "Checking which versions Adobe still supports..."
            else:
                txt = "No bundled version has Creative Cloud packages for this platform. Browse for another Set-up.exe."
        elif s and not s["ok"]:
            txt = f"Cannot be used: {s['reason']}."
        else:
            txt = ""
        self.setup_info.configure(text=txt)

    def _resolve_setup(self, choice) -> dict | None:
        if choice == AUTO_SETUP:
            return S.pick_setup([s for s in self.setups if s["reason"] != "checking..."])
        if self.custom_setup and choice == self.custom_setup:
            return {"version": self.custom_setup_ver, "path": self.custom_setup, "ok": True, "reason": ""}
        return next((s for s in self.setups if self._setup_label(s) == choice), None)

    def _hd_selected(self):
        """Selected products that Set-up.exe installs (not Acrobat or download-only components)."""
        return [s for s in self.selected if s != "APRO" and s not in EXTRA_COMPONENTS]

    def _effective_mode(self) -> str:
        mode = self.mode_var.get()
        return ("Suite" if len(self._hd_selected()) > 1 else "Single product") if mode == "Auto" else mode

    def _refresh_installer(self):
        if self.build_var.get():
            self.inst_body.grid()
        else:
            self.inst_body.grid_remove()
            return
        hd = self._hd_selected()
        if self.selected and not hd:
            self.inst_body.grid_remove()
            return
        self.single_row.pack_forget()
        self.suite_row.pack_forget()
        if self._effective_mode() == "Suite":
            self.suite_row.pack(anchor="w")
            hint = "One installer containing all selected products."
        else:
            self.single_row.pack(anchor="w")
            self.driver_menu.configure(values=hd or [""])
            if self.driver_var.get() not in hd:
                self.driver_var.set(hd[0] if hd else "")
            hint = "An installer for one product."
        if "APRO" in self.selected:
            hint += " Acrobat has its own installer and is saved separately."
        self.mode_hint.configure(text=hint)

    # ================================================================== build

    def _refresh_summary(self):
        names = [f"{self.allProducts[s]['displayName']} {i['version'].get()}" for s, i in self.selected.items()]
        self.summary_rows["Products"].configure(text=", ".join(names) or "None selected")
        self.summary_rows["Language"].configure(text=self.lang_var.get())
        if not self.build_var.get() or not self._hd_selected():
            inst = "None (download only)"
        else:
            s = self._resolve_setup(self.setup_var.get())
            mode = self._effective_mode()
            if mode == "Single product":
                mode = f"Single product ({self.driver_var.get()})"
            inst = f"{mode} · Set-up.exe {s['version'] if s else '?'}"
        self.summary_rows["Installer"].configure(text=inst)

    def _collect(self) -> BuildOptions:
        if not self.selected:
            raise PackagerError("Select at least one product.")
        out = self.out_var.get().strip()
        if not out:
            raise PackagerError("Choose a folder to save to.")
        langs = [lg.strip() for lg in self.lang_var.get().split(",") if lg.strip()] or ["all"]
        langs = [lg[:2].lower() + lg[2] + lg[3:].upper() if len(lg) == 5 else lg for lg in langs]
        known = set()
        for sap, info in self.selected.items():
            known.update(language_choices(self.allProducts[sap]["versions"][info["version"].get()]["supportedLanguages"]))
        unknown = [lg for lg in langs if lg not in known]
        if unknown:
            raise PackagerError(f"Unknown language: {', '.join(unknown)}. Pick one from the list "
                                "(e.g. en_US) or 'all'.")
        accc = self.accc_entry.get().strip()
        if accc and not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", accc):
            raise PackagerError("ACCC version must look like 6.5.0.348.")

        sels = []
        for sap, info in self.selected.items():
            asset = None
            if sap == "APRO":
                asset = next((a for a in info["assets"] if self._asset_label(a) == info["asset"].get()), None)
                if asset is None:
                    raise PackagerError("The Acrobat download list is not available yet. "
                                        "Try another Acrobat version or Reload.")
            sels.append(Selection(sap, info["version"].get(), asset))

        setup_path = None
        if self.build_var.get() and self._hd_selected():
            s = self._resolve_setup(self.setup_var.get())
            if not s and any(x["reason"] == "checking..." for x in self.setups):
                raise PackagerError("Still checking which Set-up.exe versions Adobe supports. Try again in a moment.")
            if not s:
                raise PackagerError("No usable Set-up.exe. Choose one on the Installer page.")
            if not s["ok"]:
                raise PackagerError(f"Set-up {s['version']} cannot be used: {s['reason']}.")
            setup_path = s["path"]

        mode = {"Auto": "auto", "Single product": "single", "Suite": "suite"}[self.mode_var.get()]
        return BuildOptions(out_dir=out, selections=sels, langs=langs, mode=mode,
                            driver_sap=self.driver_var.get() or None,
                            suite_name=self.suite_name.get().strip() or "Adobe Creative Cloud",
                            suite_ver=self.suite_ver.get().strip() or "1.0",
                            build_installer=self.build_var.get(), setup_path=setup_path,
                            accc_version=accc or None, cache_dir=CACHE_DIR)

    def _start_or_cancel(self):
        if self.busy:
            if self.cancel:
                self.cancel.cancel()
                self.overall_label.configure(text="Cancelling...")
            return
        if self.catalog_loading or not self.ctx:
            messagebox.showwarning(APP_TITLE, "The product catalog is not loaded yet. Wait for it or press Reload.")
            return
        try:
            opts = self._collect()
            os.makedirs(opts.out_dir, exist_ok=True)
        except (PackagerError, OSError) as e:
            messagebox.showwarning(APP_TITLE, str(e))
            return
        self._refresh_summary()
        ctx = Context(product_dir="", url_ver=self.ctx.url_ver, platform=self.ctx.platform,
                      skip_existing=self.skip_var.get(), icons=self.icons_var.get(),
                      auth=self.auth_entry.get().strip() or None)
        ctx.cdn = self.ctx.cdn
        self.cancel = CancelToken()
        self._set_busy(True)
        self.overall_bar.set(0)
        self.percent_label.configure(text="")
        allProducts, cancel = self.allProducts, self.cancel

        def work():
            self.q.put(("done", run_build(opts, ctx, allProducts, self.reporter, cancel)))
        self._run_bg(work)

    def _set_busy(self, busy):
        self.busy = busy
        if busy:
            self.start_btn.configure(text="Cancel", fg_color=("#c42b1c", "#c42b1c"), hover_color="#a32317")
        else:
            self.start_btn.configure(text="Start", fg_color=ACCENT, hover_color=ctk.ThemeManager.theme["CTkButton"]["hover_color"])
        for w in (self.reload_btn, self.platform_menu):
            w.configure(state="disabled" if busy else "normal")
        self.side_status.configure(text="Working..." if busy else "")

    # ================================================================== event loop

    def _poll(self):
        try:
            for _ in range(2000):
                self._handle(self.q.get_nowait())
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def _handle(self, ev):
        kind = ev[0]
        if kind == "log":
            self._log(ev[1])
        elif kind == "stage":
            self._log(f"== {ev[1]}")
            self.overall_label.configure(text=ev[1])
        elif kind == "file_start":
            self.file_name, self.file_total, self.file_done = ev[1], ev[2], 0
            self.speed_mark = (time.monotonic(), 0)
        elif kind == "file_progress":
            self.file_done += ev[1]
            t0, d0 = self.speed_mark
            dt = time.monotonic() - t0
            speed = (self.file_done - d0) / dt if dt > 0.5 else 0
            if dt > 2:
                self.speed_mark = (time.monotonic(), self.file_done)
            size = f"{fmt_size(self.file_done)} of {fmt_size(self.file_total)}" if self.file_total else fmt_size(self.file_done)
            self.file_label.configure(text=f"{self.file_name}  ·  {size}" + (f"  ·  {fmt_size(speed)}/s" if speed else ""))
        elif kind == "overall":
            done, total = ev[1], ev[2]
            if total:
                self.overall_bar.set(min(1, done / total))
                self.percent_label.configure(text=f"{min(100, done * 100 // total)}%")
        elif kind == "catalog":
            self._on_catalog(ev[1], ev[2], ev[3])
        elif kind == "catalog_error":
            if ev[1] == self.catalog_req:
                self.catalog_loading = False
                self.catalog_status.configure(text="Catalog failed to load")
                messagebox.showerror(APP_TITLE, f"Cannot load the product catalog:\n{ev[2]}")
        elif kind == "warn":
            messagebox.showwarning(APP_TITLE, ev[1])
        elif kind == "setups":
            self._on_setups(ev[1], ev[2])
        elif kind == "acrobat":
            self._on_acrobat(ev[1], ev[2], ev[3])
        elif kind == "done":
            self._set_busy(False)
            self.overall_bar.set(1)
            self.percent_label.configure(text="100%")
            self.overall_label.configure(text="Done")
            self.file_label.configure(text=ev[1])
            self._log(ev[1])
            messagebox.showinfo(APP_TITLE, ev[1])
        elif kind == "cancelled":
            self._set_busy(False)
            self.overall_label.configure(text="Cancelled")
            self.file_label.configure(text="Press Start to continue where it stopped.")
            self._log("Cancelled.")
        elif kind == "error":
            self._log(f"ERROR: {ev[1]}")
            if self.busy:
                self._set_busy(False)
                self.overall_label.configure(text="Failed")
            messagebox.showerror(APP_TITLE, ev[1])


    def _on_close(self):
        if self.busy:
            if not messagebox.askyesno(APP_TITLE, "A download is running. Stop it and quit?\n"
                                                  "Finished files are kept; Start again later to resume."):
                return
            if self.cancel:
                self.cancel.cancel()
        self.destroy()


def main():
    ctk.set_appearance_mode("system")
    App().mainloop()


if __name__ == "__main__":
    main()
