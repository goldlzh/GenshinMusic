"""Temporary MIDI copies, persistent family links, popup selection and rename."""
import copy
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

import genshin_gui as gui
import test_song_memory as memory_tests
from midi_editor import MidiEditorWindow
from song_library import (song_key, related_versions, link_edited_version, copy_destination,
                          rename_filename, renamed_song_store)


class VersionDataTests(unittest.TestCase):
    def test_groups_follow_actual_save_history_not_similar_names(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            names = ['A.mid', 'A-编辑.mid', 'My arrangement.mid', 'A remix.mid', 'B.mid']
            store = {}
            link_edited_version(store, root, root / names[0], root / names[1])
            link_edited_version(store, root, root / names[1], root / names[2])
            self.assertEqual(related_versions(names, store, 'A.mid'), names[:3])
            self.assertEqual(related_versions(list(reversed(names)), store, 'My arrangement.mid'), list(reversed(names[:3])))
            self.assertEqual(related_versions(names, store, 'A remix.mid'), [])
            self.assertEqual(related_versions(names, store, None), [])
            self.assertEqual(related_versions(['A.mid'], store, 'A.mid'), [])

    def test_external_source_reopens_into_same_family_after_json_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            songs, external = root / 'songs', root / 'external'
            store = {}
            first = link_edited_version(store, songs, external / 'source.mid', songs / 'one.mid')
            store = json.loads(json.dumps(store))
            second = link_edited_version(store, songs, external / 'source.mid', songs / 'two.mid')
            self.assertEqual(first, second)
            self.assertEqual(related_versions(['one.mid', 'two.mid', 'three.mid'], store, 'two.mid'), ['one.mid', 'two.mid'])
            self.assertNotIn(song_key('source.mid'), store['songs'])

    def test_renaming_preserves_family_memories_timestamps_and_other_songs(self):
        store = {'settings': {'play_hotkey': 'F7'}, 'songs': {
            song_key('A.mid'): {'file': 'A.mid', 'edit_group': 'family', 'added_at': 100, 'last_played_at': 200,
                               'labels': [{'id': 'verse', 'ratio': .3}],
                               'playback_memory': {'manual': {'channels': [0], 'play_range': {'start': .2, 'end': .9}}}},
            song_key('B.mid'): {'file': 'B.mid', 'edit_group': 'family'}}}
        before = copy.deepcopy(store)
        renamed = renamed_song_store(store, 'A.mid', '主歌.mid')
        expected = dict(before['songs'][song_key('A.mid')], file='主歌.mid')
        self.assertEqual(renamed['songs'][song_key('主歌.mid')], expected)
        self.assertEqual(store, before)
        self.assertEqual(related_versions(['B.mid', '主歌.mid'], renamed, '主歌.mid'), ['B.mid', '主歌.mid'])

    def test_copy_names_skip_existing_files_and_do_not_nest_edit_suffixes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertEqual(copy_destination(root, 'A.mid').name, 'A-编辑.mid')
            (root / 'A-编辑.mid').write_bytes(b'keep')
            (root / 'A-编辑(2).mid').write_bytes(b'also keep')
            self.assertEqual(copy_destination(root, 'A-编辑(2).mid').name, 'A-编辑(3).mid')
            self.assertEqual(copy_destination(root, 'A-编辑-编辑.mid').name, 'A-编辑(3).mid')
            self.assertEqual((root / 'A-编辑.mid').read_bytes(), b'keep')

    def test_filename_validation_keeps_midi_extensions_and_rejects_paths(self):
        self.assertEqual(rename_filename('A.MIDI', '新名'), '新名.MIDI')
        self.assertEqual(rename_filename('A.mid', 'new.midi'), 'new.midi')
        self.assertEqual(rename_filename('A.mid', 'a'), 'a.mid')
        for title in ('', '..', '.', '.mid', 'A.', '../A', 'x/y', 'x\\y', 'C:x', 'x\ny',
                      'a*', 'a?', 'NUL', 'CON.mid', 'COM1.mid', 'LPT2', 'a' * 256):
            with self.subTest(title=title), self.assertRaises(ValueError):
                rename_filename('A.mid', title)


class VersionAppTests(unittest.TestCase):
    def setUp(self):
        memory_tests.AppMemoryTests.setUp(self)
        self.addCleanup(self.close_editor)
        factory = mock.patch.object(gui, 'MidiEditorWindow', side_effect=lambda root, doc, **kwargs:
                                    MidiEditorWindow(root, doc, visible=False, **kwargs))
        factory.start()
        self.addCleanup(factory.stop)
        error = mock.patch.object(gui.messagebox, 'showerror')
        self.error = error.start()
        self.addCleanup(error.stop)

    def close_root(self):
        memory_tests.AppMemoryTests.close_root(self)

    def close_editor(self):
        if self.app.midi_editor:
            self.app._closing = True
            self.app.midi_editor.dispose()

    def version(self, source='A.mid', target='A-编辑.mid'):
        songs = self.base / 'songs'
        shutil.copy2(songs / source, songs / target)
        link_edited_version(self.app.label_store, songs, songs / source, songs / target)
        self.app._load_song_list()
        return songs / target

    def values(self):
        return list(self.app.song_combo['values'])

    def test_selected_song_shows_its_versions_x_restores_sorted_library_and_stays_cleared(self):
        app = self.app
        self.version()
        self.version(target='简化版.mid')
        app._select_in_combo('A.mid')
        self.assertEqual(set(self.values()), {'A.mid', 'A-编辑.mid', '简化版.mid'})
        self.assertEqual(str(app.version_clear_button['state']), 'normal')
        app._select_in_combo('简化版.mid')
        app.version_clear_button.invoke()
        self.assertEqual(self.values(), app.all_songs)
        self.assertEqual(app.song_combo.get(), '简化版.mid')
        app.sort_var.set('added')
        app._on_sort_change()
        app._load_song_list()
        self.assertEqual(self.values(), app.all_songs)
        self.assertEqual(str(app.version_clear_button['state']), 'disabled')
        app.song_combo.set('B.mid')
        app.song_combo.event_generate('<<ComboboxSelected>>')
        self.assertEqual(self.values(), app.all_songs)

    def test_family_keeps_chosen_sort_order_and_search_can_find_other_songs(self):
        app = self.app
        self.version()
        app.sort_var.set('added')
        app._on_sort_change()
        app._select_in_combo('A.mid')
        self.assertEqual(self.values(), [name for name in app.all_songs if name != 'B.mid'])
        app.search_var.set('B.mid')
        self.assertEqual(self.values(), ['B.mid'])
        self.assertEqual(str(app.version_clear_button['state']), 'disabled')
        app.search_var.set('A.mid')
        app._select_in_combo('A.mid')
        self.assertIn('A-编辑.mid', self.values())
        app.version_clear_button.invoke()
        self.assertEqual(app.search_var.get(), '')
        self.assertEqual(self.values(), app.all_songs)

    def test_refresh_falls_back_after_last_other_version_is_removed(self):
        app = self.app
        copy_path = self.version()
        app._select_in_combo('A.mid')
        copy_path.unlink()
        app._load_song_list()
        self.assertEqual(self.values(), app.all_songs)
        self.assertIsNone(app._version_focus)

    def test_default_save_builds_numbered_copies_keeps_original_and_restores_links_on_reload(self):
        app = self.app
        app._select_in_combo('A.mid')
        source = self.base / 'songs' / 'A.mid'
        original = source.read_bytes()
        app._open_midi_editor()
        editor = app.midi_editor
        editor.select_all()
        editor.transpose(1)
        self.assertTrue(editor.save())
        first = editor.document.path
        self.assertEqual(first.name, 'A-编辑.mid')
        self.assertEqual(set(self.values()), {'A.mid', 'A-编辑.mid'})
        first_bytes = first.read_bytes()
        editor.dispose()
        app._open_midi_editor()
        editor = app.midi_editor
        editor.select_all()
        editor.transpose(1)
        self.assertTrue(editor.save())
        self.assertEqual(editor.document.path.name, 'A-编辑(2).mid')
        self.assertEqual(first.read_bytes(), first_bytes)
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(set(self.values()), {'A.mid', 'A-编辑.mid', 'A-编辑(2).mid'})
        app.label_store = app._load_label_store()
        app._version_focus = None
        app._load_song_list()
        app._select_in_combo('A.mid')
        self.assertEqual(set(self.values()), {'A.mid', 'A-编辑.mid', 'A-编辑(2).mid'})

    def test_rename_current_song_retains_labels_parameters_and_version_family(self):
        app = self.app
        self.version()
        memory_tests.AppMemoryTests.customize(self)
        app._save_memory('manual', app._capture_memory())
        app._select_in_combo('A.mid')
        old = copy.deepcopy(app.label_store['songs'][song_key('A.mid')])
        content = (self.base / 'songs' / 'A.mid').read_bytes()
        self.assertTrue(app._rename_song_file('A.mid', '新曲名'))
        self.assertFalse((self.base / 'songs' / 'A.mid').exists())
        self.assertEqual((self.base / 'songs' / '新曲名.mid').read_bytes(), content)
        self.assertEqual(app.current_song_name, '新曲名.mid')
        self.assertEqual(app.visual_title, '新曲名.mid')
        self.assertEqual(app.current_song_key, song_key('新曲名.mid'))
        self.assertEqual(app.label_store['songs'][song_key('新曲名.mid')], dict(old, file='新曲名.mid'))
        self.assertEqual(app._load_label_store(), app.label_store)
        self.assertEqual(set(self.values()), {'新曲名.mid', 'A-编辑.mid'})
        self.assertEqual(app.transpose_var.get(), '0')
        self.assertEqual(app.speed_var.get(), 1.4)
        self.assertEqual(app.start_label_id, 'verse')

    def test_rename_export_while_editor_open_updates_save_path_and_never_recreates_old_name(self):
        app = self.app
        app._select_in_combo('A.mid')
        app._open_midi_editor()
        e = app.midi_editor
        e.select_all()
        e.transpose(1)
        self.assertTrue(e.save())
        old_path = e.export_path
        self.assertTrue(app._rename_song_file(old_path.name, '自定义版本'))
        new_path = (self.base / 'songs' / '自定义版本.mid').resolve()
        self.assertEqual(e.export_path, new_path)
        self.assertEqual(e.document.path, new_path)
        e.transpose(1)
        self.assertTrue(e.save())
        self.assertFalse(old_path.exists())
        self.assertEqual(set(self.values()), {'A.mid', '自定义版本.mid'})

    def test_rename_source_with_unsaved_editor_preserves_dirty_state_and_new_copy_family(self):
        app = self.app
        app._select_in_combo('A.mid')
        app._open_midi_editor()
        e = app.midi_editor
        e.select_all()
        e.transpose(1)
        self.assertTrue(app._rename_song_file('A.mid', '主歌'))
        self.assertTrue(e.document.dirty)
        self.assertIsNone(e.export_path)
        self.assertEqual(e.document.path.name, '主歌.mid')
        self.assertTrue(e.save())
        self.assertEqual(e.export_path.name, '主歌-编辑.mid')
        self.assertEqual(set(self.values()), {'主歌.mid', '主歌-编辑.mid'})

    def test_rename_collision_bad_path_and_config_failure_leave_files_and_metadata_untouched(self):
        app = self.app
        before = copy.deepcopy(app.label_store)
        source = (self.base / 'songs' / 'A.mid').read_bytes()
        target = (self.base / 'songs' / 'B.mid').read_bytes()
        for title in ('B.mid', '../A', 'CON'):
            self.assertFalse(app._rename_song_file('A.mid', title))
        with mock.patch.object(app, '_save_label_store', return_value=False):
            self.assertFalse(app._rename_song_file('A.mid', 'New'))
        self.assertEqual(app.label_store, before)
        self.assertEqual((self.base / 'songs' / 'A.mid').read_bytes(), source)
        self.assertEqual((self.base / 'songs' / 'B.mid').read_bytes(), target)
        self.assertFalse((self.base / 'songs' / 'New.mid').exists())
        self.assertEqual(app.current_song_name, 'A.mid')

    def test_case_only_rename_keeps_single_metadata_entry(self):
        app = self.app
        before = copy.deepcopy(app.label_store['songs'][song_key('A.mid')])
        self.assertTrue(app._rename_song_file('A.mid', 'a.mid'))
        self.assertEqual(app.label_store['songs'][song_key('a.mid')], dict(before, file='a.mid'))
        self.assertEqual(len(app.label_store['songs']), 2)
        self.assertIn('a.mid', [p.name for p in (self.base / 'songs').iterdir()])

    def test_rename_dialog_temporarily_unregisters_hotkeys_and_restores_after_cancel(self):
        app = self.app
        manager = mock.Mock()
        app.hotkey_managers['stop'] = manager
        def prompt(*args, **kwargs):
            self.assertTrue(app._renaming_song)
            self.assertFalse(app.hotkey_managers)
            self.assertFalse(app._activate_hotkey('stop', '-', save=True))
            with mock.patch.object(app, '_on_play_pause') as play:
                app._handle_hotkey_action('play')
                play.assert_not_called()
            return None
        with mock.patch.object(gui.simpledialog, 'askstring', side_effect=prompt):
            self.assertFalse(app._rename_song('A.mid'))
        self.assertFalse(app._renaming_song)
        manager.stop.assert_called_once()
        app._activate_all_hotkeys.assert_called_once()

    def test_popup_right_click_targets_clicked_row_instead_of_previous_selection(self):
        app = self.app
        self.root.attributes('-alpha', 0.0)
        self.root.deiconify()
        app._bind_song_popup()
        popdown = self.root.tk.call('ttk::combobox::PopdownWindow', str(app.song_combo))
        self.root.tk.call('wm', 'attributes', popdown, '-alpha', 0.0)
        self.root.update()
        app._select_in_combo('A.mid')
        self.root.tk.call('ttk::combobox::Post', str(app.song_combo))
        self.root.update()
        listbox = f'{popdown}.f.l'
        index = self.values().index('B.mid')
        bounds = self.root.tk.call(listbox, 'bbox', index)
        with mock.patch.object(app, '_show_song_menu', return_value='break') as menu:
            self.root.tk.call('event', 'generate', listbox, '<Button-3>', '-x', 5,
                              '-y', int(bounds[1]) + 5, '-rootx', 100, '-rooty', 100)
            self.root.update()
            menu.assert_called_once_with('B.mid', 100, 100)
        self.assertEqual(app.song_combo.get(), 'B.mid')
        self.assertEqual(self.root.tk.call('wm', 'state', popdown), 'withdrawn')
