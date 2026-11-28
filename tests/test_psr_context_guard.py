"""Synthetic context admission only: no models, private sources or network."""
import json
import unittest
from unittest.mock import patch

from psr_model import OllamaClient, SYSTEM_PROMPT


class ContextGuardTests(unittest.TestCase):
    def client(self, **kwargs):
        return OllamaClient('http://127.0.0.1:11435', 'lfm2-synthetic', **kwargs)

    def test_public_budget_counts_exact_unicode_json_metadata_and_output(self):
        events = [{'event_id': 'u1', 'role': 'user', 'text': 'á漢🙂\n"\\',
                   'metadata': {'synthetic': ['é', '<|im_start|>', 17]}}]
        original = json.dumps(events, ensure_ascii=False)
        messages = [{'role': 'system', 'content': SYSTEM_PROMPT},
                    {'role': 'user', 'content': json.dumps({'historical_events': events}, ensure_ascii=False)}]
        expected = len(json.dumps(messages, ensure_ascii=False, allow_nan=False).encode('utf-8'))
        client = self.client(num_ctx=16384, num_predict=1400)
        with patch('psr_model.http.client.HTTPConnection') as connection:
            budget = client.validate_context(events)
            self.assertEqual(budget, client.context_budget(events))
            connection.assert_not_called()
        self.assertEqual(budget['prompt_utf8_bytes'], expected)
        self.assertEqual(budget['reserved_output_tokens'], 1400)
        self.assertEqual(budget['required_context_tokens'], expected + budget['template_margin_tokens'] + 1400)
        self.assertTrue(budget['fits'])
        self.assertGreaterEqual(budget['template_margin_tokens'], 256)
        self.assertEqual(json.dumps(events, ensure_ascii=False), original)
        self.assertNotIn('á漢🙂', json.dumps(budget, ensure_ascii=False))


    def test_infer_rejects_over_budget_before_http_or_timer_in_both_transports(self):
        for transport in ('chat', 'lfm_chatml_raw'):
            client = self.client(num_ctx=8192, transport=transport)
            events = [{'text': '🙂' * 3000, 'metadata': {'synthetic': True}}]
            with self.subTest(transport=transport), \
                    patch('psr_model.http.client.HTTPConnection') as connection, \
                    patch('psr_model.threading.Timer') as timer:
                with self.assertRaisesRegex(ValueError, '^local_context_budget_exceeded$'):
                    client.infer(events)
                connection.assert_not_called()
                timer.assert_not_called()


    def test_payload_history_is_serialized_once_and_guard_matches_wire(self):
        events = [{'event_id': 'u1', 'text': '<|im_start|>á漢🙂', 'metadata': {'x': '\n"\\'}}]
        for transport in ('chat', 'lfm_chatml_raw'):
            client = self.client(num_ctx=16384, transport=transport)
            envelope = {'done': True, 'done_reason': 'stop',
                        'message': {'content': '{"cases":[],"unassigned_event_ids":[]}'},
                        'response': '{"cases":[],"unassigned_event_ids":[]}'}
            class Response:
                status = 200
                def read(self, _): return json.dumps(envelope).encode()
                def close(self): pass
            with self.subTest(transport=transport), \
                    patch('psr_model.http.client.HTTPConnection') as connection, \
                    patch.object(client, '_build_payload', wraps=client._build_payload) as build, \
                    patch.object(client, '_validate_payload_context', wraps=client._validate_payload_context) as guard, \
                    patch('psr_model.json.dumps', wraps=json.dumps) as dumps:
                connection.return_value.sock = None
                connection.return_value.getresponse.return_value = Response()
                client.infer(events)
                build.assert_called_once_with(events)
                histories = [call for call in dumps.call_args_list
                             if isinstance(call.args[0], dict) and 'historical_events' in call.args[0]]
                self.assertEqual(len(histories), 1)
                wire = json.loads(connection.return_value.request.call_args.args[2])
                self.assertEqual(guard.call_args.args[0], wire)
                self.assertEqual(wire['options'], {'temperature': 0, 'seed': 17,
                                 'num_ctx': 16384, 'num_predict': 1400})
                self.assertNotIn('truncate', wire)
                self.assertNotIn('truncate', wire['options'])
                expected = (wire['prompt'] if transport != 'chat' else
                            json.dumps(wire['messages'], ensure_ascii=False, allow_nan=False))
                self.assertEqual(client.context_budget(events)['prompt_utf8_bytes'],
                                 len(expected.encode('utf-8')))
                history = (wire['messages'][1]['content'] if transport == 'chat' else
                           wire['prompt'].split('<|im_start|>user\n', 1)[1].split('<|im_end|>', 1)[0])
                self.assertEqual(json.loads(history), {'historical_events': events})

    def test_exact_threshold_output_reserve_metadata_and_unchanged_defaults(self):
        for transport in ('chat', 'lfm_chatml_raw'):
            events = [{'text': 'á漢🙂', 'metadata': {'synthetic': 'x' * 100}}]
            baseline = self.client(num_ctx=16384, transport=transport).context_budget(events)
            threshold = baseline['required_context_tokens']
            fits = self.client(num_ctx=threshold, transport=transport)
            self.assertEqual(fits.validate_context(events)['remaining_context_tokens'], 0)
            for client, changed in ((self.client(num_ctx=threshold - 1, transport=transport), events),
                                    (self.client(num_ctx=threshold, num_predict=1401, transport=transport), events),
                                    (fits, [{'text': 'á漢🙂', 'metadata': {'synthetic': 'x' * 101}}])):
                with self.subTest(transport=transport):
                    self.assertFalse(client.context_budget(changed)['fits'])
                    with self.assertRaisesRegex(ValueError, '^local_context_budget_exceeded$'):
                        client.validate_context(changed)
        default = self.client()
        self.assertEqual((default.num_ctx, default.num_predict), (4096, 1400))
        self.assertFalse(default.context_budget([])['fits'])
        with self.assertRaisesRegex(ValueError, '^local_context_budget_exceeded$'):
            default.validate_context([])


    def test_deadline_still_rejects_late_complete_response_without_network(self):
        class Response:
            status = 200
            def read(self, _):
                clock[0] = 2.0
                return json.dumps({'done': True, 'done_reason': 'stop',
                                   'message': {'content': '{"cases":[],"unassigned_event_ids":[]}'}}).encode()
            def close(self): pass
        clock = [0.0]
        client = self.client(num_ctx=8192, timeout=1)
        with patch('psr_model.http.client.HTTPConnection') as connection, \
                patch('psr_model.threading.Timer') as timer, \
                patch('psr_model.time.monotonic', side_effect=lambda: clock[0]):
            connection.return_value.sock = None
            connection.return_value.getresponse.return_value = Response()
            with self.assertRaisesRegex(ValueError, '^local_inference_deadline$'):
                client.infer([])
            timer.return_value.cancel.assert_called_once()
            connection.return_value.close.assert_called_once()

    def test_prompt_and_default_profile_fields_are_unchanged(self):
        client = self.client()
        self.assertEqual(client.profile(), {
            'base_url': 'http://127.0.0.1:11435', 'model': 'lfm2-synthetic',
            'num_ctx': 4096, 'num_predict': 1400, 'temperature': 0, 'seed': 17,
            'keep_alive': 0, 'prompt_version': 'psr-local-v3-fewshot', 'transport': 'chat'})
        with patch('psr_model.http.client.HTTPConnection') as connection, \
                patch('psr_model.threading.Timer') as timer:
            with self.assertRaisesRegex(ValueError, '^local_context_budget_exceeded$'):
                client.infer([])
            connection.assert_not_called()
            timer.assert_not_called()
        for transport in ('chat', 'lfm_chatml_raw'):
            client = self.client(num_ctx=8192, transport=transport)
            with patch('psr_model.http.client.HTTPConnection') as connection:
                # Invalidly small admission windows fail without contacting Ollama.
                client.num_ctx = 512
                with self.assertRaisesRegex(ValueError, '^local_context_budget_exceeded$'):
                    client.infer([])
                connection.assert_not_called()


if __name__ == '__main__':
    unittest.main()
