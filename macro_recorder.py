"""
Macro Recorder - บันทึกและเล่นซ้ำการขยับเมาส์ คลิก และการพิมพ์คีย์บอร์ด

ติดตั้ง:   pip install customtkinter pynput
รัน:       python macro_recorder.py

ปุ่มลัดเริ่มต้น:  F9 = เริ่ม/หยุดบันทึก   F10 = เริ่ม/หยุดเล่นซ้ำ
"""

import json
import os
import queue
import sys
import threading
import time
import traceback
from tkinter import filedialog, messagebox

# ต้องตั้งก่อนสร้างหน้าต่าง ไม่งั้นตำแหน่งเมาส์ที่บันทึก/เล่นซ้ำจะเพี้ยนเมื่อจอตั้ง scale เกิน 100%
if sys.platform.startswith("win"):
    import ctypes

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

import customtkinter as ctk
from pynput import keyboard, mouse

APP_TITLE = "Macro Recorder"
APP_VERSION = "1.6"
HOTKEY_CHOICES = [f"F{i}" for i in range(1, 13)]
MOVE_MIN_INTERVAL = 0.008  # วินาที ลดจำนวนจุดเมาส์ที่บันทึก
FONT = "Segoe UI" if sys.platform.startswith("win") else None

# สี
BG = "#0f1115"
CARD = "#181b22"
CARD_2 = "#20242d"
TEXT_DIM = "#8b93a5"
RED = "#e5484d"
RED_H = "#c93a3f"
GREEN = "#30a46c"
GREEN_H = "#27905d"
BLUE = "#3b82f6"


def font(size=13, weight="normal"):
    return ctk.CTkFont(family=FONT, size=size, weight=weight) if FONT else ctk.CTkFont(size=size, weight=weight)


# ---------------------------------------------------------------- key helpers
def key_to_str(key):
    if isinstance(key, keyboard.KeyCode):
        if key.vk is not None:
            return f"v:{key.vk}"
        if key.char is not None:
            return f"c:{key.char}"
        return None
    return f"k:{key.name}"


def str_to_key(s):
    kind, _, val = s.partition(":")
    if kind == "v":
        return keyboard.KeyCode.from_vk(int(val))
    if kind == "c":
        return keyboard.KeyCode.from_char(val)
    return getattr(keyboard.Key, val, None)


def key_label(s):
    kind, _, val = s.partition(":")
    if kind == "k":
        return val
    if kind == "c":
        return repr(val)
    return f"vk{val}"


def send_scroll(mc, dx, dy):
    """ส่งสัญญาณเลื่อนล้อเมาส์ รองรับค่าทศนิยม (ทัชแพด/ล้อละเอียด)"""
    if sys.platform.startswith("win"):
        user32 = ctypes.windll.user32
        if dy:
            user32.mouse_event(0x0800, 0, 0, int(round(dy * 120)), 0)  # MOUSEEVENTF_WHEEL
        if dx:
            user32.mouse_event(0x1000, 0, 0, int(round(dx * 120)), 0)  # MOUSEEVENTF_HWHEEL
        return

    def to_int(v):
        if v and abs(v) < 1:
            return 1 if v > 0 else -1
        return int(round(v))

    mc.scroll(to_int(dx), to_int(dy))


if sys.platform.startswith("win"):
    from ctypes import wintypes

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", wintypes.WPARAM)]

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", wintypes.WPARAM)]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT), ("hi", _HARDWAREINPUT)]

    class _INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]


def modifiers_held():
    """ถาม Windows ว่า Ctrl/Alt/Win ถูกกดอยู่จริงไหม (เชื่อถือได้กว่าการนับเอง
    เพราะการสลับภาษาด้วย Alt+Shift ทำให้เหตุการณ์ปล่อยปุ่มหายได้) คืน None ถ้าไม่ใช่ Windows"""
    if not sys.platform.startswith("win"):
        return None
    u = ctypes.windll.user32
    return any(u.GetAsyncKeyState(vk) & 0x8000 for vk in (0x11, 0x12, 0x5B, 0x5C))


_u32 = None
if sys.platform.startswith("win"):
    _u32 = ctypes.WinDLL("user32", use_last_error=True)
    _u32.GetForegroundWindow.restype = ctypes.c_void_p
    _u32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _u32.GetKeyboardLayout.argtypes = [ctypes.c_uint]
    _u32.GetKeyboardLayout.restype = ctypes.c_void_p
    _u32.MapVirtualKeyExW.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p]
    _u32.ToUnicodeEx.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_wchar_p,
                                 ctypes.c_int, ctypes.c_uint, ctypes.c_void_p]


def char_for_vk(vk):
    """แปลงรหัสปุ่มเป็นตัวอักษร ตามภาษาคีย์บอร์ดของหน้าต่างที่กำลังพิมพ์อยู่จริง (เช่น แป้นไทย)
    คืน None ถ้าแปลงไม่ได้ (ไม่ใช่ Windows, ปุ่มไม่ใช่ตัวอักษร, หรือเป็นปุ่มเว้นวรรคแบบ dead key)"""
    if _u32 is None:
        return None
    try:
        hwnd = _u32.GetForegroundWindow()
        tid = _u32.GetWindowThreadProcessId(hwnd, None)
        hkl = _u32.GetKeyboardLayout(tid)
        state = (ctypes.c_ubyte * 256)()
        if _u32.GetAsyncKeyState(0x10) & 0x8000:
            state[0x10] = 0x80
        if _u32.GetKeyState(0x14) & 1:
            state[0x14] = 0x01
        scan = _u32.MapVirtualKeyExW(vk, 0, hkl)
        buf = ctypes.create_unicode_buffer(8)
        n = _u32.ToUnicodeEx(vk, scan, state, buf, 8, 0x4, hkl)  # 0x4 = ไม่แตะสถานะ dead key
        if n >= 1:
            return buf.value[:n]
    except Exception:
        pass
    return None


def send_unicode_char(ch, pressed):
    """ส่งตัวอักษรเข้า Windows ตรงๆ แบบ Unicode (ไม่ผ่านรหัสปุ่ม จึงไม่ขึ้นกับภาษาคีย์บอร์ดที่เปิดอยู่)
    คืนค่า False ถ้าทำไม่ได้ (ไม่ใช่ Windows)"""
    if not sys.platform.startswith("win"):
        return False
    data = ch.encode("utf-16-le")
    for i in range(0, len(data), 2):
        unit = int.from_bytes(data[i:i + 2], "little")
        flags = 0x0004 | (0 if pressed else 0x0002)  # KEYEVENTF_UNICODE (| KEYEVENTF_KEYUP)
        inp = _INPUT(type=1, ki=_KEYBDINPUT(0, unit, flags, 0, 0))  # INPUT_KEYBOARD
        ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp))
    return True


# ------------------------------------------------------------------------ app
class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")
        self.title(f"{APP_TITLE}  v{APP_VERSION}")
        self.geometry("640x800")
        self.minsize(580, 720)
        self.configure(fg_color=BG)

        # state
        self.mode = "idle"  # idle | recording | playing
        self.events = []
        self.t0 = 0.0
        self.last_move_t = 0.0
        self.down_keys = {}
        self.speed = 1.0
        self.hk_record = "F9"
        self.hk_play = "F10"
        self.win_rect = (0, 0, 0, 0)
        self.ui_queue = queue.Queue()
        self.stop_play = threading.Event()
        self.mouse_listener = None

        self._build_ui()
        self.bind("<Configure>", self._on_configure)
        self.after(50, self._poll_queue)

        # ตัวดักคีย์บอร์ดแบบ global ทำงานตลอด (ใช้ทั้งปุ่มลัดและการบันทึกคีย์)
        self.kb_listener = keyboard.Listener(on_press=self._on_key_press, on_release=self._on_key_release)
        self.kb_listener.daemon = True
        self.kb_listener.start()

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._refresh_all()

    # ------------------------------------------------------------------- UI
    def _card(self, parent):
        return ctk.CTkFrame(parent, fg_color=CARD, corner_radius=16)

    def _build_ui(self):
        wrap = ctk.CTkFrame(self, fg_color="transparent")
        wrap.pack(fill="both", expand=True, padx=20, pady=18)

        # header
        head = ctk.CTkFrame(wrap, fg_color="transparent")
        head.pack(fill="x")
        ctk.CTkLabel(head, text="Macro Recorder", font=font(26, "bold")).pack(side="left")
        self.status_pill = ctk.CTkLabel(
            head, text="  พร้อมใช้งาน  ", font=font(12, "bold"), corner_radius=20,
            fg_color=CARD_2, text_color="#c7ccd8", height=28,
        )
        self.status_pill.pack(side="right")
        ctk.CTkLabel(wrap, text="บันทึกการขยับเมาส์ คลิก และการพิมพ์ แล้วให้เครื่องทำซ้ำให้อัตโนมัติ",
                     font=font(12), text_color=TEXT_DIM, anchor="w").pack(fill="x", pady=(2, 14))

        # main buttons
        btn_row = ctk.CTkFrame(wrap, fg_color="transparent")
        btn_row.pack(fill="x")
        btn_row.grid_columnconfigure((0, 1), weight=1, uniform="b")
        self.rec_btn = ctk.CTkButton(
            btn_row, text="●  เริ่มบันทึก", height=64, corner_radius=16, font=font(17, "bold"),
            fg_color=RED, hover_color=RED_H, command=self.toggle_record,
        )
        self.rec_btn.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.play_btn = ctk.CTkButton(
            btn_row, text="▶  เล่นซ้ำ", height=64, corner_radius=16, font=font(17, "bold"),
            fg_color=GREEN, hover_color=GREEN_H, command=self.toggle_play,
        )
        self.play_btn.grid(row=0, column=1, sticky="ew", padx=(6, 0))

        # stats
        stats = self._card(wrap)
        stats.pack(fill="x", pady=(14, 0))
        stats.grid_columnconfigure((0, 1, 2), weight=1, uniform="s")
        self.stat_events = self._stat(stats, 0, "จำนวนคำสั่ง", "0")
        self.stat_time = self._stat(stats, 1, "ความยาว", "0.0 วิ")
        self.stat_loop = self._stat(stats, 2, "รอบที่เล่น", "-")

        # settings
        sett = self._card(wrap)
        sett.pack(fill="x", pady=(14, 0))
        ctk.CTkLabel(sett, text="ตั้งค่าการเล่นซ้ำ", font=font(14, "bold"), anchor="w").pack(fill="x", padx=18, pady=(14, 6))

        sp = ctk.CTkFrame(sett, fg_color="transparent")
        sp.pack(fill="x", padx=18)
        ctk.CTkLabel(sp, text="ความเร็ว", font=font(13), text_color=TEXT_DIM).pack(side="left")
        self.speed_label = ctk.CTkLabel(sp, text="1.00x", font=font(14, "bold"))
        self.speed_label.pack(side="right")
        self.speed_slider = ctk.CTkSlider(sett, from_=0.25, to=5.0, number_of_steps=95, command=self._on_speed)
        self.speed_slider.set(1.0)
        self.speed_slider.pack(fill="x", padx=18, pady=(6, 6))

        presets = ctk.CTkFrame(sett, fg_color="transparent")
        presets.pack(fill="x", padx=18, pady=(0, 10))
        for v in (0.5, 1, 2, 3, 5):
            ctk.CTkButton(
                presets, text=f"{v}x", width=56, height=28, corner_radius=14, font=font(12),
                fg_color=CARD_2, hover_color="#2b3040", command=lambda v=v: self._set_speed(v),
            ).pack(side="left", padx=(0, 6))

        grid = ctk.CTkFrame(sett, fg_color="transparent")
        grid.pack(fill="x", padx=18, pady=(0, 6))
        grid.grid_columnconfigure((0, 1, 2), weight=1, uniform="g")
        self.repeat_entry = self._field(grid, 0, "จำนวนรอบ (0 = วนไม่จบ)", "1")
        self.loop_delay_entry = self._field(grid, 1, "พักระหว่างรอบ (วิ)", "0.5")
        self.start_delay_entry = self._field(grid, 2, "หน่วงก่อนเริ่ม (วิ)", "2")

        self.move_switch = ctk.CTkSwitch(sett, text="บันทึกเส้นทางการขยับเมาส์ (ปิด = เก็บเฉพาะตำแหน่งตอนคลิก)", font=font(12))
        self.move_switch.select()
        self.move_switch.pack(anchor="w", padx=18, pady=(4, 16))

        # hotkeys
        hk = self._card(wrap)
        hk.pack(fill="x", pady=(14, 0))
        ctk.CTkLabel(hk, text="ปุ่มลัด (ใช้ได้แม้หน้าต่างนี้ถูกย่อ)", font=font(14, "bold"), anchor="w").pack(fill="x", padx=18, pady=(14, 8))
        hk_row = ctk.CTkFrame(hk, fg_color="transparent")
        hk_row.pack(fill="x", padx=18, pady=(0, 16))
        hk_row.grid_columnconfigure((0, 1), weight=1, uniform="h")
        self.hk_record_menu = self._hotkey_menu(hk_row, 0, "เริ่ม/หยุดบันทึก", self.hk_record, self._on_hk_record)
        self.hk_play_menu = self._hotkey_menu(hk_row, 1, "เริ่ม/หยุดเล่นซ้ำ", self.hk_play, self._on_hk_play)

        # log
        log_card = self._card(wrap)
        log_card.pack(fill="both", expand=True, pady=(14, 0))
        top = ctk.CTkFrame(log_card, fg_color="transparent")
        top.pack(fill="x", padx=18, pady=(14, 6))
        ctk.CTkLabel(top, text="รายการคำสั่งที่บันทึก", font=font(14, "bold")).pack(side="left")
        ctk.CTkButton(top, text="ล้าง", width=60, height=28, corner_radius=14, font=font(12),
                      fg_color=CARD_2, hover_color="#2b3040", command=self.clear_events).pack(side="right")
        ctk.CTkButton(top, text="เปิดไฟล์", width=76, height=28, corner_radius=14, font=font(12),
                      fg_color=CARD_2, hover_color="#2b3040", command=self.load_file).pack(side="right", padx=6)
        ctk.CTkButton(top, text="บันทึกไฟล์", width=86, height=28, corner_radius=14, font=font(12),
                      fg_color=BLUE, hover_color="#2f6bd0", command=self.save_file).pack(side="right")
        self.log_box = ctk.CTkTextbox(log_card, fg_color=CARD_2, corner_radius=10, font=ctk.CTkFont(family="Consolas" if FONT else "Courier", size=12))
        self.log_box.pack(fill="both", expand=True, padx=18, pady=(0, 16))
        self.log_box.configure(state="disabled")

    def _stat(self, parent, col, title, value):
        f = ctk.CTkFrame(parent, fg_color="transparent")
        f.grid(row=0, column=col, sticky="ew", pady=12)
        v = ctk.CTkLabel(f, text=value, font=font(20, "bold"))
        v.pack()
        ctk.CTkLabel(f, text=title, font=font(11), text_color=TEXT_DIM).pack()
        return v

    def _field(self, parent, col, title, default):
        f = ctk.CTkFrame(parent, fg_color="transparent")
        f.grid(row=0, column=col, sticky="ew", padx=(0 if col == 0 else 6, 0 if col == 2 else 6))
        ctk.CTkLabel(f, text=title, font=font(11), text_color=TEXT_DIM, anchor="w").pack(fill="x")
        e = ctk.CTkEntry(f, height=34, corner_radius=10, fg_color=CARD_2, border_width=0)
        e.insert(0, default)
        e.pack(fill="x", pady=(3, 0))
        return e

    def _hotkey_menu(self, parent, col, title, value, command):
        f = ctk.CTkFrame(parent, fg_color="transparent")
        f.grid(row=0, column=col, sticky="ew", padx=(0 if col == 0 else 6, 0 if col == 1 else 6))
        ctk.CTkLabel(f, text=title, font=font(11), text_color=TEXT_DIM, anchor="w").pack(fill="x")
        m = ctk.CTkOptionMenu(f, values=HOTKEY_CHOICES, command=command, height=34, corner_radius=10,
                              fg_color=CARD_2, button_color="#2b3040", button_hover_color="#363c4f")
        m.set(value)
        m.pack(fill="x", pady=(3, 0))
        return m

    # ------------------------------------------------------------- UI events
    def _on_configure(self, _e=None):
        try:
            self.win_rect = (self.winfo_rootx(), self.winfo_rooty(),
                             self.winfo_rootx() + self.winfo_width(), self.winfo_rooty() + self.winfo_height())
        except Exception:
            pass

    def _on_speed(self, v):
        self.speed = round(float(v) / 0.05) * 0.05
        self.speed_label.configure(text=f"{self.speed:.2f}x")

    def _set_speed(self, v):
        self.speed_slider.set(v)
        self._on_speed(v)

    def _on_hk_record(self, v):
        if v == self.hk_play:
            messagebox.showwarning(APP_TITLE, "ปุ่มลัดซ้ำกัน กรุณาเลือกปุ่มอื่น")
            self.hk_record_menu.set(self.hk_record)
            return
        self.hk_record = v
        self._refresh_all()

    def _on_hk_play(self, v):
        if v == self.hk_record:
            messagebox.showwarning(APP_TITLE, "ปุ่มลัดซ้ำกัน กรุณาเลือกปุ่มอื่น")
            self.hk_play_menu.set(self.hk_play)
            return
        self.hk_play = v
        self._refresh_all()

    def post(self, fn):
        self.ui_queue.put(fn)

    def _poll_queue(self):
        try:
            while True:
                self.ui_queue.get_nowait()()
        except queue.Empty:
            pass
        self.after(40, self._poll_queue)

    def _set_state(self, state):
        self.mode = state
        self._refresh_all()

    def _refresh_all(self):
        s = self.mode
        if s == "recording":
            self.status_pill.configure(text="  ● กำลังบันทึก  ", fg_color=RED, text_color="white")
            self.rec_btn.configure(text=f"■  หยุดบันทึก  ({self.hk_record})", fg_color="#7a2a2d", hover_color="#8e3236")
            self.play_btn.configure(state="disabled")
        elif s == "playing":
            self.status_pill.configure(text="  ▶ กำลังเล่นซ้ำ  ", fg_color=GREEN, text_color="white")
            self.play_btn.configure(text=f"■  หยุดเล่น  ({self.hk_play})", fg_color="#1d6b49", hover_color="#237a54", state="normal")
            self.rec_btn.configure(state="disabled")
        else:
            self.status_pill.configure(text="  พร้อมใช้งาน  ", fg_color=CARD_2, text_color="#c7ccd8")
            self.rec_btn.configure(text=f"●  เริ่มบันทึก  ({self.hk_record})", fg_color=RED, hover_color=RED_H, state="normal")
            self.play_btn.configure(text=f"▶  เล่นซ้ำ  ({self.hk_play})", fg_color=GREEN, hover_color=GREEN_H, state="normal")
        self._refresh_stats()

    def _refresh_stats(self):
        n = len(self.events)
        dur = self.events[-1]["t"] if n else 0.0
        self.stat_events.configure(text=str(n))
        self.stat_time.configure(text=f"{dur:.1f} วิ")
        if self.mode != "playing":
            self.stat_loop.configure(text="-")

    def _refresh_log(self):
        lines = []
        for ev in self.events[:400]:
            lines.append(f"{ev['t']:8.3f}s  {self._describe(ev)}")
        if len(self.events) > 400:
            lines.append(f"... และอีก {len(self.events) - 400} รายการ")
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.insert("1.0", "\n".join(lines))
        self.log_box.configure(state="disabled")

    @staticmethod
    def _describe(ev):
        t = ev["type"]
        if t == "move":
            return f"ขยับเมาส์ ({ev['x']}, {ev['y']})"
        if t == "click":
            act = "กด" if ev["pressed"] else "ปล่อย"
            return f"{act}เมาส์{ev['button']} ({ev['x']}, {ev['y']})"
        if t == "scroll":
            return f"เลื่อนเมาส์ ({ev['dx']}, {ev['dy']})"
        act = "กดปุ่ม" if ev["pressed"] else "ปล่อยปุ่ม"
        return f"{act} {key_label(ev['key'])}"

    # ------------------------------------------------------------- hotkeys
    @staticmethod
    def _hotkey_name(key):
        if isinstance(key, keyboard.Key):
            return key.name.upper()
        return None

    @staticmethod
    def _key_id(key):
        if isinstance(key, keyboard.KeyCode) and key.vk is not None:
            return ("vk", key.vk)
        return ("key", key)

    def _record_str(self, key):
        """พิมพ์ตัวอักษรธรรมดา -> เก็บเป็นตัวอักษรจริง (ไม่ขึ้นกับภาษาคีย์บอร์ดตอนเล่นซ้ำ)
        ถ้ากด Ctrl/Alt/Win ค้างอยู่ (ชอร์ตคัต) -> เก็บเป็นรหัสปุ่มตามเดิม"""
        if isinstance(key, keyboard.KeyCode) and key.vk == 0xC0:
            # ปุ่ม ~ ` : ในแป้นไทยใช้สลับภาษา ต้องกดเป็นปุ่มจริง ไม่ใช่พิมพ์ตัวอักษร
            return key_to_str(key)
        if isinstance(key, keyboard.KeyCode):
            # ถามภาษาของหน้าต่างที่พิมพ์อยู่จริง (pynput ไม่รู้ว่าเป็นแป้นไทย จึงให้ตัวอักษรอังกฤษ)
            ch = char_for_vk(key.vk) if key.vk is not None else None
            if ch is None:
                ch = key.char
            if ch and len(ch) == 1 and ch.isprintable():
                mods = modifiers_held()
                if mods is None:
                    mods = any(h.startswith(("k:ctrl", "k:alt", "k:cmd")) for h in self.down_keys.values())
                if not mods:
                    return f"c:{ch}"
        return key_to_str(key)

    def _on_key_press(self, key):
        name = self._hotkey_name(key)
        if name == self.hk_record:
            self.post(self.toggle_record)
            return
        if name == self.hk_play:
            self.post(self.toggle_play)
            return
        if self.mode != "recording":
            return
        kid = self._key_id(key)
        if kid in self.down_keys:  # กดค้าง (auto-repeat) ไม่บันทึกซ้ำ
            return
        s = self._record_str(key)
        if s is None:
            return
        self.down_keys[kid] = s
        self.events.append({"t": round(time.perf_counter() - self.t0, 4), "type": "key", "key": s, "pressed": True})

    def _on_key_release(self, key):
        name = self._hotkey_name(key)
        if name in (self.hk_record, self.hk_play):
            return
        if self.mode != "recording":
            return
        s = self.down_keys.pop(self._key_id(key), None)  # ใช้ค่าเดียวกับตอนกด
        if s is None:
            return
        self.events.append({"t": round(time.perf_counter() - self.t0, 4), "type": "key", "key": s, "pressed": False})

    # ----------------------------------------------------------- recording
    def _inside_window(self, x, y):
        l, t, r, b = self.win_rect
        return l <= x <= r and t <= y <= b

    def _now(self):
        return round(time.perf_counter() - self.t0, 4)

    def _on_move(self, x, y):
        if self.mode != "recording" or not self.move_switch.get():
            return
        if self._inside_window(x, y):
            return
        now = time.perf_counter()
        if now - self.last_move_t < MOVE_MIN_INTERVAL:
            return
        self.last_move_t = now
        self.events.append({"t": self._now(), "type": "move", "x": int(x), "y": int(y)})

    def _on_click(self, x, y, button, pressed):
        if self.mode != "recording" or self._inside_window(x, y):
            return
        self.events.append({"t": self._now(), "type": "click", "x": int(x), "y": int(y),
                            "button": button.name, "pressed": bool(pressed)})

    def _on_scroll(self, x, y, dx, dy):
        if self.mode != "recording" or self._inside_window(x, y):
            return
        self.events.append({"t": self._now(), "type": "scroll", "x": int(x), "y": int(y),
                            "dx": round(float(dx), 3), "dy": round(float(dy), 3)})

    def toggle_record(self):
        if self.mode == "idle":
            self.events = []
            self.down_keys.clear()
            self.t0 = time.perf_counter()
            self.last_move_t = 0.0
            self.mouse_listener = mouse.Listener(on_move=self._on_move, on_click=self._on_click, on_scroll=self._on_scroll)
            self.mouse_listener.daemon = True
            self.mouse_listener.start()
            self._set_state("recording")
        elif self.mode == "recording":
            if self.mouse_listener:
                self.mouse_listener.stop()
                self.mouse_listener = None
            self._set_state("idle")
            self._refresh_log()

    # ------------------------------------------------------------ playback
    def toggle_play(self):
        if self.mode == "idle":
            if not self.events:
                messagebox.showinfo(APP_TITLE, "ยังไม่มีคำสั่งที่บันทึกไว้ กด 'เริ่มบันทึก' ก่อน หรือเปิดไฟล์ที่บันทึกไว้")
                return
            try:
                repeat = max(0, int(self.repeat_entry.get()))
                loop_delay = max(0.0, float(self.loop_delay_entry.get()))
                start_delay = max(0.0, float(self.start_delay_entry.get()))
            except ValueError:
                messagebox.showwarning(APP_TITLE, "กรุณากรอกจำนวนรอบ/เวลาเป็นตัวเลข")
                return
            self.stop_play.clear()
            self._set_state("playing")
            threading.Thread(target=self._play_worker, args=(list(self.events), repeat, loop_delay, start_delay),
                             daemon=True).start()
        elif self.mode == "playing":
            self.stop_play.set()

    def _wait_until(self, target):
        while True:
            if self.stop_play.is_set():
                return False
            remain = target - time.perf_counter()
            if remain <= 0:
                return True
            time.sleep(min(remain, 0.01))

    @staticmethod
    def _goto(mc, x, y):
        """ย้ายเมาส์ไปตำแหน่งแล้วรอสั้นๆ ให้โปรแกรมปลายทางรับรู้ก่อนคลิก/เลื่อนล้อ"""
        if tuple(mc.position) != (x, y):
            mc.position = (x, y)
            time.sleep(0.02)

    def _play_worker(self, events, repeat, loop_delay, start_delay):
        mc = mouse.Controller()
        kc = keyboard.Controller()
        held_keys, held_btns = set(), set()
        try:
            if not self._wait_until(time.perf_counter() + start_delay):
                return
            n = 0
            while not self.stop_play.is_set() and (repeat == 0 or n < repeat):
                n += 1
                label = f"{n}" if repeat == 0 else f"{n}/{repeat}"
                self.post(lambda l=label: self.stat_loop.configure(text=l))
                prev_t = 0.0
                target = time.perf_counter()
                for ev in events:
                    dt = max(0.0, ev["t"] - prev_t)
                    prev_t = ev["t"]
                    target += dt / max(self.speed, 0.05)  # อ่านความเร็วสดทุกคำสั่ง ปรับระหว่างเล่นได้
                    if not self._wait_until(target):
                        return
                    t = ev["type"]
                    if t == "move":
                        mc.position = (ev["x"], ev["y"])
                    elif t == "click":
                        btn = getattr(mouse.Button, ev["button"], None)
                        if btn is None:
                            continue
                        self._goto(mc, ev["x"], ev["y"])
                        if ev["pressed"]:
                            mc.press(btn)
                            held_btns.add(btn)
                        else:
                            mc.release(btn)
                            held_btns.discard(btn)
                    elif t == "scroll":
                        self._goto(mc, ev["x"], ev["y"])
                        send_scroll(mc, ev["dx"], ev["dy"])
                    elif t == "key":
                        if ev["key"].startswith("c:") and send_unicode_char(ev["key"][2:], ev["pressed"]):
                            continue
                        k = str_to_key(ev["key"])
                        if k is None:
                            continue
                        if ev["pressed"]:
                            kc.press(k)
                            held_keys.add(k)
                        else:
                            kc.release(k)
                            held_keys.discard(k)
                if (repeat == 0 or n < repeat) and loop_delay > 0:
                    if not self._wait_until(time.perf_counter() + loop_delay):
                        return
        except Exception:
            err = traceback.format_exc()
            try:
                log_path = os.path.join(os.path.expanduser("~"), "macro_recorder_error.log")
                with open(log_path, "w", encoding="utf-8") as f:
                    f.write(err)
            except Exception:
                pass
            self.post(lambda e=err: messagebox.showerror(APP_TITLE, "การเล่นซ้ำผิดพลาด:\n\n" + e[-700:]))
        finally:
            # ปล่อยปุ่มที่ค้างอยู่ทั้งหมด กันคีย์/เมาส์ค้างเมื่อหยุดกลางคัน
            for k in held_keys:
                try:
                    kc.release(k)
                except Exception:
                    pass
            for b in held_btns:
                try:
                    mc.release(b)
                except Exception:
                    pass
            self.post(lambda: self._set_state("idle"))

    # ---------------------------------------------------------- file / misc
    def clear_events(self):
        if self.mode != "idle":
            return
        self.events = []
        self._refresh_log()
        self._refresh_stats()

    def save_file(self):
        if not self.events:
            messagebox.showinfo(APP_TITLE, "ยังไม่มีคำสั่งให้บันทึก")
            return
        path = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("Macro file", "*.json")], initialfile="my_macro.json")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "events": self.events}, f, ensure_ascii=False)

    def load_file(self):
        if self.mode != "idle":
            return
        path = filedialog.askopenfilename(filetypes=[("Macro file", "*.json")])
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            events = data["events"]
            assert isinstance(events, list)
        except Exception:
            messagebox.showerror(APP_TITLE, "ไฟล์ไม่ถูกต้อง")
            return
        self.events = events
        self._refresh_log()
        self._refresh_stats()

    def _on_close(self):
        self.stop_play.set()
        try:
            if self.mouse_listener:
                self.mouse_listener.stop()
            self.kb_listener.stop()
        except Exception:
            pass
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
