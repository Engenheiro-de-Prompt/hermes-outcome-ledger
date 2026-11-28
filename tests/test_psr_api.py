"""Synthetic loopback HTTP only; never contacts a model or reads credentials."""
import copy
import json
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

from psr_model import OllamaClient, PROMPT_VERSION, SCHEMA

MODEL = 'ollama11434/gemma-3-4b:latest'
KEY = 'synthetic-client-key'
EVENTS = [{'event_id': '1', 'session_id': 's1', 'role': 'user', 'text': 'Crie um convite.'},
          {'event_id': '2', 'session_id': 's1', 'role': 'assistant', 'text': 'Convite entregue.'}]
PAYLOAD = {'cases': [{'case_id': 'c1', 'problem': 'Criar convite.',
                     'solution': 'Convite entregue.', 'result': 'Sem confirmação independente.',
                     'status': 'partial', 'problem_event_ids': ['1'],
                     'solution_event_ids': ['2'], 'result_event_ids': ['2']}],
           'unassigned_event_ids': []}


def envelope(content=None):
    return {'model': MODEL, 'choices': [{'finish_reason': 'stop', 'message': {
        'role': 'assistant', 'content': json.dumps(PAYLOAD if content is None else content)}}],
        'usage': {'prompt_tokens': 100, 'completion_tokens': 80}}


@contextmanager
def server(response=None, status=200, privacy=True):
    calls = []
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers['Content-Length']))
            calls.append((self.path, dict(self.headers), json.loads(body)))
            data = json.dumps(envelope() if response is None else response).encode()
            self.send_response(status)
            if privacy:
                self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        def log_message(self, format, *args):
            pass
    httpd = HTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, kwargs={'poll_interval': 0.01})
    thread.start()
    try:
        yield f'http://127.0.0.1:{httpd.server_port}/v1', calls
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()


class ApiPSRTests(unittest.TestCase):
    def client(self, url, **kwargs):
        from psr_api import ApiPSRClient
        return ApiPSRClient(url, MODEL, key=KEY, num_ctx=16384, **kwargs)

    def test_default_client_can_infer_a_minimal_window(self):
        from psr_api import ApiPSRClient
        with server() as (url, calls):
            client = ApiPSRClient(url, MODEL, key=KEY)
            result = client.infer(EVENTS)
        self.assertEqual(result['payload'], PAYLOAD)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][2]['num_ctx'], 8192)

    def test_real_http_psr_preserves_native_prompt_schema_and_profile(self):
        with server() as (url, calls):
            client = self.client(url)
            result = client.infer(EVENTS)
        native = OllamaClient('http://127.0.0.1:11434', MODEL, num_ctx=16384)
        body = calls[0][2]
        self.assertEqual(calls[0][0], '/v1/chat/completions')
        self.assertEqual(calls[0][1]['Authorization'], 'Bearer ' + KEY)
        self.assertEqual(body, {'model': MODEL,
            'messages': native._build_payload(EVENTS)['messages'],
            'response_format': {'type': 'json_schema', 'json_schema': {
                'name': 'psr', 'strict': True, 'schema': SCHEMA}},
            'max_tokens': 1400, 'temperature': 0, 'seed': 17,
            'think': False, 'keep_alive': 0, 'num_ctx': 16384})
        self.assertEqual(result['payload'], PAYLOAD)
        self.assertEqual(result['prompt_tokens'], 100)
        self.assertEqual(result['generated_tokens'], 80)
        self.assertGreaterEqual(result['elapsed_seconds'], 0)
        expected = {'base_url': url, 'model': MODEL, 'transport': 'openai',
            'num_ctx': 16384, 'num_predict': 1400, 'temperature': 0, 'seed': 17,
            'keep_alive': 0, 'prompt_version': PROMPT_VERSION, 'tool_free': True}
        self.assertEqual(client.profile(), expected)
        self.assertEqual(result['profile'], expected)
        self.assertNotEqual(client.profile(), native.profile())
        self.assertNotIn(KEY, repr(client) + json.dumps(result))
        self.assertEqual(client.context_budget(EVENTS), native.context_budget(EVENTS))
        self.assertEqual(client.validate_context(EVENTS), native.validate_context(EVENTS))
        from psr_run import account_payload
        self.assertEqual(account_payload(result['payload'], EVENTS), PAYLOAD)

    def test_https_consent_precedes_key_validation_and_network(self):
        from psr_api import ApiPSRClient
        class PoisonKey:
            def __str__(self):
                raise AssertionError('credential inspected')
        with patch('api_client.socket.getaddrinfo', side_effect=AssertionError('network')):
            with self.assertRaisesRegex(ValueError, '^api_relay_consent_required$'):
                ApiPSRClient('https://example.invalid/api/public/v1', MODEL, key=PoisonKey())
            client = ApiPSRClient('https://example.invalid/api/public/v1', MODEL,
                                  key=KEY, allow_relay=True, num_ctx=8192)
            self.assertNotIn(KEY, repr(client) + json.dumps(client.profile()))

    def test_api_admission_limits_and_destinations_are_safe(self):
        from psr_api import ApiPSRClient
        for ctx in (511, 16385, 32768, True):
            with self.subTest(ctx=ctx), self.assertRaisesRegex(ValueError, '^invalid_api_profile$'):
                ApiPSRClient('http://127.0.0.1:9/v1', MODEL, key=KEY, num_ctx=ctx)
        for url in ('http://localhost:9/v1', 'http://example.invalid/v1',
                    'http://user:secret@127.0.0.1:9/v1', 'http://127.0.0.1:9/host/v1'):
            with self.subTest(url=url), self.assertRaises(ValueError) as caught:
                ApiPSRClient(url, MODEL, key=KEY)
            self.assertNotIn('secret', str(caught.exception))
        for override in ('num_gpu', 'num_thread', 'transport'):
            with self.subTest(override=override), self.assertRaises(TypeError):
                ApiPSRClient('http://127.0.0.1:9/v1', MODEL, key=KEY, **{override: 1})

    def test_context_admission_never_truncates_or_calls_http(self):
        with server() as (url, calls):
            client = self.client(url)
            events = [{'event_id': '1', 'role': 'user', 'text': 'á' * 20000}]
            before = copy.deepcopy(events)
            with self.assertRaisesRegex(ValueError, '^local_context_budget_exceeded$'):
                client.infer(events)
            self.assertEqual(events, before)
            self.assertEqual(calls, [])

    def test_envelope_contract_rejects_ambiguity_without_fallback(self):
        bad = []
        for field, value in (('model', 'other-model'), ('choices', []),
                             ('choices', envelope()['choices'] * 2)):
            item = envelope()
            item[field] = value
            bad.append(item)
        for reason in ('length', 'tool_calls', None):
            item = envelope()
            item['choices'][0]['finish_reason'] = reason
            bad.append(item)
        for field, value in (('role', 'user'), ('content', []), ('tool_call', {}), ('tool_calls', []),
                             ('tool_calls', [{'id': 'private'}]), ('function_call', {})):
            item = envelope()
            item['choices'][0]['message'][field] = value
            bad.append(item)
        for item in bad:
            with self.subTest(item=item), server(item) as (url, calls):
                with self.assertRaisesRegex(ValueError, '^api_invalid_response$'):
                    self.client(url).infer(EVENTS)
                self.assertEqual(len(calls), 1)

    def test_full_json_content_is_strict_and_errors_are_text_free(self):
        for content in ('{} trailing-private', '{"x":1,"x":2}',
                        '{"x":NaN}', '{"x":1e999}', '```json\n{}\n```', 'private-token'):
            item = envelope()
            item['choices'][0]['message']['content'] = content
            with self.subTest(content=content), server(item) as (url, calls):
                with self.assertRaisesRegex(ValueError, '^api_invalid_content$') as caught:
                    self.client(url).infer(EVENTS)
                self.assertTrue(caught.exception.__suppress_context__)
                self.assertEqual(len(calls), 1)
        # No first-object extraction and no prefix truncation of a valid reply.
        payload = copy.deepcopy(PAYLOAD)
        payload['cases'][0]['problem'] = 'á' * 15000 + ' FINAL'
        with server(envelope(payload)) as (url, calls):
            self.assertEqual(self.client(url).infer(EVENTS)['payload'], payload)

    def test_relay_failures_are_sanitized_and_never_retried(self):
        for status, privacy, response, code in (
                (401, True, {'error': KEY}, 'api_http_401'),
                (429, True, {'error': KEY}, 'api_http_429'),
                (503, True, {'error': KEY}, 'api_http_503'),
                (302, True, {}, 'api_http_302'),
                (200, False, envelope(), 'api_privacy_confirmation_missing'),
                (200, True, {'error': KEY}, 'api_error')):
            with self.subTest(status=status, code=code), server(response, status, privacy) as (url, calls):
                with self.assertRaisesRegex(ValueError, '^' + code + '$') as caught:
                    self.client(url).infer(EVENTS)
                self.assertNotIn(KEY, str(caught.exception))
                self.assertEqual(len(calls), 1)
        # A bound but non-listening socket gives a real loopback refusal, no race
        # with an unrelated process obtaining a freshly closed ephemeral port.
        import socket
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            with self.assertRaisesRegex(ValueError, '^api_transport_failure$'):
                self.client(f'http://127.0.0.1:{sock.getsockname()[1]}/v1').infer(EVENTS)

    def test_safe_small_metadata_is_separate_from_frozen_profile(self):
        item = envelope()
        metadata = {'transport': 'ollama', 'resolved_backend': 'ollama11434',
                    'runtime_overrides': {'num_ctx': 16384, 'keep_alive': 0,
                                          'temperature': 0, 'seed': 17, 'think': False}}
        item.update(metadata)
        with server(item) as (url, calls):
            client = self.client(url)
            before = client.profile()
            result = client.infer(EVENTS)
        for name, value in metadata.items():
            self.assertEqual(result[name], value)
        self.assertEqual(client.profile(), before)
        self.assertNotIn('resolved_backend', result['profile'])

    def test_unsafe_metadata_and_usage_never_escape(self):
        for value in (KEY, 'x' * 513, 'line\nbreak', {'token': KEY}, ['private']):
            item = envelope()
            item.update(transport=value, resolved_backend=value, runtime_overrides=value)
            item['usage'] = {'prompt_tokens': KEY, 'completion_tokens': -1}
            with self.subTest(value_type=type(value).__name__), server(item) as (url, calls):
                result = self.client(url).infer(EVENTS)
                for name in ('transport', 'resolved_backend', 'runtime_overrides'):
                    self.assertNotIn(name, result)
                self.assertIsNone(result['prompt_tokens'])
                self.assertIsNone(result['generated_tokens'])
                self.assertNotIn(KEY, json.dumps(result))
        with server({**envelope(), 'usage': None}) as (url, calls):
            self.assertIsNone(self.client(url).infer(EVENTS)['prompt_tokens'])


if __name__ == '__main__':
    unittest.main()
