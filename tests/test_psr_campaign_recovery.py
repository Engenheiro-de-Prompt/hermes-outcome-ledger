"""Offline recovery contract: synthetic SQLite and deterministic tool-free clients only."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import psr_run
from test_psr_run import fixture, Client


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / 'synthetic.db'
        self.work = Path(self.temp.name) / 'campaign'
        fixture(self.db)
        self.client = Client()

    def state(self):
        return json.loads((self.work / 'checkpoint.json').read_text())

    def seed(self, row, **kwargs):
        psr_run.analyze(self.db, self.work, self.client, max_windows=0, **kwargs)
        state = self.state()
        wid = state['plan'][0]['window_id']
        state['results'][wid] = row
        (self.work / 'checkpoint.json').write_text(json.dumps(state))
        return wid

    def test_started_recovery_is_opt_in_audited_and_never_repeats_ok(self):
        wid = self.seed({'status': 'started', 'started_at': 1})
        with self.assertRaisesRegex(ValueError, 'uncertain_previous_inference_no_replay'):
            psr_run.analyze(self.db, self.work, self.client)
        report = psr_run.analyze(self.db, self.work, self.client, recover_uncertain=True)
        self.assertEqual(self.client.calls, 1)
        row = self.state()['results'][wid]
        self.assertEqual(row['status'], 'ok')
        self.assertEqual(row['attempt_history'][0]['status'], 'started')
        self.assertEqual(row['attempt_history'][0]['started_at'], 1)
        self.assertEqual(row['recovery_policy'], 'local_tool_free_at_least_once')
        self.assertEqual(report['windows'][0]['attempt_history'], row['attempt_history'])
        before = (self.work / 'checkpoint.json').read_bytes()
        psr_run.analyze(self.db, self.work, self.client, recover_uncertain=True, retry_errors=True)
        self.assertEqual(self.client.calls, 1)
        self.assertEqual((self.work / 'checkpoint.json').read_bytes(), before)

    def test_transient_error_recovery_has_durable_history_and_total_attempt_cap(self):
        wid = self.seed({'status': 'error', 'reason': 'local_http_failure', 'cases': [],
                         'elapsed_seconds': 0.1, 'payload': 'DO-NOT-PERSIST', 'raw_error': 'SECRET'})
        class Failing(Client):
            def infer(self, events):
                self.calls += 1
                persisted = json.loads((work / 'checkpoint.json').read_text())['results'][wid]
                self_test.assertEqual(persisted['status'], 'started')
                self_test.assertEqual(len(persisted['attempt_history']), self.calls)
                raise ValueError('local_transport_failure')
        work, self_test = self.work, self
        client = Failing()
        psr_run.analyze(self.db, self.work, client)
        self.assertEqual(client.calls, 0)
        psr_run.analyze(self.db, self.work, client, retry_errors=True, retry_attempts=3)
        self.assertEqual(client.calls, 2)
        row = self.state()['results'][wid]
        self.assertEqual(len(row['attempt_history']), 2)
        self.assertEqual(row['reason'], 'local_transport_failure')
        self.assertNotIn('DO-NOT-PERSIST', json.dumps(row))
        self.assertNotIn('SECRET', json.dumps(row))
        psr_run.analyze(self.db, self.work, client, retry_errors=True, retry_attempts=3)
        self.assertEqual(client.calls, 2)

    def test_semantic_and_unclassified_errors_never_retry(self):
        for reason in ('reference_outside_window', 'incomplete_model_output',
                       'local_inference_failed', 'local_http_401', 'local_http_404',
                       'source_or_profile_changed', 'inference_or_case_contract_failed'):
            with self.subTest(reason=reason):
                self.seed({'status': 'error', 'reason': reason, 'cases': []})
                psr_run.analyze(self.db, self.work, self.client,
                                recover_uncertain=True, retry_errors=True)
                self.assertEqual(self.client.calls, 0)

    def test_invalid_retry_settings_refused_before_outputs(self):
        for options in ({'retry_attempts': 0}, {'retry_attempts': True}, {'retry_attempts': 1.5},
                        {'retry_attempts': 101}, {'retry_errors': 1}, {'recover_uncertain': 'yes'}):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, 'invalid_recovery_policy'):
                psr_run.analyze(self.db, self.work, self.client, **options)
        self.assertFalse(self.work.exists())

    def test_inference_has_no_open_snapshot_and_append_preserves_frozen_window(self):
        from contextlib import contextmanager
        import psr_source
        active = []
        original = psr_source._snapshot
        @contextmanager
        def tracked(db):
            with original(db) as conn:
                active.append(conn)
                try:
                    yield conn
                finally:
                    active.remove(conn)
        outer = self
        class Appending(Client):
            def infer(self, events):
                outer.assertEqual(active, [], 'SQLite snapshot held across slow inference')
                conn = sqlite3.connect(outer.db, timeout=0)
                conn.execute("INSERT INTO messages VALUES (4,'s1','user','Synthetic append',4,NULL,NULL)")
                conn.commit(); conn.close()
                return super().infer(events)
        with patch('psr_source._snapshot', tracked):
            report = psr_run.analyze(self.db, self.work, Appending())
        self.assertEqual(report['windows'][0]['status'], 'ok')
        self.assertEqual(self.state()['watermark'], 3)
        psr_run.analyze(self.db, self.work, self.client)
        self.assertEqual(self.client.calls, 0)

    def test_runtime_failure_pauses_batch_instead_of_poisoning_remaining_windows(self):
        class Failing(Client):
            def infer(self, events):
                self.calls += 1
                raise ValueError('local_http_failure')
        client = Failing()
        report = psr_run.analyze(self.db, self.work, client, max_chars=8)
        self.assertGreater(len(report['windows']), 3)
        self.assertEqual(client.calls, 1)
        self.assertEqual(sum(w['status'] == 'error' for w in report['windows']), 1)
        self.assertEqual(report['windows'][1]['status'], 'pending')

    def test_interruption_reports_started_and_never_masks_primary_exception(self):
        class Interrupted(Client):
            def infer(self, events):
                raise KeyboardInterrupt('synthetic stop')
        with self.assertRaisesRegex(KeyboardInterrupt, 'synthetic stop'):
            psr_run.analyze(self.db, self.work, Interrupted())
        self.assertTrue((self.work / 'dashboard.html').exists())
        self.assertEqual(json.loads((self.work / 'report.json').read_text())['windows'][0]['status'], 'started')
        with patch('psr_run._report_only', side_effect=OSError('synthetic report failure')):
            with self.assertRaisesRegex(KeyboardInterrupt, 'synthetic stop'):
                psr_run.analyze(self.db, self.work, Interrupted(), recover_uncertain=True)

    def test_loop_error_generates_partial_report(self):
        psr_run.analyze(self.db, self.work, self.client, max_windows=0)
        class Broken(Client):
            def infer(self, events):
                raise RuntimeError('synthetic loop failure')
        with self.assertRaisesRegex(RuntimeError, 'synthetic loop failure'):
            psr_run.analyze(self.db, self.work, Broken())
        self.assertEqual(json.loads((self.work / 'report.json').read_text())['windows'][0]['status'], 'started')

    def test_live_profile_change_cannot_be_accepted(self):
        outer = self
        class Drifting(Client):
            changed = False
            def profile(self):
                return {**super().profile(), 'model': 'changed' if self.changed else 'synthetic-test'}
            def infer(self, events):
                result = super().infer(events)
                self.changed = True
                return result
        with self.assertRaisesRegex(ValueError, 'source_or_profile_changed'):
            psr_run.analyze(self.db, self.work, Drifting())
        self.assertEqual(next(iter(self.state()['results'].values()))['status'], 'started')

    def test_cli_forwards_explicit_recovery_flags(self):
        import io
        from contextlib import redirect_stdout
        args = ['analyze', '--db', str(self.db), '--work', str(self.work), '--all',
                '--base-url', 'http://127.0.0.1:1', '--model', 'synthetic-test',
                '--recover-uncertain', '--retry-errors', '--retry-attempts', '4']
        with patch('psr_run.OllamaClient', return_value=self.client), \
                patch('psr_run.analyze', return_value={'windows': [], 'cases': []}) as run, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(psr_run.main(args), 0)
        self.assertTrue(run.call_args.kwargs['recover_uncertain'])
        self.assertTrue(run.call_args.kwargs['retry_errors'])
        self.assertEqual(run.call_args.kwargs['retry_attempts'], 4)

    def test_recovery_history_rejects_untrusted_extra_fields_and_unbounded_lists(self):
        wid = self.seed({'status': 'started'})
        for history in ([{'status': 'error', 'payload': 'SECRET'}],
                        [{'status': 'error', 'reason': 'SECRET'}],
                        [{'status': 'started'}] * 100, 'not-a-list'):
            with self.subTest(history=history):
                state = self.state()
                state['results'][wid] = {'status': 'started', 'attempt_history': history}
                (self.work / 'checkpoint.json').write_text(json.dumps(state))
                with self.assertRaisesRegex(ValueError, 'invalid_checkpoint'):
                    psr_run.analyze(self.db, self.work, self.client, recover_uncertain=True)
                self.assertEqual(self.client.calls, 0)

    def test_started_recovery_limit_never_skips_uncertain_to_run_other_windows(self):
        self.seed({'status': 'started'}, max_chars=8)
        with self.assertRaisesRegex(ValueError, 'recovery_attempt_limit'):
            psr_run.analyze(self.db, self.work, self.client, max_chars=8,
                            recover_uncertain=True, retry_attempts=1)
        self.assertEqual(self.client.calls, 0)

    def test_unknown_os_transport_error_pauses_without_recording_raw_error(self):
        class Broken(Client):
            def infer(self, events):
                self.calls += 1
                raise OSError('SECRET raw network payload')
        client = Broken()
        report = psr_run.analyze(self.db, self.work, client, max_chars=8, retry_errors=True)
        self.assertEqual(client.calls, 1)
        self.assertNotIn('SECRET', json.dumps(report))
        self.assertEqual(report['windows'][1]['status'], 'pending')

    def test_nonlocal_or_tool_enabled_client_cannot_recover(self):
        for overrides in ({'base_url': 'https://example.invalid'}, {'transport': 'external'},
                          {'tools': ['execute']}, {'tool_free': False}):
            with self.subTest(overrides=overrides):
                self.seed({'status': 'started'})
                class Unsafe(Client):
                    def profile(self):
                        return {**super().profile(), **overrides}
                # Match campaign identity so it is recovery scope, not profile drift, that rejects.
                state = self.state(); state['profile'].update(overrides)
                from psr_run import digest, plan
                state['contract'] = digest({'policy':'source_accounting_v2',
                    'plan':plan(self.db,None,9000,state['watermark']), 'profile':state['profile'],
                    'max_chars':9000,'watermark':state['watermark'],
                    'source_path':str(self.db.absolute()),'sessions':None})
                (self.work / 'checkpoint.json').write_text(json.dumps(state))
                marker = Path(str(self.work)+'.campaign.json')
                data = json.loads(marker.read_text()); data['contract'] = state['contract']
                marker.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError, 'local_tool_free_recovery_required'):
                    psr_run.analyze(self.db, self.work, Unsafe(), recover_uncertain=True)
                # Restore the synthetic campaign for the next subtest.
                state['results'] = {}; state['profile'] = self.client.profile()
                state['contract'] = digest({'policy':'source_accounting_v2',
                    'plan':state['plan'],'profile':state['profile'],'max_chars':9000,
                    'watermark':state['watermark'],'source_path':str(self.db.absolute()),'sessions':None})
                (self.work / 'checkpoint.json').write_text(json.dumps(state))
                data['contract'] = state['contract']; marker.write_text(json.dumps(data))

    def test_mutable_profile_is_frozen_before_inference(self):
        class Mutable(Client):
            def __init__(self):
                self.shared = super().profile()
            def profile(self):
                return self.shared
            def infer(self, events):
                result = super().infer(events)
                self.shared['model'] = 'changed-in-place'
                return result
        with self.assertRaisesRegex(ValueError, 'source_or_profile_changed'):
            psr_run.analyze(self.db, self.work, Mutable())
        self.assertEqual(self.state()['profile']['model'], 'synthetic-test')

    def test_write_after_inference_failure_stays_uncertain_and_does_not_retry(self):
        real = psr_run.write_atomic
        def fail_completed(path, value):
            if path.name == 'checkpoint.json' and any(
                    row['status'] == 'ok' for row in value['results'].values()):
                raise OSError('synthetic disk failure')
            return real(path, value)
        with patch('psr_run.write_atomic', side_effect=fail_completed):
            with self.assertRaisesRegex(OSError, 'synthetic disk failure'):
                psr_run.analyze(self.db, self.work, self.client, retry_errors=True)
        self.assertEqual(self.client.calls, 1)
        self.assertEqual(next(iter(self.state()['results'].values()))['status'], 'started')
        self.assertEqual(json.loads((self.work / 'report.json').read_text())['windows'][0]['status'], 'started')

    def test_only_current_window_is_materialized_with_split_tool_events(self):
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE messages SET tool_calls=? WHERE id=2", (json.dumps([{'name':'synthetic','arguments':'x'*100}]),))
        conn.commit(); conn.close()
        original = psr_run.materialize_window
        seen = []
        def tracked(db, meta, max_chars, watermark):
            seen.append(meta['window_id'])
            return original(db, meta, max_chars, watermark)
        class Unassigned(Client):
            def infer(self, events):
                self.calls += 1
                return {'elapsed_seconds':0.01,'payload':{'cases':[],
                        'unassigned_event_ids':list(dict.fromkeys(e['event_id'] for e in events))}}
        with patch('psr_run.materialize_window', side_effect=tracked):
            report = psr_run.analyze(self.db, self.work, Unassigned(), max_chars=32, max_windows=1)
        self.assertGreater(len(report['windows']), 3)
        self.assertEqual(len(seen), 1)
        seen.clear()
        with patch('psr_run.materialize_window', side_effect=tracked):
            final = psr_run.analyze(self.db, self.work, Unassigned(), max_chars=32)
        self.assertEqual(len(seen), len(final['windows'])-1)
        self.assertTrue(all(w['status']=='ok' for w in final['windows']))

    def test_current_source_mutation_is_fatal_before_next_inference(self):
        class Mutating(Client):
            def infer(self, events):
                self.calls += 1
                conn = sqlite3.connect(db)
                conn.execute("UPDATE messages SET content='changed synthetic' WHERE id=2")
                conn.commit(); conn.close()
                return {'elapsed_seconds':0.01,'payload':{'cases':[],
                        'unassigned_event_ids':list(dict.fromkeys(e['event_id'] for e in events))}}
        db = self.db; client = Mutating()
        with self.assertRaisesRegex(ValueError, 'source_changed_during_run'):
            psr_run.analyze(self.db, self.work, client, max_chars=32, retry_errors=True)
        self.assertEqual(client.calls, 1)
        report = json.loads((self.work / 'report.json').read_text())
        self.assertEqual(report['windows'][0]['status'], 'ok')
        self.assertEqual(report['windows'][1]['status'], 'pending')

    def test_recovered_attempt_retains_write_ahead_time_and_authorizing_flag(self):
        wid = self.seed({'status': 'started', 'started_at': 1})
        psr_run.analyze(self.db, self.work, self.client, recover_uncertain=True)
        row = self.state()['results'][wid]
        self.assertGreater(row['started_at'], 1)
        self.assertEqual(row['recovery_authorization'], 'recover_uncertain')
        self.assertEqual(row['attempt_count'], 2)

    def test_context_guard_error_is_sanitized_not_retryable_and_pauses(self):
        class Guarded(Client):
            def infer(self, events):
                self.calls += 1
                raise ValueError('local_context_budget_exceeded')
        client = Guarded()
        report = psr_run.analyze(self.db, self.work, client, max_chars=8, retry_errors=True)
        self.assertEqual(client.calls, 1)
        self.assertEqual(report['windows'][0]['reason'], 'local_context_budget_exceeded')
        self.assertEqual(report['windows'][1]['status'], 'pending')
        psr_run.analyze(self.db, self.work, client, max_chars=8, retry_errors=True, max_windows=0)
        self.assertEqual(client.calls, 1)

    def test_new_ambiguous_http_failure_is_not_mistaken_for_legacy_transient(self):
        class Ambiguous(Client):
            def infer(self, events):
                self.calls += 1
                raise ValueError('local_http_failure')
        client = Ambiguous()
        psr_run.analyze(self.db, self.work, client, retry_errors=True)
        self.assertEqual(client.calls, 1)
        psr_run.analyze(self.db, self.work, client, retry_errors=True)
        self.assertEqual(client.calls, 1)
        self.assertFalse(next(iter(self.state()['results'].values()))['retry_eligible'])

    def test_contract_phase_can_never_authorize_transport_replay(self):
        with patch('psr_run.account_payload', side_effect=ValueError('local_transport_failure')):
            psr_run.analyze(self.db, self.work, self.client, retry_errors=True)
        self.assertEqual(self.client.calls, 1)
        self.assertFalse(next(iter(self.state()['results'].values()))['retry_eligible'])

    def test_only_enumerated_transient_codes_recover(self):
        for reason in ('local_transport_failure', 'local_inference_deadline',
                       'local_http_408', 'local_http_429', 'local_http_500',
                       'local_http_502', 'local_http_503', 'local_http_504'):
            with self.subTest(reason=reason):
                self.seed({'status':'error','reason':reason,'cases':[]})
                before = self.client.calls
                report = psr_run.analyze(self.db, self.work, self.client, retry_errors=True)
                self.assertEqual(self.client.calls, before+1)
                self.assertEqual(report['windows'][0]['status'], 'ok')

    def test_batch_call_limit_cannot_be_bypassed_by_retries(self):
        class Offline(Client):
            def infer(self, events):
                self.calls += 1
                raise ValueError('local_transport_failure')
        client = Offline()
        psr_run.analyze(self.db, self.work, client, retry_errors=True,
                        retry_attempts=3, max_windows=1)
        self.assertEqual(client.calls, 1)
        psr_run.analyze(self.db, self.work, client, retry_errors=True,
                        retry_attempts=3, max_windows=1)
        self.assertEqual(client.calls, 2)
        psr_run.analyze(self.db, self.work, client, retry_errors=True,
                        retry_attempts=3, max_windows=1)
        self.assertEqual(client.calls, 3)
        psr_run.analyze(self.db, self.work, client, retry_errors=True,
                        retry_attempts=3, max_windows=1)
        self.assertEqual(client.calls, 3)

    def test_recovery_flags_do_not_override_frozen_source_or_selection(self):
        for change in ('content','selection','source_path','profile'):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as td:
                db = Path(td)/'synthetic.db'; work = Path(td)/'work'
                fixture(db); client = Client()
                psr_run.analyze(db, work, client, max_windows=0)
                cp = work/'checkpoint.json'; state = json.loads(cp.read_text())
                state['results'][state['plan'][0]['window_id']] = {'status':'started'}
                cp.write_text(json.dumps(state)); before = cp.read_bytes()
                args = {}
                if change == 'content':
                    conn = sqlite3.connect(db)
                    conn.execute("UPDATE messages SET content='mutated synthetic' WHERE id=1")
                    conn.commit(); conn.close()
                elif change == 'selection':
                    args['session_ids'] = ['s1']
                elif change == 'source_path':
                    db = Path(td)/'other-synthetic.db'; fixture(db)
                else:
                    class Other(Client):
                        def profile(self):
                            return {**super().profile(), 'model':'different'}
                    client = Other()
                with self.assertRaisesRegex(ValueError, 'source_or_profile_changed'):
                    psr_run.analyze(db, work, client, recover_uncertain=True, retry_errors=True, **args)
                self.assertEqual(client.calls, 0)
                self.assertEqual(cp.read_bytes(), before)


class ConfirmedReuseTests(unittest.TestCase):
    """Pinned legacy results are real synthetic inference outputs, not stubs."""
    db: Path
    work: Path
    setUp=RecoveryTests.setUp
    state=RecoveryTests.state
    def prepare_reuse(self, count=4, confirmed=3):
        import hashlib
        conn=sqlite3.connect(self.db)
        conn.execute('DELETE FROM messages')
        conn.execute('DELETE FROM sessions')
        for i in range(count):
            sid='s'+str(i)
            conn.execute('INSERT INTO sessions VALUES (?)',(sid,))
            for j,(role,text) in enumerate((('user','Crie lista'),('assistant','Lista entregue'),
                                            ('user','Conferi, ficou como pedi.'))):
                conn.execute('INSERT INTO messages VALUES (?,?,?,?,?,?,?)',
                    (i*3+j+1,sid,role,text,i*3+j,None,None))
        conn.commit(); conn.close()
        outer=self
        class Synthetic(Client):
            def infer(self, events):
                self.calls+=1
                payload=Client().infer(events)['payload']
                case=payload['cases'][0]
                case['problem_event_ids']=[events[0]['event_id']]
                case['solution_event_ids']=[events[1]['event_id']]
                case['result_event_ids']=[events[2]['event_id']]
                return {'payload':payload,'elapsed_seconds':1,'prompt_tokens':100,'generated_tokens':30}
        self.origin=self.work.parent/'legacy'
        psr_run.analyze(self.db,self.origin,Synthetic(),max_windows=confirmed)
        source_state=json.loads((self.origin/'checkpoint.json').read_text())
        config={**source_state['profile'],'work':str(self.origin),
            'checkpoint_contract':source_state['contract'],'source_watermark':source_state['watermark'],
            'max_chars':9000,'frozen_profile':source_state['profile']}
        psr_run.write_atomic(self.origin/'source-manifest.json',config)
        self.sources=[{'work':str(self.origin),'contract':source_state['contract'],
            'checkpoint_sha256':hashlib.sha256((self.origin/'checkpoint.json').read_bytes()).hexdigest()}]
        self.originals={p:p.read_bytes() for p in self.origin.iterdir()}
        self.originals[Path(str(self.origin)+'.campaign.json')]=Path(str(self.origin)+'.campaign.json').read_bytes()
        class Reuse(Synthetic):
            def profile(self):
                return {**super().profile(),'confirmed_reuse_sources_sha256':psr_run.digest(outer.sources),
                        'schema_policy':'corrected-v2'}
            def confirmed_reuse_sources(self): return outer.sources
            def validate_reused_payload(self,payload,events):
                outer.assertNotIn('session_ids',payload['cases'][0])
        self.reuse=Reuse()
        return source_state

    def assert_sources_unchanged(self):
        for path,raw in self.originals.items(): self.assertEqual(path.read_bytes(),raw)

    def test_three_confirmed_cases_reused_once_without_prefix_rpc(self):
        self.prepare_reuse()
        with patch('socket.socket',side_effect=AssertionError('network forbidden')), \
                patch('psr_run.write_atomic',wraps=psr_run.write_atomic) as writer:
            report=psr_run.analyze(self.db,self.work,self.reuse,max_windows=0)
        self.assertEqual(self.reuse.calls,0)
        self.assertEqual(len(report['cases']),3)
        self.assertEqual(sum(c.args[0].name=='checkpoint.json' for c in writer.call_args_list),2)
        for row in report['windows'][:3]:
            self.assertEqual(row['processing_mode'],'validated_reuse')
            self.assertEqual(row['reuse_provenance']['checkpoint_sha256'],self.sources[0]['checkpoint_sha256'])
            for key in ('elapsed_seconds','load_seconds','prompt_tokens','generated_tokens'):
                self.assertEqual(row[key],0)
        self.assertEqual(report['windows'][3]['status'],'pending')
        before=(self.work/'checkpoint.json').read_bytes()
        psr_run.analyze(self.db,self.work,self.reuse,max_windows=0)
        self.assertEqual((self.work/'checkpoint.json').read_bytes(),before)
        psr_run.analyze(self.db,self.work,self.reuse)
        self.assertEqual(self.reuse.calls,1)
        self.assert_sources_unchanged()

    def test_prepass_is_durable_and_snapshots_closed_before_first_rpc(self):
        from contextlib import contextmanager
        import psr_source
        self.prepare_reuse()
        active=[]; original=psr_source._snapshot
        @contextmanager
        def tracked(db):
            with original(db) as conn:
                active.append(conn)
                try: yield conn
                finally: active.remove(conn)
        infer=self.reuse.infer; validate=self.reuse.validate_reused_payload
        def check(payload,events):
            self.assertEqual(active,[])
            return validate(payload,events)
        def rpc(events):
            self.assertEqual(active,[])
            rows=self.state()['results']
            self.assertEqual(sum(r.get('processing_mode')=='validated_reuse' for r in rows.values()),3)
            return infer(events)
        self.reuse.infer=rpc;self.reuse.validate_reused_payload=check
        with patch('psr_source._snapshot',tracked):
            psr_run.analyze(self.db,self.work,self.reuse)
        self.assertEqual(self.reuse.calls,1)

    def test_tampered_source_is_rejected_before_rpc(self):
        self.prepare_reuse()
        with (self.origin/'checkpoint.json').open('a') as stream: stream.write(' ')
        with self.assertRaisesRegex(ValueError,'confirmed_reuse_checkpoint_changed'):
            psr_run.analyze(self.db,self.work,self.reuse)
        self.assertEqual(self.reuse.calls,0)

    def test_invalid_result_refs_not_reused_or_repaired(self):
        import hashlib
        self.prepare_reuse()
        cp=self.origin/'checkpoint.json';state=json.loads(cp.read_text())
        row=next(iter(state['results'].values()))
        row['cases'][0]['result_event_ids']=['99999']
        psr_run.write_atomic(cp,state)
        self.sources[0]['checkpoint_sha256']=hashlib.sha256(cp.read_bytes()).hexdigest()
        report=psr_run.analyze(self.db,self.work,self.reuse,max_windows=0)
        self.assertEqual(report['windows'][0]['status'],'pending')
        self.assertEqual(len(report['cases']),2)
        self.assertEqual(json.loads(cp.read_text())['results'],state['results'])

    def test_new_validator_cannot_mutate_or_fabricate_legacy_content(self):
        self.prepare_reuse()
        def mutate(payload,events): payload['cases'][0]['result']='Fabricated'
        self.reuse.validate_reused_payload=mutate
        report=psr_run.analyze(self.db,self.work,self.reuse,max_windows=0)
        self.assertTrue(all(w['status']=='pending' for w in report['windows']))
        self.assertEqual(self.reuse.calls,0)
        self.assert_sources_unchanged()

    def test_manifest_profile_drift_fails_closed(self):
        self.prepare_reuse()
        path=self.origin/'source-manifest.json';config=json.loads(path.read_text())
        config['frozen_profile']['model']='tampered'
        psr_run.write_atomic(path,config)
        with self.assertRaisesRegex(ValueError,'confirmed_reuse_profile_changed'):
            psr_run.analyze(self.db,self.work,self.reuse)
        self.assertEqual(self.reuse.calls,0)

    def test_contract_is_recomputed_not_just_compared_to_confirmation(self):
        import hashlib
        self.prepare_reuse()
        cp=self.origin/'checkpoint.json';legacy=json.loads(cp.read_text())
        legacy['profile']['unbound_policy']='tampered'
        psr_run.write_atomic(cp,legacy)
        path=self.origin/'source-manifest.json';config=json.loads(path.read_text())
        config['frozen_profile']=legacy['profile'];psr_run.write_atomic(path,config)
        self.sources[0]['checkpoint_sha256']=hashlib.sha256(cp.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError,'confirmed_reuse_contract_changed'):
            psr_run.analyze(self.db,self.work,self.reuse)
        self.assertEqual(self.reuse.calls,0)

    def test_no_copy_of_error_started_accounting_or_overwrite_current(self):
        import hashlib
        self.prepare_reuse()
        cp=self.origin/'checkpoint.json';legacy=json.loads(cp.read_text())
        ids=[m['window_id'] for m in legacy['plan']]
        legacy['results'][ids[0]]={'status':'error','cases':[]}
        legacy['results'][ids[1]]={'status':'started'}
        legacy['results'][ids[2]]['processing_mode']='accounting_only'
        psr_run.write_atomic(cp,legacy)
        self.sources[0]['checkpoint_sha256']=hashlib.sha256(cp.read_bytes()).hexdigest()
        psr_run.analyze(self.db,self.work,self.reuse,max_windows=0)
        self.assertEqual(self.state()['results'],{})
        current=self.state();current['results'][ids[0]]={'status':'error','cases':[],'reason':'preserved'}
        psr_run.write_atomic(self.work/'checkpoint.json',current)
        psr_run.analyze(self.db,self.work,self.reuse,max_windows=0)
        self.assertEqual(self.state()['results'],current['results'])

    def test_symlink_and_nonprivate_sources_refused(self):
        import os
        self.prepare_reuse()
        alias=self.origin.parent/'alias';alias.symlink_to(self.origin,target_is_directory=True)
        real=self.sources[0]['work'];self.sources[0]['work']=str(alias)
        with self.assertRaisesRegex(ValueError,'symlink_output_refused'):
            psr_run.analyze(self.db,self.work,self.reuse,max_windows=0)
        # A new destination avoids changing the frozen confirmation list in place.
        self.work=self.work.parent/'another';self.sources[0]['work']=real
        os.chmod(self.origin,0o755)
        with self.assertRaisesRegex(ValueError,'unsafe_confirmed_reuse_source'):
            psr_run.analyze(self.db,self.work,self.reuse,max_windows=0)
        self.assertEqual(self.reuse.calls,0)

    def test_meta_must_be_identical_not_only_same_window_id(self):
        self.prepare_reuse()
        # Artificial current planning metadata change, with identical source events.
        original=psr_run.plan
        def changed(db,sessions,chars,watermark):
            result=original(db,sessions,chars,watermark)
            if calls.pop(0): result[0]['limitations'].append('new frozen limitation')
            return result
        calls=[True,False]
        with patch('psr_run.plan',side_effect=changed):
            report=psr_run.analyze(self.db,self.work,self.reuse,max_windows=0)
        self.assertEqual(report['windows'][0]['status'],'pending')
        self.assertEqual(len(report['cases']),2)

    def test_confirmation_digest_is_required_before_rpc(self):
        self.prepare_reuse()
        original=self.reuse.profile
        self.reuse.profile=lambda:{**original(),'confirmed_reuse_sources_sha256':'0'*64}
        with self.assertRaisesRegex(ValueError,'confirmed_reuse_sources_changed'):
            psr_run.analyze(self.db,self.work,self.reuse)
        self.assertEqual(self.reuse.calls,0)

    def test_validator_rejection_leaves_all_originals_pending(self):
        self.prepare_reuse()
        def reject(payload,events): raise ValueError('new_schema_incompatible')
        self.reuse.validate_reused_payload=reject
        report=psr_run.analyze(self.db,self.work,self.reuse,max_windows=0)
        self.assertTrue(all(w['status']=='pending' for w in report['windows']))
        self.assert_sources_unchanged()

    def test_many_reused_windows_require_only_one_prepass_commit(self):
        self.prepare_reuse(count=120,confirmed=120)
        with patch('psr_run.write_atomic',wraps=psr_run.write_atomic) as writer:
            report=psr_run.analyze(self.db,self.work,self.reuse,max_windows=0)
        self.assertEqual(len(report['cases']),120)
        self.assertEqual(self.reuse.calls,0)
        self.assertEqual(sum(c.args[0].name=='checkpoint.json' for c in writer.call_args_list),2)
        self.assert_sources_unchanged()

    def test_atomic_replace_failure_leaves_empty_disk_checkpoint(self):
        self.prepare_reuse();replace=psr_run.os.replace;seen=[]
        def fail(source,target):
            if Path(target)==self.work/'checkpoint.json':
                seen.append(target)
                if len(seen)==2: raise OSError('synthetic replace failure')
            return replace(source,target)
        with patch('psr_run.os.replace',side_effect=fail):
            with self.assertRaisesRegex(OSError,'synthetic replace failure'):
                psr_run.analyze(self.db,self.work,self.reuse)
        self.assertEqual(self.reuse.calls,0)
        self.assertEqual(self.state()['results'],{})
        self.assertFalse(list(self.work.glob('*.tmp')))
        self.assert_sources_unchanged()

    def test_prepass_write_failure_prevents_any_rpc(self):
        self.prepare_reuse();real=psr_run.write_atomic
        def fail(path,value):
            if path.name=='checkpoint.json' and any(
                    r.get('processing_mode')=='validated_reuse' for r in value['results'].values()):
                raise OSError('synthetic reuse write failure')
            return real(path,value)
        with patch('psr_run.write_atomic',side_effect=fail):
            with self.assertRaisesRegex(OSError,'synthetic reuse write failure'):
                psr_run.analyze(self.db,self.work,self.reuse)
        self.assertEqual(self.reuse.calls,0)
        self.assertEqual(self.state()['results'],{})
        self.assert_sources_unchanged()


class AccountingClient(Client):
    def __init__(self):
        self.calls = 0
        self.hooks = []

    def profile(self):
        return {**super().profile(), 'accounting_policy': 'no_user_unassigned_v1'}

    def accounting_only(self, events):
        self.hooks.append([e['event_id'] for e in events])
        if any(e['role'] == 'user' for e in events):
            return None
        return {'payload': {'cases': [], 'unassigned_event_ids': list(dict.fromkeys(
            e['event_id'] for e in events))}, 'elapsed_seconds': 0,
            'load_seconds': 0, 'prompt_tokens': 0, 'generated_tokens': 0,
            'processing_mode': 'accounting_only', 'profile': self.profile()}

    def infer(self, events):
        self.calls += 1
        return {'elapsed_seconds': 0.1, 'payload': {'cases': [],
                'unassigned_event_ids': list(dict.fromkeys(e['event_id'] for e in events))}}


class AccountingPrepassTests(unittest.TestCase):
    db: Path
    work: Path
    temp: tempfile.TemporaryDirectory
    client: Client
    setUp = RecoveryTests.setUp
    state = RecoveryTests.state

    def test_prepass_persistence_failure_leaves_zero_rpc_and_reports_only_disk_state(self):
        real_write = psr_run.write_atomic
        def fail(path, value):
            if path.name == 'checkpoint.json' and value['results']:
                raise OSError('synthetic disk failure')
            return real_write(path, value)
        client = AccountingClient()
        with patch('psr_run.write_atomic', side_effect=fail):
            with self.assertRaisesRegex(OSError, 'synthetic disk failure'):
                psr_run.analyze(self.db, self.work, client, max_chars=8)
        self.assertEqual(client.calls, 0)
        self.assertEqual(self.state()['results'], {})
        report = json.loads((self.work/'report.json').read_text())
        self.assertTrue(all(w['status'] == 'pending' for w in report['windows']))

    def test_atomic_replace_failure_keeps_original_checkpoint_and_never_calls_rpc(self):
        real_replace = psr_run.os.replace
        replacements = []
        def fail(source, target):
            if Path(target).name == 'checkpoint.json':
                replacements.append(target)
                if len(replacements) == 2:
                    raise OSError('synthetic replace failure')
            return real_replace(source, target)
        client = AccountingClient()
        with patch('psr_run.os.replace', side_effect=fail):
            with self.assertRaisesRegex(OSError, 'synthetic replace failure'):
                psr_run.analyze(self.db, self.work, client, max_chars=8)
        self.assertEqual(client.calls, 0)
        self.assertEqual(self.state()['results'], {})
        self.assertFalse(list(self.work.glob('*.tmp')))

    def test_many_synthetic_windows_use_one_prepass_commit(self):
        conn = sqlite3.connect(self.db)
        conn.execute('DELETE FROM messages')
        conn.execute('DELETE FROM sessions')
        conn.executemany('INSERT INTO sessions VALUES (?)', [('s'+str(i),) for i in range(600)])
        conn.executemany('INSERT INTO messages VALUES (?,?,?,?,?,?,?)', [
            (i+1,'s'+str(i),'assistant','Synthetic accounting-only event',i,None,None)
            for i in range(600)])
        conn.commit(); conn.close()
        client = AccountingClient()
        with patch('socket.socket', side_effect=AssertionError('network forbidden')), \
                patch('psr_run.write_atomic', wraps=psr_run.write_atomic) as writer:
            report = psr_run.analyze(self.db, self.work, client)
        self.assertEqual(len(report['windows']), 600)
        self.assertEqual(client.calls, 0)
        self.assertEqual(len(client.hooks), 600)
        self.assertEqual(sum(c.args[0].name == 'checkpoint.json' for c in writer.call_args_list), 2)
        self.assertTrue(all(w['processing_mode'] == 'accounting_only' for w in report['windows']))

    def test_all_accounting_needs_no_network_or_rpc_and_resume_does_not_rewrite(self):
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE messages SET role='assistant'")
        conn.commit(); conn.close()
        client = AccountingClient()
        with patch('socket.socket', side_effect=AssertionError('network forbidden')):
            report = psr_run.analyze(self.db, self.work, client, max_chars=8)
        self.assertEqual(client.calls, 0)
        self.assertTrue(all(w['processing_mode'] == 'accounting_only' for w in report['windows']))
        before = (self.work/'checkpoint.json').read_bytes()
        client.hooks.clear()
        with patch('psr_run.materialize_window', side_effect=AssertionError('replay')), \
                patch('psr_run.write_atomic', wraps=psr_run.write_atomic) as writer:
            psr_run.analyze(self.db, self.work, client, max_chars=8)
        self.assertEqual(client.hooks, [])
        self.assertEqual(before, (self.work/'checkpoint.json').read_bytes())
        self.assertFalse(any(c.args[0].name == 'checkpoint.json' for c in writer.call_args_list))

    def test_old_status_rows_are_not_offered_to_hook_even_with_recovery(self):
        client = AccountingClient()
        psr_run.analyze(self.db, self.work, client, max_chars=8, max_windows=0)
        state = self.state()
        rows = ({'status':'ok','cases':[]},
                {'status':'error','reason':'invalid_case_fields','cases':[]},
                {'status':'started','started_at':1})
        for meta, row in zip(state['plan'], rows):
            state['results'][meta['window_id']] = row
        (self.work/'checkpoint.json').write_text(json.dumps(state))
        old_ids = {meta['window_id'] for meta in state['plan'][:3]}
        original = psr_run.materialize_window
        def checked(db, meta, max_chars, watermark):
            self.assertNotIn(meta['window_id'], old_ids)
            return original(db, meta, max_chars, watermark)
        client.hooks.clear()
        with patch('psr_run.materialize_window', side_effect=checked):
            psr_run.analyze(self.db, self.work, client, max_chars=8,
                            recover_uncertain=True, max_windows=0)
        self.assertEqual(client.calls, 0)
        for meta, row in zip(state['plan'], rows):
            self.assertEqual(self.state()['results'][meta['window_id']], row)

    def test_invalid_accounting_hook_results_fail_closed_before_rpc(self):
        mutations = [
            lambda g: g['payload'].update(unassigned_event_ids=[]),
            lambda g: g['payload']['unassigned_event_ids'].append('not-in-window'),
            lambda g: g['payload']['unassigned_event_ids'].append(g['payload']['unassigned_event_ids'][0]),
            lambda g: g['payload'].update(cases=[{}]),
            lambda g: g.update(processing_mode='local_model'),
            lambda g: g.update(elapsed_seconds=1),
            lambda g: g.update(prompt_tokens=True),
            lambda g: g.pop('generated_tokens'),
            lambda g: g.update(profile={}),
            lambda g: g.update(payload=None),
        ]
        for index, mutate in enumerate(mutations):
            with self.subTest(index=index):
                class Invalid(AccountingClient):
                    def accounting_only(self, events):
                        result = super().accounting_only(events)
                        if result is not None:
                            mutate(result)
                        return result
                client = Invalid()
                work = Path(self.temp.name)/('invalid-'+str(index))
                with self.assertRaises((ValueError, TypeError)):
                    psr_run.analyze(self.db, work, client, max_chars=8)
                self.assertEqual(client.calls, 0)
                self.assertEqual(json.loads((work/'checkpoint.json').read_text())['results'], {})

    def test_hook_cannot_skip_user_window_or_change_frozen_policy(self):
        class Invalid(AccountingClient):
            def accounting_only(self, events):
                result = super().accounting_only(events)
                if result is None:
                    result = {'payload': {'cases': [], 'unassigned_event_ids': list(dict.fromkeys(
                        e['event_id'] for e in events))}, 'processing_mode':'accounting_only',
                        'elapsed_seconds':0,'load_seconds':0,'prompt_tokens':0,'generated_tokens':0}
                return result
        client = Invalid()
        with self.assertRaisesRegex(ValueError, 'invalid_accounting_only_result'):
            psr_run.analyze(self.db, self.work, client)
        self.assertEqual(client.calls, 0)
        psr_run.analyze(self.db, self.work, AccountingClient(), max_windows=0)
        class Changed(AccountingClient):
            def profile(self):
                return {**super().profile(), 'accounting_policy':'different-policy'}
        with self.assertRaisesRegex(ValueError, 'source_or_profile_changed'):
            psr_run.analyze(self.db, self.work, Changed())

    def test_default_without_hook_uses_local_model_and_legacy_rows_without_mode_are_not_replayed(self):
        psr_run.analyze(self.db, self.work, self.client)
        state = self.state()
        for row in state['results'].values():
            self.assertEqual(row.pop('processing_mode'), 'local_model')
        (self.work/'checkpoint.json').write_text(json.dumps(state))
        before = (self.work/'checkpoint.json').read_bytes()
        psr_run.analyze(self.db, self.work, self.client)
        self.assertEqual(self.client.calls, 1)
        self.assertEqual(before, (self.work/'checkpoint.json').read_bytes())

    def test_prepass_batches_all_accounting_before_rpc_with_closed_snapshots(self):
        from contextlib import contextmanager
        import psr_source
        active = []
        original = psr_source._snapshot
        @contextmanager
        def tracked(db):
            with original(db) as conn:
                active.append(conn)
                try:
                    yield conn
                finally:
                    active.remove(conn)
        outer = self
        writes = []
        real_write = psr_run.write_atomic
        def record(path, value):
            if path.name == 'checkpoint.json':
                writes.append(json.loads(json.dumps(value)))
            return real_write(path, value)
        class Checked(AccountingClient):
            def accounting_only(self, events):
                outer.assertFalse(active)
                return super().accounting_only(events)
            def infer(self, events):
                outer.assertFalse(active)
                state = outer.state()
                rows = list(state['results'].values())
                outer.assertGreater(sum(r.get('processing_mode') == 'accounting_only' for r in rows), 1)
                return super().infer(events)
        client = Checked()
        with patch('socket.create_connection', side_effect=AssertionError('network forbidden')), \
                patch('psr_source._snapshot', tracked), patch('psr_run.write_atomic', side_effect=record):
            report = psr_run.analyze(self.db, self.work, client, max_chars=8, max_windows=1)
        accounting = [r for r in self.state()['results'].values()
                      if r.get('processing_mode') == 'accounting_only']
        self.assertGreater(len(accounting), 1)
        self.assertEqual(len(writes), 4)  # initial plan + ONE prepass + RPC before/after
        self.assertEqual(client.calls, 1)
        self.assertEqual(sum(r.get('processing_mode') == 'accounting_only'
                             for r in writes[1]['results'].values()), len(accounting))
        self.assertTrue(all(r['cases'] == [] and r['elapsed_seconds'] == 0 for r in accounting))
        self.assertEqual(report['models'][0]['accounting_policy'], 'no_user_unassigned_v1')
        self.assertTrue(any(w.get('processing_mode') == 'local_model' for w in report['windows']))
        self.assertNotIn('Lista entregue', (self.work/'checkpoint.json').read_text())
        self.assertNotIn('Crie uma', (self.work/'checkpoint.json').read_text())


class PriorityClient(AccountingClient):
    def __init__(self):
        super().__init__()
        self.inferred = []
        self.ordered = []

    def profile(self):
        return {**super().profile(), 'processing_order_policy': 'direct_first_v1'}

    def order_windows(self, plan):
        self.ordered.append(json.loads(json.dumps(plan)))
        return sorted(plan, key=lambda meta: meta['session_ids'] != ['direct'])

    def infer(self, events):
        self.inferred.append(events[0]['session_id'])
        return super().infer(events)


class ProcessingOrderTests(unittest.TestCase):
    db: Path
    work: Path
    temp: tempfile.TemporaryDirectory
    client: Client
    state = RecoveryTests.state
    base_setUp = RecoveryTests.setUp

    def setUp(self):
        self.base_setUp()
        conn = sqlite3.connect(self.db)
        conn.execute('DELETE FROM messages')
        conn.execute('DELETE FROM sessions')
        conn.executemany('INSERT INTO sessions VALUES (?)',
                         [('cli',), ('aux',), ('direct',), ('later',)])
        conn.executemany('INSERT INTO messages VALUES (?,?,?,?,?,?,?)', [
            (1, 'cli', 'user', 'Synthetic CLI request', 1, None, None),
            (2, 'aux', 'assistant', 'Synthetic auxiliary text', 2, None, None),
            (3, 'direct', 'user', 'Synthetic direct request', 3, None, None),
            (4, 'later', 'user', 'Synthetic later request', 4, None, None)])
        conn.commit(); conn.close()

    def test_invalid_permutations_fail_before_prepass_or_rpc_without_mutating_plan(self):
        def mutate_nested(plan):
            plan[0]['event_refs'][0]['content_sha256'] = 'changed'
            return plan
        def mutate_type(plan):
            plan[0]['event_count'] = True  # Python equality alone treats True as 1.
            return plan
        def add_field(plan):
            plan[0]['extra'] = 'not-frozen'
            return plan
        def remove_field(plan):
            del plan[0]['limitations']
            return plan
        def replace_list_type(plan):
            plan[0]['session_ids'] = tuple(plan[0]['session_ids'])
            return plan
        def change_integer_to_float(plan):
            plan[0]['event_count'] = 1.0
            return plan
        mutations = {
            'tuple': replace_list_type,
            'float': change_integer_to_float,
            'drop': lambda p: p[:-1],
            'duplicate': lambda p: p[:-1] + [p[0]],
            'extra': lambda p: p + [p[0]],
            'nested': mutate_nested,
            'type': mutate_type,
            'add_field': add_field,
            'remove_field': remove_field,
            'ids_only': lambda p: [w['window_id'] for w in p],
            'none': lambda p: None,
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                class Invalid(PriorityClient):
                    def order_windows(self, plan):
                        return mutate(plan)
                client = Invalid()
                work = Path(self.temp.name)/name
                canonical = psr_run.plan(self.db, None, 9000, 4)
                with patch('socket.socket', side_effect=AssertionError('network forbidden')):
                    with self.assertRaisesRegex(ValueError, 'invalid_processing_order'):
                        psr_run.analyze(self.db, work, client)
                state = json.loads((work/'checkpoint.json').read_text())
                self.assertEqual(state['plan'], canonical)
                self.assertEqual(state['results'], {})
                self.assertEqual(client.calls, 0)
                self.assertEqual(client.hooks, [])

    def test_order_hook_requires_nonempty_frozen_policy_and_callable(self):
        for index, policy in enumerate((None, '', '   ', False, 1, [])):
            with self.subTest(policy=policy):
                class Invalid(PriorityClient):
                    def profile(self):
                        result: dict = super().profile()
                        if policy is None:
                            result.pop('processing_order_policy')
                        else:
                            result['processing_order_policy'] = policy
                        return result
                client = Invalid()
                with self.assertRaisesRegex(ValueError, 'processing_order_policy_required'):
                    psr_run.analyze(self.db, Path(self.temp.name)/('policy'+str(index)), client)
                self.assertEqual(client.calls, 0)
                self.assertEqual(client.ordered, [])
                self.assertEqual(client.hooks, [])
        client = PriorityClient()
        setattr(client, 'order_windows', 'not-callable')
        with self.assertRaisesRegex(ValueError, 'invalid_processing_order_hook'):
            psr_run.analyze(self.db, self.work, client)
        self.assertEqual(client.calls, 0)

    def test_retained_hook_alias_cannot_change_frozen_metadata_during_prepass(self):
        class Retaining(PriorityClient):
            retained = None
            def order_windows(self, plan):
                self.retained = super().order_windows(plan)
                return self.retained
            def accounting_only(self, events):
                if self.retained:
                    self.retained[0]['event_refs'].clear()
                    self.retained.clear()
                return super().accounting_only(events)
        client = Retaining()
        report = psr_run.analyze(self.db, self.work, client)
        self.assertEqual(client.inferred, ['direct', 'cli', 'later'])
        self.assertTrue(all(w['status'] == 'ok' for w in report['windows']))
        self.assertTrue(all(w['event_refs'] for w in self.state()['plan']))

    def test_priority_retries_count_against_rpc_budget_and_leave_other_windows_pending(self):
        class Transient(PriorityClient):
            def infer(self, events):
                super().infer(events)
                raise ValueError('local_transport_failure')
        client = Transient()
        report = psr_run.analyze(self.db, self.work, client, max_windows=2,
                                 retry_errors=True, retry_attempts=3)
        self.assertEqual(client.inferred, ['direct', 'direct'])
        self.assertEqual(report['windows'][0]['status'], 'pending')
        self.assertEqual(report['windows'][-1]['status'], 'pending')
        self.assertEqual(report['windows'][2]['attempt_count'], 2)
        final_client = PriorityClient()
        final = psr_run.analyze(self.db, self.work, final_client, retry_errors=True)
        self.assertEqual(final_client.inferred, ['direct', 'cli', 'later'])
        self.assertTrue(all(w['status'] == 'ok' for w in final['windows']))

    def test_no_order_hook_preserves_canonical_rpc_order_and_needs_no_policy(self):
        class Unordered(AccountingClient):
            def __init__(self):
                super().__init__()
                self.inferred = []
            def infer(self, events):
                self.inferred.append(events[0]['session_id'])
                return super().infer(events)
        client = Unordered()
        psr_run.analyze(self.db, self.work, client)
        self.assertEqual(client.inferred, ['cli', 'direct', 'later'])
        self.assertNotIn('processing_order_policy', self.state()['profile'])

    def test_policy_change_or_profile_drift_in_hook_fail_closed(self):
        client = PriorityClient()
        psr_run.analyze(self.db, self.work, client, max_windows=0)
        before = (self.work/'checkpoint.json').read_bytes()
        class Changed(PriorityClient):
            def profile(self):
                return {**super().profile(), 'processing_order_policy': 'changed'}
        with self.assertRaisesRegex(ValueError, 'source_or_profile_changed'):
            psr_run.analyze(self.db, self.work, Changed())
        self.assertEqual((self.work/'checkpoint.json').read_bytes(), before)
        class Drifting(PriorityClient):
            changed = False
            def profile(self):
                return {**super().profile(), 'model': 'changed' if self.changed else 'synthetic-test'}
            def order_windows(self, plan):
                self.changed = True
                return super().order_windows(plan)
        client = Drifting()
        with self.assertRaisesRegex(ValueError, 'source_or_profile_changed'):
            psr_run.analyze(self.db, Path(self.temp.name)/'drifting', client)
        self.assertEqual(client.calls, 0)
        self.assertEqual(client.hooks, [])

    def test_priority_keeps_full_plan_prepass_and_resumes_without_replaying_ok(self):
        from contextlib import contextmanager
        import psr_source
        active = []
        original = psr_source._snapshot
        @contextmanager
        def tracked(db):
            with original(db) as conn:
                active.append(conn)
                try:
                    yield conn
                finally:
                    active.remove(conn)
        outer = self
        class Checked(PriorityClient):
            def order_windows(self, plan):
                outer.assertEqual(active, [])
                return super().order_windows(plan)
            def accounting_only(self, events):
                outer.assertEqual(active, [])
                return super().accounting_only(events)
            def infer(self, events):
                outer.assertEqual(active, [])
                return super().infer(events)
        client = Checked()
        with patch('socket.socket', side_effect=AssertionError('network forbidden')), \
                patch('psr_source._snapshot', tracked):
            report = psr_run.analyze(self.db, self.work, client, max_windows=1)
            state = self.state()
            self.assertEqual(client.inferred, ['direct'])
            self.assertEqual(client.hooks, [['1'], ['2'], ['3'], ['4']])
            self.assertEqual([w['session_ids'] for w in state['plan']],
                             [['cli'], ['aux'], ['direct'], ['later']])
            self.assertEqual(client.ordered, [state['plan']])
            self.assertEqual([w['status'] for w in report['windows']],
                             ['pending', 'ok', 'ok', 'pending'])
            accepted = {k: v for k, v in state['results'].items() if v['status'] == 'ok'}
            contract = state['contract']
            final = psr_run.analyze(self.db, self.work, client, max_windows=1,
                                    recover_uncertain=True, retry_errors=True)
            self.assertEqual(client.inferred, ['direct', 'cli'])
            self.assertEqual(final['windows'][-1]['status'], 'pending')
            psr_run.analyze(self.db, self.work, client)
            self.assertEqual(client.inferred, ['direct', 'cli', 'later'])
            self.assertEqual(self.state()['contract'], contract)
            self.assertEqual(self.state()['plan'], state['plan'])
            for wid, row in accepted.items():
                self.assertEqual(self.state()['results'][wid], row)
            before = (self.work/'checkpoint.json').read_bytes()
            psr_run.analyze(self.db, self.work, client)
            self.assertEqual(client.calls, 3)
            self.assertEqual((self.work/'checkpoint.json').read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
