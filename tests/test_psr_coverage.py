import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def sample():
    return {'schema_version': 1, 'synthetic': True, 'expected_sources': ['demo'],
            'sources': [{'id': 'demo', 'expected_parts': 1, 'parts': [{'index': 1, 'events': [
                {'id': 'u1', 'session_id': 's1', 'role': 'user', 'text': 'Crie um documento e verifique a abertura.'},
                {'id': 'a1', 'session_id': 's1', 'role': 'assistant', 'text': 'Vou criar o arquivo.'},
                {'id': 't1', 'session_id': 's1', 'role': 'tool', 'text': 'Arquivo criado; abertura ainda não verificada.'}
            ]}]}]}


class CoverageCLI(unittest.TestCase):
    def invoke(self, root, data):
        source = root / 'source.json'
        source.write_text(json.dumps(data), encoding='utf-8')
        before = source.read_bytes()
        output = root / 'coverage'
        result = subprocess.run([sys.executable, '-B', str(ROOT / 'psr_cli.py'), 'coverage',
                                 '--input', str(source), '--output', str(output)],
                                capture_output=True, text=True, cwd=root)
        self.assertEqual(source.read_bytes(), before)
        return result, output

    def test_dashboard_explains_coverage_denominators_in_portuguese(self):
        data = sample()
        data['expected_sources'].append('absent')
        data['sources'][0]['expected_parts'] = 3
        data['sources'][0]['parts'].append({'index': 3, 'events': []})
        with tempfile.TemporaryDirectory() as temp:
            result, out = self.invoke(Path(temp), data)
            self.assertEqual(result.returncode, 1)
            html = (out / 'coverage.html').read_text()
            self.assertIn('1 de 2 fontes previstas', html)
            self.assertIn('2 de 3 partes previstas', html)
            self.assertIn('Fonte ausente', html)
            self.assertIn('Parte ausente', html)

    def test_existing_output_is_refused_without_overwriting_artifacts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            result, out = self.invoke(root, sample())
            self.assertEqual(result.returncode, 0)
            before = {p.name: p.read_bytes() for p in out.iterdir()}
            result, _ = self.invoke(root, sample())
            self.assertEqual(result.returncode, 2)
            self.assertEqual({p.name: p.read_bytes() for p in out.iterdir()}, before)

    def test_untrusted_metadata_is_escaped_and_report_has_no_external_assets(self):
        from html.parser import HTMLParser
        data = sample()
        name = '<img src=x onerror=alert(1)>'
        data['expected_sources'] = [name]
        data['sources'][0]['id'] = name
        with tempfile.TemporaryDirectory() as temp:
            result, out = self.invoke(Path(temp), data)
            self.assertEqual(result.returncode, 0)
            html = (out / 'coverage.html').read_text()
            self.assertIn('&lt;img', html)
            self.assertNotIn('<img', html)
            class Check(HTMLParser):
                def handle_starttag(self, tag, attrs):
                    if tag in ('script', 'iframe', 'link') or any(k in ('src', 'href') for k, _ in attrs):
                        raise AssertionError('unexpected external or executable resource')
            Check().feed(html)

    def test_offline_regeneration_is_byte_identical(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'a').mkdir()
            (root / 'b').mkdir()
            result_a, a = self.invoke(root / 'a', sample())
            result_b, b = self.invoke(root / 'b', sample())
            self.assertEqual((result_a.returncode, result_b.returncode), (0, 0))
            self.assertEqual({p.name: p.read_bytes() for p in a.iterdir()},
                             {p.name: p.read_bytes() for p in b.iterdir()})

    def test_duplicate_json_fields_are_rejected_instead_of_silently_lost(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'source.json'
            source.write_text(json.dumps(sample()).replace('"synthetic": true', '"synthetic": false, "synthetic": true'))
            result = subprocess.run([sys.executable, '-B', str(ROOT / 'psr_cli.py'), 'coverage',
                                     '--input', str(source), '--output', str(root / 'coverage')],
                                    capture_output=True, text=True, cwd=root)
            self.assertEqual(result.returncode, 2)
            self.assertFalse((root / 'coverage').exists())

    def test_undeclared_and_duplicate_sources_or_parts_remain_visible(self):
        import copy
        data = sample()
        data['sources'][0]['parts'].append(copy.deepcopy(data['sources'][0]['parts'][0]))
        data['sources'].append(copy.deepcopy(data['sources'][0]))
        data['sources'].append({'id': 'unexpected', 'expected_parts': 1,
                                'parts': [{'index': 1, 'events': []}]})
        with tempfile.TemporaryDirectory() as temp:
            result, out = self.invoke(Path(temp), data)
            self.assertEqual(result.returncode, 1)
            report = json.loads((out / 'coverage.json').read_text())
            codes = {i['code'] for i in report['issues']}
            self.assertTrue({'unexpected_source', 'duplicate_source', 'duplicate_part'} <= codes)
            catalog = json.loads((out / 'catalog.json').read_text())
            self.assertEqual(len(catalog), sum(len(p['events']) for s in data['sources'] for p in s['parts']))

    def test_invalid_contract_never_creates_output(self):
        import copy
        base = sample()
        invalid = []
        for field, value in [('synthetic', False), ('schema_version', True),
                             ('expected_sources', []), ('expected_sources', ['demo', 'demo'])]:
            data = copy.deepcopy(base)
            data[field] = value
            invalid.append(data)
        data = copy.deepcopy(base)
        data['sources'][0]['parts'][0]['events'][0]['role'] = 'system'
        invalid.append(data)
        data = copy.deepcopy(base)
        data['sources'][0]['parts'][0]['events'][0]['reasoning'] = 'forbidden-extra'
        invalid.append(data)
        for value in [True, 0, 2, '1']:
            data = copy.deepcopy(base)
            data['sources'][0]['parts'][0]['index'] = value
            invalid.append(data)
        for index, data in enumerate(invalid):
            with self.subTest(index=index), tempfile.TemporaryDirectory() as temp:
                result, out = self.invoke(Path(temp), data)
                self.assertEqual(result.returncode, 2)
                self.assertFalse(out.exists())
                self.assertNotIn('forbidden-extra', result.stderr)

    def test_conflicting_identity_preserves_both_records_and_blocks_complete_status(self):
        data = sample()
        data['sources'][0]['parts'][0]['events'].append(
            {'id': 'u1', 'session_id': 's1', 'role': 'user', 'text': 'Pedido divergente.'})
        with tempfile.TemporaryDirectory() as temp:
            result, out = self.invoke(Path(temp), data)
            self.assertEqual(result.returncode, 1)
            report = json.loads((out / 'coverage.json').read_text())
            self.assertIn('identity_conflict', [i['code'] for i in report['issues']])
            self.assertEqual(len(json.loads((out / 'catalog.json').read_text())), 4)

    def test_missing_source_and_middle_part_are_visible_and_block_complete_acquisition(self):
        data = sample()
        data['expected_sources'].append('missing-source')
        data['sources'][0]['expected_parts'] = 3
        data['sources'][0]['parts'].append({'index': 3, 'events': []})
        with tempfile.TemporaryDirectory() as temp:
            result, out = self.invoke(Path(temp), data)
            self.assertEqual(result.returncode, 1, result.stderr)
            report = json.loads((out / 'coverage.json').read_text())
            self.assertEqual(report['acquisition_status'], 'partial')
            self.assertEqual(report['source_coverage'], {'observed': 1, 'expected': 2})
            self.assertIn({'code': 'missing_source', 'source_id': 'missing-source'}, report['issues'])
            self.assertIn({'code': 'missing_part', 'source_id': 'demo', 'part': 2}, report['issues'])
            html = (out / 'coverage.html').read_text()
            self.assertIn('missing-source', html)
            self.assertIn('missing_part', html)

    def test_catalog_and_html_preserve_roles_without_promoting_inventory_to_results(self):
        with tempfile.TemporaryDirectory() as temp:
            result, out = self.invoke(Path(temp), sample())
            self.assertEqual(result.returncode, 0, result.stderr)
            response = json.loads(result.stdout)
            self.assertEqual(Path(response['artifacts']['dashboard_html']), out / 'coverage.html')
            report = json.loads((out / 'coverage.json').read_text())
            self.assertEqual(report['acquisition_status'], 'complete_for_declared_manifest')
            self.assertEqual(report['psr_status'], 'not_started')
            self.assertIsNone(report['outcome_count'])
            self.assertEqual(report['events_by_role'], {'user': 1, 'assistant': 1, 'tool': 1})
            catalog = json.loads((out / 'catalog.json').read_text())
            self.assertEqual(len(catalog), 3)
            self.assertEqual(catalog[0]['text_sha256'], hashlib.sha256(sample()['sources'][0]['parts'][0]['events'][0]['text'].encode()).hexdigest())
            self.assertEqual([e['role'] for e in catalog], ['user', 'assistant', 'tool'])
            html = (out / 'coverage.html').read_text()
            self.assertIn('SINTÉTICO', html)
            self.assertIn('PARCIAL', html)
            self.assertNotIn('Vou criar o arquivo.', html)
            self.assertNotIn('Vou criar o arquivo.', (out / 'catalog.json').read_text())


if __name__ == '__main__':
    unittest.main()
