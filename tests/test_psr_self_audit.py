from copy import deepcopy
import json

from psr_model import SCHEMA
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import psr_self_audit as audit


class SelfAuditTests(unittest.TestCase):
    def client(self):
        return audit.AuditClient('http://127.0.0.1:11435','synthetic',num_ctx=8192)

    def events(self):
        return [{'role': role, 'event_id': role, 'text': 'synthetic'}
                for role in ('user', 'assistant', 'tool', 'system')]

    def case(self):
        return dict(case_id='arbitrary', problem='Request', solution='Delivered',
                    result='Confirmed', status='reported_resolved',
                    problem_event_ids=['user'], solution_event_ids=['assistant'],
                    result_event_ids=['tool'])

    def test_schema_complete_variants_citation_policy_and_isolation(self):
        from jsonschema import Draft202012Validator
        before = deepcopy(SCHEMA)
        client = self.client()
        first = client._build_payload(self.events())['format']
        second = client._build_payload([{'role':'user','event_id':'other','text':'x'}])['format']
        variants = first['properties']['cases']['items']['anyOf']
        self.assertEqual(len(variants), 6)
        for variant in variants:
            self.assertEqual(variant['type'], 'object')
            self.assertFalse(variant['additionalProperties'])
            self.assertEqual(set(variant['required']), set(self.case()))
        validator = Draft202012Validator(first)
        def valid(case):
            return validator.is_valid({'cases':[case], 'unassigned_event_ids':[]})
        self.assertTrue(valid(self.case()))
        for refs in (['assistant'], ['system'], [], ['tool','assistant']):
            self.assertFalse(valid({**self.case(), 'result_event_ids':refs}))
        self.assertFalse(valid({**self.case(), 'result': ''}))
        # The portable Ollama grammar uses minLength, not unsupported regex.
        # Whitespace rejection belongs to the unchanged domain validator.
        whitespace = {**self.case(), 'result': '   '}
        self.assertTrue(valid(whitespace))
        with self.assertRaises(ValueError):
            client.validate_reused_payload({'cases':[whitespace], 'unassigned_event_ids':[]}, self.events())
        for status in ('unknown', 'partial'):
            for role in ('assistant','system','user','tool'):
                self.assertTrue(valid({**self.case(), 'status':status, 'result_event_ids':[role]}))
        for text, refs, expected in [('',[],True), ('', ['assistant'],False),
                                     ('text',[],False), ('text',['tool'],True),
                                     ('text',['user'],False), ('   ',[],False)]:
            self.assertEqual(valid({**self.case(),'solution':text,'solution_event_ids':refs}),expected)
        self.assertFalse(valid({**self.case(),'problem_event_ids':['assistant']}))
        self.assertFalse(valid({**self.case(),'problem_event_ids':[]}))
        self.assertFalse(validator.is_valid({'cases':[], 'unassigned_event_ids':['system']}))
        self.assertEqual(first['properties']['unassigned_event_ids']['maxItems'],0)
        self.assertEqual(SCHEMA,before)
        snapshot = deepcopy(second)
        variants[0]['properties']['problem_event_ids']['items']['enum'].append('mutation')
        self.assertEqual(second,snapshot)
        self.assertEqual(SCHEMA,before)

    def test_profile_and_normalization_change_only_case_ids(self):
        client = self.client()
        profile = client.profile()
        self.assertEqual(profile['inference_citation_policy'],'citation-policy-v2')
        self.assertEqual(profile['case_id_policy'],'ordinal-only-v1')
        payload = {'cases':[self.case(),{**self.case(),'case_id':'duplicate'}], 'unassigned_event_ids':[]}
        before = deepcopy(payload)
        with patch.object(audit.OllamaClient,'infer',return_value={'payload':payload}):
            result = client.infer(self.events())['payload']
        self.assertEqual([c['case_id'] for c in result['cases']],['c1','c2'])
        for i, case in enumerate(before['cases']):
            self.assertEqual(result['cases'][i],{**case,'case_id':f'c{i+1}'})
        self.assertEqual(payload,before)

    def test_payload_deepcopies_the_format_returned_by_super(self):
        upstream = deepcopy(SCHEMA)
        upstream['description'] = 'upstream extension'
        before = deepcopy(upstream)
        with patch.object(audit.OllamaClient,'_build_payload',return_value={'format':upstream,'marker':True}):
            result = self.client()._build_payload(self.events())
        self.assertEqual(upstream,before)
        self.assertEqual(result['format']['description'],'upstream extension')
        self.assertTrue(result['marker'])

    def test_reuse_interface_profile_digest_and_role_validation_without_mutation(self):
        client = self.client()
        self.assertEqual(client.confirmed_reuse_sources(), [])
        sources = [{'work':'synthetic','contract':'x','checkpoint_sha256':'y'}]
        cfg = dict(base_url=client.base_url,model=client.model,num_ctx=8192,
                   num_predict=1400,num_gpu=0,num_thread=1,reuse_sources=sources)
        configured = audit.client_for(cfg)
        self.assertEqual(configured.confirmed_reuse_sources(),sources)
        self.assertEqual(configured.profile()['confirmed_reuse_sources_sha256'],audit.digest(sources))
        self.assertNotEqual(client.profile(),configured.profile())
        payload = {'cases':[self.case()], 'unassigned_event_ids':['system']}
        before = deepcopy(payload)
        client.validate_reused_payload(payload,self.events())
        self.assertEqual(payload,before)
        for changes in ({'problem_event_ids':['assistant']},
                        {'solution_event_ids':['user']},
                        {'result_event_ids':['assistant']},
                        {'result_event_ids':[]}, {'result':'  '}):
            invalid = {'cases':[{**self.case(),**changes}], 'unassigned_event_ids':[]}
            snapshot = deepcopy(invalid)
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                client.validate_reused_payload(invalid,self.events())
            self.assertEqual(invalid,snapshot)
        client.validate_reused_payload({'cases':[{**self.case(),'status':'partial',
                                       'result_event_ids':['assistant']}],
                                       'unassigned_event_ids':[]},self.events())

    def test_initialize_collects_private_prior_chain_without_reading_corpus(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = self.initialized(root)
            second_summary = audit.initialize()
            second = json.loads(audit.CONFIG.read_text())
            cp = Path(first['work'])/'checkpoint.json'
            import hashlib
            expected = {'work':first['work'],'contract':first['checkpoint_contract'],
                        'checkpoint_sha256':hashlib.sha256(cp.read_bytes()).hexdigest()}
            self.assertEqual(second['reuse_sources'],[expected])
            with patch.object(audit,'frozen_windows',side_effect=AssertionError('no corpus')):
                self.assertEqual(audit.collect_reuse_sources(second)[1],expected)
            manifest = Path(first['work'])/'source-manifest.json'
            previous = json.loads(manifest.read_text())
            previous['prior_work_preserved'] = second['work']
            audit.write_atomic(manifest,previous)
            with self.assertRaisesRegex(ValueError,'cycle'):
                audit.collect_reuse_sources(second)

    def test_reuse_chain_refuses_symlinks_external_and_nonprivate_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = self.initialized(root)
            work = Path(first['work'])
            link = root/'link'; link.symlink_to(work,target_is_directory=True)
            for path in (link, root/'nested'/'outside'):
                with self.subTest(path=str(path)),self.assertRaises(ValueError):
                    audit.collect_reuse_sources({'work':str(path)})
            work.chmod(0o755)
            with self.assertRaises(ValueError):
                audit.collect_reuse_sources(first)
            work.chmod(0o700)
            checkpoint = work/'checkpoint.json'
            checkpoint.rename(work/'original.json')
            checkpoint.symlink_to(work/'original.json')
            with self.assertRaises(ValueError):
                audit.collect_reuse_sources(first)

    def test_summary_and_html_separate_reuse_from_new_inference(self):
        report = self.report()
        report['windows'].append({'status':'ok','processing_mode':'validated_reuse'})
        summary = audit.summarize(report,self.config())
        self.assertEqual(summary['reused_windows'],1)
        self.assertEqual(summary['model_windows'],1)
        self.assertEqual(summary['unmarked_processing_windows'],0)
        self.assertIn('Janelas reutilizadas com validação',audit.executive_html(report,self.config(),summary))

    def test_no_user_evidence_is_accounted_without_network_not_claimed_as_model_work(self):
        events=[{'role':'assistant','event_id':'1','text':'feito'}, {'role':'tool','event_id':'2','text':'falhou'}]
        before = deepcopy(events)
        client = self.client()
        with patch('psr_model.http.client.HTTPConnection',side_effect=AssertionError('no_network')), patch.object(client, '_build_payload', side_effect=AssertionError('accounting bypasses payload')), patch.object(client, 'accounting_only', wraps=client.accounting_only) as hook:
            value=client.infer(events)
        hook.assert_called_once_with(events)
        self.assertEqual(events, before)
        self.assertEqual(value['processing_mode'], 'accounting_only')
        self.assertEqual(value['payload'],{'cases':[],'unassigned_event_ids':['1','2']})
        self.assertEqual(value['elapsed_seconds'],0)
        self.assertIn('accounting_policy', self.client().profile())

    def test_user_window_is_not_silently_accounted_without_model(self):
        with patch.object(audit.OllamaClient,'infer',return_value={'marker':True}) as real:
            result=self.client().infer([{'role':'user','event_id':'u','text':'pedido'}])
        self.assertTrue(result['marker']);real.assert_called_once()

    def report(self):
        return {'scope':{'event_count':3,'session_count':2,'watermark':3},
                'windows':[{'status':'ok','processing_mode':'accounting_only','elapsed_seconds':0,'prompt_tokens':0,'unassigned_event_ids':['1']},
                           {'status':'ok','processing_mode':'local_model','elapsed_seconds':1,'prompt_tokens':10}, {'status':'pending'}],
                'cases':[{'session_ids':['direct'],'status':'partial','problem':'<script>bad</script>',
                          'solution':'x','result':'y','case_id':'c','problem_event_ids':['2'],
                          'solution_event_ids':[],'result_event_ids':[]},
                         {'session_ids':['aux'],'status':'unknown','problem':'internal','solution':'',
                          'result':'','case_id':'d','problem_event_ids':['3'],'solution_event_ids':[],
                          'result_event_ids':[]}]}

    def config(self):
        return {'source_metadata':{'session_origins':{'direct':'telegram','aux':'subagent'},
                                   'sources':[{'source':'telegram','sessions':1,'user_role_events':1}],
                                   'range_utc':['2026-01-01','2026-02-01'],'imported_prefix_sessions':1}}

    def test_summary_does_not_count_auxiliary_as_direct_user_requests(self):
        result=audit.summarize(self.report(),self.config())
        self.assertEqual(result['direct_conversation_cases'],1)
        self.assertEqual(result['auxiliary_cases'],1)
        self.assertEqual(result['accounting_only_windows'],1)
        self.assertEqual(result['model_windows'],1)
        self.assertFalse(result['semantically_complete'])
        self.assertFalse(result['all_planned_attempted'])

    def test_html_escapes_derived_text_and_keeps_partial_accounting_warning(self):
        report=self.report();config=self.config();summary=audit.summarize(report,config)
        html=audit.executive_html(report,config,summary)
        self.assertNotIn('<script>',html)
        self.assertIn('&lt;script&gt;',html)
        self.assertIn('Contabilizado não significa interpretado',html)
        self.assertIn('não é pedido direto seu',html)
        self.assertNotIn('<iframe',html)

    def test_conservative_origin_is_shared_by_counts_and_cards(self):
        report=self.report(); config=self.config()
        template=report['cases'][0]
        origins=['telegram','subagent','cli','unknown','imported',None]
        report['cases']=[{**template,'session_ids':[str(i)]} for i in range(len(origins))]
        config['source_metadata']['session_origins']=dict(zip(map(str,range(len(origins))),origins))
        summary=audit.summarize(report,config)
        self.assertEqual(summary['direct_conversation_cases'],1)
        self.assertEqual(summary['auxiliary_cases'],1)
        self.assertEqual(summary['indeterminate_authorship_cases'],4)
        html=audit.executive_html(report,config,summary)
        self.assertEqual(html.count('Conversa registrada · origem telegram'),1)
        self.assertEqual(html.count('Autoria indeterminada'),4)

    def test_accounting_hook_is_explicit_not_zero_metrics(self):
        events=[{'role':'tool','event_id':'1','text':'x'}]
        self.assertEqual(self.client().accounting_only(events)['processing_mode'],'accounting_only')
        self.assertIsNone(self.client().accounting_only([{'role':'user','event_id':'2'}]))
        report=self.report()
        report['windows'][0].pop('processing_mode')
        self.assertEqual(audit.summarize(report,self.config())['accounting_only_windows'],0)
        self.assertEqual(audit.summarize(report,self.config())['model_windows'],1)
        self.assertEqual(audit.summarize(report,self.config())['unmarked_processing_windows'],1)

    def test_run_resource_pause_has_distinct_retryable_exit_without_inference(self):
        with tempfile.TemporaryDirectory() as directory:
            config = self.initialized(Path(directory))
            with patch('sys.argv', ['audit', 'run']), patch.object(audit, 'resources_ok', return_value=False), patch.object(audit, 'analyze', side_effect=AssertionError('no inference')):
                self.assertEqual(audit.main(), 75)
            progress = json.loads((Path(config['work']) / 'progress.json').read_text())
            self.assertEqual(progress['state'], 'paused_resources')

    def test_low_disk_pauses_before_gpu_or_model_work(self):
        from types import SimpleNamespace
        with patch('shutil.disk_usage', return_value=SimpleNamespace(free=1024)), patch.object(audit.subprocess, 'run', side_effect=AssertionError('no GPU probe')):
            self.assertFalse(audit.resources_ok())

    def campaign(self, root):
        import sqlite3
        db=root/'fixture.db'
        with sqlite3.connect(db) as conn:
            conn.executescript('CREATE TABLE sessions(id TEXT PRIMARY KEY,source TEXT); CREATE TABLE messages(id INTEGER PRIMARY KEY,session_id TEXT,role TEXT,content TEXT,timestamp REAL);')
            conn.executemany('INSERT INTO sessions VALUES (?,?)',[('one','telegram'),('two','subagent'),('three','cli')])
            conn.executemany('INSERT INTO messages VALUES (?,?,?,?,?)',[(1,'one','user','synthetic request',None),(2,'two','assistant','synthetic evidence',None),(3,'three','user','another synthetic request',None)])
        return db

    def test_empty_incompatible_legacy_manifest_is_not_a_reuse_source(self):
        with tempfile.TemporaryDirectory() as directory:
            config = self.initialized(Path(directory))
            path = Path(config['work']) / 'source-manifest.json'
            manifest = json.loads(path.read_text())
            manifest.pop('checkpoint_contract')
            path.write_text(json.dumps(manifest))
            self.assertEqual(audit.collect_reuse_sources(config), [])

    def test_nonempty_incompatible_legacy_manifest_still_blocks(self):
        with tempfile.TemporaryDirectory() as directory:
            config = self.initialized(Path(directory))
            work = Path(config['work'])
            manifest = json.loads((work / 'source-manifest.json').read_text())
            manifest.pop('checkpoint_contract')
            (work / 'source-manifest.json').write_text(json.dumps(manifest))
            state = json.loads((work / 'checkpoint.json').read_text())
            next(iter(state['results'].values()))['processing_mode'] = 'local_model'
            (work / 'checkpoint.json').write_text(json.dumps(state))
            with self.assertRaisesRegex(ValueError, 'reuse_manifest_contract_mismatch'):
                audit.collect_reuse_sources(config)

    def initialized(self, root):
        db=self.campaign(root)
        from contextlib import ExitStack
        stack=ExitStack()
        stack.enter_context(patch.object(audit,'DB',db))
        stack.enter_context(patch.object(audit,'BASE',root))
        stack.enter_context(patch.object(audit,'CONFIG',root/'active.json'))
        self.addCleanup(stack.close)
        audit.initialize()
        return json.loads((root/'active.json').read_text())

    def test_progress_alone_cannot_authorize_completion_or_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); config=self.initialized(root); work=Path(config['work'])
            (work/'progress.json').write_text('{"all_planned_attempted":true}')
            (work/'checkpoint.json').unlink()
            with patch('sys.argv',['audit','step']),patch.object(audit,'resources_ok',side_effect=AssertionError('no probe')),patch.object(audit,'analyze',side_effect=AssertionError('no replay')):
                self.assertEqual(audit.main(),2)
            self.assertEqual(json.loads((work/'progress.json').read_text())['state'],'blocked')

    def test_final_error_and_systemic_pending_are_nonzero_and_durable(self):
        for command in ('step','run'):
            for reason in ('local_http_503','local_transport_failure','local_inference_deadline','inference_or_case_contract_failed'):
                with self.subTest(command=command,reason=reason),tempfile.TemporaryDirectory() as directory:
                    config=self.initialized(Path(directory)); work=Path(config['work'])
                    with patch('sys.argv',['audit',command]),patch.object(audit,'resources_ok',return_value=True),patch.object(audit.AuditClient,'infer',side_effect=ValueError(reason)) as infer:
                        self.assertEqual(audit.main(),2)
                    progress=json.loads((work/'progress.json').read_text())
                    self.assertEqual(progress['state'],'blocked')
                    self.assertLessEqual(infer.call_count,3)
                    self.assertEqual(progress['accepted_windows'],1)  # deterministic prepass, no RPC
                    self.assertEqual(progress['pending_windows'],1)
                    self.assertEqual(progress['accounting_only_windows'],1)
        report=self.report(); report['windows']=[{'status':'error','reason':'local_http_503'}]
        summary=audit.summarize(report,self.config())
        self.assertTrue(summary['all_planned_attempted'])
        self.assertTrue(summary['completed_with_errors'])
        self.assertFalse(summary['all_planned_accepted'])
        self.assertEqual(summary['attempted_windows'],1)

    def test_resources_fail_closed_and_publish_safe_pause(self):
        for failure in (FileNotFoundError('secret'),audit.subprocess.TimeoutExpired('secret',5),ValueError('secret')):
            with self.subTest(failure=type(failure).__name__),tempfile.TemporaryDirectory() as directory:
                config=self.initialized(Path(directory)); work=Path(config['work'])
                with patch('sys.argv',['audit','step']),patch.object(audit,'resources_ok',side_effect=failure),patch.object(audit,'run_batch',side_effect=AssertionError('no inference')):
                    self.assertEqual(audit.main(),2)
                progress=json.loads((work/'progress.json').read_text())
                self.assertEqual(progress['state'],'paused_resources')
                html=(work/'dashboard-executivo.html').read_text()
                self.assertIn('paused_resources',html)
                self.assertIn(progress['reason'],html)
                self.assertIn(progress['updated_utc'],html)
                self.assertNotIn('secret',html)
                with patch('sys.argv',['audit','status']),patch.object(audit,'resources_ok',side_effect=AssertionError('no probe')):
                    self.assertEqual(audit.main(),2)
                self.assertEqual(json.loads((work/'progress.json').read_text())['state'],'paused_resources')

    def test_synthetic_completed_checkpoint_never_replays(self):
        with tempfile.TemporaryDirectory() as directory:
            config=self.initialized(Path(directory)); work=Path(config['work'])
            payload={'payload':{'cases':[],'unassigned_event_ids':['1']},'elapsed_seconds':0,'processing_mode':'model'}
            with patch.object(audit.OllamaClient,'infer',side_effect=lambda events: {**payload,'payload':{'cases':[],'unassigned_event_ids':[e['event_id'] for e in events]}}):
                summary=audit.run_batch(config)
            self.assertTrue(summary['all_planned_accepted'])
            (work/'progress.json').write_text('{}')
            with patch('sys.argv',['audit','run']),patch.object(audit,'resources_ok',side_effect=AssertionError('no probe')),patch.object(audit.AuditClient,'infer',side_effect=AssertionError('no replay')):
                self.assertEqual(audit.main(),0)
            self.assertEqual(json.loads((work/'progress.json').read_text())['accounting_only_windows'],1)

    def test_snapshot_rejects_symlink_and_none_dates_render(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); config=self.initialized(root)
            self.assertEqual(config['source_metadata']['range_utc'],[None,None])
            self.assertIn('data indisponível',(Path(config['work'])/'dashboard-executivo.html').read_text())
            link=root/'link.db';link.symlink_to(audit.DB)
            with patch.object(audit,'DB',link),self.assertRaises(ValueError):audit.source_metadata(2)

    def test_coordinator_lock_covers_batch_and_projection(self):
        with tempfile.TemporaryDirectory() as directory:
            config=self.initialized(Path(directory))
            with audit.coordinator_lock():
                with self.assertRaises(ValueError):audit.run_batch(config)
                with self.assertRaises(ValueError):audit.initialize()

    def test_last_batch_error_is_completed_with_errors_not_success(self):
        with tempfile.TemporaryDirectory() as directory:
            config=self.initialized(Path(directory)); work=Path(config['work'])
            def infer(events):
                if events[0]['event_id']=='3':raise ValueError('local_http_503')
                return {'payload':{'cases':[],'unassigned_event_ids':[e['event_id'] for e in events]},'elapsed_seconds':0}
            with patch('sys.argv',['audit','step']),patch.object(audit,'resources_ok',return_value=True),patch.object(audit.OllamaClient,'infer',side_effect=infer):
                self.assertEqual(audit.main(),2)
            summary=json.loads((work/'progress.json').read_text())
            self.assertTrue(summary['completed_with_errors'])
            self.assertEqual(summary['state'],'completed_with_errors')
            with patch('sys.argv',['audit','run']),patch.object(audit,'resources_ok',side_effect=AssertionError('no probe')),patch.object(audit.OllamaClient,'infer',side_effect=AssertionError('no replay')):
                self.assertEqual(audit.main(),2)

    def test_uncertain_recovery_preserves_history_and_attempt_limit(self):
        for exhausted in (False,True):
            with self.subTest(exhausted=exhausted),tempfile.TemporaryDirectory() as directory:
                config=self.initialized(Path(directory)); work=Path(config['work'])
                cp=json.loads((work/'checkpoint.json').read_text()); wid=cp['plan'][0]['window_id']
                row={'status':'started','attempt_count':3 if exhausted else 1}
                if exhausted:row['attempt_history']=[{'status':'started'},{'status':'started'}]
                cp['results'][wid]=row;(work/'checkpoint.json').write_text(json.dumps(cp))
                with patch('sys.argv',['audit','run']),patch.object(audit,'resources_ok',return_value=True),patch.object(audit.OllamaClient,'infer',side_effect=lambda events:{'payload':{'cases':[],'unassigned_event_ids':[e['event_id'] for e in events]},'elapsed_seconds':0}) as infer:
                    self.assertEqual(audit.main(),2 if exhausted else 0)
                if exhausted:self.assertEqual(infer.call_count,0)
                else:
                    recovered=json.loads((work/'checkpoint.json').read_text())['results'][wid]
                    self.assertEqual(recovered['attempt_count'],2)
                    self.assertEqual(recovered['recovery_policy'],'local_tool_free_at_least_once')
                    self.assertEqual(recovered['attempt_history'][0]['status'],'started')

    def test_changed_code_marker_and_checkpoint_contract_block_before_probe(self):
        for mutation in ('code','marker','plan','checkpoint'):
            with self.subTest(mutation=mutation),tempfile.TemporaryDirectory() as directory:
                config=self.initialized(Path(directory)); work=Path(config['work'])
                if mutation=='code':
                    config['frozen_code_sha256']={};audit.write_atomic(audit.CONFIG,config)
                elif mutation=='marker':Path(str(work)+'.campaign.json').write_text('{}')
                elif mutation=='plan':
                    cp=json.loads((work/'checkpoint.json').read_text());cp['plan'][0]['event_count']=999
                    (work/'checkpoint.json').write_text(json.dumps(cp))
                else:(work/'checkpoint.json').write_text('{}')
                with patch('sys.argv',['audit','step']),patch.object(audit,'resources_ok',side_effect=AssertionError('no probe')),patch.object(audit.OllamaClient,'infer',side_effect=AssertionError('no RPC')):
                    self.assertEqual(audit.main(),2)
                summary=json.loads((work/'progress.json').read_text())
                self.assertEqual(summary['state'],'blocked')

    @patch('shutil.disk_usage')
    def test_resource_parser_thresholds_and_malformed_are_synthetic(self, disk_usage):
        from types import SimpleNamespace
        disk_usage.return_value=SimpleNamespace(free=1024*1024*1024)
        mem='MemAvailable: 3145728 kB\n'
        for output,expected in [('3200\n',True),('3199\n',False)]:
            with patch.object(audit.Path,'read_text',return_value=mem),patch.object(audit.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout=output)):
                self.assertEqual(audit.resources_ok(),expected)
        with patch.object(audit.Path,'read_text',return_value='MemAvailable: 3145727 kB\n'),patch.object(audit.subprocess,'run',side_effect=AssertionError('no GPU probe')):
            self.assertFalse(audit.resources_ok())
        for output in ('','bad\n'):
            with patch.object(audit.Path,'read_text',return_value=mem),patch.object(audit.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout=output)),self.assertRaises((ValueError,IndexError)):
                audit.resources_ok()
        disk_usage.assert_called_with(audit.BASE)
        for free,expected in ((512*1024*1024,True),(512*1024*1024-1,False)):
            disk_usage.return_value=SimpleNamespace(free=free)
            with patch.object(audit.Path,'read_text',return_value=mem),patch.object(audit.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout='3200\n')):
                self.assertEqual(audit.resources_ok(),expected)

    def test_private_publication_and_source_hash_preserved(self):
        import hashlib
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);config=self.initialized(root); work=Path(config['work'])
            before=hashlib.sha256(audit.DB.read_bytes()).hexdigest()
            audit.source_metadata(config['source_watermark'])
            self.assertEqual(before,hashlib.sha256(audit.DB.read_bytes()).hexdigest())
            for path in work.iterdir():
                self.assertEqual(path.stat().st_mode & 0o077,0)
                self.assertNotIn('synthetic request',path.read_text())

    def test_admission_reduces_chars_without_rpc_and_keeps_fixed_profile(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);self.initialized(root)
            with sqlite3.connect(audit.DB) as conn:
                conn.execute('UPDATE messages SET content=? WHERE id=1',('x'*15000,))
            # New synthetic source identity: this test exercises admission, not reuse.
            audit.CONFIG.unlink()
            def admit(events):
                if sum(len(e['text']) for e in events)>10000:raise ValueError('local_context_budget_exceeded')
            with patch.object(audit.AuditClient,'validate_context',side_effect=admit),patch.object(audit.OllamaClient,'infer',side_effect=AssertionError('no RPC')):
                audit.initialize()
            cfg=json.loads(audit.CONFIG.read_text())
            self.assertEqual(cfg['max_chars'],10000)
            self.assertEqual((cfg['base_url'],cfg['num_ctx'],cfg['num_gpu'],cfg['num_thread']),('http://127.0.0.1:11435',32768,8,4))

    def test_persistence_failure_is_nonzero_and_never_leaks_exception(self):
        import io
        from contextlib import redirect_stdout
        with tempfile.TemporaryDirectory() as directory:
            self.initialized(Path(directory));stream=io.StringIO()
            with patch('sys.argv',['audit','step']),patch.object(audit,'resources_ok',return_value=False),patch.object(audit,'write_atomic',side_effect=OSError('private raw text')),redirect_stdout(stream):
                self.assertEqual(audit.main(),2)
            self.assertNotIn('private raw text',stream.getvalue())
            self.assertIn('blocked',stream.getvalue())
            self.assertIn('persistence_failed',stream.getvalue())

    def test_initialize_unique_ids_hash_change_and_recovery_disclosure(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); first=self.initialized(root)
            audit.initialize();second=json.loads((root/'active.json').read_text())
            self.assertNotEqual(first['work'],second['work'])
            self.assertEqual(first['recovery_policy'],'local_tool_free_at_least_once')
            self.assertIn('at-least-once',(Path(first['work'])/'dashboard-executivo.html').read_text())
            with patch.object(audit,'code_hashes',side_effect=[first['frozen_code_sha256'],{'changed':'x'}]),self.assertRaises(ValueError):audit.initialize()
            self.assertEqual(json.loads((root/'active.json').read_text())['work'],second['work'])


if __name__=='__main__':unittest.main()
