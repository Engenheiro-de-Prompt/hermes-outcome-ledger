import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from psr_run import analyze, report_only


def fixture(db):
    c = sqlite3.connect(db)
    c.executescript('CREATE TABLE sessions(id TEXT PRIMARY KEY); CREATE TABLE messages(id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, timestamp REAL, tool_name TEXT, tool_calls TEXT);')
    c.execute('INSERT INTO sessions VALUES (?)', ('s1',))
    c.executemany('INSERT INTO messages VALUES (?,?,?,?,?,?,?)', [
        (1,'s1','user','Crie uma lista simples.',1,None,None),
        (2,'s1','assistant','Lista entregue.',2,None,None),
        (3,'s1','user','Conferi, ficou como pedi.',3,None,None)])
    c.commit(); c.close()


class Client:
    calls = 0
    def profile(self): return {'model': 'synthetic-test', 'base_url': 'http://127.0.0.1:1'}
    def infer(self, events):
        self.calls += 1
        return {'elapsed_seconds': 0.2, 'payload': {'cases': [{
            'case_id':'c1','problem':'Criar lista','solution':'Lista entregue',
            'result':'Usuário conferiu e confirmou','status':'reported_resolved',
            'problem_event_ids':['1'],'solution_event_ids':['2'],'result_event_ids':['3']}],
            'unassigned_event_ids':[]}}


class RunTests(unittest.TestCase):
    def test_report_identifies_provided_source_without_rewriting_legacy_checkpoint(self):
        with tempfile.TemporaryDirectory() as td:
            db=Path(td)/'state.db';fixture(db);work=Path(td)/'work'
            analyze(db,work,Client(),session_ids=['s1'])
            cp=work/'checkpoint.json';state=json.loads(cp.read_text())
            state['scope']['source_scope']='Seleção explícita no banco principal'
            cp.write_text(json.dumps(state))
            before=cp.read_bytes()
            report=report_only(work)
            self.assertIn('banco fornecido',report['scope']['source_scope'])
            self.assertNotIn('banco principal',report['scope']['source_scope'])
            self.assertEqual(cp.read_bytes(),before)

    def test_equivalent_checkout_destination_is_refused_before_writes(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); checkout=root/'checkout';checkout.mkdir()
            db=root/'state.db';fixture(db);client=Client()
            work=root/'outside'/'..'/'checkout'/'private'
            (root/'outside').mkdir()
            with patch('psr_run.__file__',str(checkout/'psr_run.py')):
                with self.assertRaisesRegex(ValueError,'private_outputs_outside_checkout_required'):
                    analyze(db,work,client,session_ids=['s1'])
            self.assertFalse((checkout/'private').exists())
            self.assertEqual(client.calls,0)

    def test_lost_entire_work_is_not_a_new_campaign(self):
        import shutil
        with tempfile.TemporaryDirectory() as td:
            db=Path(td)/'state.db';fixture(db);work=Path(td)/'work';client=Client()
            analyze(db,work,client,session_ids=['s1'])
            shutil.rmtree(work)  # synthetic fixture only
            with self.assertRaises(ValueError): analyze(db,work,client,session_ids=['s1'])
            self.assertEqual(client.calls,1)
            self.assertFalse(work.exists())

    def test_source_identity_cannot_be_used_as_lock(self):
        import os
        for kind in ('direct','equivalent','hardlink','symlink','wal','shm','journal'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as td:
                root=Path(td);work=root/'work';lock=Path(str(work)+'.lock')
                db=lock if kind in ('direct','equivalent') else root/'state.db'
                fixture(db);os.chmod(db,0o640)
                if kind=='equivalent':
                    (root/'alias').mkdir();db=root/'alias'/'..'/db.name
                if kind in ('hardlink','symlink'):
                    (os.link if kind=='hardlink' else os.symlink)(db,lock)
                if kind in ('wal','shm','journal'):
                    sidecar=Path(str(db)+'-'+kind);sidecar.write_bytes(b'synthetic-sidecar')
                    os.chmod(sidecar,0o640);os.link(sidecar,lock)
                protected=[db]+[p for p in (Path(str(db)+s) for s in ('-wal','-shm','-journal')) if p.exists()]
                before=[(p.read_bytes(),p.stat().st_mode,p.stat().st_mtime_ns,p.stat().st_ctime_ns) for p in protected]
                client=Client()
                with self.assertRaises(ValueError): analyze(db,work,client,session_ids=['s1'])
                self.assertEqual(before,[(p.read_bytes(),p.stat().st_mode,p.stat().st_mtime_ns,p.stat().st_ctime_ns) for p in protected])
                self.assertFalse(work.exists());self.assertEqual(client.calls,0)

    def test_atomic_writer_does_not_follow_predictable_tmp_alias(self):
        from psr_run import write_atomic
        import os
        for kind in ('symlink','hardlink'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as td:
                root=Path(td);source=root/'state.db';fixture(source);os.chmod(source,0o640)
                target=root/'report.json';tmp=root/'report.json.tmp'
                (os.symlink if kind=='symlink' else os.link)(source,tmp)
                before=(source.read_bytes(),source.stat().st_mode,source.stat().st_mtime_ns)
                write_atomic(target,{'synthetic':True})
                self.assertEqual(before,(source.read_bytes(),source.stat().st_mode,source.stat().st_mtime_ns))
                self.assertEqual(json.loads(target.read_text()),{'synthetic':True})

    def test_report_obeys_campaign_lock_without_touching_artifacts(self):
        import fcntl
        with tempfile.TemporaryDirectory() as td:
            db=Path(td)/'state.db';fixture(db);work=Path(td)/'work';client=Client()
            analyze(db,work,client,session_ids=['s1'])
            before={p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in work.iterdir()}
            with open(str(work)+'.lock','a+') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                with self.assertRaisesRegex(ValueError,'campaign_busy'): report_only(work)
            self.assertEqual(before,{p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in work.iterdir()})

    def test_invalid_external_marker_blocks_analysis_and_reporting(self):
        for content in ('','{','null','{}','[]'):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as td:
                db=Path(td)/'state.db';fixture(db);work=Path(td)/'work';client=Client()
                analyze(db,work,client,session_ids=['s1'])
                marker=Path(str(work)+'.campaign.json');marker.write_text(content)
                before={p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in work.iterdir()}
                with self.assertRaises(ValueError): analyze(db,work,client,session_ids=['s1'])
                with self.assertRaises(ValueError): report_only(work)
                self.assertEqual(client.calls,1)
                self.assertEqual(before,{p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in work.iterdir()})

    def test_legacy_adoption_validates_checkpoint_before_creating_marker(self):
        for corruption in ('plan','results','profile','scope','schema_version'):
            with self.subTest(corruption=corruption), tempfile.TemporaryDirectory() as td:
                db=Path(td)/'state.db';fixture(db);work=Path(td)/'work';client=Client()
                analyze(db,work,client,session_ids=['s1'])
                marker=Path(str(work)+'.campaign.json');marker.unlink()
                cp=work/'checkpoint.json';state=json.loads(cp.read_text())
                state[corruption]=[] if corruption=='plan' else None
                cp.write_text(json.dumps(state));before=cp.read_bytes()
                with self.assertRaises(ValueError): analyze(db,work,client,session_ids=['s1'])
                self.assertFalse(marker.exists());self.assertEqual(cp.read_bytes(),before)
                self.assertEqual(client.calls,1)

    def test_valid_legacy_adoption_preserves_results_and_profile_contract(self):
        with tempfile.TemporaryDirectory() as td:
            db=Path(td)/'state.db';fixture(db);work=Path(td)/'work';client=Client()
            analyze(db,work,client,session_ids=['s1'])
            marker=Path(str(work)+'.campaign.json');marker.unlink()
            before={p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in work.iterdir()}
            state=json.loads((work/'checkpoint.json').read_text())
            analyze(db,work,client,session_ids=['s1'])
            self.assertEqual(client.calls,1)
            self.assertEqual(before,{p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in work.iterdir()})
            self.assertEqual(json.loads(marker.read_text()),{'schema_version':1,'work':str(work),
                             'contract':state['contract'],'origin':'legacy_validated'})
            saved=marker.read_bytes();analyze(db,work,client,session_ids=['s1'])
            self.assertEqual(marker.read_bytes(),saved);self.assertEqual(client.calls,1)

    def test_start_intent_survives_failure_before_work_creation(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            db=Path(td)/'state.db';fixture(db);work=Path(td)/'work';client=Client()
            original=Path.mkdir
            def interrupt(path,*args,**kwargs):
                if path==work: raise RuntimeError('synthetic interruption')
                return original(path,*args,**kwargs)
            with patch.object(Path,'mkdir',interrupt):
                with self.assertRaises(RuntimeError): analyze(db,work,client,session_ids=['s1'])
            self.assertFalse(work.exists())
            marker=Path(str(work)+'.campaign.json');before=marker.read_bytes()
            self.assertIsNone(json.loads(before)['contract'])
            with self.assertRaises(ValueError): analyze(db,work,client,session_ids=['s1'])
            self.assertEqual(marker.read_bytes(),before)
            self.assertFalse(work.exists());self.assertEqual(client.calls,0)

    def test_missing_checkpoint_is_refused_without_recreation(self):
        with tempfile.TemporaryDirectory() as td:
            db=Path(td)/'state.db';fixture(db);work=Path(td)/'work';client=Client()
            analyze(db,work,client,session_ids=['s1'])
            (work/'checkpoint.json').unlink()
            before={p.name:p.read_bytes() for p in work.iterdir()}
            with self.assertRaises(ValueError): analyze(db,work,client,session_ids=['s1'])
            with self.assertRaises(ValueError): report_only(work)
            self.assertEqual(before,{p.name:p.read_bytes() for p in work.iterdir()})
            self.assertEqual(client.calls,1)

    def test_hardlinked_artifacts_are_refused_before_any_rewrite(self):
        import os
        for name in ('checkpoint.json','report.json','dashboard.html','lock','marker'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as td:
                root=Path(td);db=root/'state.db';fixture(db);work=root/'work';client=Client()
                analyze(db,work,client,session_ids=['s1'])
                target=(Path(str(work)+'.lock') if name=='lock' else
                        Path(str(work)+'.campaign.json') if name=='marker' else work/name)
                alias=root/'alias';os.link(target,alias)
                before=(target.read_bytes(),target.stat().st_mode,target.stat().st_mtime_ns)
                with self.assertRaises(ValueError): analyze(db,work,client,session_ids=['s1'])
                with self.assertRaises(ValueError): report_only(work)
                self.assertEqual(before,(alias.read_bytes(),alias.stat().st_mode,alias.stat().st_mtime_ns))
                self.assertEqual(client.calls,1)

    def test_cli_refuses_lost_work_without_replay_or_recreation(self):
        import io
        import shutil
        from contextlib import redirect_stdout, redirect_stderr
        from unittest.mock import patch
        from psr_run import main
        with tempfile.TemporaryDirectory() as td:
            db=Path(td)/'state.db';fixture(db);work=Path(td)/'work';client=Client()
            args=['analyze','--db',str(db),'--work',str(work),'--session','s1',
                  '--base-url','http://127.0.0.1:1','--model','synthetic-test']
            with patch('psr_run.OllamaClient',return_value=client), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(main(args),0)
                shutil.rmtree(work)  # synthetic fixture only
                self.assertEqual(main(args),2)
            self.assertEqual(client.calls,1);self.assertFalse(work.exists())

    def test_uncertain_started_window_blocks_further_inference(self):
        with tempfile.TemporaryDirectory() as td:
            db=Path(td)/'state.db';fixture(db);work=Path(td)/'work';client=Client()
            analyze(db,work,client,session_ids=['s1'],max_windows=0,max_chars=40)
            cp=work/'checkpoint.json';state=json.loads(cp.read_text())
            self.assertGreater(len(state['plan']),1)
            state['results'][state['plan'][0]['window_id']]={'status':'started'}
            cp.write_text(json.dumps(state))
            with self.assertRaises(ValueError):
                analyze(db,work,client,session_ids=['s1'],max_chars=40)
            self.assertEqual(client.calls,0)

    def test_existing_destination_without_checkpoint_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            db=Path(td)/'state.db';fixture(db);work=Path(td)/'work';work.mkdir()
            sentinel=work/'keep.txt';sentinel.write_text('preserve')
            with self.assertRaises(ValueError): analyze(db,work,Client(),session_ids=['s1'])
            self.assertEqual(sentinel.read_text(),'preserve')
            self.assertFalse((work/'checkpoint.json').exists())

    def test_symlink_destination_does_not_touch_target(self):
        with tempfile.TemporaryDirectory() as td:
            db=Path(td)/'state.db';fixture(db);target=Path(td)/'target'
            analyze(db,target,Client(),session_ids=['s1'])
            work=Path(td)/'work';work.symlink_to(target,target_is_directory=True)
            before=(target/'checkpoint.json').read_bytes()
            report_before=(target/'report.json').read_bytes()
            with self.assertRaises(ValueError): analyze(db,work,Client(),session_ids=['s1'])
            self.assertEqual((target/'checkpoint.json').read_bytes(),before)
            self.assertEqual((target/'report.json').read_bytes(),report_before)

    def test_concurrent_process_lock_refuses_inference(self):
        import fcntl
        with tempfile.TemporaryDirectory() as td:
            db=Path(td)/'state.db';fixture(db);work=Path(td)/'work';client=Client()
            with open(str(work)+'.lock','w') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                with self.assertRaises(ValueError): analyze(db,work,client,session_ids=['s1'])
            self.assertEqual(client.calls,0)

    def test_invalid_execution_limits_fail_before_creating_outputs_or_network(self):
        for limit in (-1,True,1.5):
            with self.subTest(limit=limit), tempfile.TemporaryDirectory() as td:
                db=Path(td)/'state.db';fixture(db);work=Path(td)/'work';client=Client()
                with self.assertRaises(ValueError):
                    analyze(db,work,client,session_ids=['s1'],max_windows=limit)
                self.assertFalse(work.exists());self.assertEqual(client.calls,0)

    def test_later_appends_do_not_change_a_frozen_campaign_or_replay(self):
        with tempfile.TemporaryDirectory() as td:
            db=Path(td)/'state.db';fixture(db);work=Path(td)/'work';client=Client()
            first=analyze(db,work,client,session_ids=['s1'])
            c=sqlite3.connect(db)
            c.execute("INSERT INTO messages(id,session_id,role,content,timestamp) VALUES(4,'s1','user','Outro pedido posterior',4.0)")
            c.commit();c.close()
            resumed=analyze(db,work,client,session_ids=['s1'])
            self.assertEqual(resumed['cases'],first['cases'])
            self.assertEqual(client.calls,1)

    def test_cli_can_reproduce_request_local_transport_and_runtime_profile(self):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from psr_run import main
        with patch('psr_run.OllamaClient') as factory, patch('psr_run.analyze',return_value={'cases':[],'windows':[]}):
            with redirect_stdout(io.StringIO()):
                code=main(['analyze','--db','/tmp/not-read-psr.db','--base-url','http://127.0.0.1:11435','--work','/tmp/not-created-psr-test','--session','s1',
                           '--model','lfm2.5-2.6b-q8-gpu:latest','--transport','lfm_chatml_raw',
                           '--num-predict','1600','--num-gpu','8'])
        self.assertEqual(code,0)
        self.assertEqual(factory.call_args.kwargs['transport'],'lfm_chatml_raw')
        self.assertEqual(factory.call_args.kwargs['num_predict'],1600)
        self.assertEqual(factory.call_args.kwargs['num_gpu'],8)

    def test_known_failure_is_durable_with_timing_and_is_not_replayed(self):
        class Failing(Client):
            def infer(self,events):
                self.calls+=1
                raise ValueError('incomplete_model_output')
        with tempfile.TemporaryDirectory() as td:
            db=Path(td)/'state.db';fixture(db);work=Path(td)/'work';client=Failing()
            analyze(db,work,client,session_ids=['s1'])
            row=next(iter(json.loads((work/'checkpoint.json').read_text())['results'].values()))
            self.assertEqual(row['reason'],'incomplete_model_output')
            self.assertGreaterEqual(row['elapsed_seconds'],0)
            analyze(db,work,client,session_ids=['s1'])
            self.assertEqual(client.calls,1)

    def test_missing_evidence_is_retained_as_unassigned_without_changing_case_claims(self):
        from psr_run import account_payload
        events=[{'event_id':'u1','role':'user','text':'pedido'},
                {'event_id':'a1','role':'assistant','text':'tentativa'},
                {'event_id':'t1','role':'tool','text':'contexto sem associação'}]
        for event in events:event['session_id']='s1'
        payload={'cases':[{'case_id':'c1','problem':'pedido','solution':'tentativa',
                 'result':'','status':'partial','problem_event_ids':['u1'],
                 'solution_event_ids':['a1'],'result_event_ids':[]}],'unassigned_event_ids':[]}
        import copy
        before=copy.deepcopy(payload)
        result=account_payload(payload,events)
        self.assertEqual(result['unassigned_event_ids'],['t1'])
        self.assertEqual(result['cases'],before['cases'])
        self.assertEqual(payload,before)
        bad=copy.deepcopy(payload);bad['cases'][0]['result_event_ids']=['a1']
        bad['cases'][0]['result']='alegação';bad['cases'][0]['status']='reported_resolved'
        with self.assertRaises(ValueError):account_payload(bad,events)

    def test_sqlite_to_validated_private_report_and_resume_without_inference(self):
        with tempfile.TemporaryDirectory() as td:
            db=Path(td)/'state.db'; fixture(db); work=Path(td)/'work'; client=Client()
            r=analyze(db,work,client,session_ids=['s1'])
            self.assertEqual(len(r.get('cases',[])),1)
            self.assertEqual(client.calls,1)
            self.assertTrue((work/'dashboard.html').is_file())
            before=(work/'checkpoint.json').read_bytes()
            analyze(db,work,client,session_ids=['s1'])
            self.assertEqual(client.calls,1)
            self.assertEqual((work/'checkpoint.json').read_bytes(),before)
            report_only(work)
            self.assertEqual(client.calls,1)
            self.assertNotIn('Crie uma lista simples.',(work/'checkpoint.json').read_text())


if __name__=='__main__': unittest.main()
