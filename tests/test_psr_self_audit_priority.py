import unittest
from psr_self_audit import AuditClient, client_for


class AuditPriorityTests(unittest.TestCase):
    def test_direct_first_keeps_all_windows_and_does_not_mutate_input(self):
        client = AuditClient('http://127.0.0.1:11435', 'synthetic', num_ctx=32768)
        client.session_origins = {'a': 'subagent', 'c': 'cli', 't': 'telegram'}
        plan = [{'window_id': 'aux', 'session_ids': ['a']}, {'window_id': 'cli', 'session_ids': ['c']}, {'window_id': 'direct', 'session_ids': ['t']}]
        result = client.order_windows(plan)
        self.assertEqual([m['window_id'] for m in result], ['direct', 'cli', 'aux'])
        self.assertEqual([m['window_id'] for m in plan], ['aux', 'cli', 'direct'])
        self.assertEqual(client.profile()['processing_order_policy'], 'telegram-cli-aux-v1')

    def test_native_schema_avoids_unsupported_regex_and_domain_keeps_whitespace_guard(self):
        import json
        from psr_run import account_payload
        client = AuditClient('http://127.0.0.1:11435', 'synthetic', num_ctx=32768)
        events = [{'event_id':'u','role':'user','text':'pedido','session_id':'s'},
                  {'event_id':'a','role':'assistant','text':'feito','session_id':'s'}]
        self.assertNotIn('"pattern"', json.dumps(client._build_payload(events)['format']))
        case = {'case_id':'c1','problem':'pedido','solution':' ','result':'','status':'partial',
                'problem_event_ids':['u'],'solution_event_ids':['a'],'result_event_ids':[]}
        with self.assertRaisesRegex(ValueError, 'claim_evidence_mismatch'):
            account_payload({'cases':[case],'unassigned_event_ids':[]}, events)

    def test_generation_prompt_leaves_unassigned_complement_to_inventory(self):
        client = AuditClient('http://127.0.0.1:11435', 'synthetic', num_ctx=32768)
        payload = client._build_payload([{'event_id':'u','role':'user','text':'pedido'}])
        text = payload['messages'][0]['content']
        self.assertIn('complemento será calculado pelo inventário', text)
        self.assertIn('não confirma seu próprio atendimento', text)
        self.assertEqual(client.profile()['inventory_reference_policy'], 'derive-unassigned-v1')

    def test_factory_passes_frozen_origin_metadata_without_network(self):
        cfg = {'base_url': 'http://127.0.0.1:11435', 'model': 'synthetic', 'num_ctx': 32768, 'num_predict': 2400, 'num_gpu': 8, 'num_thread': 4, 'source_metadata': {'session_origins': {'t': 'telegram'}}}
        client = client_for(cfg)
        self.assertEqual(client.session_origins, {'t': 'telegram'})
