import unittest
from psr_self_audit_notice import compose


class NoticeTests(unittest.TestCase):
    def test_running_and_paused_are_silent(self):
        self.assertEqual(compose({'state':'running'},'/private/report.html'),'')
        self.assertEqual(compose({'state':'paused_resources'},'/private/report.html'),'')

    def test_completed_does_not_claim_semantic_approval(self):
        text=compose({'state':'processing_complete_with_review_pending','event_count':42,'model_windows':3,
                      'accounting_only_windows':9,'error_windows':0,'pending_windows':0},'/private/report.html')
        self.assertIn('42',text)
        self.assertIn('revisão',text.lower())
        self.assertIn('contabilizadas',text)
        self.assertIn('MEDIA:/private/report.html',text)
        self.assertNotIn('validado integralmente',text)

    def test_blocker_is_not_hidden_as_success(self):
        text=compose({'state':'blocked','reason':'model_contract','pending_windows':5},'/private/report.html')
        self.assertIn('bloqueada',text)
        self.assertIn('não concluída',text)
        self.assertNotIn('etapa automática encerrada',text)
        self.assertIn('5',text)


if __name__=='__main__':unittest.main()
