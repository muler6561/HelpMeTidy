import json
import time
import unittest
from copy import deepcopy
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from google import genai
from google.genai import errors, types
from pydantic import ValidationError

from help_me_tidy.agent import Agent, AgentResult
from help_me_tidy.demo import DemoClient, FEEDBACK_MESSAGE, feedback_demo_scene, run_demo, run_feedback_demo
from help_me_tidy.planning import create_plan, parse_requirements
from help_me_tidy.scene import SceneAnalysis
from help_me_tidy.tools import MemoryBackend, ToolContext, Tools, UserActions


def function(name, args, call_id='call_1', signature=None):
    return types.Part(function_call=types.FunctionCall(name=name, args=args, id=call_id),
                      thought_signature=signature)


def final(status='answered', item=None, questions=None):
    return types.Part(text=json.dumps({'status': status, 'message': '模型可能猜錯的位置',
        'questions': questions or [], 'location_item_id': item}))


class ScriptedClient:
    def __init__(self, *turns):
        self.models = self
        self.turns = iter(turns)
        self.requests = []

    def generate_content(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        turn = next(self.turns)
        if isinstance(turn, Exception):
            raise turn
        return SimpleNamespace(candidates=[types.Candidate(
            content=types.Content(role='model', parts=turn), finish_reason='STOP')])


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.scene = SceneAnalysis.model_validate_json((Path(__file__).parents[1]
            / 'examples/planning_scene.json').read_text(encoding='utf-8'))
        self.backend = MemoryBackend()
        self.sid = self.backend.create_session(self.scene)['data']['session_id']
        self.tools = Tools(self.backend)
        self.trace = []

    def run_agent(self, client, message='計算機在哪裡', **kwargs):
        return Agent(self.tools, client, model='test-model', **kwargs).handle_message(
            self.sid, message, request_id='req_test', trace=self.trace)

    def lookup_client(self, item='item_calculator'):
        return ScriptedClient([function('lookup_item_location', {'item_id': item})], [final(item=item)])

    def test_actual_lookup_confirmed_location_and_sdk_history(self):
        UserActions(self.backend).confirm_item_location(
            ToolContext(session_id=self.sid, operation_id='confirm', expected_revision=0),
            'item_calculator', 'region_right')
        client = ScriptedClient([types.Part(text='思考內容', thought=True),
            function('lookup_item_location', {'item_id': 'item_calculator'}, signature=b'signature')],
            [final(item='item_calculator')])
        result = self.run_agent(client)
        self.assertEqual(result.status, 'answered')
        self.assertEqual(result.location.region_id, 'region_right')
        self.assertIn('桌面右側', result.message)
        self.assertNotIn('猜錯', result.message)
        self.assertEqual(result.revision, 1)
        history = client.requests[1]['contents']
        self.assertEqual(history[1].parts[1].thought_signature, b'signature')
        self.assertTrue(history[1].parts[0].thought)
        response = history[2].parts[0].function_response
        self.assertEqual(history[2].role, 'user')
        self.assertEqual(response.id, 'call_1')
        self.assertEqual(response.name, 'lookup_item_location')
        self.assertEqual(response.response['data']['location']['region_id'], 'region_right')
        config = client.requests[0]['config']
        self.assertTrue(config.automatic_function_calling.disable)
        self.assertEqual(len(config.tools[0].function_declarations), 5)
        self.assertEqual(config.http_options.retry_options.attempts, 1)
        self.assertTrue(all('elapsed_seconds' in e for e in self.trace))
        self.assertEqual(AgentResult.model_validate_json(result.model_dump_json()), result)

    def test_observed_position_is_not_confirmed(self):
        result = self.run_agent(self.lookup_client())
        self.assertEqual(result.status, 'answered')
        self.assertIsNone(result.location)
        self.assertIn('尚無', result.message)
        self.assertNotIn('桌面左側', result.message)

    def test_suggested_location_is_not_confirmed(self):
        req = parse_requirements(self.scene, '計算機每天用，不要放進抽屜，桌面左邊要留空')
        draft = create_plan(self.scene, req)
        self.assertTrue(self.tools.save_plan(ToolContext(session_id=self.sid,
            operation_id='fixture_plan', expected_revision=0), draft.plan.model_dump(mode='json'))['ok'])
        result = self.run_agent(self.lookup_client())
        self.assertIsNone(result.location)
        self.assertIn('建議位置', result.message)
        self.assertIn('尚未確認', result.message)

    def test_missing_item_is_answered(self):
        result = self.run_agent(self.lookup_client('missing'), '鑰匙在哪裡')
        self.assertEqual(result.status, 'answered')
        self.assertEqual(result.message, '沒有此物品紀錄。')

    def test_guess_without_lookup_is_rejected(self):
        guessed = [final(item='item_calculator')]
        result = self.run_agent(ScriptedClient(guessed, guessed, guessed))
        self.assertEqual(result.error.code, 'INVALID_MODEL_OUTPUT')
        missing_evidence = [final()]
        result = self.run_agent(ScriptedClient(missing_evidence, missing_evidence, missing_evidence))
        self.assertEqual(result.status, 'failed')

    def test_unregistered_and_cross_session_arguments_never_execute(self):
        client = ScriptedClient([
            function('complete_step', {}, 'a'),
            function('get_session_state', {'session_id': 'foreign'}, 'b'),
            function('lookup_item_location', {'item_id': 1}, 'c')], [final()])
        result = self.run_agent(client, '你好')
        self.assertEqual(result.status, 'answered')
        responses = client.requests[1]['contents'][2].parts
        self.assertEqual([p.function_response.id for p in responses], ['a', 'b', 'c'])
        self.assertEqual([p.function_response.response['error']['code'] for p in responses],
                         ['UNKNOWN_TOOL', 'INVALID_REQUEST', 'INVALID_REQUEST'])
        self.assertEqual(self.backend.history(self.sid)['state']['revision'], 0)

    def test_sequential_writes_use_updated_revision_and_return_saved_plan(self):
        message = '計算機每天用，不要放進抽屜，桌面左邊要留空'
        req = parse_requirements(self.scene, message)
        candidate = create_plan(self.scene, req, based_on_revision=1).plan.model_dump(mode='json')
        client = ScriptedClient([
            function('update_requirements', {'requirements': req.model_dump(mode='json')}, 'req'),
            function('validate_plan', {'candidate': candidate}, 'validate'),
            function('save_plan', {'candidate': candidate}, 'save')], [final('plan_ready')])
        result = self.run_agent(client, message)
        self.assertEqual(result.status, 'plan_ready')
        self.assertEqual(result.revision, 2)
        self.assertEqual(result.plan.plan_version, 1)
        responses = client.requests[1]['contents'][2].parts
        self.assertTrue(all(p.function_response.response['ok'] for p in responses))
        self.assertEqual(len(self.backend.history(self.sid)['plans']), 1)

    def test_unsaved_plan_and_invalid_final_output_rejected(self):
        for part in [final('plan_ready'), final('needs_input'), types.Part(text='not json'),
                     types.Part(text='{"status": "unknown"}')]:
            with self.subTest(part=part):
                client = ScriptedClient([part], [part], [part])
                result = self.run_agent(client, '整理桌面')
                self.assertEqual(result.error.code, 'INVALID_MODEL_OUTPUT')
                self.assertEqual(len(client.requests), 3)

    def test_needs_input_and_forged_requirement(self):
        q = {'question_id': 'q_test', 'text': '請補充需求', 'related_ids': []}
        result = self.run_agent(ScriptedClient([final('needs_input', questions=[q])]))
        self.assertEqual(result.status, 'needs_input')
        req = parse_requirements(self.scene, '計算機每天用')
        client = ScriptedClient([function('update_requirements',
            {'requirements': req.model_dump(mode='json')})], [final('needs_input', questions=[q])])
        self.run_agent(client, '你好')
        self.assertEqual(self.backend.history(self.sid)['state']['revision'], 0)
        self.assertEqual(client.requests[1]['contents'][2].parts[0].function_response.response['error']['code'], 'INVALID_REQUEST')

    def test_sdk_errors_are_sanitized_and_state_reloaded(self):
        result = self.run_agent(ScriptedClient(RuntimeError('secret_api_key')))
        self.assertEqual(result.error.code, 'MODEL_UNAVAILABLE')
        self.assertNotIn('secret_api_key', result.model_dump_json())
        UserActions(self.backend).confirm_item_location(
            ToolContext(session_id=self.sid, operation_id='new', expected_revision=0),
            'item_calculator', 'region_drawer')
        result = self.run_agent(self.lookup_client())
        self.assertEqual(result.location.region_id, 'region_drawer')

    def test_duplicate_call_ids_rejected_before_side_effects(self):
        invalid = [function('get_session_state', {}, 'same'),
                   function('lookup_item_location', {'item_id': 'item_calculator'}, 'same')]
        client = ScriptedClient(invalid, invalid, invalid)
        result = self.run_agent(client)
        self.assertEqual(result.error.code, 'INVALID_MODEL_OUTPUT')
        self.assertEqual(len(self.trace), 1)

    def test_missing_provider_id_supported(self):
        client = ScriptedClient([function('lookup_item_location', {'item_id': 'item_calculator'}, None)],
                                [final(item='item_calculator')])
        self.assertEqual(self.run_agent(client).status, 'answered')
        self.assertIsNone(client.requests[1]['contents'][2].parts[0].function_response.id)

    def test_execution_limits_and_missing_session(self):
        client = ScriptedClient([function('get_session_state', {})])
        self.assertEqual(self.run_agent(client, max_rounds=1).error.code, 'EXECUTION_LIMIT')
        client = ScriptedClient([function('get_session_state', {}, 'a'), function('get_session_state', {}, 'b')])
        self.assertEqual(self.run_agent(client, max_tool_calls=1).error.code, 'EXECUTION_LIMIT')
        self.sid = 'absent'
        self.assertEqual(self.run_agent(ScriptedClient()).error.code, 'SESSION_NOT_FOUND')

    def test_result_contract_and_demo(self):
        data = run_demo(DemoClient(), 'demo')
        self.assertEqual(data['result']['status'], 'answered')
        self.assertIn('lookup_item_location', [e['tool'] for e in data['trace']])
        bad = data['result'].copy()
        bad['status'] = 'failed'
        with self.assertRaises(ValidationError):
            AgentResult.model_validate(bad)

    def test_transient_http_and_transport_timeout_share_two_retries(self):
        client = ScriptedClient(errors.ServerError(504, {}), httpx.ReadTimeout('private'), [final()])
        clock = time.monotonic
        offset = 0

        def advance(delay):
            nonlocal offset
            offset += delay

        with patch('help_me_tidy.execution.time.sleep', side_effect=advance) as sleep, \
                patch('help_me_tidy.execution.time.monotonic', side_effect=lambda: clock() + offset):
            result = self.run_agent(client, '你好', timeout_seconds=8)
        self.assertEqual(result.status, 'answered')
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [1, 2])
        timeouts = [r['config'].http_options.timeout for r in client.requests]
        self.assertLessEqual(timeouts[0], 8000)
        self.assertLessEqual(timeouts[1], timeouts[0] - 1000)
        self.assertLessEqual(timeouts[2], timeouts[1] - 2000)

    def test_real_sdk_transport_respects_rate_limit_and_disables_its_own_retries(self):
        requests = []

        def respond(request):
            requests.append(request)
            return httpx.Response(429, headers={'Retry-After': '4'}, json={
                'error': {'status': 'RESOURCE_EXHAUSTED', 'details': [
                    {'@type': 'type.googleapis.com/google.rpc.RetryInfo', 'retryDelay': '5.5s'}]},
            })

        with genai.Client(api_key='test-key', vertexai=False, http_options=types.HttpOptions(
                client_args={'transport': httpx.MockTransport(respond)},
                retry_options=types.HttpRetryOptions(attempts=5, initial_delay=.001))) as client:
            with patch('help_me_tidy.execution.time.sleep') as sleep:
                result = self.run_agent(client, '你好', model_timeout_ms=1000)
        self.assertEqual(len(requests), 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [5.5, 5.5])
        self.assertEqual(result.error.code, 'RATE_LIMITED')
        self.assertTrue(result.error.retryable)
        self.assertEqual(result.error.details['retry_after_seconds'], 5.5)

    def test_rate_limit_beyond_deadline_and_non_transient_errors_do_not_retry(self):
        rate = errors.ClientError(429, {}, response=httpx.Response(429, headers={'Retry-After': '300'}))
        for exc, code in [(rate, 'RATE_LIMITED'), (errors.ClientError(401, {}), 'MODEL_UNAVAILABLE'),
                          (errors.ClientError(403, {}), 'MODEL_UNAVAILABLE'),
                          (errors.ClientError(400, {}), 'MODEL_UNAVAILABLE')]:
            with self.subTest(exc=exc), patch('help_me_tidy.execution.time.sleep') as sleep:
                client = ScriptedClient(exc)
                result = self.run_agent(client, '你好')
                self.assertEqual(result.error.code, code)
                self.assertEqual(result.error.retryable, code == 'RATE_LIMITED')
                self.assertEqual(len(client.requests), 1)
                sleep.assert_not_called()

    def test_transient_retry_attempts_count_toward_model_limit(self):
        with patch('help_me_tidy.execution.time.sleep') as sleep:
            client = ScriptedClient(TimeoutError(), TimeoutError())
            result = self.run_agent(client, '你好', max_rounds=2)
        self.assertEqual(result.error.code, 'EXECUTION_LIMIT')
        self.assertEqual(len(client.requests), 2)
        sleep.assert_called_once_with(1)

    def test_hung_sdk_call_cannot_exceed_the_turn_deadline(self):
        release = Event()
        client = SimpleNamespace(models=SimpleNamespace(generate_content=lambda **kwargs: release.wait(5)))
        started = time.monotonic()
        try:
            result = self.run_agent(client, '你好', timeout_seconds=.15)
            self.assertEqual(result.error.code, 'EXECUTION_LIMIT')
            self.assertLess(time.monotonic() - started, 1.5)
        finally:
            release.set()

    def test_malformed_output_can_be_corrected_with_specific_diagnostics(self):
        client = ScriptedClient([types.Part(text='{"status":"incorrect"}')], [final()])
        result = self.run_agent(client, '你好')
        self.assertEqual(result.status, 'answered')
        prompt = client.requests[1]['contents'][-1].parts[0].text
        self.assertIn('status', prompt)
        self.assertIn('literal_error', prompt)

    def test_plan_validation_returns_violations_then_accepts_correction(self):
        requirements = parse_requirements(self.scene, '計算機每天用')
        candidate = create_plan(self.scene, requirements).plan.model_dump(mode='json')
        bad = deepcopy(candidate)
        bad['pending_confirmations'] = []
        client = ScriptedClient([
            function('validate_plan', {'candidate': bad}, 'bad'),
            function('save_plan', {'candidate': bad}, 'deferred')], [
            function('validate_plan', {'candidate': candidate}, 'valid'),
            function('save_plan', {'candidate': candidate}, 'save')], [final('plan_ready')])
        result = self.run_agent(client, '整理桌面')
        self.assertEqual(result.status, 'plan_ready')
        parts = client.requests[1]['contents'][-1].parts
        self.assertEqual(parts[0].function_response.response['data']['violations'][0]['code'], 'MISSING_CONFIRMATION')
        self.assertEqual(parts[1].function_response.response['error']['code'], 'TOOL_DEFERRED')
        self.assertEqual(len(self.backend.history(self.sid)['plans']), 1)

    def test_plan_corrections_stop_after_two_attempts(self):
        requirements = parse_requirements(self.scene, '計算機每天用')
        candidate = create_plan(self.scene, requirements).plan.model_dump(mode='json')
        candidate['pending_confirmations'] = []
        responses = [[function('save_plan', {'candidate': dict(candidate, change_reason=f'第 {i} 版')}, f'bad{i}')]
                     for i in range(3)]
        client = ScriptedClient(*responses)
        result = self.run_agent(client, '整理桌面')
        self.assertEqual(result.error.code, 'PLAN_INVALID')
        self.assertEqual(len(client.requests), 3)
        self.assertIn('MISSING_CONFIRMATION', result.model_dump_json())
        self.assertEqual(self.backend.history(self.sid)['plans'], [])

    def test_conflicting_requirements_return_needs_input_immediately(self):
        message = '計算機必須放在桌面右側，不要放在桌面右側'
        requirements = parse_requirements(self.scene, message)
        client = ScriptedClient([function('update_requirements', {'requirements': requirements.model_dump(mode='json')})])
        result = self.run_agent(client, message)
        self.assertEqual(result.status, 'needs_input')
        self.assertIn('互相衝突', result.questions[0].text)
        self.assertEqual(len(client.requests), 1)

    def test_repeated_tool_with_unchanged_state_stops_before_reexecution(self):
        client = ScriptedClient([function('get_session_state', {}, 'a')], [function('get_session_state', {}, 'b')])
        result = self.run_agent(client, '你好')
        self.assertEqual(result.error.code, 'NO_PROGRESS')
        self.assertEqual(len(self.trace), 2)

    def test_identical_requirement_write_has_no_state_change(self):
        message = '計算機每天用'
        req = parse_requirements(self.scene, message)
        args = {'requirements': req.model_dump(mode='json')}
        client = ScriptedClient(*[[function('update_requirements', args, f'write{i}')] for i in range(3)])
        result = self.run_agent(client, message)
        self.assertEqual(result.error.code, 'NO_PROGRESS')
        self.assertEqual(result.revision, 1)
        self.assertEqual(len(self.backend.history(self.sid)['requirements_history']), 1)

    def test_tool_cap_includes_initial_state_read(self):
        batch = [function('lookup_item_location', {'item_id': str(i)}, f'lookup{i}') for i in range(10)]
        result = self.run_agent(ScriptedClient(batch), '整理桌面')
        self.assertEqual(result.error.code, 'EXECUTION_LIMIT')
        self.assertEqual(len(self.trace), 10)


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        self.backend = MemoryBackend()
        self.tools = Tools(self.backend)
        self.scene = feedback_demo_scene()
        self.trace = []

    def prepare_plan(self, requirements_message='計算機每天用'):
        self.sid = self.backend.create_session(self.scene)['data']['session_id']
        req = parse_requirements(self.scene, requirements_message)
        self.assertTrue(self.tools.update_requirements(self.context('requirements', 0), req.model_dump(mode='json'))['ok'])
        plan = create_plan(self.scene, req, based_on_revision=1).plan
        self.assertTrue(self.tools.save_plan(self.context('save', 1), plan.model_dump(mode='json'))['ok'])
        step = next(s for s in plan.steps if s.item_ids == ['item_calculator'])
        self.assertTrue(UserActions(self.backend).complete_step(self.context('complete', 2), 1, step.step_id)['ok'])
        return self.backend.history(self.sid)

    def context(self, operation_id, revision):
        return ToolContext(session_id=self.sid, operation_id=operation_id, expected_revision=revision)

    def run_feedback(self, message=FEEDBACK_MESSAGE, **kwargs):
        return Agent(self.tools, None, model='offline', **kwargs).handle_message(
            self.sid, message, request_id='feedback', trace=self.trace)

    def test_drawer_feedback_updates_shelf_and_retains_completed_step(self):
        before = self.prepare_plan()
        message = '抽屜放不下、書架中層可用'
        result = self.run_feedback(message)
        self.assertEqual(result.status, 'plan_ready')
        old = before['state']['current_plan']
        new = result.plan.model_dump(mode='json')
        self.assertEqual(new['plan_version'], 2)
        self.assertEqual(new['plan_id'], old['plan_id'])
        self.assertEqual(new['steps'][1], old['steps'][1])
        self.assertNotEqual(new['steps'][0]['step_id'], old['steps'][0]['step_id'])
        self.assertEqual(new['assignments'][0]['region_id'], 'region_shelf')
        self.assertEqual(new['assignments'][0]['fit_status'], 'unknown')
        self.assertIn(message, new['change_reason'])
        self.assertTrue(any('實際尺寸' in s and '書架中層' in s for s in new['pending_confirmations']))
        after = self.backend.history(self.sid)
        self.assertEqual([p['plan_version'] for p in after['plans']], [1, 2])
        self.assertEqual(after['state']['locations'], before['state']['locations'])
        self.assertEqual(after['state']['revision'], 4)
        regions = {r['region_id']: r for r in after['state']['scene']['regions']}
        self.assertEqual(regions['region_shelf']['availability'], 'available')
        self.assertEqual(regions['region_drawer']['availability'], 'available')
        new_rule = after['state']['requirements']['entries'][-1]
        self.assertEqual((new_rule['rule'], new_rule['item_ids'], new_rule['region_ids']),
                         ('forbidden_region', ['item_book'], ['region_drawer']))
        self.assertEqual(after['state']['requirements']['entries'][:-1], before['state']['requirements']['entries'])

    def test_ambiguous_drawer_stops_before_writes(self):
        drawer = self.scene.regions[0].model_copy(update={'region_id': 'region_drawer_2', 'name': '第二層抽屜'})
        self.scene.regions.append(drawer)
        before = self.prepare_plan()
        result = self.run_feedback('抽屜放不下、書架中層可用')
        self.assertEqual(result.status, 'needs_input')
        self.assertEqual(result.questions[0].related_ids, ['region_drawer', 'region_drawer_2'])
        self.assertEqual(self.backend.history(self.sid), before)
        self.assertEqual(len(self.trace), 1)
        follow_up = self.run_feedback('第一層抽屜放不下課本，書架中層可用')
        self.assertEqual(follow_up.status, 'plan_ready')
        self.assertEqual(follow_up.plan.plan_version, 2)

    def test_feedback_conflicting_with_existing_requirement_is_atomic(self):
        before = self.prepare_plan('課本必須放進第一層抽屜')
        result = self.run_feedback()
        self.assertEqual(result.status, 'needs_input')
        self.assertIn('衝突', result.questions[0].text)
        self.assertEqual(self.backend.history(self.sid), before)

    def test_lost_write_acknowledgment_reloads_committed_progress_without_resend(self):
        self.prepare_plan()
        execute = self.backend.execute

        def lose_ack(context, name, payload, write, action):
            result = execute(context, name, payload, write, action)
            if name == 'revise_plan_from_feedback':
                raise TimeoutError('private diagnostic')
            return result

        with patch.object(self.backend, 'execute', side_effect=lose_ack) as calls:
            result = self.run_feedback()
        self.assertEqual(result.status, 'failed')
        self.assertTrue(result.error.details['state_reloaded'])
        self.assertIn(':feedback:1', result.error.details['operation_id'])
        self.assertEqual(result.plan.plan_version, 2)
        self.assertEqual([c.args[1] for c in calls.call_args_list],
                         ['get_session_state', 'revise_plan_from_feedback', 'get_session_state'])

    def test_late_writer_cannot_commit_after_the_memory_transaction_deadline(self):
        before = self.prepare_plan()
        execute = self.backend.execute
        entered, release, completed = Event(), Event(), Event()

        def block_write(context, name, payload, write, action):
            def blocked(record):
                entered.set()
                release.wait(5)
                return action(record)

            if name != 'revise_plan_from_feedback':
                return execute(context, name, payload, write, action)
            try:
                return execute(context, name, payload, write, blocked)
            finally:
                completed.set()

        with patch.object(self.backend, 'execute', side_effect=block_write):
            try:
                result = self.run_feedback(timeout_seconds=.25)
                self.assertTrue(entered.is_set())
                self.assertEqual(result.error.code, 'EXECUTION_LIMIT')
                self.assertFalse(result.error.details['state_reloaded'])
                self.assertEqual(result.plan.plan_version, 1)
            finally:
                release.set()
                self.assertTrue(completed.wait(1))
        self.assertEqual(self.backend.history(self.sid), before)

    def test_feedback_demo_exercises_normal_entry_point(self):
        data = run_feedback_demo()
        self.assertEqual(data['result']['status'], 'plan_ready')
        self.assertEqual(data['before_plan']['plan_version'], 1)
        self.assertEqual(data['result']['plan']['plan_version'], 2)


if __name__ == '__main__':
    unittest.main()
