"""Prepare region boards from the plan saved by the API."""

import json
from pathlib import Path

ROOT = Path(__file__).parent
BOARD_JS = (ROOT / 'layout_board.js').read_text(encoding='utf-8')
BOARD_CSS = (ROOT / 'layout_board.css').read_text(encoding='utf-8')
CELLS = [(row, column) for row in (1, 2, 0) for column in (1, 0, 2)]
CELL_NAMES = (
    ('左後側', '後方中央', '右後側'),
    ('左側中央', '中央', '右側中央'),
    ('左前側', '前方中央', '右前側'),
)


def layout_model(state):
    plan = state.get('plan') or {}
    scene = state.get('scene') or {}
    names = {item['item_id']: item['name'] for item in scene.get('items', [])}
    completed = {item for step in plan.get('steps', []) if step['status'] == 'completed'
                 for item in step['item_ids']}
    saved = {p['item_id']: p for p in plan.get('placements', [])}
    regions = []
    for region in scene.get('regions', []):
        region_id = region['region_id']
        items = [a['item_id'] for a in plan.get('assignments', [])
                 if a['region_id'] == region_id and a['item_id'] in names]
        if not items:
            continue
        occupied = [(p['row'], p['column']) for p in saved.values() if p['region_id'] == region_id]
        entries, suggested = [], False
        for item in items:
            if item in saved:
                row, column = saved[item]['row'], saved[item]['column']
            elif item in completed:
                row = column = None
            else:
                row, column = min(CELLS, key=occupied.count)
                occupied.append((row, column))
                suggested = True
            entries.append({'id': item, 'name': names[item], 'row': row,
                            'column': column, 'locked': item in completed})
        regions.append({'id': region_id, 'name': region['name'], 'items': entries, 'suggested': suggested})
    return json.dumps({'regions': regions, 'cell_names': CELL_NAMES, 'plan_version': plan.get('plan_version'),
                       'revision': state.get('revision'), 'session_id': state.get('sid'),
                       'notice': state.get('layout_notice'), 'attempt': state.get('layout_attempt'),
                       'saved': state.get('layout_saved', False)}, ensure_ascii=False)
