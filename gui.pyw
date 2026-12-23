"""
SC FFB FX - small tray GUI.

Double-click this file (runs with pythonw, no console), or use run_gforce_ffb.bat.
Shows telemetry port / stream status, live G-force and FFB gain, and has
"Close to tray", "Run silently next time" and "Start with Windows" toggles.
"""
from __future__ import annotations

import contextlib
import ctypes
import io
import os
import queue
import sys
import threading
import tkinter as tk
import winreg
from pathlib import Path
from tkinter import messagebox, ttk

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import gforce_ffb as core  # noqa: E402
from sc_telemetry import passphrase_error  # noqa: E402

APP_NAME = "SC FFB FX"
CONFIG_PATH = core.APP_DIR / "config.json"   # next to the .exe when compiled
COMPILED = "__compiled__" in globals()
ICON_PATH = HERE / "assets" / "sc_ffb_fx.ico"   # bundled data: next to the code / inside the exe
WINDOW_ICON_PATH = HERE / "assets" / "app_window.ico"   # title bar + taskbar (no lettering)
TRAY_ICONS = {"on": HERE / "assets" / "tray_connected.png",   # ship in green
              "off": HERE / "assets" / "tray_waiting.png"}    # ship in grey
APP_ID = "sharxbyte.SC_FFB_FX"                   # own taskbar identity (not python.exe's)
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "SCGForceFFB"
SHOW_EVENT = "Local\\SC_GForce_FFB_Show"

GREEN, AMBER, RED, GREY = "#2e9d4f", "#d08a12", "#c63c3c", "#8a8a8a"


# --------------------------------------------------------------------------
# Start with Windows (per-user Run key, no admin)
# --------------------------------------------------------------------------
def _launch_command() -> str:
    if COMPILED:                                   # the .exe itself
        return f'"{Path(sys.argv[0]).resolve()}"'
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    return f'"{pyw if pyw.exists() else exe}" "{HERE / "gui.pyw"}"'


def autostart_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, RUN_VALUE)
            return True
    except FileNotFoundError:
        return False


def set_autostart(on: bool):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, RUN_VALUE, 0, winreg.REG_SZ, _launch_command())
        else:
            try:
                winreg.DeleteValue(k, RUN_VALUE)
            except FileNotFoundError:
                pass


# --------------------------------------------------------------------------
# Tray icon
# --------------------------------------------------------------------------
def make_icon_image(color: str):
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2, 2, 62, 62), fill=color)
    d.ellipse((14, 14, 50, 50), fill=(255, 255, 255, 255))
    d.ellipse((22, 22, 42, 42), fill=color)
    return img


def app_icon_image(size: int = 256):
    """The text-free app icon as a PIL image (title bar / taskbar)."""
    from PIL import Image
    im = Image.open(WINDOW_ICON_PATH)
    im.size = max(im.info.get("sizes", {(256, 256)}))
    im.load()
    return im.convert("RGBA").resize((size, size), Image.LANCZOS)


def status_icon(state: str, size: int = 64):
    """Tray indicator: the app icon with the ship in green ('on' = connected to the game's
    telemetry) or grey ('off' = waiting)."""
    from PIL import Image
    return Image.open(TRAY_ICONS[state]).convert("RGBA").resize((size, size), Image.LANCZOS)


def set_window_icon(root):
    """Title bar + taskbar icon. Tk's own .ico reader can't handle the PNG-compressed
    256 px images in modern .ico files, so set it from images in memory (iconphoto) and
    also hand Windows the .ico directly via LoadImage/WM_SETICON."""
    from PIL import ImageTk
    try:
        root._icon_photos = [ImageTk.PhotoImage(app_icon_image(s)) for s in (16, 24, 32, 48, 64, 256)]
        root.iconphoto(True, *root._icon_photos)
    except Exception:
        pass
    try:
        user32 = ctypes.windll.user32
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        IMAGE_ICON, LR_LOADFROMFILE, WM_SETICON = 1, 0x10, 0x80
        root.update_idletasks()
        hwnd = int(root.wm_frame(), 16)                      # the real top-level window
        big = user32.LoadImageW(None, str(WINDOW_ICON_PATH), IMAGE_ICON,
                                user32.GetSystemMetrics(11), user32.GetSystemMetrics(12), LR_LOADFROMFILE)
        small = user32.LoadImageW(None, str(WINDOW_ICON_PATH), IMAGE_ICON,
                                  user32.GetSystemMetrics(49), user32.GetSystemMetrics(50), LR_LOADFROMFILE)
        if big:
            user32.SendMessageW(hwnd, WM_SETICON, 1, big)
        if small:
            user32.SendMessageW(hwnd, WM_SETICON, 0, small)
    except Exception:
        pass


class Tray:
    """pystray icon on its own thread; menu clicks are posted to the GUI queue.
    Shows the app icon in green when connected to the game's telemetry, greyed out when
    waiting."""

    def __init__(self, post):
        import pystray
        self._pystray = pystray
        self._state = "off"
        self._images = {s: status_icon(s) for s in ("on", "off")}
        menu = pystray.Menu(
            pystray.MenuItem("Show", lambda: post("show"), default=True),
            pystray.MenuItem("Quit", lambda: post("quit")),
        )
        self.icon = pystray.Icon(APP_ID, self._images["off"], APP_NAME, menu)
        self.icon.run_detached()

    def update(self, color: str, tooltip: str):
        state = "on" if color in (GREEN, AMBER) else "off"   # connected vs waiting
        if state != self._state:
            self._state = state
            self.icon.icon = self._images[state]
        self.icon.title = tooltip[:127]

    def stop(self):
        try:
            self.icon.stop()
        except Exception:
            pass


# --------------------------------------------------------------------------
# Window
# --------------------------------------------------------------------------
class Bar(tk.Canvas):
    def __init__(self, master, width=190, height=14):
        super().__init__(master, width=width, height=height, highlightthickness=0, bg="#e4e4e4")
        self.w, self.h = width, height
        self.rect = self.create_rectangle(0, 0, 0, height, width=0, fill=GREEN)

    def set(self, frac: float, color: str = GREEN):
        frac = min(1.0, max(0.0, frac))
        self.coords(self.rect, 0, 0, round(self.w * frac), self.h)
        self.itemconfigure(self.rect, fill=color)


class App:
    def __init__(self, root: tk.Tk, cfg: dict, setup_msgs: str):
        self.root, self.cfg = root, cfg
        self.q: queue.Queue[str] = queue.Queue()
        self.scaler = core.Scaler(cfg, write_devices=True, log=lambda m: self.q.put("log:" + m))
        self.scaler.config_path = CONFIG_PATH   # hand edits to config.json apply live
        self.tray = Tray(self.q.put)
        self._build()
        self.scaler.start()
        threading.Thread(target=self._wait_show_event, daemon=True).start()

        root.protocol("WM_DELETE_WINDOW", self.on_close)
        if cfg["start_silently"]:
            root.withdraw()
        if setup_msgs:
            self.set_log(setup_msgs.strip().splitlines()[-1].strip("-> "))
            if not cfg["start_silently"]:
                root.after(300, lambda: messagebox.showinfo(APP_NAME, setup_msgs, parent=root))
        self.tick()

    # ---- layout ----
    def _build(self):
        r = self.root
        r.title(APP_NAME)
        r.resizable(False, False)
        set_window_icon(r)   # title bar + taskbar
        outer = ttk.Frame(r, padding=10)
        outer.grid(sticky="nsew")
        f = ttk.LabelFrame(outer, text=" Monitor ", padding=8)
        f.grid(row=0, column=0, sticky="nsew")
        f.columnconfigure(1, minsize=200)
        self._build_effects(outer)
        port = self.cfg["telemetry_address"].rpartition(":")[2]

        def row(i, label):
            ttk.Label(f, text=label).grid(row=i, column=0, sticky="w", pady=2)

        def dot_label(i):
            fr = ttk.Frame(f)
            fr.grid(row=i, column=1, columnspan=2, sticky="w", padx=(12, 0))
            c = tk.Canvas(fr, width=12, height=12, highlightthickness=0)
            dot = c.create_oval(1, 1, 11, 11, fill=GREY, width=0)
            c.pack(side="left", padx=(0, 6))
            lbl = ttk.Label(fr, text="-")
            lbl.pack(side="left")
            return c, dot, lbl

        row(0, f"Telemetry port {port}")
        self.port_w = dot_label(0)
        row(1, "Passphrase")
        self._build_passphrase(f, 1)
        row(2, "Stream")
        self.stream_w = dot_label(2)
        row(3, "Ship")
        self.ship_lbl = ttk.Label(f, text="-")
        self.ship_lbl.grid(row=3, column=1, columnspan=2, sticky="w", padx=(12, 0))

        row(4, "G-force")
        self.g_bar = Bar(f)
        self.g_bar.grid(row=4, column=1, sticky="w", padx=(12, 0))
        self.g_lbl = ttk.Label(f, text="-", width=14, font=("Segoe UI", 10, "bold"))
        self.g_lbl.grid(row=4, column=2, sticky="w", padx=(8, 0))

        row(5, "FFB gain")
        self.gain_bar = Bar(f)
        self.gain_bar.grid(row=5, column=1, sticky="w", padx=(12, 0))
        self.gain_lbl = ttk.Label(f, text="-", width=14)
        self.gain_lbl.grid(row=5, column=2, sticky="w", padx=(8, 0))

        row(6, "Devices")
        self.dev_lbl = ttk.Label(f, text="-", wraplength=330)
        self.dev_lbl.grid(row=6, column=1, columnspan=2, sticky="w", padx=(12, 0))

        row(7, "Haptics out")
        self.hap_lbl = ttk.Label(f, text="-", wraplength=330)
        self.hap_lbl.grid(row=7, column=1, columnspan=2, sticky="w", padx=(12, 0))

        row(8, "In use")
        self.use_lbl = ttk.Label(f, text="-", wraplength=330)
        self.use_lbl.grid(row=8, column=1, columnspan=2, sticky="w", padx=(12, 0))
        f.rowconfigure(9, weight=1)
        self._logo = self._load_logo(255)
        if self._logo:   # fills the empty space under the monitor rows
            tk.Label(f, image=self._logo, borderwidth=0).grid(row=9, column=0, columnspan=3,
                                                              padx=6, pady=(6, 0))

        f = ttk.Frame(outer)     # bottom area spans both columns
        f.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0))

        self.v_tray = tk.BooleanVar(value=self.cfg["close_to_tray"])
        self.v_silent = tk.BooleanVar(value=self.cfg["start_silently"])
        self.v_auto = tk.BooleanVar(value=autostart_enabled())
        opts = ttk.Frame(f)
        opts.grid(row=7, column=0, columnspan=3, sticky="w")
        self.v_last_used = tk.BooleanVar(value=self.cfg["haptics_last_used_only"])
        ttk.Checkbutton(opts, text="Effects only on the controller last used (sticks or gamepad)",
                        variable=self.v_last_used, command=self.on_toggle_last_used).pack(anchor="w")
        vp = ttk.Frame(opts)
        vp.pack(anchor="w")
        self.v_vpad = tk.BooleanVar(value=self.cfg["virtual_pad_enabled"])
        ttk.Checkbutton(vp, text="Show my Switch-style gamepad to games as an Xbox controller",
                        variable=self.v_vpad, command=self.on_toggle_vpad).pack(side="left")
        self.vpad_lbl = ttk.Label(vp, text="", foreground=GREY)
        self.vpad_lbl.pack(side="left", padx=(6, 0))
        ttk.Checkbutton(opts, text="Close to tray", variable=self.v_tray,
                        command=self.on_toggle_tray).pack(anchor="w")
        ttk.Checkbutton(opts, text="Run silently next time (start hidden in tray)",
                        variable=self.v_silent, command=self.on_toggle_silent).pack(anchor="w")
        ttk.Checkbutton(opts, text="Start with Windows", variable=self.v_auto,
                        command=self.on_toggle_auto).pack(anchor="w")

        f.columnconfigure(2, weight=1)
        btns = ttk.Frame(f)
        btns.grid(row=8, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        ttk.Button(btns, text="Open config", command=self.open_config).pack(side="left")
        ttk.Button(btns, text="Reload config", command=self.reload_config).pack(side="left", padx=6)
        ttk.Button(btns, text="Quit", command=self.quit).pack(side="right")

        self.log_lbl = ttk.Label(f, text="", foreground=GREY, wraplength=640)
        self.log_lbl.grid(row=9, column=0, columnspan=3, sticky="w", pady=(8, 0))

    def _build_passphrase(self, f, r):
        """Star Citizen 5.0+ telemetry passphrase. Empty = the one the game saved in its
        profile; type one here only if that isn't found or is out of date."""
        fr = ttk.Frame(f)
        fr.grid(row=r, column=1, columnspan=2, sticky="w", padx=(12, 0), pady=2)
        self.v_phrase = tk.StringVar(value=self.cfg.get("telemetry_passphrase", ""))
        self.v_phrase_show = tk.BooleanVar(value=False)
        ent = ttk.Entry(fr, textvariable=self.v_phrase, width=22, show="\u2022")
        ent.pack(side="left")
        ent.bind("<Return>", lambda e: self.on_passphrase())
        ent.bind("<FocusOut>", lambda e: self.on_passphrase())
        ttk.Checkbutton(fr, text="Show", variable=self.v_phrase_show,
                        command=lambda: ent.configure(show="" if self.v_phrase_show.get() else "\u2022")
                        ).pack(side="left", padx=(6, 0))
        self.phrase_lbl = ttk.Label(fr, text="", foreground=GREY)
        self.phrase_lbl.pack(side="left", padx=(6, 0))

    def on_passphrase(self):
        phrase = self.v_phrase.get().strip()
        if phrase == self.cfg.get("telemetry_passphrase", ""):
            return
        if len(phrase) > 128 or any(not (32 <= ord(c) < 127) for c in phrase):
            self.set_log("Passphrase not saved: use up to 128 printable ASCII characters.")
            return
        self.cfg["telemetry_passphrase"] = phrase
        core.save_config(CONFIG_PATH, {"telemetry_passphrase": phrase})
        self.set_log("Passphrase saved; used on the next connection attempt." if phrase
                     else "Passphrase cleared: using the one saved in the game's profile.")

    @staticmethod
    def _load_logo(size: int):
        """'Made by the Community' badge (Star Citizen fan kit). Bundled next to the code
        (inside the exe when compiled), so it's found via __file__, not APP_DIR."""
        try:
            from PIL import Image, ImageTk
            img = Image.open(HERE / "assets" / "made_by_the_community.png").convert("RGBA")
            return ImageTk.PhotoImage(img.resize((size, size), Image.LANCZOS))
        except (OSError, ImportError):
            return None

    EFFECTS = [  # (config prefix, label, has test button)
        ("gforce", "G-force scaling", False),
        ("gunfire", "Gunfire shake", True),
        ("missile", "Missile launch kick", True),
        ("crash", "Crash / explosion", True),
        ("stick_shaker", "Stick shaker (5.0+)", False),
        ("shield_hit", "Shield hit jolt", True),
        ("hull_hit", "Hull hit shake", True),
        ("gamepad", "Gamepad rumble", False),      # an output: overall strength
    ]

    @staticmethod
    def _amount_key(key):
        return "gamepad_strength" if key == "gamepad" else f"{key}_intensity"

    def _build_effects(self, outer):
        fx = ttk.LabelFrame(outer, text=" Effects ", padding=8)
        fx.grid(row=0, column=1, sticky="nsew", padx=(10, 0))
        self.fx_vars = {}
        r = 0
        for key, label, has_test in self.EFFECTS:
            on = tk.BooleanVar(value=self.cfg[f"{key}_enabled"])
            amt = tk.DoubleVar(value=round(self.cfg[self._amount_key(key)] * 100))
            # One line per effect: toggle | intensity slider | % | Test (slider hidden when off)
            ttk.Checkbutton(fx, text=label, variable=on,
                            command=lambda k=key: self.on_fx_toggle(k)).grid(row=r, column=0,
                                                                              sticky="w", pady=2)
            row = ttk.Frame(fx)
            row.grid(row=r, column=1, columnspan=2, sticky="w", padx=(8, 0))
            pct = ttk.Label(row, text=f"{amt.get():.0f}%", width=5)
            scale = ttk.Scale(row, from_=0, to=100, variable=amt, length=110,
                              command=lambda v, k=key: self.on_fx_slide(k, v))
            scale.bind("<ButtonRelease-1>", lambda e, k=key: self.save_fx(k))
            scale.pack(side="left", padx=(0, 6))
            pct.pack(side="left")
            if has_test:
                ttk.Button(row, text="Test", width=5,
                           command=lambda k=key: self.scaler.request_test(k.replace("_hit", ""))
                           ).pack(side="left", padx=(2, 0))
            self.fx_vars[key] = (on, amt, pct, row)
            if not on.get():
                row.grid_remove()
            r += 1

        ttk.Separator(fx).grid(row=r, column=0, columnspan=3, sticky="ew", pady=8)
        r += 1
        self.fx_live = {}
        for name in ("Game reports", "Weapons", "Shields", "Hull", "Last effect"):
            ttk.Label(fx, text=name).grid(row=r, column=0, sticky="nw")
            lbl = ttk.Label(fx, text="-", wraplength=230)
            lbl.grid(row=r, column=1, columnspan=2, sticky="w", padx=(10, 0))
            self.fx_live[name] = lbl
            r += 1

    def on_fx_toggle(self, key):
        on, _, _, row = self.fx_vars[key]
        if on.get():
            row.grid()
        else:
            row.grid_remove()
        self.save_fx(key)

    def on_fx_slide(self, key, value):
        _, amt, pct, _ = self.fx_vars[key]
        pct.configure(text=f"{float(value):.0f}%")
        self.cfg[self._amount_key(key)] = round(float(value)) / 100   # live, engine reads cfg

    def save_fx(self, key):
        on, amt, _, _ = self.fx_vars[key]
        self.cfg[f"{key}_enabled"] = on.get()
        self.cfg[self._amount_key(key)] = round(amt.get()) / 100
        core.save_config(CONFIG_PATH, {f"{key}_enabled": self.cfg[f"{key}_enabled"],
                                       self._amount_key(key): self.cfg[self._amount_key(key)]})

    # ---- periodic update ----
    def tick(self):
        while True:
            try:
                msg = self.q.get_nowait()
            except queue.Empty:
                break
            if msg == "show":
                self.show()
            elif msg == "quit":
                self.quit()
                return
            elif msg.startswith("log:"):
                self.set_log(msg[4:])

        st = self.scaler.status
        c, dot, lbl = self.port_w
        c.itemconfigure(dot, fill=GREEN if st["port_open"] else RED)
        lbl.configure(text="Open" if st["port_open"] else "Closed (game not running or telemetry off)")

        src = st.get("passphrase_source", "")
        self.phrase_lbl.configure(text=("" if src == "typed" else f"auto: {src}") if src else "auto")
        c, dot, lbl = self.stream_w
        if st["connected"] and st["g"] is not None:
            color, text = GREEN, "Receiving G data"
        elif st["connected"]:
            color, text = AMBER, "Connected, no G meter (not flying)"
        elif passphrase_error(st["error"]):
            color, text = RED, "Wrong or missing passphrase (see Options > Game Telemetry in game)"
        else:
            color, text = GREY, "Waiting"
        c.itemconfigure(dot, fill=color)
        lbl.configure(text=text)
        self.ship_lbl.configure(text=core.short_ship_name(st["vehicle"]).replace("_", " ") or "-")

        g, gmax = st["g"], st["gmax"]
        if g is None:
            self.g_bar.set(0)
            self.g_lbl.configure(text="-")
        else:
            limit = gmax if (gmax and gmax > 0) else self.cfg["g_high"]
            frac = abs(g) / limit
            self.g_bar.set(frac, RED if frac >= 0.9 else AMBER if frac >= 0.6 else GREEN)
            self.g_lbl.configure(text=f"{g:+.2f} / {limit:.1f} G")
        self.gain_bar.set(st["gain"])
        self.gain_lbl.configure(text=f"{st['gain']:.0%}")

        devs = st["devices"]
        if devs:
            names = {}
            for d in devs:
                names[d] = names.get(d, 0) + 1
            self.dev_lbl.configure(text=", ".join(f"{n}x {d}" if n > 1 else d for d, n in names.items()))
        else:
            self.dev_lbl.configure(text="none found (still looking)")

        faces, lvl = st["shield_faces"], st["shield_level"]
        if faces:
            self.fx_live["Shields"].configure(text=" / ".join(f"{x:.0f}" for x in faces)
                                              + (f"  (total {lvl:.0f})" if lvl is not None else ""))
        else:
            self.fx_live["Shields"].configure(text=f"{lvl:.0f}" if lvl is not None else "-")
        hp = st["health"]
        self.fx_live["Hull"].configure(text=(f"{hp:.0%}" if hp is not None and hp <= 1.0
                                             else f"{hp:.0f}" if hp is not None else "-"))
        outs = []
        if self.cfg.get("haptic_udp_enabled"):
            outs.append(f"UDP {self.cfg['haptic_udp_host']}:{self.cfg['haptic_udp_port']}")
        if self.cfg.get("haptic_serial_enabled"):
            outs.append(f"serial {self.cfg['haptic_serial_port']}")
        self.hap_lbl.configure(text=", ".join(outs) if outs else "off (enable in config)")
        gp = st.get("gamepad") or {}
        text_use = gp.get("in_use") or "nothing touched yet"
        if gp.get("error"):
            text_use += f" (gamepad: {gp['error']})"
        elif gp.get("pad"):
            text_use += f" (rumble: {gp['pad']})" if gp["pad"] != gp.get("in_use") else " (rumble on)"
        self.use_lbl.configure(text=text_use)
        vp = st.get("virtual_pad") or {}
        self.vpad_lbl.configure(text=vp.get("error") or ("on" if vp.get("on") else
                                "waiting for the gamepad" if self.cfg["virtual_pad_enabled"] else ""))
        sch = st.get("schema")
        if sch and sch.get("reports"):
            have = set(sch["reports"])
            feats = [("shields", "VehicleState.shields"), ("hull", "VehicleState.health"),
                     ("gunfire", "ForceFeedbackFrame.gunfire"), ("missile mode", "ActorState.operator_mode")]
            self.fx_live["Game reports"].configure(
                text="  ".join(f"{n} {'✓' if lbl in have else '✗'}" for n, lbl in feats))
        mode = "missiles" if st.get("missile_mode") else "guns"
        self.fx_live["Weapons"].configure(text=f"{mode}{', firing' if st.get('firing') else ''}")
        n_fx, n_dev = st["effect_devices"], len(st["devices"])
        ev = st["last_event"] or "-"
        if n_dev and n_fx < n_dev:
            ev += f"  ({n_dev - n_fx} device(s) can't play effects)"
        self.fx_live["Last effect"].configure(text=ev)

        tip = (f"{APP_NAME}\nG {g:+.2f}  gain {st['gain']:.0%}" if g is not None
               else f"{APP_NAME}\n{text}  gain {st['gain']:.0%}")
        self.tray.update(color, tip)
        self.root.after(100, self.tick)

    # ---- actions ----
    def set_log(self, text: str):
        self.log_lbl.configure(text=text)

    def show(self):
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(200, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()

    def on_close(self):
        if self.v_tray.get():
            self.root.withdraw()
        else:
            self.quit()

    def on_toggle_last_used(self):
        self.cfg["haptics_last_used_only"] = self.v_last_used.get()
        core.save_config(CONFIG_PATH, {"haptics_last_used_only": self.cfg["haptics_last_used_only"]})

    def on_toggle_vpad(self):
        self.cfg["virtual_pad_enabled"] = self.v_vpad.get()
        core.save_config(CONFIG_PATH, {"virtual_pad_enabled": self.cfg["virtual_pad_enabled"]})

    def on_toggle_tray(self):
        self.cfg["close_to_tray"] = self.v_tray.get()
        core.save_config(CONFIG_PATH, {"close_to_tray": self.cfg["close_to_tray"]})

    def on_toggle_silent(self):
        self.cfg["start_silently"] = self.v_silent.get()
        core.save_config(CONFIG_PATH, {"start_silently": self.cfg["start_silently"]})

    def on_toggle_auto(self):
        try:
            set_autostart(self.v_auto.get())
            self.set_log("Will start with Windows." if self.v_auto.get() else "Won't start with Windows.")
        except OSError as e:
            self.v_auto.set(autostart_enabled())
            messagebox.showerror(APP_NAME, f"Couldn't change startup setting:\n{e}", parent=self.root)

    def open_config(self):
        os.startfile(CONFIG_PATH)

    def reload_config(self):
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                new = core.load_config(CONFIG_PATH)
        except (OSError, ValueError) as e:
            messagebox.showerror(APP_NAME, f"Config error:\n{e}", parent=self.root)
            return
        self.cfg.update(new)   # the engine reads this same dict every tick
        warn = out.getvalue().strip()
        self.set_log(warn or "Config reloaded (device selection applies on next device rescan).")

    def _wait_show_event(self):
        k32 = ctypes.windll.kernel32
        k32.CreateEventW.restype = ctypes.c_void_p
        h = k32.CreateEventW(None, False, False, SHOW_EVENT)
        while True:
            if k32.WaitForSingleObject(ctypes.c_void_p(h), 0xFFFFFFFF) == 0:
                self.q.put("show")

    def quit(self):
        self.set_log("Restoring gain...")
        self.root.update_idletasks()
        self.scaler.stop()          # restores idle gain on the devices
        self.tray.stop()
        self.root.destroy()


def _signal_existing_instance() -> bool:
    k32 = ctypes.windll.kernel32
    k32.OpenEventW.restype = ctypes.c_void_p
    EVENT_MODIFY_STATE = 0x0002
    h = k32.OpenEventW(EVENT_MODIFY_STATE, False, SHOW_EVENT)
    if not h:
        return False
    k32.SetEvent(ctypes.c_void_p(h))
    k32.CloseHandle(ctypes.c_void_p(h))
    return True


def main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass
    try:   # group the taskbar button under this app's own icon, even when run via pythonw
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except (AttributeError, OSError):
        pass

    if not core.single_instance():
        if not _signal_existing_instance():
            r = tk.Tk()
            r.withdraw()
            messagebox.showinfo(APP_NAME, "SC FFB FX is already running in a console window.")
        return

    with contextlib.redirect_stdout(io.StringIO()) as out:
        cfg = core.load_config(CONFIG_PATH)
        if cfg["auto_enable_telemetry"]:
            core.setup_telemetry(cfg)
    msgs = "\n".join(ln for ln in out.getvalue().splitlines() if not ln.startswith("wrote default"))

    root = tk.Tk()
    App(root, cfg, msgs)
    root.mainloop()


if __name__ == "__main__":
    main()
