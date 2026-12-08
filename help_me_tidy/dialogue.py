"""User-facing clarification when a conversation cannot safely change a plan."""

import re
from dataclasses import dataclass

from .feedback import question
from .planning import allowed_regions
from .scene import Question


@dataclass(frozen=True)
class Clarification:
    message: str
    questions: tuple[Question, ...] = ()


FIT_SHORTHAND = re.compile(r'(?:這(?:個|件)|它)?\s*(?:放不下|放不進|塞不下|塞不進)(?:去)?')
UNSPECIFIED_DESTINATION = re.compile(r'(?:可以|好|對|對的|是|是的|沒錯|嗯|'
                                     r'(?:想)?(?:移到|移至|放到|改放|換到)(?:其他|別的)(?:地方|區域|位置))')
NEW_REGION = re.compile(r'^(?:請)?(?:補充|新增|加上)(?:一個)?(?:可用)?(?:收納)?(?:區域|位置)'
                        r'\s*[:：]?\s*(.+)$')
REMOVED_ITEM = re.compile(r'移出|移除|拿走|拿開|移走|丟掉|扔掉|報廢|封存')
NON_REPORT = re.compile(r'[？?]|沒(?:有)?(?:移出|移除|拿走|拿開|移走|丟掉|扔掉|報廢|封存)|'
                        r'如果|假如|還沒|不要|不想|(?:可以|能不能)(?:把|將)?[^，。]{0,12}(?:移除|移出|拿走|封存)')
BLOCKED_DESTINATION = re.compile(r'替代區域|放不[下進]|改放(?:到)?哪|放到哪|'
                                  r'提供.{0,14}(?:區域|位置)|(?:哪個|哪一個)(?:區域|位置)')
SAVED_CLAIM = re.compile(r'(?:已(?:經)?|剛剛)(?:為(?:你|您))?'
                         r'(?:把|將|把這件|在清單中)?[^。！？.!?]{0,30}?'
                         r'(?:更新|新增|補登|保存|儲存|改放|安排|移出|移除|排除|刪除|封存|取消|'
                         r'調整|改成|移到|移至|重排|換到)')
ASK = re.compile(r'[？?]|請問|請(?:再)?(?:告訴|提供|指定|確認|選擇)|可以改放哪')


def reported_removed_item(items, message):
    if not REMOVED_ITEM.search(message) or NON_REPORT.search(message):
        return None
    mentioned = [item for item in items if item.name in message]
    return mentioned[0] if len(mentioned) == 1 else None


def contextual_clarification(state, message):
    """Handle concrete limits without modifying the scene or guessing the user's choice."""
    scene = state.scene
    if not scene:
        return None
    text = message.strip().rstrip('。！？!?')
    match = NEW_REGION.fullmatch(text)
    if match:
        name = match[1].strip(' 「」『』')
        if name and not any(region.name == name for region in scene.regions):
            return Clarification(f'「{name}」尚未登錄。請先補登這個區域，或告訴我可以改放到哪個已登錄的區域。')

    removed = reported_removed_item(scene.items, message)
    if removed:
        return Clarification(f'我收到你對「{removed.name}」的回報。請先在物品清單更新它的狀態，讓待辦反映這項變動。')

    pending = state.pending_questions
    if len(pending) == 1 and UNSPECIFIED_DESTINATION.fullmatch(text) and BLOCKED_DESTINATION.search(pending[0].text):
        return Clarification(destination_message(state, pending), tuple(pending))

    if FIT_SHORTHAND.fullmatch(text):
        planned_items = {a.item_id for a in state.current_plan.assignments} if state.current_plan else set()
        focus = set(pending[0].related_ids) & planned_items if len(pending) == 1 else set()
        if len(planned_items) > 1 and len(focus) != 1:
            items = [i for i in scene.items if i.item_id in planned_items]
            choices = '、'.join(i.name for i in items[:4])
            ask = question(f'是哪個物品放不下？你可以回覆物品名稱，例如「{choices}」。',
                           [i.item_id for i in items])
            return Clarification('我需要先知道要調整哪一件。', (ask,))
    return None


def destination_message(state, questions):
    if state.scene and any(BLOCKED_DESTINATION.search(q.text) for q in questions):
        available = [r for r in state.scene.regions if r.availability == 'available' and not r.needs_confirmation]
        if not available:
            return '目前沒有已確認可用的區域。先確認一個區域的可用狀態，就能繼續安排。'
        if state.current_plan:
            related = {i for q in questions for i in q.related_ids}
            placements = [a for a in state.current_plan.assignments if a.item_id in related]
            if len(placements) == 1:
                placement = placements[0]
                allowed = allowed_regions(state.scene, state.requirements, placement.item_id)
                alternatives = [r.name for r in available
                                if r.region_id in allowed and r.region_id != placement.region_id]
                if not alternatives:
                    return '目前沒有符合條件的其他區域。補登可用區域後，就能繼續安排。'
                choices = '、'.join(f'「{name}」' for name in alternatives)
                return f'目前可考慮改放到{choices}。'
    return '這項調整還在等你確認。'


def distinct_questions(questions):
    seen, distinct = set(), []
    for entry in questions:
        signature = re.sub(r'[\W_]+', '', entry.text)
        if signature not in seen:
            seen.add(signature)
            distinct.append(entry)
    return distinct


def clarification_message(state, message, questions, *, verified_blocker=False):
    """Leave questions to the question field and report only verified progress."""
    if verified_blocker:
        return destination_message(state, questions)
    question_text = [re.sub(r'[\W_]+', '', q.text) for q in questions]
    explanation = []
    for sentence in re.split(r'(?<=[。！？!?])|\n+', message):
        part = sentence.strip()
        normalized = re.sub(r'[\W_]+', '', part)
        if not normalized or ASK.search(part) or SAVED_CLAIM.search(part):
            continue
        if any(normalized in text or text in normalized for text in question_text if text):
            continue
        explanation.append(part)
    return ''.join(explanation) or destination_message(state, questions)


def recoverable_planning_reply(state, error):
    code = error['code']
    if code in ('INVALID_REFERENCE', 'INVALID_EVIDENCE'):
        if state.pending_questions:
            questions = distinct_questions(state.pending_questions)
            return Clarification(destination_message(state, questions), tuple(questions))
        if code != 'INVALID_REFERENCE' or not state.scene:
            return None
        options = '、'.join(r.name for r in state.scene.regions if r.availability == 'available')
        text = f'要改用哪個已登錄的區域（{options}）？' if options else '哪個已登錄的區域可以使用？'
        return Clarification('這次調整引用的區域或物品尚未對上清單。', (question(text),))
    if code == 'PLAN_INVALID':
        violations = error.get('details', {}).get('violations', [])
        expected = {'CONFLICTING_REQUIREMENTS', 'CONSTRAINT_VIOLATION', 'REGION_UNAVAILABLE',
                    'UNRESOLVED_REQUIREMENTS', 'UNRESOLVED_CONSTRAINT'}
        if violations and all(v['code'] in expected for v in violations):
            if state.pending_questions:
                return Clarification(destination_message(state, state.pending_questions), tuple(state.pending_questions))
            return Clarification('這次安排與現有收納條件衝突。',
                                 (question('你希望改用哪個可用區域，或調整哪一項收納條件？'),))
    return None
