"""Synthetic tests for supplementary source-key repair schemas."""
import unittest
import tools.watch_overnight_campaign as watcher

class WatcherSchemaTests(unittest.TestCase):
    def test_metadata_cannot_become_request_or_effect(self):
        events=[{'event_id':'m','role':'session_meta','text':'SYNTHETIC METADATA'}]
        helper=getattr(watcher,'map_part_schema',None)
        self.assertTrue(callable(helper),'role-bound per-part schema is missing')
        if not callable(helper):return
        schema=helper(events)
        item=schema['properties']['observations_by_part']['properties']['m']['items']
        self.assertEqual(item['properties']['kind']['enum'],['limitation'])
        self.assertEqual(schema['properties']['observations_by_part']['required'],['m'])
        from psr_overnight_pipeline import validate_map
        payload={'observations':[{'kind':item['properties']['kind']['enum'][0],
                                  'summary':'Metadados não comprovam efeito.','refs':['m']}]}
        self.assertEqual(validate_map(payload,events),payload)
        for kind in ('request','confirmation','evidence','intervention'):
            with self.assertRaises(ValueError):
                validate_map({'observations':[{'kind':kind,'summary':'Resumo sintético.','refs':['m']}]},events)

if __name__=='__main__':unittest.main()
