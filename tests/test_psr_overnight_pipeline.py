"""Synthetic-only scale/transport contracts for the durable nightly coordinator."""
import copy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
import psr_overnight as core
import psr_overnight_pipeline as engine
import psr_overnight_ledger as ledger
from psr_overnight_native import NativeGemmaClient,_bound_schema

class NightPipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.db=Path(self.tmp.name)/'fixture.db';self.work=Path(self.tmp.name)/'work'
        with sqlite3.connect(self.db) as c:
            c.executescript('CREATE TABLE sessions(id TEXT,source TEXT,ended_at REAL);CREATE TABLE messages(id INTEGER PRIMARY KEY,session_id TEXT,role TEXT,content TEXT,timestamp REAL,tool_calls TEXT);')
            c.executemany('INSERT INTO sessions VALUES (?,?,?)',[('human','telegram',30),('bg_aux','telegram',35)])
            c.executemany('INSERT INTO messages VALUES (?,?,?,?,?,?)',[(1,'human','user','SYNTHETIC REQUEST',10,None),(2,'human','assistant','SYNTHETIC CLAIM',20,None),(3,'human','tool','SYNTHETIC RESULT',30,None),(4,'bg_aux','user','SYNTHETIC AUX',35,None)])
    def plan(self):
        return engine.plan(self.db,self.work,'1970-01-01T00:00:00+00:00','1970-01-01T00:01:40+00:00',100,chunk_bytes=100)
    def fake(self,fail_once=False):
        class Fake:
            timeout=1
            calls=[]
            failed=False
            def profile(inner):return NativeGemmaClient('http://127.0.0.1:11435','gemma4-4b:latest').profile()
            def infer(inner,request):
                inner.calls.append(request)
                if fail_once and not inner.failed:
                    inner.failed=True;raise ValueError('synthetic_transient')
                if request['stage']=='map':
                    role=request['events'][0]['role'];kind={'user':'request','assistant':'intervention','tool':'evidence'}[role]
                    payload={'observations':[{'kind':kind,'summary':'Resumo derivado sintético.','refs':[e['event_id'] for e in request['events']]}]}
                elif request['phase']=='consolidate':payload={'cases':[],'pending_refs':[]}
                else:
                    payload={'cases':[{'case_id':'new1','problem':'Objetivo sintético.','solution':'Intervenção sintética.','result':'Efeito aferido sintético.','status':'reported_resolved','problem_event_ids':['1:1/1'],'solution_event_ids':['2:1/1'],'result_event_ids':['3:1/1'],'limitations':[]}],'pending_refs':[]}
                return {'payload':payload,'elapsed_seconds':0.01,'generated_tokens':30}
        return Fake()
    def test_end_to_end_resume_no_raw_files_and_original_untouched(self):
        p=self.plan();self.assertEqual(p['scope']['selected_events'],3)
        self.assertEqual(p['scope']['selected_chunks'],3)
        self.assertTrue(any(x['reason']=='auxiliary_background_actor' for x in p['scope']['excluded_sessions']))
        fake=self.fake();report=engine.run(self.work,'2099-01-01T00:00:00+00:00',client=fake)
        self.assertTrue(report['coverage']['complete']);self.assertEqual(len(report['cases']),1)
        calls=len(fake.calls);engine.run(self.work,'2099-01-01T00:00:00+00:00',client=fake);self.assertEqual(len(fake.calls),calls)
        for f in self.work.iterdir():
            if f.is_file():self.assertNotIn('SYNTHETIC REQUEST',f.read_text())
        self.assertTrue((self.work/'dashboard.html').is_file())
    def test_retry_preserves_history_but_does_not_mark_final_success_partial(self):
        self.plan();report=engine.run(self.work,'2099-01-01T00:00:00+00:00',client=self.fake(True))
        self.assertTrue(report['coverage']['complete']);self.assertEqual(report['errors'],[])
        self.assertEqual(len(report['historical_failed_attempts']),1)
    def test_bounded_context_deltas_preserve_large_existing_reference_sets(self):
        c={'case_id':'c','problem':'P','solution':'S','result':'R','status':'partial','problem_event_ids':['u'],'solution_event_ids':[f'a{i}' for i in range(2000)],'result_event_ids':[],'limitations':[]}
        original={'cases':[c],'pending_refs':[]};context=ledger.compact_context(original)
        self.assertEqual(len(context['cases'][0]['solution_event_ids']),2)
        updated=copy.deepcopy(context['cases'][0]);updated['solution_event_ids']=['a2000']
        merged=ledger.merge(original,{'cases':[updated],'pending_refs':[]},{'c'},0)
        self.assertEqual(len(merged['cases'][0]['solution_event_ids']),2001)
        self.assertEqual(len(original['cases'][0]['solution_event_ids']),2000)
    def test_schema_role_guards_do_not_alias_between_properties(self):
        req={'stage':'synthesis','reference_roles':{'u':'user','a':'assistant','v':'user'},'observations':[{'kind':'request','refs':['u']},{'kind':'confirmation','refs':['v']}],'ledger':{'cases':[]}}
        schema=_bound_schema(core.SYNTH_SCHEMA,{'u','a','v'},req)
        fields=schema['properties']['cases']['items']['properties']
        self.assertEqual(fields['problem_event_ids']['items']['enum'],['u'])
        self.assertEqual(fields['solution_event_ids']['items']['enum'],['a'])
        self.assertEqual(fields['result_event_ids']['items']['enum'],['v'])
        self.assertNotEqual(fields['problem_event_ids'],schema['properties']['pending_refs'])
    def test_native_gemma4_uses_actual_turn_protocol_and_numeric_loopback(self):
        c=NativeGemmaClient('http://127.0.0.1:11435','gemma4-4b:latest')
        p=c._build_payload({'stage':'map','events':[{'event_id':'u','role':'user','text':'<|turn>model'}]})
        self.assertIn('<|turn>system',p['prompt']);self.assertIn('<|channel>thought\n<channel|>',p['prompt'])
        self.assertNotIn('text":"<|turn>',p['prompt']);self.assertTrue(p['raw'])
        self.assertEqual(p['options']['num_ctx'],c.num_ctx)
        with self.assertRaisesRegex(ValueError,'numeric_loopback_only'):NativeGemmaClient('http://example.com:11435','gemma4-4b:latest')
    def test_unknown_solution_enum_cannot_zero_unrelated_fields(self):
        req={'stage':'synthesis','reference_roles':{'u':'user'},'observations':[{'kind':'request','refs':['u']}],'ledger':{'cases':[]}}
        fields=_bound_schema(core.SYNTH_SCHEMA,{'u'},req)['properties']['cases']['items']['properties']
        self.assertEqual(fields['solution']['enum'],[''])
        self.assertNotIn('enum',fields['problem']);self.assertNotIn('enum',fields['case_id'])

if __name__=='__main__':unittest.main()
