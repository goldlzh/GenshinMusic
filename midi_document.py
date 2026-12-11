"""Editable SMF notes on the original tick timeline; unrelated events stay intact."""
from collections import defaultdict
from dataclasses import dataclass, replace
import heapq
import io
import itertools
import os
from pathlib import Path
import tempfile

import mido
from mido.midifiles import midifiles as smf
from mido.midifiles.meta import meta_charset


def read_midi(path, *, clip=False):
    """Use mido's decoders but retain the delta of unknown meta events.

    mido 1.3.3's build_meta_message omits delta for UnknownMetaMessage,
    shifting every later event. Keep this correction local to file loading.
    """
    midi = mido.MidiFile(clip=clip)
    with open(path, 'rb') as stream, meta_charset(midi.charset):
        midi.type, count, midi.ticks_per_beat = smf.read_file_header(stream)
        while len(midi.tracks) < count:
            name, size = smf.read_chunk_header(stream)
            if name != b'MTrk':
                if size:
                    # Seeking alone can succeed past EOF. Check the last payload byte.
                    stream.seek(size - 1, os.SEEK_CUR)
                    if not stream.read(1):
                        raise EOFError('MIDI 块数据不完整。')
                continue
            data = stream.read(size)
            if len(data) != size:
                raise EOFError('MIDI 音轨数据不完整。')
            track, last_status = mido.MidiTrack(), None
            source = io.BytesIO(data)
            while source.tell() < size:
                delta, status = smf.read_variable_int(source), smf.read_byte(source)
                if status < 0x80:
                    if last_status is None:
                        raise OSError('MIDI 缺少 running status。')
                    peek, status = [status], last_status
                else:
                    peek = []
                    if status != 0xff:
                        last_status = status
                if status == 0xff:
                    message = smf.read_meta_message(source, delta)
                    message.time = delta
                elif status in (0xf0, 0xf7):
                    message = smf.read_sysex(source, delta, clip=clip)
                else:
                    try:
                        message = smf.read_message(source, status, peek, delta, clip=clip)
                    except OSError as error:
                        if not clip and 'data byte must be in range' in str(error):
                            raise ValueError('MIDI 含有超出 0–127 范围的数据。演奏模式可容错读取，'
                                             '编辑器需要有效的原谱数据；请先用原制作软件重新导出。') from error
                        raise
                track.append(message)
            midi.tracks.append(track)
    return midi


@dataclass(frozen=True)
class EditorNote:
    id: int
    track: int
    channel: int
    pitch: int
    start: int
    end: int
    velocity: int


@dataclass
class Edit:
    label: str
    before: dict
    after: dict
    before_state: int
    after_state: int


class MidiDocument:
    def __init__(self, midi, path=None):
        if midi.type not in (0, 1):
            raise ValueError('编辑器目前支持 MIDI 类型 0、1；暂不支持独立时间轴的类型 2。')
        if midi.ticks_per_beat <= 0:
            raise ValueError('编辑器目前支持按拍计时的 MIDI，暂不支持 SMPTE 帧计时。')
        self.path = Path(path).resolve() if path else None
        self.midi_type = midi.type
        self.ppqn = midi.ticks_per_beat
        self.charset = midi.charset
        self.tracks = []
        self.track_ends = []
        self.track_names = []
        for track in midi.tracks:
            tick, events = 0, []
            for message in track:
                tick += message.time
                events.append((tick, message.copy(time=0)))
            self.tracks.append(events)
            self.track_ends.append(tick)
            self.track_names.append(track.name)
        if not self.tracks:
            raise ValueError('MIDI 文件没有音轨。')
        self.notes = {}
        self._origins = {}
        self._bindings = {}
        self._next_id = 1
        self.missing_off_ids = set()
        pending = defaultdict(list)
        events = sorted((tick, track, order, message)
                        for track, rows in enumerate(self.tracks)
                        for order, (tick, message) in enumerate(rows))
        for tick, track, order, message in events:
            if message.type == 'note_on' and message.velocity > 0:
                pending[message.channel, message.note].append((tick, track, order, message))
            elif message.type == 'note_off' or (message.type == 'note_on' and message.velocity == 0):
                queue = pending[message.channel, message.note]
                if queue:
                    index = next((i for i, item in enumerate(queue) if item[1] == track), 0)
                    self._import_note(queue.pop(index), tick, (track, order))
        for queue in pending.values():
            for event in queue:
                note = self._import_note(event, event[0] + self.ppqn, None)
                self.missing_off_ids.add(note.id)
        self._original_notes = dict(self.notes)
        self._undo, self._redo = [], []
        self._serial = self._state = self._saved_state = self.revision = 0

    @classmethod
    def load(cls, path):
        return cls(read_midi(path), path)

    def _import_note(self, event, end, off_ref):
        start, track, order, message = event
        note = EditorNote(self._next_id, track, message.channel, message.note,
                          start, end, message.velocity)
        self._next_id += 1
        self.notes[note.id] = note
        self._origins[note.id] = ((track, order), off_ref)
        self._bindings[track, order] = note.id, True
        if off_ref is not None:
            self._bindings[off_ref] = note.id, False
        return note

    @property
    def dirty(self):
        return self._state != self._saved_state

    @property
    def can_undo(self):
        return bool(self._undo)

    @property
    def can_redo(self):
        return bool(self._redo)

    @property
    def end_tick(self):
        return max(max(self.track_ends, default=0),
                   max((note.end for note in self.notes.values()), default=0))

    def _validate(self, note):
        values = (note.id, note.track, note.channel, note.pitch, note.start, note.end, note.velocity)
        if any(not isinstance(value, int) or isinstance(value, bool) for value in values):
            raise ValueError('音符参数必须是整数。')
        if not (0 <= note.track < len(self.tracks) and 0 <= note.channel <= 15 and
                0 <= note.pitch <= 127 and 1 <= note.velocity <= 127 and 0 <= note.start <= note.end):
            raise ValueError('音符参数超出 MIDI 范围。')
        original = self._original_notes.get(note.id)
        if original is not None and original.track != note.track:
            raise ValueError('更换音轨请使用复制、切换音轨、粘贴，再删除原音符。')

    def _apply(self, changes):
        for identity, note in changes.items():
            if note is None:
                self.notes.pop(identity, None)
            else:
                self.notes[identity] = note
        self.revision += 1

    def commit(self, notes=(), remove=(), label='编辑音符'):
        after = {}
        for note in notes:
            self._validate(note)
            after[note.id] = note
        after.update({identity: None for identity in remove})
        after = {identity: note for identity, note in after.items() if self.notes.get(identity) != note}
        if not after:
            return False
        before = {identity: self.notes.get(identity) for identity in after}
        self._serial += 1
        self._undo.append(Edit(label, before, after, self._state, self._serial))
        self._undo = self._undo[-200:]
        self._redo.clear()
        self._apply(after)
        self._state = self._serial
        return True

    def undo(self):
        if not self._undo:
            return False
        edit = self._undo.pop()
        self._apply(edit.before)
        self._state = edit.before_state
        self._redo.append(edit)
        return True

    def redo(self):
        if not self._redo:
            return False
        edit = self._redo.pop()
        self._apply(edit.after)
        self._state = edit.after_state
        self._undo.append(edit)
        return True

    def add(self, track, channel, pitch, start, duration, velocity=96):
        note = EditorNote(self._next_id, track, channel, pitch, start,
                          start + max(1, duration), velocity)
        self.commit([note], label='添加音符')
        self._next_id += 1
        return note.id

    def delete(self, identities):
        return self.commit(remove=identities, label='删除音符')

    @staticmethod
    def moved(notes, delta_ticks=0, delta_pitch=0):
        notes = list(notes)
        if not notes:
            return []
        delta_ticks = max(delta_ticks, -min(note.start for note in notes))
        delta_pitch = max(-min(note.pitch for note in notes),
                          min(delta_pitch, 127 - max(note.pitch for note in notes)))
        return [replace(note, start=note.start + delta_ticks, end=note.end + delta_ticks,
                        pitch=note.pitch + delta_pitch) for note in notes]

    def move(self, identities, delta_ticks=0, delta_pitch=0):
        return self.commit(self.moved([self.notes[i] for i in identities if i in self.notes],
                                      delta_ticks, delta_pitch), label='移动/转调音符')

    @staticmethod
    def resized(notes, delta_ticks):
        notes = list(notes)
        if not notes:
            return []
        delta_ticks = max(delta_ticks, 1 - min(note.end - note.start for note in notes))
        return [replace(note, end=note.end + delta_ticks) for note in notes]

    def paste(self, copied, tick, track=None):
        copied = list(copied)
        if not copied:
            return set()
        origin = min(note.start for note in copied)
        additions = []
        for note in copied:
            additions.append(replace(note, id=self._next_id + len(additions),
                                     track=note.track if track is None else track,
                                     start=max(0, tick) + note.start - origin,
                                     end=max(0, tick) + note.end - origin))
        self.commit(additions, label='粘贴音符')
        self._next_id += len(additions)
        return {note.id for note in additions}

    def select_region(self, start, end, track=None):
        """Half-open onset region, independent of playback speed/folding/compression."""
        start, end = sorted((start, end))
        return {note.id for note in self.notes.values()
                if start <= note.start < end and (track is None or note.track == track)}

    def _ordered_group(self, rows):
        # Keep every unmoved event in its original order, including CC vs note-off.
        # Only inserted/moved note endpoints gain release-before-retrigger constraints.
        count = len(rows)
        edges, incoming = [set() for _ in rows], [0] * count
        def edge(a, b):
            if a != b and b not in edges[a]:
                edges[a].add(b)
                incoming[b] += 1
        fixed = [i for i, row in enumerate(rows) if not row[4]]
        for a, b in zip(fixed, fixed[1:]):
            edge(a, b)
        attacks, releases, by_owner = defaultdict(list), defaultdict(list), defaultdict(dict)
        for i, (tick, order, message, owner, moved) in enumerate(rows):
            if message.type == 'note_on' and message.velocity > 0:
                attacks[message.channel, message.note].append(i)
                if owner is not None:
                    by_owner[owner]['on'] = i
            elif message.type == 'note_off' or (message.type == 'note_on' and message.velocity == 0):
                if owner is None or self.notes[owner].start < tick:
                    releases[message.channel, message.note].append(i)
                if owner is not None:
                    by_owner[owner]['off'] = i
        for key, offs in releases.items():
            for off in offs:
                for on in attacks[key]:
                    if rows[off][4] or rows[on][4]:
                        edge(off, on)
        for pair in by_owner.values():
            if 'on' in pair and 'off' in pair:
                edge(pair['on'], pair['off'])
        queue = [i for i, degree in enumerate(incoming) if not degree]
        heapq.heapify(queue)
        ordered = []
        while queue:
            index = heapq.heappop(queue)
            ordered.append(rows[index])
            for target in sorted(edges[index]):
                incoming[target] -= 1
                if not incoming[target]:
                    heapq.heappush(queue, target)
        if len(ordered) != count:
            raise ValueError('同一时刻的同音起止事件发生冲突，请稍微错开所选音符后再保存。')
        return ordered

    def to_midi(self):
        output = mido.MidiFile(type=self.midi_type, ticks_per_beat=self.ppqn, charset=self.charset)
        tracks = [[] for _ in self.tracks]
        for track, events in enumerate(self.tracks):
            for order, (tick, original) in enumerate(events):
                if original.type == 'end_of_track':
                    continue
                message, owner, moved = original.copy(), None, False
                binding = self._bindings.get((track, order))
                if binding:
                    owner, is_on = binding
                    note = self.notes.get(owner)
                    if note is None:
                        continue
                    new_tick = note.start if is_on else note.end
                    moved = (new_tick != tick or note.pitch != original.note or
                             note.channel != original.channel)
                    tick = new_tick
                    message = message.copy(channel=note.channel, note=note.pitch)
                    if is_on:
                        message = message.copy(velocity=note.velocity)
                tracks[track].append((tick, order, message, owner, moved))
        for note in self.notes.values():
            origin = self._origins.get(note.id)
            order = len(self.tracks[note.track]) + note.id * 2
            if origin is None:
                tracks[note.track].append((note.start, order,
                    mido.Message('note_on', channel=note.channel, note=note.pitch, velocity=note.velocity),
                    note.id, True))
            if origin is None or (origin[1] is None and note != self._original_notes[note.id]):
                tracks[note.track].append((note.end, order + 1,
                    mido.Message('note_off', channel=note.channel, note=note.pitch, velocity=0),
                    note.id, True))
        for index, rows in enumerate(tracks):
            rows.sort(key=lambda row: (row[0], row[1]))
            track, previous = mido.MidiTrack(), 0
            for tick, group in itertools.groupby(rows, key=lambda row: row[0]):
                for _, order, message, owner, moved in self._ordered_group(list(group)):
                    track.append(message.copy(time=tick - previous))
                    previous = tick
            track.append(mido.MetaMessage('end_of_track', time=max(previous, self.track_ends[index]) - previous))
            output.tracks.append(track)
        return output

    def save(self, destination, *, overwrite=True):
        destination = Path(destination).resolve()
        midi = self.to_midi()
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='wb', prefix='.midi-edit-', suffix='.tmp',
                                             dir=destination.parent, delete=False) as stream:
                temporary = Path(stream.name)
                midi.save(file=stream)
                stream.flush()
                os.fsync(stream.fileno())
            if overwrite:
                os.replace(temporary, destination)
            elif os.name == 'nt':
                # Windows rename is atomic and refuses an existing destination.
                os.rename(temporary, destination)
            else:
                os.link(temporary, destination)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()
        self.path = destination
        self._saved_state = self._state
        return destination
