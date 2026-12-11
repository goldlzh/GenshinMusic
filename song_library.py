"""曲库排序与时间记录；时间戳和原有歌曲记忆共用同一份配置。"""

import math
import os
import copy
from pathlib import Path
import re
import time
import unicodedata
import uuid
from functools import lru_cache

from pypinyin import lazy_pinyin


SORT_MODES = {"name": "首字母 A–Z", "added": "添加时间", "played": "播放时间"}


def normalize_sort_mode(value):
    return value if isinstance(value, str) and value in SORT_MODES else "name"


def song_key(name):
    return os.path.normcase(name).replace("\\", "/")


def valid_timestamp(value):
    # 排除 JSON 中的字符串、布尔值、NaN 和超出日期范围的值。
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value) if 0 < value < 253402214400 and math.isfinite(value) else 0.0


@lru_cache(maxsize=8192)
def song_name_key(name):
    title = unicodedata.normalize("NFKC", os.path.splitext(name)[0]).casefold()
    romanized = "".join(lazy_pinyin(title))
    romanized = "".join(c for c in unicodedata.normalize("NFKD", romanized)
                        if not unicodedata.combining(c))
    # 歌名开头的括号、书名号、空白等不抢占字母顺序。
    romanized = romanized.lstrip()
    while romanized and not romanized[0].isalnum():
        romanized = romanized[1:]
    first = romanized[:1]
    group = 0 if first and "a" <= first <= "z" else (1 if first.isdigit() else 2)
    return group, romanized, name.casefold(), name


def song_entry(store, name):
    entry = store.get("songs", {}).get(song_key(name))
    return entry if isinstance(entry, dict) else {}


def edit_group(store, name):
    if not isinstance(name, str):
        return None
    value = song_entry(store, name).get('edit_group')
    return value if isinstance(value, str) and value else None


def related_versions(names, store, selected):
    """Keep the library's current order; only recorded edits belong together."""
    group = edit_group(store, selected)
    if group is None or selected not in names:
        return []
    related = [name for name in names if edit_group(store, name) == group]
    return related if len(related) > 1 else []


def link_edited_version(store, music_dir, source, destination):
    """A stable group survives renaming, branching edits and reopening the app."""
    library = os.path.normcase(os.path.realpath(music_dir))
    paths = [Path(path).resolve() if path else None for path in (source, destination)]
    settings = store.setdefault('settings', {})
    external = settings.get('midi_edit_sources')
    if not isinstance(external, dict):
        external = settings['midi_edit_sources'] = {}
    def inside(path):
        return path is not None and os.path.normcase(str(path.parent)) == library
    def identity(path):
        return os.path.normcase(str(path))
    origin = paths[0]
    group = (edit_group(store, origin.name) if inside(origin) else external.get(identity(origin))) if origin else None
    if not isinstance(group, str) or not group:
        group = uuid.uuid4().hex
    for path in paths:
        if path is None:
            continue
        if inside(path):
            songs = store.setdefault('songs', {})
            entry = songs.get(song_key(path.name))
            if not isinstance(entry, dict):
                entry = songs[song_key(path.name)] = {'file': path.name, 'labels': []}
            entry['edit_group'] = group
        else:
            external[identity(path)] = group
    return group


def copy_destination(directory, source):
    """Suggest an unused copy name, including when editing an existing copy."""
    stem = Path(source).stem if source else '新曲目'
    stem = re.sub(r'(?:-编辑(?:\(\d+\))?)+$', '', stem) or '新曲目'
    directory = Path(directory)
    index = 1
    while True:
        suffix = '' if index == 1 else f'({index})'
        path = directory / f'{stem}-编辑{suffix}.mid'
        if not path.exists():
            return path
        index += 1


def rename_filename(old_name, title):
    title = title.strip()
    if not title or any(ord(char) < 32 or char in '<>:"/\\|?*' for char in title):
        raise ValueError('名称不能为空，且不能包含路径或 <>:"/\\|?* 等字符。')
    suffix = Path(old_name).suffix
    if title.lower().endswith(('.mid', '.midi')):
        filename = title
        stem = title[:-len(Path(title).suffix)]
    else:
        stem, filename = title, title + suffix
    if not stem or stem.endswith(('.', ' ')) or stem.split('.')[0].upper() in {
            'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)),
            *(f'LPT{i}' for i in range(1, 10)), 'COM¹', 'COM²', 'COM³', 'LPT¹', 'LPT²', 'LPT³'}:
        raise ValueError('请使用有效的 Windows 文件名，不能以点结尾或使用设备保留名。')
    if len(filename.encode('utf-16-le')) // 2 > 255:
        raise ValueError('文件名过长，请缩短名称。')
    return filename


def renamed_song_store(store, old_name, new_name):
    result = copy.deepcopy(store)
    songs = result.setdefault('songs', {})
    entry = songs.pop(song_key(old_name), {})
    if not isinstance(entry, dict):
        entry = {}
    entry['file'] = new_name
    entry.setdefault('labels', [])
    songs[song_key(new_name)] = entry
    return result


def sort_songs(names, store, mode):
    mode = normalize_sort_mode(mode)
    if mode == "name":
        return sorted(names, key=song_name_key)
    field = "added_at" if mode == "added" else "last_played_at"
    return sorted(names, key=lambda name: (
        -valid_timestamp(song_entry(store, name).get(field)), song_name_key(name)))


def register_songs(names, music_dir, store, now=None):
    """旧曲库用文件创建时间初始化；此后新增歌曲记录首次发现的时间。"""
    now = time.time() if now is None else now
    settings = store.setdefault("settings", {})
    initial_scan = settings.get("library_indexed") is not True
    songs = store.setdefault("songs", {})
    changed = initial_scan
    for name in names:
        key = song_key(name)
        entry = songs.get(key)
        if not isinstance(entry, dict):
            entry = songs[key] = {"file": name, "labels": []}
            changed = True
        if valid_timestamp(entry.get("added_at")):
            continue
        added_at = now
        if initial_scan:
            try:
                stat = os.stat(os.path.join(music_dir, name))
                # Windows 的 birthtime/ctime 为创建时间；其他系统无 birthtime 时用修改时间。
                fallback = stat.st_ctime if os.name == "nt" else stat.st_mtime
                added_at = valid_timestamp(getattr(stat, "st_birthtime", fallback)) or now
            except OSError:
                pass
        entry["added_at"] = added_at
        changed = True
    settings["library_indexed"] = True
    return changed


def format_timestamp(value, missing="尚无记录"):
    timestamp = valid_timestamp(value)
    if not timestamp:
        return missing
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(timestamp))
    except (OSError, OverflowError, ValueError):
        return missing
