"""Consumer CLI integration, exclusively synthetic HTTP and SQLite fixtures."""
import contextlib
import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest

import psr_run


class ApiCLIIntegrationTests(unittest.TestCase):
    def test_remote_consent_and_runtime_mismatch_refused_before_key_file(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        base = dict(base_url='https://example.invalid/v1', model='ollama11434/gemma-3-4b:latest',
                    allow_relay=False, num_gpu=None, num_thread=None, recover_uncertain=False,
                    retry_errors=False, timeout=180, num_ctx=16384, num_predict=1600,
                    key_file='/never/read/a/credential')
        with patch('psr_run.os.open', side_effect=AssertionError('credential must not be opened')):
            with self.assertRaisesRegex(ValueError, 'relay_consent_required'):
                psr_run.api_client_from_args(SimpleNamespace(**base))
            with self.assertRaisesRegex(ValueError, 'api_runtime_overrides_not_supported'):
                psr_run.api_client_from_args(SimpleNamespace(**{**base, 'allow_relay': True, 'num_gpu': 8}))
            with self.assertRaisesRegex(ValueError, 'api_recovery_not_supported'):
                psr_run.api_client_from_args(SimpleNamespace(**{**base, 'allow_relay': True, 'retry_errors': True}))

    def test_client_key_must_be_private_regular_unlinked_and_bounded(self):
        from types import SimpleNamespace
        import os
        import psr_run
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); key = root/'client.key'
            args = dict(base_url='http://127.0.0.1:1/v1',model='ollama11434/gemma-3-4b:latest',
                        allow_relay=False,num_gpu=None,num_thread=None,recover_uncertain=False,
                        retry_errors=False,timeout=180,num_ctx=16384,num_predict=1600,key_file=str(key))
            key.write_text('synthetic-client-key'); key.chmod(0o600)
            client = psr_run.api_client_from_args(SimpleNamespace(**args))
            self.assertEqual(client.profile()['transport'], 'openai')
            key.chmod(0o644)
            with self.assertRaisesRegex(ValueError,'invalid_private_key_file'):
                psr_run.api_client_from_args(SimpleNamespace(**args))
            key.chmod(0o600)
            linked = root/'linked.key'; os.link(key, linked)
            with self.assertRaisesRegex(ValueError,'invalid_private_key_file'):
                psr_run.api_client_from_args(SimpleNamespace(**args))
            linked.unlink()
            key.write_text('x'*4097)
            with self.assertRaisesRegex(ValueError,'invalid_private_key_file'):
                psr_run.api_client_from_args(SimpleNamespace(**args))
            key.unlink(); key.symlink_to(root/'target.key')
            with self.assertRaises(OSError):
                psr_run.api_client_from_args(SimpleNamespace(**args))
            key.unlink(); os.mkfifo(key,0o600)
            with self.assertRaisesRegex(ValueError,'invalid_private_key_file'):
                psr_run.api_client_from_args(SimpleNamespace(**args))

    def test_http_failure_is_persisted_without_retry_or_secret_leak(self):
        from test_psr_run import fixture
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); db = root/'source.db'; fixture(db)
            key = root/'client.key'; key.write_text('synthetic-client-key'); key.chmod(0o600)
            work = root/'campaign'
            args = ['analyze','--db',str(db),'--work',str(work),'--session','s1',
                    '--base-url','http://127.0.0.1:1/v1','--model','ollama11434/gemma-3-4b:latest',
                    '--transport','openai','--key-file',str(key),'--num-ctx','16384']
            with patch('psr_api.ApiPSRClient.infer', side_effect=ValueError('api_http_503')) as infer:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(psr_run.main(args), 1)
                    self.assertEqual(psr_run.main(['report','--work',str(work)]), 1)
                self.assertEqual(infer.call_count, 1)
            checkpoint = json.loads((work/'checkpoint.json').read_text())
            errors = [row for row in checkpoint['results'].values() if row['status']=='error']
            self.assertEqual(len(errors), 1)
            self.assertEqual(errors[0]['reason'], 'api_http_503')
            self.assertFalse(errors[0]['retry_eligible'])
            self.assertNotIn('synthetic-client-key',json.dumps(checkpoint))

    def test_api_pipeline_persists_report_and_resume_does_not_repeat_inference(self):
        from test_psr_run import fixture
        calls = []
        payload = {'cases': [{'case_id': 'c1', 'problem': 'Criar lista simples',
            'solution': 'Lista entregue', 'result': 'Usuário conferiu a lista',
            'status': 'reported_resolved', 'problem_event_ids': ['1'],
            'solution_event_ids': ['2'], 'result_event_ids': ['3']}],
            'unassigned_event_ids': []}
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args): pass
            def do_POST(self):
                calls.append((self.path, self.headers.get('Authorization'),
                    json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                body = json.dumps({'model': 'ollama11434/gemma-3-4b:latest',
                    'choices': [{'message': {'role': 'assistant', 'content': json.dumps(payload)},
                                 'finish_reason': 'stop'}],
                    'usage': {'prompt_tokens': 100, 'completion_tokens': 50}}).encode()
                self.send_response(200); self.send_header('Cache-Control', 'no-store')
                self.send_header('Content-Length', str(len(body))); self.end_headers()
                self.wfile.write(body)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); db = root / 'state.db'; fixture(db)
            key = root / 'key'; key.write_text('synthetic-client-key'); key.chmod(0o600)
            work = root / 'campaign'
            with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
                args = ['analyze', '--db', str(db), '--session', 's1', '--work', str(work),
                    '--transport', 'openai', '--base-url', f'http://127.0.0.1:{server.server_port}/v1',
                    '--model', 'ollama11434/gemma-3-4b:latest', '--key-file', str(key),
                    '--num-ctx', '16384']
                def invoke(argv):
                    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                        try: return psr_run.main(argv)
                        except SystemExit as exc: return exc.code
                try:
                    self.assertEqual(invoke(args), 0)
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(calls[0][0], '/v1/chat/completions')
                    self.assertEqual(calls[0][1], 'Bearer synthetic-client-key')
                    state = json.loads((work / 'checkpoint.json').read_text())
                    self.assertEqual(state['profile']['transport'], 'openai')
                    self.assertEqual(invoke(args), 0)
                    self.assertEqual(len(calls), 1)
                    key.unlink()
                    self.assertEqual(invoke(['report', '--work', str(work)]), 0)
                    self.assertTrue((work / 'dashboard.html').is_file())
                    self.assertEqual(json.loads((work / 'report.json').read_text())['cases'][0]['status'], 'reported_resolved')
                    for file in work.iterdir():
                        self.assertNotIn('synthetic-client-key', file.read_text())
                finally:
                    server.shutdown(); thread.join(timeout=2)
