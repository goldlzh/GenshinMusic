"""MIDI editor regression tests; every write uses a temporary directory."""
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import mido
from mido.midifiles.meta import UnknownMetaMessage

from midi_document import MidiDocument, read_midi


def track_from_absolute(rows):
    track = mido.MidiTrack()
    previous = 0
    for tick, message in rows:
        track.append(message.copy(time=tick - previous))
        previous = tick
    return track


def absolute(midi):
    result = []
    for track in midi.tracks:
        tick, events = 0, []
        for message in track:
            tick += message.time
            events.append((tick, message.copy(time=0)))
        result.append(events)
    return result


def fixture():
    midi = mido.MidiFile(type=1, ticks_per_beat=480)
    midi.tracks = [track_from_absolute([
        (0, mido.MetaMessage('track_name', name='Tempo')),
        (0, mido.MetaMessage('set_tempo', tempo=500000)),
        (0, mido.MetaMessage('time_signature', numerator=3, denominator=4)),
        (0, mido.MetaMessage('key_signature', key='G')),
        (10, mido.MetaMessage('lyrics', text='original lyric')),
        (960, mido.MetaMessage('set_tempo', tempo=750000)),
        (1920, mido.MetaMessage('end_of_track'))]), track_from_absolute([
        (0, mido.MetaMessage('track_name', name='Piano')),
        (0, mido.Message('program_change', channel=0, program=12)),
        (0, mido.Message('control_change', channel=0, control=64, value=127)),
        (120, mido.Message('note_on', channel=0, note=60, velocity=91)),
        (200, mido.Message('control_change', channel=0, control=11, value=70)),
        (240, mido.Message('note_on', channel=1, note=64, velocity=84)),
        (600, mido.Message('note_off', channel=0, note=60, velocity=47)),
        (620, mido.Message('control_change', channel=0, control=64, value=0)),
        (720, mido.Message('note_on', channel=1, note=64, velocity=0)),
        (960, mido.Message('pitchwheel', channel=1, pitch=987)),
        (970, mido.Message('sysex', data=[1, 2, 3, 127])),
        (980, UnknownMetaMessage(0x70, data=(1, 2, 3))),
        (2000, mido.MetaMessage('end_of_track'))]), track_from_absolute([
        (0, mido.MetaMessage('track_name', name='Drums')),
        (360, mido.Message('note_on', channel=9, note=36, velocity=100)),
        (480, mido.Message('note_off', channel=9, note=36, velocity=5)),
        (1920, mido.MetaMessage('end_of_track'))])]
    return midi


def simple(rows, midi_type=0):
    midi = mido.MidiFile(type=midi_type, ticks_per_beat=480)
    midi.tracks.append(track_from_absolute(rows + [(max(t for t, _ in rows) + 480, mido.MetaMessage('end_of_track'))]))
    return midi


class MidiDocumentTests(unittest.TestCase):
    def test_read_midi_skips_unknown_chunks_between_tracks(self):
        header = b'MThd\x00\x00\x00\x06\x00\x01\x00\x02\x01\xe0'
        first = b'MTrk\x00\x00\x00\x04\x0c\xff\x2f\x00'
        second = b'MTrk\x00\x00\x00\x04\x1f\xff\x2f\x00'
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'unknown-chunks.mid'
            path.write_bytes(header + first + b'JUNK\x00\x00\x00\x04MTrk'
                             + b'ZERO\x00\x00\x00\x00' + second)
            midi = read_midi(path)
        self.assertEqual(absolute(midi), [[(12, mido.MetaMessage('end_of_track'))],
                                         [(31, mido.MetaMessage('end_of_track'))]])

    def test_read_midi_rejects_truncated_unknown_chunk(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'truncated-chunk.mid'
            path.write_bytes(b'MThd\x00\x00\x00\x06\x00\x00\x00\x01\x01\xe0'
                             b'JUNK\x00\x00\x00\x04abc')
            with self.assertRaisesRegex(EOFError, '数据不完整'):
                read_midi(path)

    def test_unchanged_roundtrip_preserves_every_event_and_original_ticks(self):
        original = fixture()
        document = MidiDocument(original)
        self.assertEqual(len(document.notes), 3)
        self.assertEqual(absolute(document.to_midi()), absolute(original))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'unknown-meta.mid'
            document.save(path)
            reloaded = read_midi(path)
        self.assertEqual((reloaded.type, reloaded.ticks_per_beat), (1, 480))
        self.assertEqual(absolute(reloaded), absolute(original))
        self.assertFalse(document.dirty)

    def test_edit_both_endpoints_leaves_metadata_and_other_notes_at_original_ticks(self):
        document = MidiDocument(fixture())
        note = next(n for n in document.notes.values() if n.pitch == 60)
        document.commit([replace(note, start=360, end=1440, pitch=67, channel=2, velocity=42)])
        rows = absolute(document.to_midi())
        self.assertIn((360, mido.Message('note_on', channel=2, note=67, velocity=42)), rows[1])
        self.assertIn((1440, mido.Message('note_off', channel=2, note=67, velocity=47)), rows[1])
        self.assertEqual(rows[0], absolute(fixture())[0])
        self.assertEqual(rows[2], absolute(fixture())[2])
        non_notes = lambda events: [(t, m) for t, m in events if m.type not in ('note_on', 'note_off')]
        self.assertEqual(non_notes(rows[1]), non_notes(absolute(fixture())[1]))
        self.assertIn((720, mido.Message('note_on', channel=1, note=64, velocity=0)), rows[1])

    def test_delete_does_not_remove_pedal_or_unrelated_messages(self):
        original = fixture()
        document = MidiDocument(original)
        document.delete(document.notes.copy())
        self.assertEqual(absolute(document.to_midi()),
                         [[(t, m) for t, m in rows if m.type not in ('note_on', 'note_off')]
                          for rows in absolute(original)])
        document.undo()
        self.assertEqual(absolute(document.to_midi()), absolute(original))

    def test_type_zero_and_nonstandard_ppqn_stay_unchanged(self):
        original = simple([(0, mido.Message('note_on', note=60)), (177, mido.Message('note_off', note=60))])
        original.ticks_per_beat = 97
        document = MidiDocument(original)
        self.assertEqual((document.to_midi().type, document.to_midi().ticks_per_beat), (0, 97))
        self.assertEqual(absolute(document.to_midi()), absolute(original))

    def test_new_notes_extend_end_of_track_and_keep_all_deltas_nonnegative(self):
        document = MidiDocument(fixture())
        identity = document.add(1, 4, 127, 4000, 600, 127)
        output = document.to_midi()
        self.assertEqual(absolute(output)[1][-1][0], 4600)
        self.assertTrue(all(m.time >= 0 for t in output.tracks for m in t))
        reread = MidiDocument(output)
        self.assertIn(replace(document.notes[identity], id=max(reread.notes)), reread.notes.values())

    def test_missing_off_is_preserved_until_note_is_edited(self):
        original = simple([(0, mido.Message('note_off', note=61)),
                           (120, mido.Message('note_on', note=60, velocity=74))])
        document = MidiDocument(original)
        identity = next(iter(document.notes))
        self.assertEqual(document.missing_off_ids, {identity})
        self.assertEqual(absolute(document.to_midi()), absolute(original))
        document.move([identity], delta_pitch=1)
        rows = absolute(document.to_midi())[0]
        self.assertIn((600, mido.Message('note_off', note=61, velocity=0)), rows)
        self.assertIn((0, mido.Message('note_off', note=61)), rows)
        document.undo()
        self.assertEqual(absolute(document.to_midi()), absolute(original))

    def test_same_track_pairing_is_preferred_and_otherwise_uses_cross_track_off(self):
        midi = mido.MidiFile()
        midi.tracks = [track_from_absolute([(0, mido.Message('note_on', note=60)),
                                           (50, mido.Message('note_on', note=61))]),
                       track_from_absolute([(10, mido.Message('note_on', note=60)),
                                            (100, mido.Message('note_off', note=60)),
                                            (120, mido.Message('note_off', note=61)),
                                            (200, mido.Message('note_off', note=60))])]
        doc = MidiDocument(midi)
        self.assertEqual(sorted((n.track, n.start, n.end) for n in doc.notes.values()),
                         [(0, 0, 200), (0, 50, 120), (1, 10, 100)])
        note = next(n for n in doc.notes.values() if n.pitch == 61)
        doc.move([note.id], 20, 2)
        output = absolute(doc.to_midi())
        self.assertIn((70, mido.Message('note_on', note=63)), output[0])
        self.assertIn((140, mido.Message('note_off', note=63)), output[1])

    def test_repeated_pitch_uses_fifo_without_dropping_notes(self):
        doc = MidiDocument(simple([(0, mido.Message('note_on', note=60)),
                                   (10, mido.Message('note_on', note=60)),
                                   (30, mido.Message('note_off', note=60)),
                                   (40, mido.Message('note_on', note=60, velocity=0))]))
        self.assertEqual(sorted((n.start, n.end) for n in doc.notes.values()), [(0, 30), (10, 40)])

    def test_transpose_reorders_new_same_pitch_boundary_but_preserves_fixed_pedal_order(self):
        midi = simple([(0, mido.Message('note_on', note=60)),
                       (480, mido.Message('note_on', note=61)),
                       (480, mido.Message('control_change', control=64, value=0)),
                       (480, mido.Message('note_off', note=60, velocity=20)),
                       (960, mido.Message('note_off', note=61))])
        doc = MidiDocument(midi)
        note = next(n for n in doc.notes.values() if n.pitch == 61)
        doc.move([note.id], delta_pitch=-1)
        at_boundary = [m for t, m in absolute(doc.to_midi())[0] if t == 480]
        self.assertEqual([m.type for m in at_boundary], ['control_change', 'note_off', 'note_on'])
        self.assertEqual(sorted((n.start, n.end) for n in MidiDocument(doc.to_midi()).notes.values()),
                         [(0, 480), (480, 960)])

    def test_moving_and_pasting_retrigger_orders_release_before_new_attack(self):
        for mode in ('move', 'paste'):
            with self.subTest(mode=mode):
                midi = simple([(0, mido.Message('note_on', note=60)),
                               (240, mido.Message('note_off', note=60)),
                               (480, mido.Message('note_on', note=60)),
                               (960, mido.Message('note_off', note=60))])
                doc = MidiDocument(midi)
                first = min(doc.notes.values(), key=lambda n: n.start)
                if mode == 'move':
                    doc.move([first.id], 960)
                else:
                    doc.paste([first], 960)
                boundary = [m.type for t, m in absolute(doc.to_midi())[0] if t == 960]
                self.assertEqual(boundary, ['note_off', 'note_on'])

    def test_zero_duration_original_and_paste_remain_on_then_off(self):
        original = simple([(120, mido.Message('note_on', note=60)),
                           (120, mido.Message('note_off', note=60))])
        doc = MidiDocument(original)
        self.assertEqual(absolute(doc.to_midi()), absolute(original))
        doc.paste(doc.notes.values(), 240)
        self.assertEqual([m.type for t, m in absolute(doc.to_midi())[0] if t == 240], ['note_on', 'note_off'])

    def test_group_move_clamps_whole_chord_and_keeps_intervals(self):
        doc = MidiDocument(fixture())
        rows = list(doc.notes.values())
        moved = doc.moved(rows, -9999, 200)
        self.assertEqual(min(n.start for n in moved), 0)
        self.assertEqual(max(n.pitch for n in moved), 127)
        self.assertEqual(len({b.start - a.start for a, b in zip(rows, moved)}), 1)
        self.assertEqual(len({b.pitch - a.pitch for a, b in zip(rows, moved)}), 1)
        self.assertEqual([n.end - n.start for n in moved], [n.end - n.start for n in rows])
        self.assertEqual(min(n.pitch for n in doc.moved(rows, delta_pitch=-200)), 0)

    def test_group_resize_never_goes_below_one_tick(self):
        doc = MidiDocument(fixture())
        rows = list(doc.notes.values())
        changed = doc.resized(rows, -9999)
        self.assertEqual(min(n.end - n.start for n in changed), 1)
        self.assertEqual(len({b.end - a.end for a, b in zip(rows, changed)}), 1)

    def test_region_uses_half_open_onset_and_optional_track(self):
        doc = MidiDocument(fixture())
        notes = list(doc.notes.values())
        expected = {n.id for n in notes if 120 <= n.start < 360}
        self.assertEqual(doc.select_region(360, 120), expected)
        self.assertEqual(doc.select_region(120, 480, track=2), {n.id for n in notes if n.channel == 9})
        self.assertFalse(doc.select_region(120, 120))

    def test_paste_keeps_offsets_channels_lengths_and_optional_target_track(self):
        doc = MidiDocument(fixture())
        copied = list(doc.notes.values())
        identities = doc.paste(copied, 2400, track=1)
        additions = sorted((doc.notes[i] for i in identities), key=lambda n: n.id)
        self.assertEqual(min(n.start for n in additions), 2400)
        self.assertEqual({n.track for n in additions}, {1})
        for old, new in zip(copied, additions):
            self.assertEqual((new.start - old.start, new.end - old.end), (2280, 2280))
            self.assertEqual((new.channel, new.pitch, new.velocity), (old.channel, old.pitch, old.velocity))
        doc.undo()
        self.assertFalse(identities.intersection(doc.notes))
        doc.redo()
        self.assertEqual([doc.notes[n.id] for n in additions], additions)

    def test_save_state_tracks_undo_redo_and_branching(self):
        with tempfile.TemporaryDirectory() as directory:
            doc = MidiDocument(fixture())
            identities = list(doc.notes)
            doc.move(identities, delta_pitch=1)
            self.assertTrue(doc.dirty)
            doc.save(Path(directory) / 'edited.mid')
            self.assertFalse(doc.dirty)
            doc.undo()
            self.assertTrue(doc.dirty)
            doc.redo()
            self.assertFalse(doc.dirty)
            doc.move(identities, 120)
            doc.undo()
            self.assertFalse(doc.dirty)
            doc.move(identities, 240)
            self.assertTrue(doc.dirty)
            self.assertFalse(doc.can_redo)
            self.assertFalse(doc.commit(doc.notes.values()))

    def test_invalid_compound_edit_is_transactional(self):
        doc = MidiDocument(fixture())
        a, b = list(doc.notes.values())[:2]
        before = dict(doc.notes)
        with self.assertRaises(ValueError):
            doc.commit([replace(a, pitch=a.pitch + 1), replace(b, pitch=200)])
        self.assertEqual(doc.notes, before)
        self.assertFalse(doc.can_undo)
        self.assertFalse(doc.dirty)

    def test_commit_rejects_boolean_note_fields(self):
        doc = MidiDocument(fixture())
        note = next(iter(doc.notes.values()))
        for field in ('id', 'track', 'channel', 'pitch', 'start', 'end', 'velocity'):
            for value in (True, False):
                with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, '必须是整数'):
                    doc.commit([replace(note, **{field: value})])
        with self.assertRaises(ValueError):
            doc.commit([replace(note, id=True), doc.notes[1]])
        self.assertFalse(doc.dirty)

    def test_failed_atomic_replace_keeps_destination_and_dirty_state(self):
        with tempfile.TemporaryDirectory() as directory:
            original = Path(directory) / 'original.mid'
            fixture().save(original)
            content = original.read_bytes()
            doc = MidiDocument.load(original)
            doc.move(doc.notes.keys(), delta_pitch=1)
            with mock.patch('midi_document.os.replace', side_effect=PermissionError('locked')):
                with self.assertRaises(PermissionError):
                    doc.save(original)
            self.assertTrue(doc.dirty)
            self.assertEqual(original.read_bytes(), content)
            self.assertEqual(sorted(p.name for p in Path(directory).iterdir()), ['original.mid'])

    def test_save_copy_leaves_original_bytes_intact_and_is_readable(self):
        with tempfile.TemporaryDirectory() as directory:
            original, edited = Path(directory) / 'original.mid', Path(directory) / '编辑.mid'
            fixture().save(original)
            content = original.read_bytes()
            doc = MidiDocument.load(original)
            doc.move(doc.notes.keys(), delta_pitch=2)
            doc.save(edited)
            self.assertEqual(original.read_bytes(), content)
            self.assertEqual(absolute(read_midi(edited)), absolute(doc.to_midi()))
            self.assertEqual(doc.path, edited.resolve())

    def test_unsupported_file_types_rejected_before_editing(self):
        for midi in (mido.MidiFile(type=2), mido.MidiFile(ticks_per_beat=-6360), mido.MidiFile()):
            with self.subTest(midi=midi), self.assertRaises(ValueError):
                MidiDocument(midi)

    def test_playback_analysis_and_editor_share_unknown_meta_timing(self):
        from midi_engine import analyze_midi
        midi = simple([(0, mido.MetaMessage('set_tempo', tempo=500000)),
                       (240, UnknownMetaMessage(0x70, data=(1, 2, 3))),
                       (480, mido.Message('note_on', note=60)),
                       (960, mido.Message('note_off', note=60))])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'meta-timing.mid'
            midi.save(path)
            info = analyze_midi(path, log=lambda message: None)
            self.assertIsNotNone(info)
            self.assertEqual(absolute(info['mid']), absolute(midi))
            self.assertEqual(absolute(MidiDocument.load(path).to_midi()), absolute(midi))

    def test_truncated_file_and_invalid_running_status_fail_without_partial_document(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'broken.mid'
            fixture().save(path)
            path.write_bytes(path.read_bytes()[:-3])
            with self.assertRaises(EOFError):
                MidiDocument.load(path)
            path.write_bytes(b'MThd\x00\x00\x00\x06\x00\x00\x00\x01\x01\xe0'
                             b'MTrk\x00\x00\x00\x03\x00\x40\x40')
            with self.assertRaises(OSError):
                MidiDocument.load(path)

    def test_missing_end_markers_are_added_without_changing_any_event_time(self):
        midi = mido.MidiFile()
        midi.tracks = [mido.MidiTrack([mido.MetaMessage('set_tempo', tempo=500000)]),
                       mido.MidiTrack([mido.Message('note_on', note=60, time=120),
                                       mido.Message('note_off', note=60, time=480)])]
        output = absolute(MidiDocument(midi).to_midi())
        for original, edited in zip(absolute(midi), output):
            self.assertEqual(edited[:-1], original)
            self.assertEqual(edited[-1], (original[-1][0], mido.MetaMessage('end_of_track')))

    def test_invalid_note_data_is_rejected_for_editing_and_playback_remains_tolerant(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'invalid-velocity.mid'
            path.write_bytes(b'MThd\x00\x00\x00\x06\x00\x00\x00\x01\x01\xe0'
                             b'MTrk\x00\x00\x00\x08\x00\x90\x3c\xff\x00\xff\x2f\x00')
            original = path.read_bytes()
            with self.assertRaisesRegex(ValueError, '0–127'):
                MidiDocument.load(path)
            clipped = read_midi(path, clip=True)
            self.assertEqual(clipped.tracks[0][0].velocity, 127)
            self.assertEqual(path.read_bytes(), original)

    def test_copy_save_never_overwrites_a_file_created_after_name_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            original = root / 'original.mid'
            target = root / 'copy.mid'
            fixture().save(original)
            doc = MidiDocument.load(original)
            doc.move(doc.notes, delta_pitch=1)
            target.write_bytes(b'another file arrived')
            with self.assertRaises(FileExistsError):
                doc.save(target, overwrite=False)
            self.assertEqual(target.read_bytes(), b'another file arrived')
            self.assertTrue(doc.dirty)
            self.assertEqual(doc.path, original)
            self.assertFalse(list(Path(directory).glob('.midi-edit-*')))
