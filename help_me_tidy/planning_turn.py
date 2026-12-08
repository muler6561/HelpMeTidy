"""Validate Gemini's interpretation and execute it through the planning and storage contracts."""

import re
from typing import Literal

from pydantic import Field, ValidationError

from . import planning
from .feedback import FitFeedback, apply_feedback, question
from .layout import LayoutHint, placement_steps, seed_placements
from .scene import Contract, SceneAnalysis, Text, allocate_id
from .tools import Plan, Requirement, Requirements, ToolError, references, store_plan


class RequirementInput(Contract):
    kind: Literal['hard_constraint', 'preference', 'usage']
    rule: Literal['forbidden_region', 'required_region', 'keep_region_empty', 'usage_frequency', 'note']
    item_ids: list[Text] = Field(default_factory=list)
    region_ids: list[Text] = Field(default_factory=list)
    value: Text | None = None
    source_text: Text


class RegionInput(Contract):
    region_id: Text
    availability: Literal['available', 'unavailable']
    source_text: Text
    question_id: Text | None = None


class PlanningInput(Contract):
    requirements: list[RequirementInput] = Field(
        default_factory=list,
        description='ONLY new constraints/preferences explicitly stated in user_message; omit or [] if none',
    )
    region_updates: list[RegionInput] = Field(
        default_factory=list,
        description='ONLY regions whose availability (available/unavailable) is explicitly stated in user_message; never pass unknown or unchanged regions',
    )
    resolved_question_ids: list[Text] = Field(
        default_factory=list,
        description='ONLY question_ids explicitly answered in user_message; omit or [] if none',
    )
    layout_hints: list[LayoutHint] = Field(
        default_factory=list, max_length=40,
        description='Optional near/separate suggestions between existing item IDs, not hard constraints',
    )
    fit_feedback: FitFeedback | None = Field(
        default=None,
        description='ONLY when user reports an item does not fit in its currently planned region',
    )


AVAILABILITY = re.compile(r'可用|可以用|能用|能不能用|開放|能否|是否.*用|有沒有.*(?:空間|空位)|有空(?:位|間)')
OCCUPANCY_QUESTION = re.compile(r'(?:是否|有沒有).*(?:放置|放了|放著|裝了|裝著|其他).*(?:物品|東西)')
NEGATIVE = re.compile(r'不可以|不可|不能|不行|不開放|未開放|無法|沒有空|沒空位|沒空間|塞滿|已滿|放滿|裝滿|滿了|不方便')
POSITIVE = re.compile(r'可以|可用|能用|開放|有空位|有空間|是空的|空的|沒放(?:東西|物品|其他)|沒有放(?:東西|物品|其他)|沒(?:其他)?(?:東西|物品)|沒有(?:其他)?(?:東西|物品)')
UNCERTAIN = re.compile(r'[？?]|(?:嗎|呢)[。！!\s]*$|不確定|不知道|未確認|不能確認|可能|也許|如果|假如')
NEGATIVE_QUESTION = re.compile(r'不(?:可用|能使用|能用|開放|方便)|沒有(?:空間|空位)|已滿')


def user_sources(state, user_message, allow_history=False):
    recent = [m.get('text', '') for m in state.messages[-8:] if m.get('role') == 'user']
    return [user_message, *recent] if allow_history else [user_message]


def evidence(text, sources):
    if not any(text in source for source in sources):
        raise ToolError('INVALID_EVIDENCE', '需要引用使用者的原文才能更改收納條件')


def availability_matches(text, availability, *, answers_question=False, inverted_question=False):
    if UNCERTAIN.search(text):
        return False
    short = re.sub(r'[\W_]+', '', text).lower()
    if NEGATIVE.search(text):
        return availability == 'unavailable'
    if POSITIVE.search(text) or (answers_question and short in {
            '是', '是的', '對', '對的', '沒錯', '有', '好', '好的', 'ok', '沒問題'}):
        return availability == 'available'
    if answers_question:
        if inverted_question:
            if short in {'否', '沒有', '沒'}:
                return availability == 'available'
            if short in {'是', '有'}:
                return availability == 'unavailable'
        else:
            if short in {'否', '沒有', '不', '不用'}:
                return availability == 'unavailable'
            if short in {'是', '是的', '對', '對的', '沒錯', '有', '好', '好的', 'ok', '沒問題'}:
                return availability == 'available'
    return False


def enclosing_statements(text, message):
    statements = [part.strip() for part in re.split(r'[，,。；;\n]+', message) if text in part]
    return statements or [message]


def update_regions(state, updates, message):
    regions = {r.region_id: r for r in state.scene.regions}
    pending = {q.question_id: q for q in state.pending_questions}
    scene_questions = {q.question_id: q for q in state.scene.questions}
    resolved, changed_ids = set(), set()
    for update in updates:
        evidence(update.source_text, [message])
        references(state, [], [update.region_id])
        region = regions[update.region_id]
        question_ref = pending.get(update.question_id) or scene_questions.get(update.question_id)
        if update.question_id is None and len(pending) == 1:
            question_ref = next(iter(pending.values()))
        is_avail_q = bool(question_ref and AVAILABILITY.search(question_ref.text))
        is_occupancy_only = bool(question_ref and OCCUPANCY_QUESTION.search(question_ref.text)) and not is_avail_q
        related = (question_ref is not None and question_ref.related_ids == [region.region_id]
                   and (is_avail_q or is_occupancy_only))
        if update.question_id and not related:
            raise ToolError('INVALID_REFERENCE', '可用狀態必須回答該區域的待答問題')
        explicit = region.name in update.source_text
        from_pending = question_ref is not None and question_ref.question_id in pending
        short_answer = (bool(related) and from_pending and len(pending) == 1
                        and not NEGATIVE_QUESTION.search(question_ref.text))
        statements = enclosing_statements(update.source_text, message)
        if (not explicit and not short_answer) or not all(
                availability_matches(text, update.availability, answers_question=short_answer,
                                     inverted_question=is_occupancy_only)
                for text in statements):
            raise ToolError('INVALID_EVIDENCE', '請確認使用者是否已說明該區域可用')
        if update.region_id in changed_ids:
            raise ToolError('INVALID_REQUEST', '同一區域只能提交一個可用狀態')
        changed_ids.add(update.region_id)
        if related:
            resolved.add(question_ref.question_id)
        region.availability, region.needs_confirmation = update.availability, False
        # Remove questions specifically about availability, preserving other uncertainties.
        simple = re.compile(rf'(?:請確認|請問)?[「『]?{re.escape(region.name)}[」』]?(?:目前)?'
                            r'(?:是否可用|是否可供(?:收納)?使用|能否使用|可用嗎|可以使用嗎|可以用嗎)[？?。]?')
        state.scene.questions = [q for q in state.scene.questions
                                 if q.related_ids != [region.region_id] or not simple.fullmatch(q.text)]
    return resolved


def merge_requirements(state, inputs, sources, resolved_ids, user_message):
    old = state.requirements
    entries = old.entries.copy()
    for draft in inputs:
        evidence(draft.source_text, sources)
        references(state, draft.item_ids, draft.region_ids)
        signature = draft.model_dump()
        if any(entry.model_dump(exclude={'requirement_id'}) == signature for entry in entries):
            continue
        payload = {'requirement_id': allocate_id('requirement'), **signature}
        try:
            planning.Requirement.model_validate(payload)
        except ValidationError as exc:
            details = {'fields': [{'path': list(e['loc']), 'type': e['type'], 'msg': e['msg']}
                                  for e in exc.errors(include_input=False)]}
            raise ToolError('INVALID_REQUEST', '需求類型或參數不符合收納規則', details=details) from None
        entries.append(Requirement.model_validate(payload))
    facts = [r.source_text for r in entries] + [user_message]
    return Requirements(source_text='\n'.join(dict.fromkeys(facts)), entries=entries,
                        questions=[q for q in old.questions if q.question_id not in resolved_ids])


def revised_plan(draft, previous, message):
    if previous is None:
        return Plan.model_validate(draft.model_dump())
    assignments = {a.item_id: a.region_id for a in draft.assignments}
    kept = [s for s in previous.steps if all(assignments.get(i) == s.target_region_id for i in s.item_ids)]
    covered = {i for s in kept for i in s.item_ids}
    data = draft.model_dump()
    data.update(plan_id=previous.plan_id, plan_version=previous.plan_version + 1,
                change_reason=f'依使用者回饋更新：{message}',
                steps=[s.model_dump() for s in kept] + [
                    s.model_dump() for s in draft.steps if not set(s.item_ids) <= covered])
    return Plan.model_validate(data)


def apply_planning_input(record, inputs, message):
    state = record.state
    if not state.scene or not state.scene.confirmed:
        return {'questions': [question('請先確認目前辨識結果，再建立收納計畫。').model_dump()]}, False

    old_plan = state.current_plan
    old_requirements, old_scene = state.requirements, state.scene.model_copy(deep=True)
    sources = user_sources(state, message, allow_history=bool(state.pending_questions or old_plan is None))
    resolved = update_regions(state, inputs.region_updates, message)
    explicit_refs = {rid for r in inputs.requirements for rid in [*r.item_ids, *r.region_ids]}
    for question_id in inputs.resolved_question_ids:
        previous = next((q for q in [*state.pending_questions, *old_requirements.questions, *state.scene.questions]
                         if q.question_id == question_id), None)
        if question_id not in resolved and (not previous or not inputs.requirements or (
                previous.related_ids and not set(previous.related_ids) & explicit_refs)):
            raise ToolError('INVALID_REFERENCE', '只能解除本輪已回答的待答問題')
        resolved.add(question_id)
    state.scene = SceneAnalysis.model_validate(state.scene.model_dump())
    state.requirements = merge_requirements(state, inputs.requirements, sources, resolved, message)
    pending = state.pending_questions
    state.pending_questions = [q for q in pending if q.question_id not in resolved]
    changed = old_requirements.entries != state.requirements.entries or old_requirements.questions != state.requirements.questions
    if changed:
        record.requirements_history.append(state.requirements.model_copy(deep=True))

    if inputs.fit_feedback is not None:
        feedback = inputs.fit_feedback
        evidence(feedback.source_text, sources)
        if not re.search(r'放不[下進]|塞不[下進]|太大|裝不[下進]', feedback.source_text):
            raise ToolError('INVALID_EVIDENCE', '需要使用者明確回報原區域放不下')
        references(state, [feedback.item_id], [feedback.source_region_id])
        if feedback.available_region_id:
            references(state, [], [feedback.available_region_id])
            target = next(r for r in state.scene.regions if r.region_id == feedback.available_region_id)
            claims = [part for part in re.split(r'[，,。；;\n]+', feedback.source_text) if target.name in part]
            if target.availability != 'available' and not (claims and all(
                    availability_matches(part, 'available') for part in claims)):
                q = question(f'請確認「{target.name}」是否可用。', [target.region_id])
                return {'questions': [q.model_dump()]}, False
        data, saved = apply_feedback(record, feedback)
        if not saved:
            return data, False
    else:
        if old_plan is not None and not changed and old_scene == state.scene:
            return {'message': '目前計畫與條件相同。'}, False
        previous_regions = {a.item_id: a.region_id for a in old_plan.assignments} if old_plan else {}
        requirements = planning.Requirements.model_validate(state.requirements.model_dump())
        draft = planning.create_plan(state.scene, requirements, based_on_revision=state.revision,
                                     previous_regions=previous_regions)
        if draft.plan is None:
            questions = [q.model_dump() for q in draft.questions]
            if old_plan is not None:
                return {'questions': questions}, False
            return {'questions': questions, 'scene': state.scene.model_dump(mode='json'),
                    'requirements': state.requirements.model_dump(mode='json')}, (
                        changed or old_scene != state.scene or pending != state.pending_questions)
        candidate = revised_plan(draft.plan, old_plan, message)
        candidate.placements = seed_placements(candidate.assignments, state.requirements, old_plan,
                                               hints=inputs.layout_hints)
        candidate.steps = placement_steps(state.scene, candidate)
        data = store_plan(record, candidate)
    return {**data, 'scene': state.scene.model_dump(mode='json'),
            'requirements': state.requirements.model_dump(mode='json')}, True
