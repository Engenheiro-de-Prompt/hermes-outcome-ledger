import unittest
from psr_self_audit import executive_html, summarize


class UnprovedResultViewTests(unittest.TestCase):
    def fixture(self, refs):
        config = {'source_metadata': {'session_origins': {'s':'telegram'}, 'sources': [], 'range_utc': [None,None], 'imported_prefix_sessions':0}}
        case = {'case_id':'c1','session_ids':['s'],'problem':'Criar exportação','solution':'Investigação iniciada','result':'A demanda não foi concluída em todo o histórico.','status':'partial','problem_event_ids':['u'],'solution_event_ids':['a'],'result_event_ids':refs}
        report = {'scope':{'event_count':2,'session_count':1,'watermark':2},'windows':[{'status':'ok','processing_mode':'local_model','unassigned_event_ids':[]}],'cases':[case]}
        return report,config

    def test_unreferenced_negative_claim_is_not_primary_result(self):
        report,config=self.fixture([])
        html=executive_html(report,config,summarize(report,config))
        section=html.split('<h3>Resultado</h3>',1)[1]
        primary=section.split('</p>',1)[0]
        self.assertNotIn('não foi concluída',primary)
        self.assertIn('Ainda não demonstrado neste recorte',primary)
        self.assertIn('Hipótese não comprovada',section)
        self.assertIn(report['cases'][0]['result'],html)

    def test_referenced_claim_stays_visible_and_source_unchanged(self):
        report,config=self.fixture(['t'])
        original=report['cases'][0]['result']
        html=executive_html(report,config,summarize(report,config))
        primary=html.split('<h3>Resultado</h3>',1)[1].split('</p>',1)[0]
        self.assertIn(original,primary)
        self.assertEqual(report['cases'][0]['result'],original)
