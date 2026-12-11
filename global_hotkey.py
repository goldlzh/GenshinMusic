"""Parse shortcuts and listen for global hotkey messages on Windows."""
import ctypes
from ctypes import wintypes
import threading


class GlobalHotkey:
    """基于 Windows RegisterHotKey 的全局快捷键，不依赖额外第三方库。"""

    MODIFIERS = {
        "ALT": 0x0001,
        "CTRL": 0x0002,
        "CONTROL": 0x0002,
        "SHIFT": 0x0004,
        "WIN": 0x0008,
        "WINDOWS": 0x0008,
    }
    SPECIAL_KEYS = {
        "SPACE": 0x20,
        "TAB": 0x09,
        "ENTER": 0x0D,
        "ESC": 0x1B,
        "ESCAPE": 0x1B,
        "INSERT": 0x2D,
        "DELETE": 0x2E,
        "HOME": 0x24,
        "END": 0x23,
        "PAGEUP": 0x21,
        "PAGEDOWN": 0x22,
    }
    # 常用标点使用 Windows 虚拟键码；名称形式可以避免“+”与组合键分隔符冲突。
    SYMBOL_KEYS = {
        "/": (0xBF, "/"),
        "SLASH": (0xBF, "/"),
        "-": (0xBD, "-"),
        "MINUS": (0xBD, "-"),
        "=": (0xBB, "="),
        "EQUAL": (0xBB, "="),
        "+": (0x6B, "Num+"),
        "PLUS": (0x6B, "Num+"),
        "*": (0x6A, "Num*"),
        "MULTIPLY": (0x6A, "Num*"),
        ",": (0xBC, ","),
        "COMMA": (0xBC, ","),
        ".": (0xBE, "."),
        "PERIOD": (0xBE, "."),
        ";": (0xBA, ";"),
        "SEMICOLON": (0xBA, ";"),
        "'": (0xDE, "'"),
        "QUOTE": (0xDE, "'"),
        "[": (0xDB, "["),
        "LBRACKET": (0xDB, "["),
        "]": (0xDD, "]"),
        "RBRACKET": (0xDD, "]"),
        "\\": (0xDC, "\\"),
        "BACKSLASH": (0xDC, "\\"),
        "`": (0xC0, "`"),
        "BACKTICK": (0xC0, "`"),
        "NUM/": (0x6F, "Num/"),
        "NUM*": (0x6A, "Num*"),
        "NUM-": (0x6D, "Num-"),
        "NUM+": (0x6B, "Num+"),
        "NUM.": (0x6E, "Num."),
    }
    HOTKEY_ID = 0x4A71
    WM_HOTKEY = 0x0312
    WM_QUIT = 0x0012
    MOD_NOREPEAT = 0x4000

    def __init__(self, hotkey_text, callback):
        self.hotkey_text = hotkey_text
        self.callback = callback
        self.thread = None
        self.thread_id = None
        self.ready = threading.Event()
        self.registered = False
        self.error_code = 0
        self.modifiers = 0
        self.vk = 0
        self.normalized = ""

    @classmethod
    def parse(cls, text):
        raw = text.strip().replace("＋", "+")
        # “+”本身表示主键；组合键中的加号请写成 Plus 或 Num+。
        if raw == "+":
            parts = ["NUM+"]
        else:
            upper_raw = raw.upper()
            # 保护 Num+，避免被作为组合键分隔符拆开。
            protected = upper_raw.replace("NUM+", "NUMPLUS")
            parts = [p.strip() for p in protected.split("+") if p.strip()]
            parts = ["NUM+" if p == "NUMPLUS" else p for p in parts]
        if not parts:
            raise ValueError("快捷键不能为空")
        modifiers = 0
        modifier_names = []
        main_key = None
        vk = None
        for part in parts:
            if part in cls.MODIFIERS:
                modifiers |= cls.MODIFIERS[part]
                canonical = "Ctrl" if part in ("CTRL", "CONTROL") else (
                    "Alt" if part == "ALT" else ("Shift" if part == "SHIFT" else "Win")
                )
                if canonical not in modifier_names:
                    modifier_names.append(canonical)
                continue
            if main_key is not None:
                raise ValueError("快捷键只能包含一个主按键")
            if len(part) == 1 and ("A" <= part <= "Z" or "0" <= part <= "9"):
                vk = ord(part)
                main_key = part
            elif part.startswith("F") and part[1:].isdigit() and 1 <= int(part[1:]) <= 24:
                vk = 0x70 + int(part[1:]) - 1
                main_key = part
            elif part in cls.SPECIAL_KEYS:
                vk = cls.SPECIAL_KEYS[part]
                main_key = "Esc" if part in ("ESC", "ESCAPE") else part.title()
            elif part in cls.SYMBOL_KEYS:
                vk, main_key = cls.SYMBOL_KEYS[part]
            else:
                raise ValueError(f"不支持的按键：{part}")
        if main_key is None:
            raise ValueError("请指定主按键，例如 F8、/、Num+ 或 Ctrl+Alt+L")
        normalized = "+".join(modifier_names + [main_key])
        return modifiers, vk, normalized

    def start(self):
        self.modifiers, self.vk, self.normalized = self.parse(self.hotkey_text)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        self.ready.wait(timeout=1.0)
        return self.registered

    def stop(self):
        if self.thread_id:
            ctypes.windll.user32.PostThreadMessageW(self.thread_id, self.WM_QUIT, 0, 0)
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=1.0)

    def _run(self):
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self.thread_id = kernel32.GetCurrentThreadId()
        flags = self.modifiers | self.MOD_NOREPEAT
        self.registered = bool(user32.RegisterHotKey(None, self.HOTKEY_ID, flags, self.vk))
        if not self.registered:
            self.error_code = ctypes.get_last_error()
            self.ready.set()
            return
        self.ready.set()
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == self.WM_HOTKEY and msg.wParam == self.HOTKEY_ID:
                    self.callback()
        finally:
            user32.UnregisterHotKey(None, self.HOTKEY_ID)
            self.registered = False
