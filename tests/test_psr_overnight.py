"""Synthetic-only overnight pipeline tests. No live services or source databases."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import importlib


class OvernightTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / 'synthetic.db'
        self.work = Path(self.tmp.name) / 'work'
        with sqlite3.connect(self.db) as c:
            c.executescript('CREATE TABLE sessions(id TEXT,source TEXT,ended_at REAL);'
                            'CREATE TABLE messages(id INTEGER PRIMARY KEY,session_id TEXT,role TEXT,content TEXT,timestamp REAL,tool_calls TEXT,reasoning TEXT);')
            c.executemany('INSERT INTO sessions VALUES (?,?,?)', [('old','telegram',30),('new','telegram',70),('open','telegram',None),('cli','cli',60)])
            c.executemany('INSERT INTO messages VALUES (?,?,?,?,?,?,?)', [
                (1,'old','user','RAW_REQUEST',10,None,'SECRET_REASONING'),
                (2,'old','assistant','RAW_DELIVERY',20,None,None),
                (3,'old','tool','RAW_TOOL',30,None,None),
                (4,'new','user','😀á'*30,60,None,None),
                (5,'new','tool',None,70,'[{"name":"x"}]',None),
                (6,'open','user','OPEN',65,None,None),
                (7,'cli','user','CLI',50,None,None)])
        self.m = importlib.import_module('psr_overnight')

    def plan(self, **kw):
        return self.m.plan(self.db, self.work, '1970-01-01T00:00:00+00:00',
                           '1970-01-01T00:01:40+00:00', **kw)

    def test_plan_freezes_whole_sessions_and_unicode_without_raw_artifacts(self):
        p = self.plan(chunk_bytes=64, max_calls=2)
        self.assertEqual(p['scope']['selected_sessions'], 1)
        self.assertEqual(p['sessions'][0]['session_id'], 'old')
        self.assertEqual(p['scope']['available_sessions'], 3)
        self.assertEqual(p['scope']['selected_events'], 3)
        self.assertTrue(any(x['reason']=='budget' for x in p['scope']['excluded_sessions']))
        self.assertTrue(any(x['reason']=='not_closed' for x in p['scope']['excluded_sessions']))
        for f in self.work.iterdir():
            if f.is_file():
                text = f.read_text()
                for secret in ('RAW_REQUEST','RAW_DELIVERY','RAW_TOOL','SECRET_REASONING','OPEN'):
                    self.assertNotIn(secret,text)
                self.assertEqual(f.stat().st_mode & 0o777,0o600)
        self.assertEqual(self.work.stat().st_mode & 0o777,0o700)
        chunks = self.m.load_chunks(p)
        self.assertEqual({e['role'] for ch in chunks.values() for e in ch}, {'user','assistant','tool'})
        self.assertEqual(p, json.loads((self.work/'plan.json').read_text()))

    def test_map_synthesis_all_roles_resume_and_private_report(self):
        self.plan(max_calls=1, chunk_bytes=64)
        outer = self
        class Fake:
            timeout = 180
            def __init__(self): self.calls = []
            def profile(self): return outer.m.OvernightClient('http://127.0.0.1:11435','qwen3:8b').profile()
            def infer(self, request):
                self.calls.append(request)
                if request['stage']=='map':
                    payload = {'observations':[{'kind':'evidence','summary':'Síntese derivada.',
                                'refs':[e['event_id'] for e in request['events']]}]}
                else:
                    payload = {'cases':[{'case_id':'c1','problem':'Pedido sintético.',
                        'solution':'Intervenção registrada.','result':'Ferramenta confirmou.',
                        'status':'reported_resolved','problem_event_ids':['1:1/1'],
                        'solution_event_ids':['2:1/1'],'result_event_ids':['3:1/1'],
                        'limitations':['Interpretação provisória.']}], 'pending_refs':[]}
                return {'payload':payload,'elapsed_seconds':0.02}
        fake = Fake()
        r = self.m.run(self.work,'2099-01-01T00:00:00+00:00',client=fake)
        self.assertTrue(r['coverage']['complete'])
        self.assertEqual(r['cases'][0]['status'],'reported_resolved')
        self.assertEqual(r['validation']['semantic_review'],'local_model_provisional')
        self.assertEqual(len(fake.calls),2)
        self.m.run(self.work,'2099-01-01T00:00:00+00:00',client=fake)
        self.assertEqual(len(fake.calls),2)
        for name in ('report.json','dashboard.html','resumo.md'):
            self.assertTrue((self.work/name).exists())
            self.assertNotIn('RAW_', (self.work/name).read_text())
    def test_unicode_parts_reconstruct_tool_calls_and_no_reasoning(self):
        p = self.plan(chunk_bytes=64)
        chunks = self.m.load_chunks(p)
        parts = [e for ch in chunks.values() for e in ch if e['event_id'].startswith('4:')]
        self.assertEqual(''.join(e['text'] for e in parts),'😀á'*30)
        self.assertTrue(all(len(e['text'].encode())<=64 for e in parts))
        self.assertEqual(len(parts),3)
        self.assertNotIn('SECRET_REASONING',json.dumps(chunks))
        self.assertTrue(any('tool_calls' in e['text'] for ch in chunks.values() for e in ch))

    def test_source_mutation_refused_before_rpc_and_deadline_no_calls(self):
        self.plan(max_calls=1,chunk_bytes=64)
        class NoRPC:
            def profile(inner): return self.m.OvernightClient('http://127.0.0.1:11435','qwen3:8b').profile()
            def infer(inner, request): self.fail('RPC not allowed')
        r = self.m.run(self.work,'1970-01-01T00:00:01+00:00',client=NoRPC())
        self.assertFalse(r['coverage']['complete'])
        with sqlite3.connect(self.db) as c:
            c.execute("UPDATE messages SET content='CHANGED' WHERE id=1")
        with self.assertRaisesRegex(ValueError,'source_hash_changed'):
            self.m.run(self.work,'2099-01-01T00:00:00+00:00',client=NoRPC())

    def test_semantic_failure_preserved_retry_bounded_unknown_is_valid(self):
        self.plan(max_calls=1,chunk_bytes=64)
        outer = self
        class Bad:
            def __init__(inner): inner.n=0
            def profile(inner): return outer.m.OvernightClient('http://127.0.0.1:11435','qwen3:8b').profile()
            def infer(inner, request):
                inner.n+=1
                return {'payload':{'observations':[{'kind':'evidence','summary':'Bad refs','refs':['INVENTED']}]}}
        bad=Bad()
        r=self.m.run(self.work,'2099-01-01T00:00:00+00:00',client=bad)
        self.assertEqual(r['errors'][0]['error'],'reference_invalid')
        self.assertFalse(r['coverage']['complete'])
        self.m.run(self.work,'2099-01-01T00:00:00+00:00',client=bad)
        self.assertEqual(bad.n,1)
        r=self.m.run(self.work,'2099-01-01T00:00:00+00:00',client=bad,retry_errors=True)
        self.assertEqual(len(r['errors']),2)
        self.m.run(self.work,'2099-01-01T00:00:00+00:00',client=bad,retry_errors=True)
        self.assertEqual(bad.n,2)
        value={'cases':[],'pending_refs':['1:1/1']}
        self.assertEqual(self.m.validate_synth(value,{'1:1/1':'user'}),value)

    def test_assistant_success_and_report_checkpoint_tamper_rejected(self):
        self.plan(max_calls=1,chunk_bytes=64)
        c={'case_id':'c','problem':'Pedido','solution':'Entrega','result':'Sem confirmação',
           'status':'reported_resolved','problem_event_ids':['1:1/1'],
           'solution_event_ids':['2:1/1'],'result_event_ids':['2:1/1'],'limitations':[]}
        with self.assertRaisesRegex(ValueError,'assistant_not_success_evidence'):
            self.m.validate_synth({'cases':[c],'pending_refs':[]},{'1:1/1':'user','2:1/1':'assistant'})
        p=json.loads((self.work/'plan.json').read_text())
        cp=json.loads((self.work/'checkpoint.json').read_text())
        key='map:'+p['sessions'][0]['chunks'][0]['chunk_id']
        cp['calls'][key]={'status':'ok','attempts':[], 'payload':{'observations':[
            {'kind':'evidence','summary':'Invalid','refs':['BAD']} ]}}
        (self.work/'checkpoint.json').write_text(json.dumps(cp))
        with self.assertRaisesRegex(ValueError,'reference_invalid'):
            self.m.report(self.work)

    def test_local_profile_payload_uses_custom_schema_and_conservative_context(self):
        c=self.m.OvernightClient('http://127.0.0.1:11435','synthetic')
        request={'stage':'map','events':[]}
        p=c._build_payload(request)
        self.assertEqual(p['keep_alive'],'5m')
        self.assertEqual(p['format'],self.m.MAP_SCHEMA)
        self.assertEqual(p['options'],{'temperature':0,'seed':17,'num_ctx':32768,'num_predict':1800,'num_gpu':99})
        self.assertTrue(c.validate_context(request)['fits'])
        self.assertNotIn('tools',p)
        with self.assertRaisesRegex(ValueError,'numeric_loopback_only'):
            self.m.OvernightClient('http://localhost:11435','synthetic')
    def test_started_recovery_is_explicit_and_synthesis_rolls_ledger(self):
        p=self.plan(chunk_bytes=16,exclude_session='new')
        cp=json.loads((self.work/'checkpoint.json').read_text())
        key='map:'+p['sessions'][0]['chunks'][0]['chunk_id']
        cp['calls'][key]={'status':'started','attempts':[{'status':'started','started_at':1}]}
        (self.work/'checkpoint.json').write_text(json.dumps(cp))
        outer=self
        class Fake:
            def __init__(inner): inner.calls=[]
            def profile(inner): return outer.m.OvernightClient('http://127.0.0.1:11435','qwen3:8b').profile()
            def infer(inner,request):
                inner.calls.append(request)
                if request['stage']=='map':
                    return {'payload':{'observations':[{'kind':'limitation','summary':'Síntese '+('x'*650),
                        'refs':[e['event_id'] for e in request['events']]}]}}
                return {'payload':{'cases':[],'pending_refs':list(request['reference_roles'])}}
        fake=Fake()
        r=self.m.run(self.work,'2099-01-01T00:00:00+00:00',client=fake)
        self.assertFalse(r['coverage']['complete'])
        original=self.m.batches
        with patch.object(self.m,'batches',lambda items: original(items,limit=900)):
            r=self.m.run(self.work,'2099-01-01T00:00:00+00:00',client=fake,recover_uncertain=True)
        self.assertTrue(r['coverage']['complete'])
        self.assertTrue(any(c.get('phase')=='consolidate' for c in fake.calls))
        self.assertEqual(len(r['observations']),p['scope']['selected_chunks'])
        self.assertEqual(r['errors'][0]['status'],'started')
        cp=json.loads((self.work/'checkpoint.json').read_text())
        self.assertEqual(cp['calls'][key]['attempts'][1]['recovery_policy'],'local_tool_free_at_least_once')

    def test_raw_echo_is_rejected_and_month_universe_explicit(self):
        p=self.plan(max_calls=1,chunk_bytes=64)
        self.assertEqual(p['scope']['month_universe']['sessions'],3)
        events=self.m.load_chunks(p)[p['sessions'][0]['chunks'][0]['chunk_id']]
        value={'observations':[{'kind':'evidence','summary':'RAW_REQUEST',
                               'refs':[e['event_id'] for e in events]}]}
        with self.assertRaisesRegex(ValueError,'raw_echo_rejected'):
            self.m.validate_map(value,events)


if __name__ == '__main__':
    unittest.main()
