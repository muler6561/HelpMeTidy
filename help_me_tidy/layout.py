"""Schematic placements for a plan. A cell describes intent, never object size."""

from collections import Counter, defaultdict
from typing import Literal

from pydantic import Field

from .scene import Contract, Text, allocate_id


class Cell(Contract):
    row: int = Field(ge=0, le=2)
    column: int = Field(ge=0, le=2)


class Placement(Cell):
    item_id: Text
    region_id: Text
    basis: Literal['daily_access', 'rare_storage', 'manual'] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )


class LayoutHint(Contract):
    item_id: Text
    reference_item_id: Text
    relation: Literal['near', 'separate']


CELLS = [(row, column) for row in (1, 2, 0) for column in (1, 0, 2)]


def completed_items(plan):
    if plan is None:
        return set()
    return {item for step in plan.steps if step.status == 'completed' for item in step.item_ids}


def distance(left, right):
    return abs(left[0] - right[0]) + abs(left[1] - right[1])


def seed_placements(assignments, requirements, previous=None, *, hints=(), regions=None):
    """Reuse existing cells and place new items only in the regions being planned."""
    targets = {entry.item_id: entry.region_id for entry in assignments}
    old_targets = {a.item_id: a.region_id for a in previous.assignments} if previous else {}
    locked = {item for item in completed_items(previous) if old_targets.get(item) == targets.get(item)}
    frequency = {}
    for req in requirements.entries:
        if req.rule == 'usage_frequency':
            frequency.update(dict.fromkeys(req.item_ids, req.value))

    kept = []
    for placement in previous.placements if previous else ():
        item = placement.item_id
        if targets.get(item) != placement.region_id:
            continue
        usage = {'daily_access': 'daily', 'rare_storage': 'rarely'}.get(placement.basis)
        if item not in locked and usage and frequency.get(item) != usage:
            placement = placement.model_copy(update={'basis': None})
        kept.append(placement)
    kept_ids = {p.item_id for p in kept}

    relationships = defaultdict(dict)
    for hint in hints:
        item, anchor = hint.item_id, hint.reference_item_id
        if item != anchor and item in targets and targets[item] == targets.get(anchor):
            # Prefer separation when the model returns competing suggestions.
            relation = relationships[item].get(anchor)
            relation = 'separate' if 'separate' in (relation, hint.relation) else 'near'
            relationships[item][anchor] = relationships[anchor][item] = relation

    occupied = defaultdict(Counter)
    locations = {}
    for placement in kept:
        cell = (placement.row, placement.column)
        occupied[placement.region_id][cell] += 1
        locations[placement.item_id] = cell

    priority = {'daily': 0, 'rarely': 2}
    order = sorted(assignments, key=lambda a: priority.get(frequency.get(a.item_id), 1))
    for entry in order:
        item, region = entry.item_id, entry.region_id
        if item in kept_ids or item in locked or (regions is not None and region not in regions):
            continue
        peers = relationships[item]
        usage = frequency.get(item)
        facing_row = {'daily': 2, 'rarely': 0}.get(usage, 1)

        def score(cell):
            separate = sum(distance(cell, locations[anchor]) < 2 for anchor, relation in peers.items()
                           if relation == 'separate' and anchor in locations)
            nearby = sum(distance(cell, locations[anchor]) for anchor, relation in peers.items()
                         if relation == 'near' and anchor in locations)
            row_distance = abs(cell[0] - facing_row)
            access = row_distance if usage in priority else 0
            return separate, occupied[region][cell], access, nearby, row_distance

        row, column = min(CELLS, key=score)
        basis = {'daily': 'daily_access', 'rarely': 'rare_storage'}.get(usage) if row == facing_row else None
        placed = Placement(item_id=item, region_id=region, row=row, column=column, basis=basis)
        kept.append(placed)
        occupied[region][(row, column)] += 1
        locations[item] = (row, column)
    return kept


CELL_NAMES = (
    ('左後側', '後方中央', '右後側'),
    ('左側中央', '中央', '右側中央'),
    ('左前側', '前方中央', '右前側'),
)


def placement_steps(scene, plan, *, regions=None):
    """Refresh pending steps in the edited regions using stable, already placed anchors."""
    from .tools import PlanStep

    items = {item.item_id: item.name for item in scene.items}
    names = {region.region_id: region.name for region in scene.regions}
    placements = {item.item_id: item for item in plan.placements}
    anchors = defaultdict(list)
    for step in plan.steps:
        if step.status == 'completed':
            for item_id in step.item_ids:
                if placement := placements.get(item_id):
                    anchors[placement.region_id].append(placement)

    steps = []
    for step in plan.steps:
        region = step.target_region_id
        if step.status == 'completed' or (regions is not None and region not in regions):
            steps.append(step)
            continue
        if not any(item in placements for item in step.item_ids):
            steps.append(step)
            continue
        for item_id in step.item_ids:
            placement = placements.get(item_id)
            item = f'「{items[item_id]}」'
            target = f'「{names[region]}」'
            instruction = f'把{item}放在{target}。'
            if placement is not None:
                row, column = placement.row, placement.column
                label = CELL_NAMES[row][column]
                instruction = f'把{item}放在{target}的{label}。'
                neighbor = next((p for p in reversed(anchors[region])
                                 if distance((row, column), (p.row, p.column)) <= 1), None)
                if neighbor is not None:
                    anchor = f'「{items[neighbor.item_id]}」'
                    if (row, column) == (neighbor.row, neighbor.column):
                        instruction = f'把{item}和{anchor}一起放在{target}的{label}。'
                    else:
                        side = ('左側' if column < neighbor.column else '右側') if row == neighbor.row else (
                            '前方' if row > neighbor.row else '後方')
                        instruction = f'把{item}放在{target}的{label}，也就是{anchor}{side}。'
                anchors[region].append(placement)
            if step.item_ids == [item_id] and instruction == step.instruction:
                steps.append(step)
            else:
                steps.append(PlanStep(step_id=allocate_id('step'), instruction=instruction,
                                      item_ids=[item_id], target_region_id=region,
                                      status='pending', completed_at=None))
    return steps
