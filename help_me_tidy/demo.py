"""Synthetic fixtures for the location and feedback CLI demonstrations."""

import json
from types import SimpleNamespace

from google.genai import types


class DemoClient:
    """Only simulates model responses; the actual Tools and backend are executed."""

    def __init__(self):
        self.models = self

    def generate_content(self, *, contents, **kwargs):
        if len(contents) == 1:
            parts = [types.Part(function_call=types.FunctionCall(
                id='demo_lookup_1', name='lookup_item_location', args={'item_id': 'item_calculator'}))]
        else:
            parts = [types.Part(text=json.dumps({'status': 'answered', 'message': '依查詢結果回答',
                'questions': [], 'location_item_id': 'item_calculator'}, ensure_ascii=False))]
        return SimpleNamespace(candidates=[types.Candidate(
            content=types.Content(role='model', parts=parts), finish_reason=types.FinishReason.STOP)])


def run_demo(client, model, *, model_timeout_ms=120_000):
    from .agent import Agent
    from .scene import SceneAnalysis
    from .tools import MemoryBackend, Tools, ToolContext, UserActions

    # Explicit synthetic fixture, never inferred from a model suggestion.
    scene = SceneAnalysis.model_validate({
        'image_ids': ['demo_image'], 'confirmed': True, 'questions': [], 'relations': [],
        'items': [{'item_id': 'item_calculator', 'name': '計算機',
                   'observed_region_id': None, 'observation': '示範物品', 'needs_confirmation': False}],
        'regions': [{'region_id': 'region_right', 'name': '桌面右側', 'availability': 'available',
                     'dimensions': {'width_cm': None, 'depth_cm': None, 'height_cm': None},
                     'needs_confirmation': False}],
    })
    backend = MemoryBackend()
    sid = backend.create_session(scene)['data']['session_id']
    UserActions(backend).confirm_item_location(
        ToolContext(session_id=sid, operation_id='demo_confirm', expected_revision=0),
        'item_calculator', 'region_right')
    trace = []
    result = Agent(Tools(backend), client, model=model, model_timeout_ms=model_timeout_ms).handle_message(
        sid, '計算機在哪裡', trace=trace)
    return {'mode': 'offline_model_double' if isinstance(client, DemoClient) else 'live_gemini',
            'fixture': '合成資料，含模擬使用者確認位置',
            'result': result.model_dump(mode='json'), 'trace': trace}


FEEDBACK_MESSAGE = '第一層抽屜放不下，書架中層可用'


def feedback_demo_scene():
    from .scene import SceneAnalysis

    dimensions = {'width_cm': None, 'depth_cm': None, 'height_cm': None}
    return SceneAnalysis.model_validate({
        'image_ids': ['demo_image'], 'confirmed': True, 'relations': [],
        'items': [
            {'item_id': 'item_book', 'name': '課本', 'observed_region_id': 'region_drawer',
             'observation': '示範物品', 'needs_confirmation': False},
            {'item_id': 'item_calculator', 'name': '計算機', 'observed_region_id': 'region_right',
             'observation': '示範物品', 'needs_confirmation': False},
        ],
        'regions': [
            {'region_id': 'region_drawer', 'name': '第一層抽屜', 'availability': 'available',
             'dimensions': dimensions, 'needs_confirmation': False},
            {'region_id': 'region_right', 'name': '桌面右側', 'availability': 'available',
             'dimensions': dimensions, 'needs_confirmation': False},
            {'region_id': 'region_shelf', 'name': '書架中層', 'availability': 'unknown',
             'dimensions': dimensions, 'needs_confirmation': True},
        ],
        'questions': [{'question_id': 'q_shelf', 'text': '請確認書架中層是否可用。', 'related_ids': ['region_shelf']}],
    })


def run_feedback_demo():
    from .agent import Agent
    from .planning import create_plan, parse_requirements
    from .tools import MemoryBackend, State, Tools, ToolContext, UserActions

    scene = feedback_demo_scene()
    backend = MemoryBackend()
    sid = backend.create_session(scene)['data']['session_id']
    tools = Tools(backend)
    requirements = parse_requirements(scene, '計算機每天用')
    plan = create_plan(scene, requirements, based_on_revision=1).plan
    tools.update_requirements(ToolContext(session_id=sid, operation_id='demo_requirements', expected_revision=0),
                              requirements.model_dump(mode='json'))
    tools.save_plan(ToolContext(session_id=sid, operation_id='demo_save', expected_revision=1), plan.model_dump(mode='json'))
    step_id = next(s.step_id for s in plan.steps if 'item_calculator' in s.item_ids)
    UserActions(backend).complete_step(
        ToolContext(session_id=sid, operation_id='demo_complete', expected_revision=2), 1, step_id)
    before = State.model_validate(tools.get_session_state(ToolContext(session_id=sid))['data'])
    trace = []
    result = Agent(tools, None, model='offline').handle_message(sid, FEEDBACK_MESSAGE, trace=trace)
    after = State.model_validate(tools.get_session_state(ToolContext(session_id=sid))['data'])
    return {'mode': 'offline_feedback', 'feedback': FEEDBACK_MESSAGE,
            'before_plan': before.current_plan.model_dump(mode='json'), 'result': result.model_dump(mode='json'),
            'regions': [r.model_dump(mode='json') for r in after.scene.regions], 'trace': trace}
