"""Key availability affects mapping, recommendations, live ownership and saved UI state."""
import unittest
from unittest import mock
from types import SimpleNamespace
import tkinter as tk
import mido
from midi_engine import (ALL_KEYS, KEY_ROWS, NOTE_MAP, MidiNote, map_note,
                         normalize_available_keys, find_best_transpose, count_playable,
                         finalize_notes, build_schedule, sustained_note_flags, build_unavailable_notes)
from live_midi import LiveSettings, LiveNoteState
from performance_view import COLORS
import genshin_gui as gui
from test_song_memory import AppMemoryTests as AppFixture
from test_live_gui import FakeLive


def note(pitch, start=0, melody=True):
    return MidiNote(start, start + 2, pitch, 0, 0, melody, start + 3)


class AvailableKeysTests(unittest.TestCase):
    def test_missing_and_empty_settings_are_distinct_and_normalized(self):
        self.assertEqual(normalize_available_keys(), ALL_KEYS)
        self.assertEqual(normalize_available_keys([]), frozenset())
        self.assertEqual(normalize_available_keys(['q', 'A', 'bad', 12]), frozenset('QA'))
        keys = {'A'}
        settings = LiveSettings(available_keys=keys)
        keys.add('Q')
        self.assertEqual(settings.available_keys, frozenset('A'))

    def test_default_mapping_preserves_every_legacy_midi_pitch(self):
        for pitch in range(128):
            folded = pitch
            while folded > 83: folded -= 12
            while folded < 48: folded += 12
            for fold in (False, True):
                expected = pitch if pitch in NOTE_MAP else folded if fold and folded in NOTE_MAP else None
                self.assertEqual(map_note(pitch, fold), expected, (pitch, fold))

    def test_two_rows_and_sparse_keys_only_fold_to_enabled_same_pitch_class(self):
        upper = frozenset(KEY_ROWS[0] + KEY_ROWS[1])
        for low, middle in zip(KEY_ROWS[2], KEY_ROWS[1]):
            pitch = next(p for p, k in NOTE_MAP.items() if k == low)
            self.assertIsNone(map_note(pitch, False, upper))
            self.assertEqual(NOTE_MAP[map_note(pitch, True, upper)], middle)
        self.assertEqual(map_note(48, True, {'Q'}), 72)
        self.assertEqual(map_note(60, True, {'Z', 'Q'}), 48)  # equal distance prefers lower
        self.assertIsNone(map_note(60, False, {'Z', 'Q'}))
        self.assertIsNone(map_note(62, True, {'Z', 'Q'}))
        self.assertIsNone(map_note(61, True, ALL_KEYS))

    def test_recommendation_and_counts_use_enabled_keys(self):
        tagged = [note(60)]
        self.assertEqual(find_best_transpose(tagged, False), 0)
        for fold in (False, True):
            self.assertEqual(find_best_transpose(tagged, fold, {'Q'}), 12)
        self.assertEqual(count_playable([note(48), note(60, melody=False)], 0, False, {'A'}), (0, 1))
        self.assertEqual(count_playable([note(48), note(60, melody=False)], 0, True, {'A'}), (1, 1))

    def test_empty_selection_cannot_play_or_propose_spurious_transpose(self):
        tagged = [note(60), note(72)]
        for fold in (False, True):
            self.assertEqual(find_best_transpose(tagged, fold, set()), 0)
            self.assertEqual(finalize_notes(tagged, 0, fold, log=lambda _: None, available_keys=set()), [])
        live = LiveNoteState(LiveSettings(available_keys=set(), merge=False))
        self.assertEqual(live.feed(mido.Message('note_on', note=60, velocity=100), 0), [])

    def test_disabled_and_duplicate_keys_do_not_create_long_chords(self):
        tagged = [note(48, melody=False), note(60, melody=False), note(64, melody=False)]
        self.assertEqual(sustained_note_flags(tagged, 'chord', 0, True, {'A'}), [False, False, False])
        playable = finalize_notes(tagged, 0, True, log=lambda _: None, duration_mode='chord', available_keys={'A'})
        schedule = build_schedule(playable)
        self.assertEqual([(n.key, n.end - n.start) for n in schedule], [('A', .04)])
        playable = finalize_notes(tagged, 0, True, log=lambda _: None, duration_mode='chord', available_keys={'A', 'D'})
        self.assertTrue(all(n.sustained for n in playable))

    def test_red_notes_explain_disabled_keys(self):
        tagged = [note(60), note(62, .5)]
        playable = finalize_notes(tagged, 0, False, log=lambda _: None, available_keys={'A'})
        missing = build_unavailable_notes(tagged, 0, False, playable, available_keys={'A'})
        self.assertEqual([(n.pitch, n.reason) for n in missing], [(62, '对应琴键已禁用')])

    def test_custom_fold_preserves_live_note_ownership_and_release(self):
        state = LiveNoteState(LiveSettings(merge=False, available_keys={'Q'}))
        self.assertEqual(state.feed(mido.Message('note_on', note=48, velocity=100), 0), [('down', 'Q')])
        self.assertEqual(state.feed(mido.Message('note_on', note=60, velocity=100, channel=1), .001), [])
        self.assertEqual(state.feed(mido.Message('note_on', note=62, velocity=100), .15), [])
        self.assertEqual(state.feed(mido.Message('note_off', note=48), .2), [])
        self.assertEqual(state.feed(mido.Message('note_off', note=60, channel=1), .3), [('up', 'Q')])


class AvailableKeysGuiTests(unittest.TestCase):
    setUp = AppFixture.setUp
    close_root = AppFixture.close_root
    read_saved = AppFixture.read_saved

    def click_key(self, key, view=None):
        view = view or self.app.visual_view
        view.update_state(self.app.visual_snapshot, force=True)
        x1, y1, x2, y2 = view.keyboard_canvas.coords(view._key_items[key][0])
        return view._on_key_click(SimpleNamespace(x=(x1 + x2) / 2, y=(y1 + y2) / 2))

    def open_hidden_visual(self):
        window = tk.Toplevel(self.root)
        window.withdraw()
        with mock.patch.object(gui.tk, 'Toplevel', return_value=window):
            self.app._open_visual_window()
        return self.app.floating_visual

    def test_parameter_button_focuses_inline_keyboard_without_popup_or_setting_change(self):
        self.app.main_tabs.select(1)
        with mock.patch.object(gui.tk, 'Toplevel') as popup:
            self.app.available_keys_btn.invoke()
            popup.assert_not_called()
        self.assertEqual(self.app.main_tabs.select(), str(self.app.visual_view))
        self.assertEqual(self.app.available_keys, ALL_KEYS)
        self.assertEqual(len(self.app.visual_view._key_items), 21)
        self.assertNotIn('available_keys', self.read_saved()['settings'])

    def test_apply_recomputes_song_and_persists_across_song_memory(self):
        self.app._remember_manually()
        self.app.key_preset_buttons['仅中高音'].invoke()
        expected = frozenset(KEY_ROWS[0] + KEY_ROWS[1])
        self.assertEqual(self.app.available_keys, expected)
        self.assertEqual(set(self.read_saved()['settings']['available_keys']), expected)
        self.assertEqual(set(self.app._load_label_store()['settings']['available_keys']), expected)
        self.assertIn('14/21', self.app.available_keys_btn['text'])
        self.assertTrue(set(n.key for n in self.app.cached_notes) <= expected)
        self.app._analyze_song('B.mid')
        self.app._analyze_song('A.mid')
        self.app._restore_memory()
        self.assertEqual(self.app.available_keys, expected)
        self.assertEqual(self.app._live_settings().available_keys, expected)

    def test_apply_stops_live_session_and_reconnect_uses_new_snapshot(self):
        self.app.live_device_var.set('Test keyboard')
        with mock.patch.object(gui, 'LiveMidiInput', FakeLive), mock.patch.object(self.app, '_refresh_midi_ports', return_value=['Test keyboard']):
            self.app._start_live(delay=0)
            previous = self.app.live_input
            self.click_key('Q')
            self.assertTrue(previous.stopped.is_set())
            self.assertIsNone(self.app.live_input)
            self.app._start_live(delay=0)
            self.assertEqual(self.app.live_input.settings.available_keys, ALL_KEYS - {'Q'})

    def test_apply_cancels_pending_song_start_and_empty_selection_blocks_live(self):
        self.app._start_playback(start_ratio=0, countdown=5)
        self.app.key_preset_buttons['清空'].invoke()
        self.assertFalse(self.app.session_active)
        self.assertIsNone(self.app._pending_start)
        self.assertTrue(self.app.countdown_abort.is_set())
        self.assertEqual(self.app.cached_notes, [])
        self.assertEqual(self.read_saved()['settings']['available_keys'], [])
        with mock.patch.object(gui, 'LiveMidiInput') as constructor:
            self.app._start_live()
            constructor.assert_not_called()

    def test_save_failure_keeps_previous_selection(self):
        with mock.patch.object(self.app, '_save_label_store', return_value=False):
            self.click_key('Q')
        self.assertEqual(self.app.available_keys, ALL_KEYS)
        self.assertEqual(self.app.visual_view.available_keys, ALL_KEYS)
        rect, _ = self.app.visual_view._key_items['Q']
        self.assertEqual(self.app.visual_view.keyboard_canvas.itemcget(rect, 'fill'), COLORS['key'])
        self.assertNotIn('available_keys', self.app.label_store['settings'])

    def test_region_recommendation_receives_enabled_keys(self):
        self.app._apply_available_keys({'A', 'S'})
        selected = [note(61), note(63, 1)]
        with mock.patch.object(gui, 'find_best_transpose', wraps=find_best_transpose) as find:
            self.app._update_suggestions(region_notes=selected)
        self.assertEqual(find.call_count, 2)
        for call in find.call_args_list:
            self.assertEqual(call.args[0], selected)
            self.assertEqual(call.args[2], frozenset('AS'))
        self.assertEqual(self.app.suggested_offset, -1)


    def test_click_releases_playback_and_synchronizes_both_views_and_saved_state(self):
        floating = self.open_hidden_visual()
        self.app._start_playback(start_ratio=0, countdown=0)
        old_player = self.app.player
        with mock.patch.object(self.app.visual_view, 'on_seek') as seek:
            self.click_key('Q')
            seek.assert_not_called()
        self.assertTrue(old_player.stopped)
        self.assertIsNone(self.app.player)
        self.assertFalse(self.app.session_active)
        self.assertEqual(set(self.read_saved()['settings']['available_keys']), ALL_KEYS - {'Q'})
        for view in (self.app.visual_view, floating):
            self.assertEqual(view.available_keys, ALL_KEYS - {'Q'})
            self.assertEqual(view.keyboard_canvas.itemcget(view._key_items['Q'][0], 'fill'), COLORS['key_disabled'])
        self.click_key('Q', floating)
        self.assertEqual(self.app.available_keys, ALL_KEYS)
        self.assertEqual(self.app.visual_view.available_keys, ALL_KEYS)
        self.click_key('U', floating)
        self.app._close_visual_window()
        self.assertEqual(self.open_hidden_visual().available_keys, ALL_KEYS - {'U'})

    def test_real_canvas_click_can_reenable_a_key_with_empty_selection_and_no_song(self):
        self.app.key_preset_buttons['清空'].invoke()
        self.app.tagged = None
        self.app._set_visual_schedule([], title='', detail='')
        # Exercise the real Tk canvas binding in an invisible mapped window.
        for callback in self.root.tk.call('after', 'info'):
            self.root.after_cancel(callback)
        self.root.attributes('-alpha', 0.0)
        self.root.overrideredirect(True)
        self.root.deiconify()
        view = self.app.visual_view
        canvas = view.keyboard_canvas
        enabled = set()
        for width, height, key in ((1000, 980, 'A'), (820, 900, 'Z'), (1264, 980, 'U')):
            with self.subTest(width=width, height=height, key=key):
                self.root.geometry(f'{width}x{height}+0+0')
                self.root.update()
                view.update_state(self.app.visual_snapshot, force=True)
                self.assertTrue(canvas.winfo_ismapped())
                self.assertGreaterEqual(canvas.winfo_height(), 66)
                x1, y1, x2, y2 = canvas.coords(view._key_items[key][0])
                self.assertLessEqual(y2, canvas.winfo_height())
                with mock.patch.object(gui, 'pydirectinput') as keyboard:
                    canvas.event_generate('<Button-1>', x=round((x1 + x2) / 2), y=round((y1 + y2) / 2))
                    self.root.update()
                    enabled.add(key)
                    self.assertEqual(self.app.available_keys, enabled)
                    self.assertEqual(set(self.read_saved()['settings']['available_keys']), enabled)
                    self.assertEqual(canvas.itemcget(view._key_items[key][0], 'fill'), COLORS['key'])
                    self.assertEqual(keyboard.mock_calls, [])


del AppFixture
