"""Global shortcut parsing and Win32 message handling, without registering a real hotkey."""
import ctypes
from ctypes import wintypes
import unittest
from unittest import mock

from global_hotkey import GlobalHotkey


class GlobalHotkeyTests(unittest.TestCase):
    def test_gui_reexports_hotkey_class(self):
        from genshin_gui import GlobalHotkey as GuiHotkey
        self.assertIs(GuiHotkey, GlobalHotkey)

    def test_parse_normalizes_aliases_and_numpad_plus(self):
        for text, expected in [
            ("Control + CTRL + Alt + l", (3, ord("L"), "Ctrl+Alt+L")),
            ("Shift＋Num+", (4, 0x6B, "Shift+Num+")),
            ("+", (0, 0x6B, "Num+")),
            ("F24", (0, 0x87, "F24")),
        ]:
            with self.subTest(text=text):
                self.assertEqual(GlobalHotkey.parse(text), expected)

    def test_parse_rejects_invalid_combinations(self):
        for text in ("", "Ctrl+Shift", "A+B", "F25"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                GlobalHotkey.parse(text)

    def test_message_loop_dispatches_only_the_registered_hotkey(self):
        callback = mock.Mock()
        hotkey = GlobalHotkey("Ctrl+F8", callback)
        hotkey.modifiers, hotkey.vk, hotkey.normalized = hotkey.parse(hotkey.hotkey_text)
        messages = iter([(0x0400, hotkey.HOTKEY_ID), (hotkey.WM_HOTKEY, 0),
                         (hotkey.WM_HOTKEY, hotkey.HOTKEY_ID)])

        def get_message(pointer, *_):
            event = next(messages, None)
            if event is None:
                return 0
            message = ctypes.cast(pointer, ctypes.POINTER(wintypes.MSG)).contents
            message.message, message.wParam = event
            return 1

        with mock.patch("global_hotkey.ctypes.windll", create=True) as windll:
            user32 = windll.user32
            user32.RegisterHotKey.return_value = 1
            user32.GetMessageW.side_effect = get_message
            hotkey._run()

        user32.RegisterHotKey.assert_called_once_with(None, hotkey.HOTKEY_ID,
                                                     hotkey.MOD_NOREPEAT | 2, 0x77)
        callback.assert_called_once_with()
        user32.UnregisterHotKey.assert_called_once_with(None, hotkey.HOTKEY_ID)
        self.assertFalse(hotkey.registered)
