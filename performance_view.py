"""演奏时值谱与 21 键状态。绘图只在 Tk 主线程执行。"""

import bisect
import collections
import math
import time
import tkinter as tk
from tkinter import ttk

from midi_engine import NOTE_MAP, PlaybackSnapshot, TIME_EPSILON, normalize_available_keys


KEYS = tuple(NOTE_MAP.values())
KEY_INDEX = {key: i for i, key in enumerate(KEYS)}
KEY_PITCH = {key: pitch for pitch, key in NOTE_MAP.items()}
NOTE_NAMES = ('C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B')
COLORS = {
    'background': '#111c2b', 'grid': '#2b3e54', 'staff': '#56677d',
    'melody': '#72b6ff', 'accompaniment': '#b19bf3', 'past': '#506078',
    'active': '#5ce5af', 'recent': '#f7c873', 'text': '#dce6f4',
    'muted': '#8da0b8', 'key': '#233449', 'cursor': '#f7c873',
    'key_disabled': '#151e2a', 'key_disabled_text': '#69788b',
    'unavailable': '#ff737d', 'unavailable_past': '#a8525e', 'outside_grid': '#563440',
    'play_range': '#20394b', 'range_boundary': '#87cce9', 'selection_anchor': '#d5a1f5',
}
PHASE_NAMES = {'preview': '谱面预览', 'ready': '等待起播', 'countdown': '倒计时',
               'playing': '演奏中', 'paused': '已暂停', 'stopped': '已停止', 'finished': '演奏完成'}


def pitch_name(key):
    pitch = KEY_PITCH[key] if isinstance(key, str) else key
    return f'{NOTE_NAMES[pitch % 12]}{pitch // 12 - 1}'


def pitch_degree(pitch, chromatic=False):
    degree = (pitch // 12 - 4) * 7 + (0, 0, 1, 1, 2, 3, 3, 4, 4, 5, 5, 6)[pitch % 12]
    return degree + (.5 if chromatic and pitch % 12 in (1, 3, 6, 8, 10) else 0)


def time_text(seconds):
    if seconds < 0:
        return '-' + time_text(-seconds)
    minutes, ms = divmod(round(seconds * 1000), 60000)
    return f'{minutes}:{ms // 1000:02d}.{ms % 1000:03d}'


class ScheduleIndex:
    """按键/音高二分定位可见音符，前缀最晚结束时间兼容重叠的不可奏音。"""

    def __init__(self, notes=()):
        self.notes = tuple(notes)
        self.total = max((note.end for note in self.notes), default=0.0)
        self.start = min((note.start for note in self.notes), default=0.0)
        groups = collections.defaultdict(list)
        for index, note in enumerate(self.notes):
            groups[getattr(note, 'key', None) or note.pitch].append((index, note))
        self.groups = []
        for group in groups.values():
            group.sort(key=lambda item: item[1].start)
            ends, latest = [], -math.inf
            for _, note in group:
                latest = max(latest, note.end)
                ends.append(latest)
            self.groups.append((group, [note.start for _, note in group], ends))

    def visible(self, left, right):
        result = []
        for group, starts, ends in self.groups:
            first = bisect.bisect_right(ends, left)
            last = bisect.bisect_left(starts, right)
            result.extend((index, note) for index, note in group[first:last] if note.end > left)
        return result


def note_color(index, note, snapshot):
    if index in snapshot.active_note_ids:
        return COLORS['active']
    if note.end <= snapshot.position or note.start < snapshot.position - TIME_EPSILON:
        return COLORS['past']
    return COLORS['melody' if note.melody else 'accompaniment']


class PerformanceView(ttk.Frame):
    def __init__(self, parent, *, on_detach=None, on_seek=None, view_mode=None, window_span=None,
                 on_key_toggle=None, available_keys=None):
        super().__init__(parent)
        self.index = ScheduleIndex()
        self.unavailable_index = ScheduleIndex()
        self.low_degree, self.high_degree = 0, 20
        self.snapshot = PlaybackSnapshot()
        self.song_name = ''
        self.detail = ''
        self.on_seek = on_seek
        self.on_key_toggle = on_key_toggle
        self.available_keys = normalize_available_keys(available_keys)
        self._drawn_timeline = None
        self.view_mode = view_mode or tk.StringVar(self, value='五线谱时值')
        self.window_span = window_span or tk.StringVar(self, value='8 秒')
        self._revision = 0
        self._last_signature = None
        self._items = {}
        self._note_styles = {}
        self._key_items = {}
        self._key_styles = {}
        self._key_size = None
        self._unavailable_items = {}
        self._hover_text = ''
        self._status_text = ''
        self._manual_left = None
        self.play_range = None
        self.selection_anchor = None
        self.follow_var = tk.BooleanVar(self, value=True)

        toolbar = ttk.Frame(self)
        ttk.Label(toolbar, text='谱面:').pack(side='left', padx=(4, 3))
        view_combo = ttk.Combobox(toolbar, textvariable=self.view_mode, state='readonly',
                                  values=('五线谱时值', '长条谱'), width=12)
        view_combo.pack(side='left')
        ttk.Label(toolbar, text='时间窗:').pack(side='left', padx=(12, 3))
        span_combo = ttk.Combobox(toolbar, textvariable=self.window_span, state='readonly',
                                  values=('4 秒', '8 秒', '12 秒'), width=6)
        span_combo.pack(side='left')
        ttk.Checkbutton(toolbar, text='跟随演奏', variable=self.follow_var,
                        command=self._invalidate).pack(side='left', padx=8)
        if on_detach:
            ttk.Button(toolbar, text='独立窗口 / 置顶', command=on_detach).pack(side='right', padx=4)
        view_combo.bind('<<ComboboxSelected>>', self._invalidate)
        span_combo.bind('<<ComboboxSelected>>', self._invalidate)

        self.canvas = tk.Canvas(self, height=140, background=COLORS['background'],
                                highlightthickness=0)
        self.canvas.bind('<MouseWheel>', self._on_wheel)
        self.canvas.bind('<Button-4>', self._on_wheel)
        self.canvas.bind('<Button-5>', self._on_wheel)
        self.canvas.bind('<Button-1>', self._on_score_click)
        self.canvas.tag_bind('unavailable', '<Enter>', self._show_unavailable_hint)
        self.canvas.tag_bind('unavailable', '<Leave>', self._hide_unavailable_hint)
        self.time_scrollbar = ttk.Scrollbar(self, orient='horizontal', command=self._scroll_time)
        self.keyboard_canvas = tk.Canvas(self, height=66, background=COLORS['background'],
                                         highlightthickness=0, cursor='hand2' if on_key_toggle else '')
        self.keyboard_canvas.bind('<Button-1>', self._on_key_click)
        legend = ttk.Label(self, text='绿：按下  蓝/紫：旋律/伴奏  灰：已释放/跳过  红：无法演奏  金边：刚触发；线长表示音长',
                            font=('Microsoft YaHei UI', 8))
        hint = ttk.Label(self, text='谱面：滚轮浏览、左键定位；琴键：点击启用/禁用（暗色划线）· 自动保存',
                         font=('Microsoft YaHei UI', 8))
        self.status_var = tk.StringVar(value='下方琴键可点击启用/禁用；解析歌曲后显示谱面。')
        self.status_label = ttk.Label(self, textvariable=self.status_var, font=('Microsoft YaHei UI', 8))
        # 可点击键盘优先保留完整三排；矮窗口先压缩说明与谱面，不隐藏低音键。
        self.keyboard_canvas.pack(side='bottom', fill='x')
        toolbar.pack(fill='x', pady=(2, 3))
        self.status_label.pack(side='bottom', fill='x', padx=3, pady=(0, 2))
        hint.pack(side='bottom', anchor='w', padx=3)
        legend.pack(side='bottom', anchor='w', padx=3)
        self.time_scrollbar.pack(side='bottom', fill='x')
        self.canvas.pack(fill='both', expand=True)
        self.bind('<Configure>', self._invalidate)

    def _invalidate(self, event=None):
        self._last_signature = None

    def set_available_keys(self, keys):
        keys = normalize_available_keys(keys)
        if keys != self.available_keys:
            self.available_keys = keys
            self._invalidate()
            self.update_state(self.snapshot, force=True)

    def _on_key_click(self, event):
        # 键盘和谱面分属两个 Canvas；只命中实际键框，行标题和键间空隙不处理。
        if self.on_key_toggle is not None:
            for key, (rect, _) in self._key_items.items():
                x1, y1, x2, y2 = self.keyboard_canvas.coords(rect)
                if x1 <= event.x <= x2 and y1 <= event.y <= y2:
                    # 设置由 App 保存成功后同步回来，避免保存失败时显示状态与实际状态不符。
                    self.on_key_toggle(key)
                    break
        return 'break'

    def set_schedule(self, notes, song_name='', detail='', *, unavailable=()):
        self.index = ScheduleIndex(notes)
        self.unavailable_index = ScheduleIndex(unavailable)
        degrees = [pitch_degree(note.pitch, chromatic=True) for note in self.unavailable_index.notes]
        self.low_degree = min(0, math.floor(min(degrees, default=0)))
        self.high_degree = max(20, math.ceil(max(degrees, default=20)))
        self.song_name, self.detail = song_name, detail
        self.snapshot = PlaybackSnapshot()
        self.canvas.delete('note')
        self._items.clear()
        self._note_styles.clear()
        self.canvas.delete('unavailable')
        self._unavailable_items.clear()
        self._hover_text = ''
        self._manual_left = None
        self._drawn_timeline = None
        self.play_range = None
        self.selection_anchor = None
        self.canvas.delete('play-range', 'selection-anchor')
        self.follow_var.set(True)
        self._revision += 1
        self._invalidate()

    def _range_position(self, seconds):
        if seconds is None or not self.index.notes:
            return None
        try:
            seconds = float(seconds)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(seconds):
            return None
        return max(0.0, min(seconds, self.index.total))

    def set_play_range(self, start_seconds=None, end_seconds=None):
        """只显示演奏秒数对应的选区；传入 None 清除，不改变播放位置或时间轴。"""
        start, end = self._range_position(start_seconds), self._range_position(end_seconds)
        selected = tuple(sorted((start, end))) if start is not None and end is not None else None
        if selected is not None and selected[1] - selected[0] <= TIME_EPSILON:
            selected = None
        if selected != self.play_range:
            self.play_range = selected
            self._invalidate()
            self.update_state(self.snapshot, force=True)

    def set_selection_anchor(self, seconds):
        """显示两点选段的首点；None 清除提示，不改变原有点击定位回调。"""
        anchor = self._range_position(seconds)
        if anchor != self.selection_anchor:
            self.selection_anchor = anchor
            self._invalidate()
            self.update_state(self.snapshot, force=True)

    def _time_bounds(self, span):
        start = min(0.0, self.unavailable_index.start)
        end = max(self.index.total, self.unavailable_index.total, 0.0)
        return start - span * .23, end + span * .77

    def _scroll_time(self, action, value, unit=None):
        span = float(self.window_span.get().split()[0])
        low, high = self._time_bounds(span)
        left = self._manual_left if self._manual_left is not None else self.snapshot.position - span * .23
        if action == 'moveto':
            left = low + float(value) * (high - low)
        elif action == 'scroll':
            left += float(value) * span * (.9 if unit == 'pages' else .1)
        self._manual_left = max(low, min(left, high - span))
        self.follow_var.set(False)
        self._invalidate()
        self.update_state(self.snapshot, force=True)

    def _on_wheel(self, event):
        number = getattr(event, 'num', None)
        steps = -1 if number == 4 else 1 if number == 5 else -getattr(event, 'delta', 0) / 120.0
        if getattr(event, 'state', 0) & 0x0001:
            steps *= .1
        if steps:
            self._scroll_time('scroll', steps, 'units')
        return 'break'

    def follow_position(self):
        """用户主动定位时，让谱面跟着定位光标移动。"""
        self.follow_var.set(True)
        self._manual_left = None
        self._invalidate()

    def _on_score_click(self, event):
        if not self.on_seek or not self.index.notes or self._drawn_timeline is None:
            return 'break'
        margin, right, left_time, pixels_per_second = self._drawn_timeline
        if not margin <= event.x <= right:
            return 'break'
        position = left_time + (event.x - margin) / pixels_per_second
        # 命中音头时对齐它的起音；点击延长线仍按点击处时间定位，不倒回旧音头。
        current = self.canvas.find_withtag('current')
        if current:
            tag = next((tag for tag in self.canvas.gettags(current[0]) if tag.startswith('note:')), None)
            if tag:
                note = self.index.notes[int(tag.split(':')[1])]
                head_x = margin + (note.start - left_time) * pixels_per_second
                if abs(event.x - head_x) <= 6:
                    position = note.start
        self.on_seek(max(0.0, min(position, self.index.total)))
        return 'break'

    def _show_unavailable_hint(self, event):
        current = self.canvas.find_withtag('current')
        if not current:
            return
        tag = next((tag for tag in self.canvas.gettags(current[0]) if tag.startswith('unavailable:')), None)
        if tag:
            note = self.unavailable_index.notes[int(tag.split(':')[1])]
            self._hover_text = f'{pitch_name(note.pitch)} · {note.reason} · {time_text(note.start)} ～ {time_text(note.end)} · 仅显示，不发送按键'
            self.status_var.set(self._hover_text)

    def _hide_unavailable_hint(self, event):
        self._hover_text = ''
        self.status_var.set(self._status_text)

    def update_state(self, snapshot, *, wall_time=None, force=False):
        self.snapshot = snapshot
        if not force and not self.winfo_ismapped():
            return
        wall_time = time.perf_counter() if wall_time is None else wall_time
        recent = frozenset(index for index, when in snapshot.recent_triggers if 0 <= wall_time - when <= .18)
        width, height = max(self.canvas.winfo_width(), 200), max(self.canvas.winfo_height(), 70)
        signature = (self._revision, round(snapshot.position, 3), snapshot.phase,
                     snapshot.active_note_ids, recent, width, height,
                     self.keyboard_canvas.winfo_width(), self.view_mode.get(), self.window_span.get())
        signature += (self.follow_var.get(), self._manual_left, self.play_range, self.selection_anchor)
        if signature == self._last_signature:
            return
        self._last_signature = signature
        self.status_label.configure(wraplength=max(100, width - 6))
        span = float(self.window_span.get().split()[0])
        margin, right = 58.0, width - 8.0
        left_time = snapshot.position - span * .23
        low, high = self._time_bounds(span)
        if not self.follow_var.get():
            if self._manual_left is None:
                self._manual_left = left_time
            left_time = max(low, min(self._manual_left, high - span))
        else:
            self._manual_left = None
        self.time_scrollbar.set((left_time - low) / (high - low), (left_time + span - low) / (high - low))
        pixels_per_second = (right - margin) / span
        self._drawn_timeline = (margin, right, left_time, pixels_per_second)

        def x_at(seconds):
            return margin + (seconds - left_time) * pixels_per_second

        top, bottom = (38.0 if self.unavailable_index.notes else 23.0), height - 6.0
        row_height = (bottom - top) / (self.high_degree - self.low_degree + 1)
        staff_low, staff_high = self.low_degree - 4, self.high_degree + 2
        step = (bottom - top) / (staff_high - staff_low)
        staff = self.view_mode.get() == '五线谱时值'

        def y_at(degree):
            return (bottom - (degree - staff_low) * step if staff else
                    bottom - (degree - self.low_degree + .5) * row_height)

        self._draw_grid(width, height, margin, right, left_time, span, x_at, y_at, staff, row_height)
        visible = self.index.visible(left_time, left_time + span)
        visible_ids = {index for index, _ in visible}
        for index in list(self._items):
            if index not in visible_ids:
                for item in self._items.pop(index):
                    self.canvas.delete(item)
                self._note_styles.pop(index, None)
        for index, note in visible:
            if index not in self._items:
                tags = ('note', f'note:{index}')
                self._items[index] = (
                    self.canvas.create_rectangle(0, 0, 0, 0, tags=tags),
                    self.canvas.create_oval(0, 0, 0, 0, tags=tags),
                    self.canvas.create_line(0, 0, 0, 0, tags=tags),
                    self.canvas.create_line(0, 0, 0, 0, tags=tags),
                    self.canvas.create_text(0, 0, text=note.key, tags=tags,
                                            fill=COLORS['background'], font=('Consolas', 8, 'bold')),
                )
            bar, head, stem, ledger, label = self._items[index]
            degree = KEY_INDEX[note.key]
            x1, x2, y = max(margin, x_at(note.start)), min(right, x_at(note.end)), y_at(degree)
            x2 = max(x1 + 1.5, x2)
            color = note_color(index, note, snapshot)
            active = index in snapshot.active_note_ids
            outline = COLORS['recent'] if index in recent and not active else color
            half = max(1.3, min(6.0, row_height * .35))
            head_x = x_at(note.start)
            head_visible = staff and margin <= head_x <= right - 4
            ledger_degree = 7 if degree == 7 else 19 if degree >= 19 else None
            label_visible = not staff and row_height >= 12 and x2 - x1 >= 20
            style = (color, outline, staff, head_visible, label_visible)
            if self._note_styles.get(index) != style:
                self.canvas.itemconfigure(bar, fill=color, outline=outline)
                self.canvas.itemconfigure(head, fill=color, outline=outline,
                                          state='normal' if head_visible else 'hidden')
                self.canvas.itemconfigure(stem, fill=color, state='normal' if head_visible else 'hidden')
                self.canvas.itemconfigure(ledger, fill=COLORS['staff'],
                                          state='normal' if head_visible and ledger_degree is not None else 'hidden')
                self.canvas.itemconfigure(label, state='normal' if label_visible else 'hidden')
                self._note_styles[index] = style
            if staff:
                self.canvas.coords(bar, x1, y - 1, x2, y + 1)
                if head_visible:
                    radius = max(2, min(4.3, step * .7))
                    self.canvas.coords(head, head_x - radius * 1.4, y - radius,
                                       head_x + radius * 1.4, y + radius)
                    stem_x = head_x + radius * 1.2
                    self.canvas.coords(stem, stem_x, y, stem_x, max(top, y - step * 3))
                if ledger_degree is not None and head_visible:
                    self.canvas.coords(ledger, head_x - 8, y_at(ledger_degree), head_x + 8, y_at(ledger_degree))
                    self.canvas.tag_lower(ledger, head)
            else:
                self.canvas.coords(bar, x1, y - half, x2, y + half)
                if label_visible:
                    self.canvas.coords(label, (x1 + x2) / 2, y)
        self._draw_unavailable(left_time, span, margin, right, x_at, y_at, staff, row_height, snapshot)
        self._draw_play_range(margin, right, top, bottom, x_at)
        self.canvas.delete('cursor')
        cursor_x = x_at(snapshot.position)
        if margin <= cursor_x <= right:
            self.canvas.create_line(cursor_x, top - 4, cursor_x, bottom, fill=COLORS['cursor'], width=2, tags='cursor')
            self.canvas.create_polygon(cursor_x - 4, top - 5, cursor_x + 4, top - 5, cursor_x, top,
                                       fill=COLORS['cursor'], outline='', tags='cursor')
        if not self.index.notes and not self.unavailable_index.notes:
            self.canvas.create_text((margin + right) / 2, height / 2,
                                     text='选择歌曲并解析后，音符将在这里显示', fill=COLORS['muted'],
                                     font=('Microsoft YaHei UI', 10), tags='cursor')
        self._draw_keyboard(snapshot, recent)
        held = [self.index.notes[index].key for index in snapshot.active_note_ids if 0 <= index < len(self.index.notes)]
        key_text = ' '.join(held[:9]) + (' …' if len(held) > 9 else '')
        state_text = f'按下 {len(held)} 键：{key_text}' if held else '当前未按键'
        title = self.song_name if len(self.song_name) <= 24 else self.song_name[:23] + '…'
        missing = f' · 无法演奏 {len(self.unavailable_index.notes)} 音' if self.unavailable_index.notes else ''
        selection = (f' · 选区 {time_text(self.play_range[0])} ～ {time_text(self.play_range[1])}'
                     if self.play_range is not None else '')
        if self.selection_anchor is not None:
            selection += f' · 首点 {time_text(self.selection_anchor)}，再点击一个位置完成选段'
        self._status_text = (f'{PHASE_NAMES.get(snapshot.phase, "预览")}  {time_text(snapshot.position)} / '
                             f'{time_text(self.index.total)}  ·  {state_text}{missing}{selection}  ·  {title} {self.detail}')
        self.status_var.set(self._hover_text or self._status_text)

    def _draw_play_range(self, margin, right, top, bottom, x_at):
        canvas = self.canvas
        canvas.delete('play-range', 'selection-anchor')
        if self.play_range is not None:
            start, end = self.play_range
            left_x, right_x = max(margin, x_at(start)), min(right, x_at(end))
            if right_x > left_x:
                canvas.create_rectangle(left_x, top - 4, right_x, bottom,
                                        fill=COLORS['play_range'], outline='', state='disabled',
                                        tags=('play-range', 'play-range-fill'))
                # 留在底色之上、网格和音符之下，不能遮挡已有长音或不可奏音。
                canvas.tag_raise('play-range-fill', 'grid-background')
            first_caption_bottom = None
            for seconds, text, tag in ((start, '起点', 'play-range-start'), (end, '终点', 'play-range-end')):
                x = x_at(seconds)
                if margin <= x <= right:
                    canvas.create_line(x, top - 4, x, bottom, fill=COLORS['range_boundary'], width=2,
                                       state='disabled', tags=('play-range', tag))
                    anchor, dx = ('nw', 4) if text == '起点' else ('ne', -4)
                    if x < margin + 40:
                        anchor, dx = 'nw', 4
                    elif x > right - 40:
                        anchor, dx = 'ne', -4
                    caption_y = (first_caption_bottom + 2 if first_caption_bottom is not None
                                 and x_at(end) - x_at(start) < 70 else top)
                    caption = canvas.create_text(x + dx, caption_y, text=text, anchor=anchor,
                                                 fill=COLORS['range_boundary'], font=('Microsoft YaHei UI', 8),
                                                 state='disabled', tags=('play-range', 'play-range-caption'))
                    bounds = canvas.bbox(caption)
                    if bounds:
                        canvas.move(caption, max(0, margin - bounds[0]) - max(0, bounds[2] - right), 0)
                        if text == '起点':
                            first_caption_bottom = bounds[3]
        if self.selection_anchor is not None:
            x = x_at(self.selection_anchor)
            if margin <= x <= right:
                canvas.create_line(x, top - 4, x, bottom, fill=COLORS['selection_anchor'], width=2,
                                   dash=(4, 3), state='disabled', tags=('selection-anchor', 'selection-anchor-line'))
                anchor, dx = ('ne', -4) if x > (margin + right) / 2 else ('nw', 4)
                canvas.create_text(x + dx, top, text='首点', anchor=anchor,
                                   fill=COLORS['selection_anchor'], font=('Microsoft YaHei UI', 8),
                                   state='disabled', tags=('selection-anchor', 'selection-anchor-caption'))

    def _draw_unavailable(self, left, span, margin, right, x_at, y_at, staff, row_height, snapshot):
        visible = self.unavailable_index.visible(left, left + span)
        visible_ids = {index for index, _ in visible}
        for index in list(self._unavailable_items):
            if index not in visible_ids:
                for item in self._unavailable_items.pop(index):
                    self.canvas.delete(item)
        for index, note in visible:
            if index not in self._unavailable_items:
                tags = ('unavailable', f'unavailable:{index}')
                self._unavailable_items[index] = (
                    self.canvas.create_rectangle(0, 0, 0, 0, tags=tags),
                    self.canvas.create_oval(0, 0, 0, 0, tags=tags, width=2),
                    self.canvas.create_text(0, 0, text=pitch_name(note.pitch), anchor='sw',
                                            tags=tags, font=('Consolas', 8, 'bold')),
                )
            bar, head, label = self._unavailable_items[index]
            color = COLORS['unavailable_past'] if note.end <= snapshot.position else COLORS['unavailable']
            x1, x2 = max(margin, x_at(note.start)), min(right, x_at(note.end))
            x2 = max(x1 + 2, x2)
            y = y_at(pitch_degree(note.pitch, chromatic=not staff))
            half = 2.5 if staff else max(1.3, min(5, row_height * .3))
            self.canvas.coords(bar, x1, y - half, x2, y + half)
            # 五线谱中升音与本位音共用线位，空心虚线保留下面可奏长音的颜色。
            self.canvas.itemconfigure(bar, fill='' if staff else color, outline=color,
                                      dash=(3, 2) if staff else ())
            head_x = x_at(note.start)
            head_visible = staff and margin <= head_x <= right - 4
            self.canvas.coords(head, head_x - 4, y - 2.5, head_x + 4, y + 2.5)
            self.canvas.itemconfigure(head, fill='', outline=color,
                                      state='normal' if head_visible else 'hidden')
            self.canvas.coords(label, x1 + 4, y - 3)
            self.canvas.itemconfigure(label, fill=color)

    def _draw_grid(self, width, height, margin, right, left_time, span, x_at, y_at, staff, row_height):
        canvas = self.canvas
        canvas.delete('grid')
        canvas.create_rectangle(margin, y_at(20.5), right, y_at(-.5), fill='#162638', outline='',
                                tags=('grid', 'grid-background'))
        if staff:
            for degree in (-3, -1, 1, 3, 5, 9, 11, 13, 15, 17):
                canvas.create_line(margin, y_at(degree), right, y_at(degree),
                                   fill=COLORS['staff'], tags='grid')
            for text, degree in (('高音 G', 13), ('低音 F', 1)):
                canvas.create_text(margin - 7, y_at(degree), text=text, anchor='e',
                                   fill=COLORS['muted'], font=('Microsoft YaHei UI', 8), tags='grid')
            canvas.create_text(margin - 7, y_at(7), text='C4', anchor='e',
                               fill=COLORS['muted'], font=('Consolas', 8), tags='grid')
        else:
            for degree in range(self.low_degree, self.high_degree + 1):
                octave, note_index = divmod(degree, 7)
                pitch = 48 + octave * 12 + (0, 2, 4, 5, 7, 9, 11)[note_index]
                key = NOTE_MAP.get(pitch)
                y = y_at(degree)
                canvas.create_line(margin, y + row_height / 2, right, y + row_height / 2,
                                   fill=(COLORS['outside_grid'] if key is None else
                                         COLORS['staff'] if degree % 7 == 0 else COLORS['grid']), tags='grid')
                if row_height >= 11 or degree % 7 == 0:
                    canvas.create_text(margin - 5, y, text=f'{key} {pitch_name(key)}' if key else pitch_name(pitch), anchor='e',
                                       fill=COLORS['muted'] if key else COLORS['unavailable'], font=('Consolas', 8), tags='grid')
        tick_step = 2 if span > 8 else 1
        tick = math.ceil(left_time / tick_step) * tick_step
        while tick < left_time + span:
            x = x_at(tick)
            canvas.create_line(x, 23, x, height - 6, fill=COLORS['grid'], dash=(2, 4), tags='grid')
            canvas.create_text(x, 10, text=time_text(tick).rsplit('.', 1)[0],
                               fill=COLORS['muted'], font=('Consolas', 8), tags='grid')
            tick += tick_step
        canvas.tag_lower('grid')

    def _draw_keyboard(self, snapshot, recent):
        canvas = self.keyboard_canvas
        width, height = max(canvas.winfo_width(), 200), max(canvas.winfo_height(), 66)
        active_keys = {self.index.notes[index].key for index in snapshot.active_note_ids
                       if 0 <= index < len(self.index.notes)}
        recent_keys = {self.index.notes[index].key for index in recent if 0 <= index < len(self.index.notes)}
        if self._key_size != (width, height):
            canvas.delete('all')
            self._key_items.clear()
            self._key_styles.clear()
            self._key_size = width, height
            cell_w, cell_h = (width - 45) / 7, height / 3
            for row, (label, keys) in enumerate((('高', KEYS[14:]), ('中', KEYS[7:14]), ('低', KEYS[:7]))):
                y1, y2 = row * cell_h + 2, (row + 1) * cell_h - 2
                canvas.create_text(17, (y1 + y2) / 2, text=label, fill=COLORS['muted'],
                                   font=('Microsoft YaHei UI', 8))
                for column, key in enumerate(keys):
                    x1, x2 = 36 + column * cell_w, 36 + (column + 1) * cell_w - 5
                    rect = canvas.create_rectangle(x1, y1, x2, y2)
                    text = canvas.create_text((x1 + x2) / 2, (y1 + y2) / 2,
                                               text=f'{key} · {pitch_name(key)}', font=('Consolas', 9, 'bold'))
                    self._key_items[key] = rect, text
        for key, (rect, text) in self._key_items.items():
            enabled = key in self.available_keys
            pressed = enabled and key in active_keys
            triggered = enabled and key in recent_keys
            style = (enabled, pressed, triggered)
            if self._key_styles.get(key) == style:
                continue
            fill = COLORS['key_disabled'] if not enabled else COLORS['active'] if pressed else COLORS['key']
            outline = COLORS['recent'] if triggered and not pressed else fill
            text_color = COLORS['key_disabled_text'] if not enabled else COLORS['background'] if pressed else COLORS['text']
            font = ('Consolas', 9, 'bold') if enabled else ('Consolas', 9, 'bold', 'overstrike')
            canvas.itemconfigure(rect, fill=fill, outline=outline, width=2 if triggered else 1)
            canvas.itemconfigure(text, fill=text_color, font=font)
            self._key_styles[key] = style
