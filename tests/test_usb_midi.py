import ctypes
import unittest
from unittest.mock import Mock, call, patch

from usb_midi import WindowsMidiPort, decode_short_message


class WindowsMidiTests(unittest.TestCase):
    def test_decode_short_message_uses_only_channel_message_bytes(self):
        with patch('usb_midi.mido.Message.from_bytes') as from_bytes:
            self.assertIs(decode_short_message(0xFF40D2), from_bytes.return_value)
            from_bytes.assert_called_once_with([0xD2, 0x40])
            self.assertIsNone(decode_short_message(0x7F))
            self.assertIsNone(decode_short_message(0xF0))
            self.assertEqual(from_bytes.call_count, 1)

    def open_port(self):
        backend = Mock()
        # The mock WinMM API never invokes the callback, so a portable ctypes
        # callback is sufficient on hosts without WINFUNCTYPE.
        with patch.object(ctypes, 'WINFUNCTYPE', ctypes.CFUNCTYPE, create=True):
            port = WindowsMidiPort(backend, 0, Mock())
        backend.api.reset_mock()
        return port, backend.api

    def test_close_reports_every_status_and_only_runs_once(self):
        port, api = self.open_port()
        api.midiInStop.return_value = 5
        api.midiInReset.return_value = 8
        api.midiInClose.return_value = 65
        with self.assertLogs('usb_midi', level='WARNING') as logs:
            port.close()
            port.close()
        self.assertEqual(api.mock_calls, [
            call.midiInStop(port.handle), call.midiInReset(port.handle), call.midiInClose(port.handle)])
        self.assertEqual([record.getMessage() for record in logs.records], [
            'midiInStop returned WinMM status 5',
            'midiInReset returned WinMM status 8',
            'midiInClose returned WinMM status 65'])

    def test_close_continues_after_os_error(self):
        port, api = self.open_port()
        api.midiInStop.side_effect = OSError('device disconnected')
        api.midiInReset.return_value = api.midiInClose.return_value = 0
        with self.assertLogs('usb_midi', level='ERROR') as logs:
            port.close()
        self.assertIn('midiInStop', logs.records[0].getMessage())
        api.midiInReset.assert_called_once_with(port.handle)
        api.midiInClose.assert_called_once_with(port.handle)
