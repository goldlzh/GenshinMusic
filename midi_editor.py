"""Small piano-roll editor. It edits MIDI ticks and never sends game input."""
import bisect
from collections import Counter, defaultdict
from dataclasses import replace
import math
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from midi_document import MidiDocument
from song_library import copy_destination


NOTE_NAMES = ('C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B')
SNAPS = {'不吸附': None, '1/4': 1, '1/8': 2, '1/16': 4, '1/32': 8}


def pitch_name(pitch):
    return f'{NOTE_NAMES[pitch % 12]}{pitch // 12 - 1}'


class MidiEditorWindow(tk.Toplevel):
    def __init__(self, parent, document, *, save_directory=None, on_saved=None, on_closed=None, visible=True):
        super().__init__(parent)
        self.withdraw()
        self.document = document
        self.save_directory = Path(save_directory or (document.path.parent if document.path else Path.cwd()))
        self.on_saved, self.on_closed = on_saved, on_closed
        self.export_path = None
        self.selected = set()
        self.clipboard = []
        self.cursor_tick, self.cursor_pitch = 0, 60
        self.region = None
        self._drag = None
        self._ruler_anchor = None
        self._preview = {}
        self._redraw_id = None
        self._index_key, self._index = None, {}
        self._closed = False
        self._mapped_once = False
        self._center_id = None
        self.pixels_per_beat, self.row_height = 72.0, 20
        self.geometry(f'{min(1180, self.winfo_screenwidth() - 80)}x{min(760, self.winfo_screenheight() - 80)}')
        self.minsize(900, 520)
        self.protocol('WM_DELETE_WINDOW', self.request_close)
        self._build_ui()
        self._load_document(document)
        if visible:
            self.deiconify()
        self._center_id = self.after_idle(self._center_notes)

    def _build_ui(self):
        tools = ttk.Frame(self, padding=(8, 6))
        tools.pack(fill='x')
        for title, command in (('打开 MIDI', self.open_file), ('保存副本', self.save),
                               ('另存为…', self.save_as), ('撤销', self.undo), ('重做', self.redo),
                               ('复制', self.copy), ('粘贴', self.paste), ('删除', self.delete)):
            button = ttk.Button(tools, text=title, command=command, width=9)
            button.pack(side='left', padx=(0, 4))
            if title == '撤销':
                self.undo_button = button
            elif title == '重做':
                self.redo_button = button
        ttk.Button(tools, text='全选当前音轨', command=self.select_all).pack(side='right')

        options = ttk.Frame(self, padding=(8, 0, 8, 5))
        options.pack(fill='x')
        ttk.Label(options, text='音轨').pack(side='left')
        self.track_var = tk.StringVar()
        self.track_combo = ttk.Combobox(options, textvariable=self.track_var, state='readonly', width=29)
        self.track_combo.pack(side='left', padx=(4, 12))
        self.track_combo.bind('<<ComboboxSelected>>', self._track_changed)
        ttk.Label(options, text='吸附').pack(side='left')
        self.snap_var = tk.StringVar(value='1/16')
        snap = ttk.Combobox(options, textvariable=self.snap_var, values=tuple(SNAPS), state='readonly', width=7)
        snap.pack(side='left', padx=(4, 12))
        snap.bind('<<ComboboxSelected>>', lambda event: self._schedule_redraw())
        ttk.Label(options, text='横向缩放').pack(side='left')
        self.zoom_var = tk.StringVar(value='100%')
        zoom = ttk.Combobox(options, textvariable=self.zoom_var, values=('25%', '50%', '100%', '200%', '400%'),
                            width=6, state='readonly')
        zoom.pack(side='left', padx=(4, 12))
        zoom.bind('<<ComboboxSelected>>', self._zoom_changed)
        ttk.Label(options, text='添加通道').pack(side='left')
        self.channel_var = tk.StringVar(value='1')
        ttk.Combobox(options, textvariable=self.channel_var, values=tuple(str(i) for i in range(1, 17)),
                     width=4, state='readonly').pack(side='left', padx=4)
        ttk.Label(options, text='10 为鼓组').pack(side='left')

        region_tools = ttk.Frame(self, padding=(8, 0, 8, 5))
        region_tools.pack(fill='x')
        ttk.Label(region_tools, text='选段：第').pack(side='left')
        self.region_start_var, self.region_end_var = tk.StringVar(value='1'), tk.StringVar(value='5')
        ttk.Entry(region_tools, textvariable=self.region_start_var, width=7).pack(side='left', padx=4)
        ttk.Label(region_tools, text='拍 到 第').pack(side='left')
        ttk.Entry(region_tools, textvariable=self.region_end_var, width=7).pack(side='left', padx=4)
        ttk.Label(region_tools, text='拍').pack(side='left')
        ttk.Button(region_tools, text='选中片段', command=self.select_region).pack(side='left', padx=(4, 18))
        ttk.Label(region_tools, text='转调(半音)').pack(side='left')
        self.transpose_var = tk.StringVar(value='0')
        ttk.Spinbox(region_tools, textvariable=self.transpose_var, from_=-127, to=127, width=5).pack(side='left', padx=4)
        ttk.Button(region_tools, text='转调选中', command=self.transpose).pack(side='left', padx=4)
        for title, offset in (('−12', -12), ('−1', -1), ('+1', 1), ('+12', 12)):
            ttk.Button(region_tools, text=title, width=4, command=lambda offset=offset: self.transpose(offset)).pack(side='left', padx=2)

        ttk.Label(self, text='原谱编辑 · 一拍为四分音符；速度变化保留。双击空白添加，拖动音符移动，拖动右端改音长。',
                  padding=(8, 0, 8, 2)).pack(fill='x')
        ttk.Label(self, text='空白处拖框多选 · Ctrl/Shift+单击增减选择 · 拖动上方拍标选片段 · 滚轮上下浏览，Shift+滚轮左右浏览',
                  padding=(8, 0, 8, 5)).pack(fill='x')
        self.status_var = tk.StringVar()
        ttk.Label(self, textvariable=self.status_var, padding=8, wraplength=1100).pack(side='bottom', fill='x')

        inspector = ttk.Frame(self, padding=8)
        inspector.pack(side='bottom', fill='x')
        self.pitch_var = tk.StringVar(value='60')
        self.start_var = tk.StringVar(value='1')
        self.duration_var = tk.StringVar(value='1')
        self.velocity_var = tk.StringVar(value='96')
        for label, variable, width in (('音高(0–127)', self.pitch_var, 5), ('起点(第几拍)', self.start_var, 9),
                                        ('音长(拍)', self.duration_var, 8), ('力度(1–127)', self.velocity_var, 5)):
            ttk.Label(inspector, text=label).pack(side='left')
            ttk.Entry(inspector, textvariable=variable, width=width).pack(side='left', padx=(4, 10))
        self.apply_button = ttk.Button(inspector, text='应用单音参数', command=self.apply_properties)
        self.apply_button.pack(side='left', padx=4)
        ttk.Button(inspector, text='添加音符', command=self.add_from_properties).pack(side='left', padx=4)

        area = ttk.Frame(self)
        area.pack(fill='both', expand=True, padx=8)
        area.rowconfigure(1, weight=1)
        area.columnconfigure(1, weight=1)
        ttk.Label(area, text='音高 / 拍').grid(row=0, column=0)
        self.ruler = tk.Canvas(area, height=26, background='#243447', highlightthickness=0)
        self.ruler.grid(row=0, column=1, sticky='ew')
        self.piano = tk.Canvas(area, width=76, background='#172231', highlightthickness=0)
        self.piano.grid(row=1, column=0, sticky='ns')
        self.canvas = tk.Canvas(area, background='#172231', highlightthickness=0, takefocus=True)
        self.canvas.grid(row=1, column=1, sticky='nsew')
        self.h_scroll = ttk.Scrollbar(area, orient='horizontal', command=self._scroll_x)
        self.h_scroll.grid(row=2, column=1, sticky='ew')
        self.v_scroll = ttk.Scrollbar(area, command=self._scroll_y)
        self.v_scroll.grid(row=1, column=2, sticky='ns')
        self.canvas.configure(xscrollcommand=self._x_scrolled, yscrollcommand=self._y_scrolled)
        self.canvas.bind('<Configure>', lambda event: self._schedule_redraw())
        self.canvas.bind('<Map>', lambda event: self._center_notes() if not self._mapped_once else None)
        self.canvas.bind('<Button-1>', self._press)
        self.canvas.bind('<B1-Motion>', self._motion)
        self.canvas.bind('<ButtonRelease-1>', self._release)
        self.canvas.bind('<Double-Button-1>', self._double_click)
        self.canvas.bind('<MouseWheel>', self._wheel)
        self.piano.bind('<MouseWheel>', self._wheel)
        self.ruler.bind('<Button-1>', self._ruler_press)
        self.ruler.bind('<B1-Motion>', self._ruler_motion)
        self.ruler.bind('<ButtonRelease-1>', self._ruler_release)
        for sequence, command in (('<Control-z>', self.undo), ('<Control-y>', self.redo),
                                   ('<Control-c>', self.copy), ('<Control-v>', self.paste),
                                   ('<Control-a>', self.select_all), ('<Delete>', self.delete)):
            self.bind(sequence, lambda event, command=command: self._shortcut(command))
        self.bind('<Control-s>', lambda event: self._shortcut(self.save, anywhere=True))
        self.bind('<Control-Shift-S>', lambda event: self._shortcut(self.save_as, anywhere=True))
        self.bind('<Control-o>', lambda event: self._shortcut(self.open_file, anywhere=True))
        self.bind('<Escape>', lambda event: self._shortcut(self.cancel_interaction))
        for sequence, ticks, pitch in (('<Left>', -1, 0), ('<Right>', 1, 0), ('<Up>', 0, 1),
                                       ('<Down>', 0, -1), ('<Shift-Up>', 0, 12), ('<Shift-Down>', 0, -12)):
            self.bind(sequence, lambda event, t=ticks, p=pitch: self._shortcut(lambda: self._nudge(t, p)))

    @property
    def active_track(self):
        return self._track_values.get(self.track_var.get())

    @property
    def grid_ticks(self):
        divisor = SNAPS[self.snap_var.get()]
        return self.document.ppqn / divisor if divisor else 1

    def snap(self, tick):
        if SNAPS[self.snap_var.get()] is None:
            return max(0, round(tick))
        step = self.grid_ticks
        return max(0, round(math.floor(tick / step + .5) * step))

    def _load_document(self, document):
        self.document = document
        self.export_path = None
        self.selected, self.clipboard = set(), []
        self._drag, self._preview, self.region = None, {}, None
        self._ruler_anchor = None
        self._track_names = []
        for name in document.track_names:
            try:
                name = name.encode('latin1').decode('utf-8')
            except (UnicodeError, AttributeError):
                pass
            self._track_names.append(name or '未命名')
        self._track_revision = None
        self._track_values = {'全部音轨': None}
        self.track_var.set('全部音轨')
        first = min(document.notes.values(), key=lambda note: (note.start, note.id), default=None)
        self.cursor_tick, self.cursor_pitch = (first.start, first.pitch) if first else (0, 60)
        self.channel_var.set(str((first.channel if first else 0) + 1))
        self._index_key = None
        warning = f'；{len(document.missing_off_ids)} 个音缺少关音，显示为一拍，修改后补齐关音' if document.missing_off_ids else ''
        self._changed(f'已载入 {len(document.notes)} 个原始音符{warning}。保存后可回主窗口演奏。')

    def _refresh_track_options(self):
        if self._track_revision == self.document.revision:
            return
        active = self.active_track
        counts = Counter(note.track for note in self.document.notes.values())
        self._track_values = {'全部音轨': None}
        for index, name in enumerate(self._track_names):
            self._track_values[f'{index + 1}. {name}（{counts[index]} 音）'] = index
        self.track_combo['values'] = tuple(self._track_values)
        self.track_var.set(next(label for label, value in self._track_values.items() if value == active))
        self._track_revision = self.document.revision

    def _track_changed(self, event=None):
        self.cancel_interaction()
        self.selected.clear()
        self.region = None
        rows = [note for note in self.document.notes.values() if self.active_track is None or note.track == self.active_track]
        if rows:
            self.channel_var.set(str(Counter(note.channel for note in rows).most_common(1)[0][0] + 1))
            first = min(rows, key=lambda note: (note.start, note.id))
            self.cursor_tick, self.cursor_pitch = first.start, first.pitch
        self._changed()
        if rows:
            self._center_notes()

    def _bounds(self):
        self.world_width = max(16 * self.pixels_per_beat,
                               (self.document.end_tick / self.document.ppqn + 8) * self.pixels_per_beat)
        self.canvas.configure(scrollregion=(0, 0, self.world_width, 128 * self.row_height))

    def _center_notes(self):
        if self._closed:
            return
        if self._center_id is not None:
            self.after_cancel(self._center_id)
            self._center_id = None
        self.update_idletasks()
        if not self.canvas.winfo_ismapped():
            return
        self._mapped_once = True
        self._bounds()
        height = max(100, self.canvas.winfo_height())
        center = (127 - self.cursor_pitch + .5) * self.row_height
        self.canvas.yview_moveto(max(0, center - height / 2) / (128 * self.row_height))
        self.canvas.xview_moveto(max(0, self._x(self.cursor_tick) - 40) / self.world_width)
        self._schedule_redraw()

    def _zoom_changed(self, event=None):
        left_tick = self._tick(self.canvas.canvasx(0))
        self.pixels_per_beat = 72 * float(self.zoom_var.get().rstrip('%')) / 100
        self._bounds()
        self.canvas.xview_moveto(self._x(left_tick) / self.world_width)
        self._schedule_redraw()

    def _scroll_x(self, *args):
        self.canvas.xview(*args)
        self._schedule_redraw()

    def _scroll_y(self, *args):
        self.canvas.yview(*args)
        self._schedule_redraw()

    def _x_scrolled(self, first, last):
        self.h_scroll.set(first, last)
        self._schedule_redraw()

    def _y_scrolled(self, first, last):
        self.v_scroll.set(first, last)
        self._schedule_redraw()

    def _wheel(self, event):
        steps = -int(event.delta / 120) or (-1 if event.delta > 0 else 1)
        if event.state & 1:
            self._scroll_x('scroll', steps, 'units')
        else:
            self._scroll_y('scroll', steps, 'units')
        return 'break'

    def _schedule_redraw(self):
        if not self._closed and self._redraw_id is None:
            self._redraw_id = self.after_idle(self._redraw)

    def _x(self, tick):
        return tick / self.document.ppqn * self.pixels_per_beat

    def _tick(self, x):
        return x / self.pixels_per_beat * self.document.ppqn

    def _pitch(self, y):
        return max(0, min(127, 127 - int(y // self.row_height)))

    def _note_box(self, note):
        y = (127 - note.pitch) * self.row_height
        x = self._x(note.start)
        return x, y + 2, max(x + 4, self._x(note.end)), y + self.row_height - 2

    def _visible_notes(self, left, right, low, high):
        key = self.document.revision, self.active_track
        if key != self._index_key:
            groups = defaultdict(list)
            for note in self.document.notes.values():
                if self.active_track is None or note.track == self.active_track:
                    groups[note.pitch].append(note)
            self._index = {}
            for pitch, notes in groups.items():
                notes.sort(key=lambda note: (note.start, note.id))
                ends, latest = [], 0
                for note in notes:
                    latest = max(latest, note.end, note.start + 1)
                    ends.append(latest)
                self._index[pitch] = notes, [note.start for note in notes], ends
            self._index_key = key
        visible = []
        for pitch in range(low, high + 1):
            if pitch not in self._index:
                continue
            notes, starts, ends = self._index[pitch]
            first, last = bisect.bisect_left(ends, left), bisect.bisect_right(starts, right)
            visible.extend(note for note in notes[first:last]
                           if note.id not in self._preview and max(note.end, note.start + 1) >= left)
        visible.extend(note for note in self._preview.values()
                       if note.end >= left and note.start <= right and low <= note.pitch <= high)
        return visible

    def _redraw(self):
        self._redraw_id = None
        if self._closed:
            return
        canvas = self.canvas
        canvas.delete('all')
        self.piano.delete('all')
        self.ruler.delete('all')
        left, top = canvas.canvasx(0), canvas.canvasy(0)
        width, height = max(100, canvas.winfo_width()), max(100, canvas.winfo_height())
        right, bottom = left + width, top + height
        low, high = self._pitch(bottom), self._pitch(top)
        for pitch in range(low, high + 1):
            y = (127 - pitch) * self.row_height
            black = pitch % 12 in (1, 3, 6, 8, 10)
            color = '#131d2a' if black else '#1d2c3e'
            canvas.create_rectangle(left, y, right, y + self.row_height, fill=color, outline='#28394d', tags='grid')
            self.piano.create_rectangle(0, y - top, 76, y + self.row_height - top,
                                        fill='#182231' if black else '#dce3ed', outline='#41546b')
            self.piano.create_text(38, y + self.row_height / 2 - top,
                                   text=f'{pitch_name(pitch)}  {pitch}', fill='#c9d3df' if black else '#203047',
                                   font=('Consolas', 9))
        step = self.grid_ticks
        while self._x(step) < 8:
            step *= 2
        first = math.floor(self._tick(left) / step)
        last = math.ceil(self._tick(right) / step)
        for index in range(first, last + 1):
            tick = index * step
            major = abs(tick / self.document.ppqn - round(tick / self.document.ppqn)) < 1e-7
            x = self._x(tick)
            canvas.create_line(x, top, x, bottom, fill='#52627a' if major else '#2b3c51', tags='grid')
        beat_step = max(1, math.ceil(48 / self.pixels_per_beat))
        for beat in range(max(0, math.floor(left / self.pixels_per_beat / beat_step) * beat_step),
                          math.ceil(right / self.pixels_per_beat) + 1, beat_step):
            x = beat * self.pixels_per_beat - left
            self.ruler.create_line(x, 18, x, 26, fill='#acbdd2')
            self.ruler.create_text(x + 4, 10, text=f'{beat + 1}', anchor='w', fill='#dce6f4', font=('Consolas', 9))
        if self.region is not None:
            a, b = sorted(self.region)
            x1, x2 = self._x(a), self._x(b)
            canvas.create_rectangle(x1, top, x2, bottom, fill='#4b6381', stipple='gray25', outline='#7f9fc5', tags='region')
            self.ruler.create_rectangle(x1 - left, 22, x2 - left, 26, fill='#f7c873', outline='')
        self.drawn_notes = {}
        visible = self._visible_notes(self._tick(left) - self.document.ppqn / self.pixels_per_beat * 4,
                                      self._tick(right), low, high)
        for note in sorted(visible, key=lambda note: (note.id in self.selected, note.id)):
            x1, y1, x2, y2 = self._note_box(note)
            selected = note.id in self.selected
            fill = '#f7c873' if selected else '#8290a5' if note.channel == 9 else '#75b9ee'
            tags = ('note', f'note:{note.id}')
            rect = canvas.create_rectangle(x1, y1, x2, y2, fill=fill,
                                            outline='#fff2c2' if selected else '#3f83b6', width=2 if selected else 1, tags=tags)
            self.drawn_notes[note.id] = rect
            if x2 - x1 >= 42:
                canvas.create_text(max(x1, left) + 4, (y1 + y2) / 2, text=pitch_name(note.pitch),
                                    anchor='w', fill='#172231', font=('Consolas', 8), tags=tags)
        cursor = self._x(self.cursor_tick)
        canvas.create_line(cursor, top, cursor, bottom, fill='#dfae56', dash=(3, 3), tags='cursor')
        if self._drag and self._drag['mode'] == 'box':
            x1, y1 = self._drag['origin']
            x2, y2 = self._drag.get('last', (x1, y1))
            canvas.create_rectangle(x1, y1, x2, y2, outline='#f7c873', dash=(4, 2), width=2, tags='marquee')

    def _hit(self, x, y):
        for item in reversed(self.canvas.find_overlapping(x - 1, y - 1, x + 1, y + 1)):
            for tag in self.canvas.gettags(item):
                if tag.startswith('note:'):
                    return int(tag.split(':', 1)[1])
        return None

    def _press(self, event):
        self.canvas.focus_set()
        x, y = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        identity = self._hit(x, y)
        extend = bool(event.state & (1 | 4))
        self._preview = {}
        if identity is not None:
            if extend:
                self.selected.symmetric_difference_update({identity})
                self._drag = None
            else:
                if identity not in self.selected:
                    self.selected = {identity}
                note = self.document.notes[identity]
                x1, _, x2, _ = self._note_box(note)
                mode = 'resize' if x2 - x1 >= 12 and x >= x2 - 6 else 'move'
                self._drag = dict(mode=mode, origin=(x, y), anchor=note,
                                  base=[self.document.notes[i] for i in self.selected])
            self.cursor_tick = self.document.notes[identity].start
            self.cursor_pitch = self.document.notes[identity].pitch
        else:
            self.cursor_tick, self.cursor_pitch = self.snap(self._tick(x)), self._pitch(y)
            old = set(self.selected) if extend else set()
            self.selected = old
            self._drag = dict(mode='box', origin=(x, y), base=old)
        self._update_inspector()
        self._schedule_redraw()
        return 'break'

    def _motion(self, event):
        if not self._drag:
            return 'break'
        x, y = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        drag = self._drag
        drag['last'] = (x, y)
        if drag['mode'] == 'box':
            x1, x2 = sorted((drag['origin'][0], x))
            y1, y2 = sorted((drag['origin'][1], y))
            identities = set()
            for note in self._visible_notes(self._tick(x1), self._tick(x2), self._pitch(y2), self._pitch(y1)):
                a, b, c, d = self._note_box(note)
                if a <= x2 and c >= x1 and b <= y2 and d >= y1:
                    identities.add(note.id)
            self.selected = drag['base'] | identities
        else:
            dx = self._tick(x - drag['origin'][0])
            anchor = drag['anchor']
            if drag['mode'] == 'move':
                delta = self.snap(anchor.start + dx) - anchor.start
                pitch = round((drag['origin'][1] - y) / self.row_height)
                notes = self.document.moved(drag['base'], delta, pitch)
            else:
                delta = self.snap(anchor.end + dx) - anchor.end
                notes = self.document.resized(drag['base'], delta)
            self._preview = {note.id: note for note in notes}
        self._schedule_redraw()
        return 'break'

    def _release(self, event=None):
        if self._drag is None:
            return 'break'
        if event is not None and self._drag.get('last') is not None:
            self._motion(event)
        preview = tuple(self._preview.values())
        self._drag, self._preview = None, {}
        if preview:
            self.document.commit(preview, label='拖动音符')
        self._changed()
        return 'break'

    def cancel_interaction(self):
        self._drag, self._preview = None, {}
        self._ruler_anchor = None
        self._schedule_redraw()

    def _double_click(self, event):
        x, y = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        self.cancel_interaction()
        if self._hit(x, y) is not None:
            return 'break'
        self.cursor_tick, self.cursor_pitch = self.snap(self._tick(x)), self._pitch(y)
        duration = max(1, round(self.grid_ticks)) if SNAPS[self.snap_var.get()] else self.document.ppqn
        identity = self.document.add(self._new_track(), int(self.channel_var.get()) - 1,
                                      self.cursor_pitch, self.cursor_tick, duration)
        self.selected = {identity}
        self._changed('已添加音符。')
        return 'break'

    def _ruler_press(self, event):
        self.cancel_interaction()
        self.canvas.focus_set()
        self.cursor_tick = self.snap(self._tick(self.canvas.canvasx(0) + event.x))
        self._ruler_anchor = self.cursor_tick
        self.region = None
        self._schedule_redraw()
        return 'break'

    def _ruler_motion(self, event):
        if getattr(self, '_ruler_anchor', None) is not None:
            end = self.snap(self._tick(self.canvas.canvasx(0) + event.x))
            self.region = tuple(sorted((self._ruler_anchor, end)))
            self._schedule_redraw()
        return 'break'

    def _ruler_release(self, event):
        self._ruler_motion(event)
        self._ruler_anchor = None
        if self.region and self.region[1] > self.region[0]:
            self.cursor_tick = self.region[0]
            self.selected = self.document.select_region(*self.region, track=self.active_track)
            self.region_start_var.set(self._beat_text(self.region[0], origin=True))
            self.region_end_var.set(self._beat_text(self.region[1], origin=True))
        self._changed()
        return 'break'

    def _new_track(self):
        if self.active_track is not None:
            return self.active_track
        rows = list(self.document.notes.values())
        return rows[0].track if rows else (1 if len(self.document.tracks) > 1 else 0)

    def _beat_text(self, tick, origin=False):
        return f'{tick / self.document.ppqn + int(origin):.6f}'.rstrip('0').rstrip('.')

    def _read_tick(self, text, origin=False):
        number = float(text)
        if not math.isfinite(number) or number < int(origin):
            raise ValueError('拍数必须是有效数字，起点从第 1 拍开始。')
        return round((number - int(origin)) * self.document.ppqn)

    def _properties(self):
        pitch, velocity = int(self.pitch_var.get()), int(self.velocity_var.get())
        start = self._read_tick(self.start_var.get(), origin=True)
        duration = self._read_tick(self.duration_var.get())
        if not 0 <= pitch <= 127 or not 1 <= velocity <= 127 or duration < 1:
            raise ValueError('音高为 0–127、力度为 1–127，音长至少为一个 MIDI tick。')
        return pitch, start, duration, velocity

    def _error(self, error):
        messagebox.showerror('MIDI 编辑', str(error), parent=self)

    def apply_properties(self):
        if len(self.selected) != 1:
            return
        try:
            pitch, start, duration, velocity = self._properties()
            old = self.document.notes[next(iter(self.selected))]
            self.document.commit([replace(old, pitch=pitch, start=start, end=start + duration, velocity=velocity)],
                                  label='音符参数')
            self._changed('单音参数已更新。')
        except (ValueError, OverflowError) as error:
            self._error(error)

    def add_from_properties(self):
        try:
            pitch, start, duration, velocity = self._properties()
            identity = self.document.add(self._new_track(), int(self.channel_var.get()) - 1,
                                          pitch, start, duration, velocity)
            self.selected = {identity}
            self.cursor_tick, self.cursor_pitch = start, pitch
            self._changed('已添加音符。')
            self._center_notes()
        except (ValueError, OverflowError) as error:
            self._error(error)

    def _update_inspector(self):
        self.apply_button.configure(state='normal' if len(self.selected) == 1 else 'disabled')
        if len(self.selected) == 1:
            note = self.document.notes[next(iter(self.selected))]
            self.pitch_var.set(str(note.pitch))
            self.start_var.set(self._beat_text(note.start, origin=True))
            self.duration_var.set(self._beat_text(note.end - note.start))
            self.velocity_var.set(str(note.velocity))
        elif not self.selected:
            self.pitch_var.set(str(self.cursor_pitch))
            self.start_var.set(self._beat_text(self.cursor_tick, origin=True))

    def select_region(self):
        try:
            start = self._read_tick(self.region_start_var.get(), origin=True)
            end = self._read_tick(self.region_end_var.get(), origin=True)
            if end <= start:
                raise ValueError('选段终点必须晚于起点。')
            self.cancel_interaction()
            self.region = (start, end)
            self.cursor_tick = start
            self.selected = self.document.select_region(start, end, self.active_track)
            self._changed('已按起音位置选择片段，包含起点、不包含终点。')
        except (ValueError, OverflowError) as error:
            self._error(error)

    def transpose(self, offset=None):
        try:
            offset = int(self.transpose_var.get()) if offset is None else offset
            if not -127 <= offset <= 127:
                raise ValueError('转调范围为 −127 至 +127 半音。')
            rows = [self.document.notes[i] for i in self.selected]
            moved = self.document.moved(rows, delta_pitch=offset)
            amount = moved[0].pitch - rows[0].pitch if rows else 0
            self.document.commit(moved, label='片段转调')
            self._changed(f'选中音符转调 {amount:+d} 半音。')
        except ValueError as error:
            self._error(error)

    def _nudge(self, ticks, pitch):
        self.cancel_interaction()
        self.document.move(self.selected, delta_ticks=round(ticks * self.grid_ticks), delta_pitch=pitch)
        self._changed()

    def copy(self):
        self.clipboard = [self.document.notes[i] for i in sorted(self.selected)]
        self.status_var.set(f'已复制 {len(self.clipboard)} 个音符；点击空白处或拍标定位后粘贴。')

    def paste(self):
        if not self.clipboard:
            return
        self.cancel_interaction()
        self.selected = self.document.paste(self.clipboard, self.cursor_tick, track=self.active_track)
        self._changed(f'已粘贴 {len(self.selected)} 个音符。')

    def delete(self):
        self.cancel_interaction()
        self.document.delete(self.selected)
        self.selected.clear()
        self._changed('已删除选中音符，可撤销。')

    def select_all(self):
        self.cancel_interaction()
        self.selected = {note.id for note in self.document.notes.values()
                         if self.active_track is None or note.track == self.active_track}
        self._changed()

    def undo(self):
        self.cancel_interaction()
        self.document.undo()
        self._changed('已撤销。')

    def redo(self):
        self.cancel_interaction()
        self.document.redo()
        self._changed('已重做。')

    def _changed(self, message=''):
        self.selected.intersection_update(self.document.notes)
        self._refresh_track_options()
        name = self.document.path.name if self.document.path else '未命名.mid'
        self.title(f'{"* " if self.document.dirty else ""}{name} — MIDI 编辑器')
        self.undo_button.configure(state='normal' if self.document.can_undo else 'disabled')
        self.redo_button.configure(state='normal' if self.document.can_redo else 'disabled')
        self._update_inspector()
        self._bounds()
        self.status_var.set(f'{len(self.document.notes)} 音 · 选中 {len(self.selected)} 音 · 光标第 {self._beat_text(self.cursor_tick, origin=True)} 拍'
                            + (f' · {message}' if message else ' · 编辑快捷键：Ctrl+Z/Y、Ctrl+C/V/A、Delete；方向键微调。'))
        self._schedule_redraw()

    def _shortcut(self, command, anywhere=False):
        focus = self.focus_get()
        if not anywhere and focus is not None and focus.winfo_class() in ('Entry', 'TEntry', 'TSpinbox', 'TCombobox', 'Text'):
            return None
        command()
        return 'break'

    def save(self):
        if self.export_path is not None:
            return self._save_to(self.export_path)
        try:
            destination = copy_destination(self.save_directory, self.document.path)
        except OSError as error:
            self._error(error)
            return False
        return self._save_to(destination, overwrite=False)

    def save_as(self):
        proposal = copy_destination(self.save_directory, self.document.path)
        destination = filedialog.asksaveasfilename(parent=self, title='另存 MIDI（默认保留原文件）',
            initialdir=str(self.save_directory), initialfile=proposal.name,
            defaultextension='.mid', filetypes=[('MIDI 文件', '*.mid *.midi')])
        return self._save_to(destination) if destination else False

    def _save_to(self, destination, *, overwrite=True):
        self._release()
        source = self.document.path
        try:
            path = self.document.save(destination, overwrite=overwrite)
        except (OSError, ValueError, OverflowError) as error:
            self._error(error)
            return False
        self.export_path = path
        self._changed(f'已保存 {path.name}。')
        if self.on_saved:
            try:
                self.on_saved(path, source)
            except Exception as error:
                self.status_var.set(f'MIDI 已保存，但刷新曲库失败：{error}')
        return True

    def open_file(self):
        path = filedialog.askopenfilename(parent=self, title='打开 MIDI',
            initialdir=str(self.save_directory), filetypes=[('MIDI 文件', '*.mid *.midi')])
        if not path:
            return
        try:
            document = MidiDocument.load(path)
        except Exception as error:
            self._error(error)
            return
        if not self.confirm_close():
            return
        # 保存提示可能刚覆盖了用户要重新打开的同一个文件。
        if self.document.path == Path(path).resolve():
            try:
                document = MidiDocument.load(path)
            except Exception as error:
                self._error(error)
                return
        self._load_document(document)
        self._center_notes()

    def confirm_close(self):
        self._release()
        if not self.document.dirty:
            return True
        answer = messagebox.askyesnocancel('尚未保存', '当前 MIDI 修改尚未保存，是否先保存？', parent=self)
        return self.save() if answer is True else answer is False

    def request_close(self):
        if not self.confirm_close():
            return False
        self.dispose()
        return True

    def dispose(self):
        if self._closed:
            return
        self._closed = True
        if self._center_id is not None:
            self.after_cancel(self._center_id)
            self._center_id = None
        if self._redraw_id is not None:
            self.after_cancel(self._redraw_id)
            self._redraw_id = None
        self.destroy()
        if self.on_closed:
            self.on_closed(self)
