"""Export synthetic custom-key cases to verify Android against the desktop engine."""
import itertools
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from midi_engine import (KEY_ROWS, MidiNote, DURATION_MODES, find_best_transpose,
                         finalize_notes, build_schedule)


def export(android_root):
    tagged = [MidiNote(t, t + length, pitch, 0, 0, melody, t + length + 1)
              for t, length, pitch, melody in [
                  (2, 2, 60, True), (2, 1, 48, False), (2.012, .8, 52, False),
                  (2.02, .9, 55, False), (2.3, .2, 84, False), (3, .5, 72, True),
                  (3.5, .5, 62, True), (4, .5, 65, True), (5, .5, 61, True),
                  (10, .001, 83, True)]]
    masks = [''.join(KEY_ROWS), KEY_ROWS[0] + KEY_ROWS[1], KEY_ROWS[0], 'Q', 'ZQ', 'ASGWT', '']
    lines = []
    count = 0
    for mask, mode, fold, speed in itertools.product(masks, DURATION_MODES, (False, True), (.5, 1., 2.)):
        keys = frozenset(mask)
        offsets = [find_best_transpose(tagged, f, keys) for f in (False, True)]
        offset = offsets[int(fold)]
        lines.append('\t'.join(map(str, ['C', count, mode, int(fold), speed, offset, *offsets, mask or '-'])))
        for n in tagged:
            lines.append('\t'.join(map(str, ['N', n.start, n.end, n.pitch, int(n.melody), n.pedal_end])))
        notes = finalize_notes(tagged, offset, fold, log=lambda _: None, duration_mode=mode,
                               sustain_pedal=True, available_keys=keys)
        for n in build_schedule(notes, speed):
            assert n.key in keys
            lines.append('\t'.join(map(str, ['E', n.start, n.end, n.key, int(n.melody)])))
        count += 1
    path = Path(android_root) / 'app/src/test/resources/available_keys.tsv'
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print(f'Exported {count} custom-key timing scenarios.')


if __name__ == '__main__': export(sys.argv[1])
