"""Resolve explicit fit feedback and revise the current plan without resetting progress."""

import re

from .planning import allowed_regions, fit_question
from .layout import placement_steps, seed_placements
from .scene import Contract, Question, Text, allocate_id
from .tools import Assignment, Plan, PlanStep, Requirement, Requirements, ToolError, store_plan


class FitFeedback(Contract):
    item_id: Text
    source_region_id: Text
    available_region_id: Text | None = None
    source_text: Text


def question(text, related_ids=()):
    return Question(question_id=allocate_id('question'), text=text, related_ids=list(related_ids))


def _name(text):
    return re.sub(r'[「」『』\s]', '', text)


def _matching_regions(scene, name):
    exact = [r for r in scene.regions if _name(r.name) == name]
    return exact or [r for r in scene.regions if name and name in _name(r.name)]


def resolve_feedback(state, message) -> FitFeedback | Question | None:
    """Accept explicit fit reports. Ask about unclear names or additional clauses."""
    if not re.search(r'放不[下進]', message):
        return None
    if not state.scene or not state.current_plan:
        return question('請先建立收納計畫，再指出放不下的物品及原本安排的區域。')
    scene, plan = state.scene, state.current_plan
    items = {i.item_id: i for i in scene.items}
    clauses = [_name(s) for s in re.split(r'[，,、。；;！!\n]+', message) if _name(s)]
    first = re.sub(r'^(?:回饋[：:]|我發現)', '', clauses[0])
    match = re.fullmatch(r'(.+?)放不[下進](.*)', first)
    clarify = '請說明哪個物品放不下、原本安排在哪個區域，以及哪個替代區域可用。'
    if not match or len(clauses) > 2:
        return question(clarify)
    left, right = match.groups()
    item_name, region_name = right, left
    selected = None
    if '在' in left and not right:
        item_name, region_name = left.split('在', 1)
    elif any(_name(i.name) == left for i in items.values()):
        item_name, region_name = left, right
        if not region_name:
            assignments = [a for a in plan.assignments if _name(items[a.item_id].name) == item_name]
            if len(assignments) != 1:
                return question(f'請指出哪個「{item_name}」及其原本安排的區域。',
                                [a.item_id for a in assignments])
            selected = assignments[0]

    if selected is None:
        matches = _matching_regions(scene, region_name)
        if len(matches) != 1:
            choices = '、'.join(r.name for r in matches)
            return question(f'請確認放不下的是哪個區域（{choices}）。' if matches else clarify,
                            [r.region_id for r in matches])
        source = matches[0]
        assignments = [a for a in plan.assignments if a.region_id == source.region_id
                       and (not item_name or _name(items[a.item_id].name) == item_name)]
        if len(assignments) != 1:
            choices = '、'.join(items[a.item_id].name for a in assignments)
            text = (f'「{source.name}」的哪個物品放不下（{choices}）？' if assignments else clarify)
            return question(text, [source.region_id] + [a.item_id for a in assignments])
        selected = assignments[0]

    target = None
    if len(clauses) == 2:
        available = re.fullmatch(r'(?:改放|改用)?(.+?)(?:可以用|可用|能用|可以放|有空位)', clauses[1])
        if not available:
            return question(clarify, [selected.item_id, selected.region_id])
        matches = _matching_regions(scene, available[1])
        if len(matches) != 1:
            choices = '、'.join(r.name for r in matches)
            return question(f'請確認哪個替代區域可用（{choices}）。' if matches else clarify,
                            [r.region_id for r in matches])
        target = matches[0].region_id
        if target == selected.region_id:
            return question('請指出另一個可用區域來放置此物品。', [selected.item_id, target])
    return FitFeedback(item_id=selected.item_id, source_region_id=selected.region_id,
                       available_region_id=target, source_text=message.strip())


def _move_step(item_ids, region, items):
    names = '、'.join(f'「{items[i].name}」' for i in item_ids)
    return PlanStep(step_id=allocate_id('step'), item_ids=item_ids, target_region_id=region.region_id,
                    instruction=f'先確認「{region.name}」有足夠空間，再將{names}整理至該處。',
                    status='pending', completed_at=None)


def apply_feedback(record, feedback):
    """Run against a transaction copy. Publish scene, constraints and plan together."""
    state = record.state
    scene, old = state.scene, state.current_plan
    if not scene or not old or not any(a.item_id == feedback.item_id and a.region_id == feedback.source_region_id
                                      for a in old.assignments):
        raise ToolError('INVALID_REFERENCE', '找不到回饋所指的現行配置')
    items = {i.item_id: i for i in scene.items}
    regions = {r.region_id: r for r in scene.regions}
    item = items[feedback.item_id]
    source = regions[feedback.source_region_id]
    target = regions.get(feedback.available_region_id)
    if feedback.available_region_id is not None and (target is None or target == source):
        raise ToolError('INVALID_REFERENCE', '替代區域必須是場景中另一個區域')
    removed_questions = []
    if target:
        target.availability, target.needs_confirmation = 'available', False
        availability_question = re.compile(
            rf'(?:請確認|請問)?{re.escape(_name(target.name))}(?:是否)?(?:可用|可以用)[？?。]?')
        removed_questions = [q for q in scene.questions if q.related_ids == [target.region_id]
                             and availability_question.fullmatch(_name(q.text))]
        scene.questions = [q for q in scene.questions if q not in removed_questions]
    new_rule = Requirement(requirement_id=allocate_id('requirement'), kind='hard_constraint',
                           rule='forbidden_region', item_ids=[item.item_id], region_ids=[source.region_id],
                           value=None, source_text=feedback.source_text)
    old_requirements = state.requirements
    sources = [old_requirements.source_text] if old_requirements.source_text else list(dict.fromkeys(
        req.source_text for req in old_requirements.entries))
    requirements = Requirements(source_text='\n'.join(sources + [feedback.source_text]),
                                entries=[*old_requirements.entries, new_rule], questions=old_requirements.questions)
    if requirements.questions:
        return {'questions': [q.model_dump(mode='json') for q in requirements.questions]}, False

    allowed = allowed_regions(scene, requirements, item.item_id)
    if target is None:
        options = [r for r in scene.regions if r.region_id in allowed
                   and r.availability == 'available' and not r.needs_confirmation]
        if len(options) == 1:
            target = options[0]
        else:
            choices = '、'.join(r.name for r in options)
            alternatives = f'（{choices}）' if choices else '或需調整的限制'
            q = question(f'「{item.name}」放不進「{source.name}」。請確認替代區域{alternatives}。',
                         [item.item_id, source.region_id] + [r.region_id for r in options])
            return {'questions': [q.model_dump(mode='json')]}, False
    if target.region_id not in allowed:
        q = question(f'「{item.name}」放入「{target.name}」會與既有限制衝突。請確認要調整哪項限制或改用其他區域。',
                     [item.item_id, source.region_id, target.region_id])
        return {'questions': [q.model_dump(mode='json')]}, False

    old_warning = fit_question(item.name, source.name)
    dropped = {old_warning, *(q.text for q in removed_questions)}
    pending = [text for text in old.pending_confirmations if text not in dropped]
    warning = fit_question(item.name, target.name)
    if warning not in pending:
        pending.append(warning)
    reason = f'使用者回報「{item.name}」放不進「{source.name}」，改安排至「{target.name}」。'
    assignment = Assignment(item_id=item.item_id, region_id=target.region_id,
                            reason=f'你回報「{source.name}」放不下，改用已確認可用的區域。',
                            fit_status='unknown')
    assignments = [assignment if a.item_id == item.item_id else a for a in old.assignments]
    steps = []
    for step in old.steps:
        if item.item_id not in step.item_ids:
            steps.append(step)
            continue
        remaining_items = [i for i in step.item_ids if i != item.item_id]
        if remaining_items:
            steps.append(_move_step(remaining_items, regions[step.target_region_id], items))
        steps.append(_move_step([item.item_id], target, items))
    candidate = Plan(plan_id=old.plan_id, plan_version=old.plan_version + 1, based_on_revision=state.revision,
                     change_reason=f'{reason}回饋原文「{feedback.source_text}」', assignments=assignments,
                     steps=steps, pending_confirmations=pending)
    affected = {source.region_id, target.region_id}
    if old.placements:
        candidate.placements = seed_placements(assignments, requirements, old, regions=affected)
        candidate.steps = placement_steps(scene, candidate, regions=affected)
    state.requirements = requirements
    record.requirements_history.append(requirements.model_copy(deep=True))
    try:
        stored = store_plan(record, candidate)
    except ToolError as exc:
        if exc.code != 'PLAN_INVALID':
            raise
        violations = '、'.join(dict.fromkeys(v['message'] for v in exc.details['violations']))
        q = question(f'目前無法套用回饋（{violations}）。請補充可用區域或需調整的限制。',
                     [item.item_id, source.region_id, target.region_id])
        return {'questions': [q.model_dump(mode='json')]}, False
    return {**stored, 'message': reason + ' 請確認實際容量。'}, True
