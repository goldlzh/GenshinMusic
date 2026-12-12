"""Hidden Tk interaction and editor/library integration tests. No game input."""
from dataclasses import replace
from pathlib import Path
import tempfile
from types import SimpleNamespace
import tkinter as tk
from tkinter import ttk
import unittest
from unittest import mock

import genshin_gui as gui
import test_song_memory as memory_tests
from midi_document import MidiDocument
import midi_editor as editor_ui
from midi_editor import MidiEditorWindow
from test_midi_document import fixture, absolute


class MidiEditorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='midi-editor-test-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.original = self.base / 'original.mid'
        fixture().save(self.original)
        self.original_bytes = self.original.read_bytes()
        self.doc = MidiDocument.load(self.original)
        self.root = tk.Tk()
        self.root.withdraw()
        self.editor = MidiEditorWindow(self.root, self.doc, save_directory=self.base, visible=False)
        # Native Tk layout and bindings, with an entirely transparent test window.
        self.editor.attributes('-alpha', 0.0)
        self.editor.deiconify()
        self.root.update()
        self.addCleanup(self.close)
        self.on_error = mock.patch.object(editor_ui.messagebox, 'showerror')
        self.error = self.on_error.start()
        self.addCleanup(self.on_error.stop)

    def close(self):
        self.editor.dispose()
        for callback in self.root.tk.call('after', 'info'):
            self.root.after_cancel(callback)
        self.root.destroy()

    def update(self):
        self.root.update()

    def note(self, pitch=60):
        return next(n for n in self.doc.notes.values() if n.pitch == pitch)

    def event(self, tick, pitch, state=0):
        return SimpleNamespace(x=self.editor._x(tick) - self.editor.canvas.canvasx(0),
                               y=(127 - pitch + .5) * self.editor.row_height - self.editor.canvas.canvasy(0),
                               state=state)

    def test_drag_previews_then_commits_once_and_undo_restores_original(self):
        e, before = self.editor, dict(self.doc.notes)
        note = self.note()
        start = self.event(note.start + 80, note.pitch)
        e.canvas.event_generate('<ButtonPress-1>', x=round(start.x), y=round(start.y))
        for shift in (30, 80, 160, 240):
            position = self.event(note.start + 80 + shift, note.pitch + 2)
            e.canvas.event_generate('<B1-Motion>', x=round(position.x), y=round(position.y), state=256)
        self.assertEqual(self.doc.notes, before)
        self.assertFalse(self.doc.dirty)
        e.canvas.event_generate('<ButtonRelease-1>', x=round(position.x), y=round(position.y))
        self.assertEqual(self.doc.notes[note.id], replace(note, start=360, end=840, pitch=62))
        self.assertEqual(len(self.doc._undo), 1)
        e.undo()
        self.assertEqual(self.doc.notes, before)
        e.redo()
        self.assertEqual(self.doc.notes[note.id].pitch, 62)

    def test_resize_changes_end_only_and_escape_cancels_preview(self):
        e, note = self.editor, self.note()
        start = self.event(note.end, note.pitch)
        start.x -= 2
        e._press(start)
        self.assertEqual(e._drag['mode'], 'resize')
        end = SimpleNamespace(x=start.x + 36, y=start.y, state=0)
        e._motion(end)
        e.cancel_interaction()
        self.assertEqual(self.doc.notes[note.id], note)
        self.assertFalse(self.doc.can_undo)
        e._press(start)
        e._motion(end)
        e._release(end)
        self.assertEqual(self.doc.notes[note.id], replace(note, end=840))

    def test_marquee_control_selection_and_delete_undo(self):
        e = self.editor
        e._press(self.event(0, 67))
        e._motion(self.event(500, 59))
        e._release(self.event(500, 59))
        self.assertEqual({self.doc.notes[i].pitch for i in e.selected}, {60, 64})
        self.update()
        note = self.note()
        e._press(self.event(note.start + 80, note.pitch, state=4))
        e._release()
        self.assertEqual({self.doc.notes[i].pitch for i in e.selected}, {64})
        e.delete()
        self.assertEqual({n.pitch for n in self.doc.notes.values()}, {60, 36})
        e.undo()
        self.assertEqual({n.pitch for n in self.doc.notes.values()}, {60, 64, 36})

    def test_double_click_empty_adds_snapped_note_without_altering_other_notes(self):
        e, before = self.editor, dict(self.doc.notes)
        e._double_click(self.event(810, 69))
        new = self.doc.notes[next(iter(e.selected))]
        self.assertEqual((new.start, new.end, new.pitch), (840, 960, 69))
        self.assertEqual({i: self.doc.notes[i] for i in before}, before)
        self.update()
        count = len(self.doc.notes)
        e._double_click(self.event(880, 69))
        self.assertEqual(len(self.doc.notes), count)

    def test_ruler_drag_selects_half_open_region_and_only_that_region_transposes(self):
        e, drum = self.editor, self.note(36)
        def ruler(tick):
            return SimpleNamespace(x=e._x(tick) - e.canvas.canvasx(0))
        e._ruler_press(ruler(360))
        e._ruler_motion(ruler(120))
        e._ruler_release(ruler(120))
        self.assertEqual(e.region, (120, 360))
        self.assertEqual(e.cursor_tick, 120)
        self.assertEqual((e.region_start_var.get(), e.region_end_var.get()), ('1.25', '1.75'))
        self.assertEqual({self.doc.notes[i].pitch for i in e.selected}, {60, 64})
        e.transpose(12)
        self.assertEqual({n.pitch for n in self.doc.notes.values()}, {72, 76, 36})
        self.assertEqual(self.doc.notes[drum.id], drum)
        self.assertEqual(len(self.doc._undo), 1)

    def test_track_filter_region_copy_paste_and_counts(self):
        e = self.editor
        e.track_var.set(next(label for label, track in e._track_values.items() if track == 2))
        e._track_changed()
        self.update()
        self.assertEqual(e.channel_var.get(), '10')
        self.assertEqual(set(e.drawn_notes), {self.note(36).id})
        e.region_start_var.set('1')
        e.region_end_var.set('3')
        e.select_region()
        self.assertEqual(e.selected, {self.note(36).id})
        e.copy()
        e.cursor_tick = 2400
        e.paste()
        pasted = self.doc.notes[next(iter(e.selected))]
        self.assertEqual((pasted.track, pasted.channel, pasted.start, pasted.end), (2, 9, 2400, 2520))
        self.assertIn('2 音', e.track_var.get())
        e.undo()
        self.assertIn('1 音', e.track_var.get())

    def test_single_note_properties_and_invalid_input_leave_document_unchanged(self):
        e, note = self.editor, self.note()
        e.selected = {note.id}
        e._changed()
        for var, value in ((e.pitch_var, '67'), (e.start_var, '4.5'), (e.duration_var, '2.25'), (e.velocity_var, '43')):
            var.set(value)
        e.apply_properties()
        self.assertEqual(self.doc.notes[note.id], replace(note, pitch=67, start=1680, end=2760, velocity=43))
        saved = dict(self.doc.notes)
        for var, value in ((e.pitch_var, '128'), (e.start_var, 'nan'), (e.duration_var, '0')):
            e._changed()
            var.set(value)
            e.apply_properties()
            self.assertEqual(self.doc.notes, saved)
        self.assertEqual(self.error.call_count, 3)

    def test_entry_shortcuts_do_not_delete_or_select_notes(self):
        e = self.editor
        entry = ttk.Entry(e)
        with mock.patch.object(e, 'focus_get', return_value=entry):
            action = mock.Mock()
            self.assertIsNone(e._shortcut(action))
            action.assert_not_called()
            self.assertEqual(e._shortcut(action, anywhere=True), 'break')
            action.assert_called_once()
        entry.destroy()

    def test_save_defaults_to_copy_and_subsequent_save_uses_export_path(self):
        e = self.editor
        target = self.base / 'original-编辑.mid'
        e.selected = {self.note().id}
        e.transpose(2)
        callback = e.on_saved = mock.Mock()
        with mock.patch.object(editor_ui.filedialog, 'asksaveasfilename', return_value=str(target)) as dialog:
            self.assertTrue(e.save())
            self.assertEqual(e.export_path, target)
            e.transpose(1)
            self.assertTrue(e.save())
            dialog.assert_not_called()
        self.assertFalse(self.doc.dirty)
        self.assertEqual(self.original.read_bytes(), self.original_bytes)
        self.assertEqual(absolute(MidiDocument.load(target).to_midi()), absolute(self.doc.to_midi()))
        self.assertEqual(callback.call_count, 2)
        self.assertEqual(callback.call_args_list[0].args, (target, self.original))
        self.assertEqual(callback.call_args_list[1].args, (target, target))

    def test_cancel_save_failure_and_close_cancel_keep_edits(self):
        e = self.editor
        e.select_all()
        e.transpose(1)
        with mock.patch.object(editor_ui.filedialog, 'asksaveasfilename', return_value=''):
            self.assertFalse(e.save_as())
        with mock.patch.object(self.doc, 'save', side_effect=PermissionError('locked')):
            self.assertFalse(e._save_to(self.base / 'locked.mid'))
            with mock.patch.object(editor_ui.messagebox, 'askyesnocancel', return_value=True):
                self.assertFalse(e.confirm_close())
        with mock.patch.object(editor_ui.messagebox, 'askyesnocancel', return_value=None):
            self.assertFalse(e.request_close())
        self.assertFalse(e._closed)
        self.assertTrue(self.doc.dirty)
        self.assertEqual(self.original.read_bytes(), self.original_bytes)

    def test_open_another_file_prompts_and_resets_history_only_after_confirmation(self):
        e = self.editor
        e.select_all()
        e.transpose(1)
        with mock.patch.object(editor_ui.filedialog, 'askopenfilename', return_value=str(self.original)):
            with mock.patch.object(editor_ui.messagebox, 'askyesnocancel', return_value=None):
                e.open_file()
                self.assertIs(e.document, self.doc)
            with mock.patch.object(editor_ui.messagebox, 'askyesnocancel', return_value=False):
                e.open_file()
        self.assertIsNot(e.document, self.doc)
        self.assertFalse(e.document.can_undo)
        self.assertFalse(e.document.dirty)
        self.assertFalse(e.clipboard)
        self.assertIsNone(e.export_path)

    def test_viewport_culls_notes_without_missing_a_long_crossing_note(self):
        e = self.editor
        long_note = self.doc.add(1, 0, 60, 0, 200000)
        for tick in range(0, 50000, 100):
            self.doc.add(1, 0, 60, tick, 20)
        # End-prefix index must not draw all short notes preceding the viewport.
        visible = e._visible_notes(60000, 65000, 60, 60)
        self.assertEqual({n.id for n in visible}, {long_note})
        e._changed()
        self.update()
        self.assertLess(len(e.drawn_notes), 100)

    def test_reopen_same_file_after_save_prompt_loads_the_just_saved_version(self):
        e = self.editor
        target = self.base / 'edited.mid'
        self.assertTrue(e._save_to(target))
        e.select_all()
        e.transpose(2)
        expected = {n.pitch for n in e.document.notes.values()}
        with mock.patch.object(editor_ui.filedialog, 'askopenfilename', return_value=str(target)), \
             mock.patch.object(editor_ui.messagebox, 'askyesnocancel', return_value=True):
            e.open_file()
        self.assertEqual({n.pitch for n in e.document.notes.values()}, expected)
        self.assertFalse(e.document.dirty)
        self.assertFalse(e.document.can_undo)

    def test_controls_fit_at_minimum_window_size_and_canvas_remains_usable(self):
        e = self.editor
        e.geometry('900x520')
        self.update()
        clipped = []
        def visit(widget):
            for child in widget.winfo_children():
                if child.winfo_class() in ('TButton', 'TEntry', 'TCombobox', 'TSpinbox'):
                    self.assertTrue(child.winfo_ismapped(), str(child))
                    self.assertGreaterEqual(child.winfo_width(), child.winfo_reqwidth(), str(child))
                    if child.winfo_ismapped() and (child.winfo_rootx() < e.winfo_rootx() or
                        child.winfo_rootx() + child.winfo_width() > e.winfo_rootx() + e.winfo_width()):
                        clipped.append(child.winfo_class())
                visit(child)
        visit(e)
        self.assertEqual(clipped, [])
        self.assertGreater(e.canvas.winfo_height(), 170)
        self.assertGreater(e.canvas.winfo_width(), 700)


class EditorIntegrationTests(unittest.TestCase):
    def setUp(self):
        memory_tests.AppMemoryTests.setUp(self)
        self.addCleanup(self.close_editor)
        factory = mock.patch.object(gui, 'MidiEditorWindow', side_effect=lambda root, doc, **kwargs:
                                    MidiEditorWindow(root, doc, visible=False, **kwargs))
        self.factory = factory.start()
        self.addCleanup(factory.stop)

    def close_root(self):
        memory_tests.AppMemoryTests.close_root(self)

    def close_editor(self):
        if self.app.midi_editor:
            self.app._closing = True
            self.app.midi_editor.dispose()

    def test_open_uses_selected_song_stops_playback_and_unregisters_hotkeys(self):
        app = self.app
        app._select_in_combo('B.mid')
        manager = mock.Mock()
        app.hotkey_managers['stop'] = manager
        with mock.patch.object(app, '_on_stop', wraps=app._on_stop) as stop:
            app._open_midi_editor()
            stop.assert_called_once()
        manager.stop.assert_called_once()
        self.assertFalse(app.hotkey_managers)
        self.assertEqual(app.midi_editor.document.path.name, 'B.mid')
        self.assertTrue(app._live_auto_suspended)
        self.assertFalse(app._activate_hotkey('stop', '-', save=True))
        with mock.patch.object(app, '_on_play_pause') as play:
            app._handle_hotkey_action('play')
            play.assert_not_called()
        with mock.patch.object(app.midi_editor, 'deiconify'), mock.patch.object(app.midi_editor, 'lift'):
            app._open_midi_editor()
        self.factory.assert_called_once()
        app._activate_all_hotkeys.reset_mock()
        app.midi_editor.dispose()
        self.assertIsNone(app.midi_editor)
        app._activate_all_hotkeys.assert_called_once()

    def test_save_into_library_refreshes_selects_and_parses_new_copy(self):
        app = self.app
        app._select_in_combo('A.mid')
        app.search_var.set('A.mid')
        original = (self.base / 'songs' / 'A.mid').read_bytes()
        old_labels = list(app._current_labels())
        app._open_midi_editor()
        e = app.midi_editor
        e.select_all()
        e.transpose(1)
        target = self.base / 'songs' / 'Edited.mid'
        self.assertTrue(e._save_to(target))
        self.assertEqual(app.current_song_name, 'Edited.mid')
        self.assertEqual(app.song_combo.get(), 'Edited.mid')
        self.assertIn('Edited.mid', app.all_songs)
        self.assertIsNotNone(app.info)
        self.assertEqual(app.search_var.get(), '')
        self.assertEqual((self.base / 'songs' / 'A.mid').read_bytes(), original)
        self.assertEqual(app.label_store['songs'][app._song_key('A.mid')]['labels'], old_labels)

    def test_main_close_cancel_preserves_window_and_periodic_callbacks(self):
        app = self.app
        app._open_midi_editor()
        with mock.patch.object(app.midi_editor, 'confirm_close', return_value=False), \
             mock.patch.object(self.root, 'after_cancel') as cancel:
            app._on_close()
        self.assertFalse(app._closing)
        self.assertIsNotNone(app.midi_editor)
        cancel.assert_not_called()

    def test_main_close_confirm_does_not_reactivate_hotkeys(self):
        app = self.app
        app._open_midi_editor()
        app._activate_all_hotkeys.reset_mock()
        with mock.patch.object(self.root, 'after') as later:
            app._on_close()
        self.assertTrue(app._closing)
        self.assertIsNone(app.midi_editor)
        app._activate_all_hotkeys.assert_not_called()
        later.assert_called_once_with(200, self.root.destroy)
