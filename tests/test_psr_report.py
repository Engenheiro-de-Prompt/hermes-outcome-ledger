"""Contratos PSR exercitados somente com dados sintéticos em memória."""
import copy
from html.parser import HTMLParser
import unittest

import psr_report


def events():
    return [dict(event_id=e, session_id='sessão-sintética', role=r, text=t,
                 timestamp=None, tool_name=None, content_sha256='a' * 64,
                 part=1, total_parts=1)
            for e, r, t in [('u1', 'user', 'Pedido sintético'),
                            ('a1', 'assistant', 'Resolvi'),
                            ('t1', 'tool', 'Saída sintética'),
                            ('u2', 'user', 'Funcionou no exemplo')]]


def case():
    return dict(case_id='c1', problem='Pedido derivado', solution='Intervenção derivada',
                result='Relato de funcionamento', status='reported_resolved',
                problem_event_ids=['u1'], solution_event_ids=['a1', 't1'],
                result_event_ids=['u2'])


def payload():
    return dict(cases=[case()], unassigned_event_ids=[])


class ValidationTests(unittest.TestCase):
    def test_closed_schema_types_and_duplicates_are_refused(self):
        variants = []
        for key in payload():
            d = payload(); del d[key]; variants.append(d)
        d = payload(); d['extra'] = 'ignored?'; variants.append(d)
        for key, value in case().items():
            d = payload(); del d['cases'][0][key]; variants.append(d)
            for invalid in (None, True, 1, {}, 'not-list' if isinstance(value, list) else []):
                d = payload(); d['cases'][0][key] = invalid; variants.append(d)
        for key in ('case_id', 'problem'):
            d = payload(); d['cases'][0][key] = '  '; variants.append(d)
        for status in ('verified', 'resolved', 'success', ''):
            d = payload(); d['cases'][0]['status'] = status; variants.append(d)
        d = payload(); d['cases'][0]['extra'] = 1; variants.append(d)
        d = payload(); d['cases'].append(case()); variants.append(d)
        for key in ('problem_event_ids', 'solution_event_ids', 'result_event_ids'):
            d = payload(); d['cases'][0][key] *= 2; variants.append(d)
            for invalid in (False, '', {}, 3):
                d = payload(); d['cases'][0][key] = [invalid]; variants.append(d)
        for invalid in (None, {}, True, '[]'):
            d = payload(); d['cases'] = invalid; variants.append(d)
            d = payload(); d['unassigned_event_ids'] = invalid; variants.append(d)
        for invalid in (['u1', 'u1'], [1], ['']):
            d = payload(); d['unassigned_event_ids'] = invalid; variants.append(d)
        variants.extend([None, [], 'not JSON code'])
        for index, data in enumerate(variants):
            with self.subTest(index=index), self.assertRaises(ValueError):
                psr_report.validate_cases(data, events())

    def test_all_events_are_accounted_for_inside_this_window(self):
        data = payload()
        data['cases'][0]['result_event_ids'] = ['outside']
        with self.assertRaisesRegex(ValueError, 'reference_outside_window'):
            psr_report.validate_cases(data, events())
        data = payload()
        extra = dict(events()[0], event_id='u3')
        with self.assertRaisesRegex(ValueError, 'unaccounted_event'):
            psr_report.validate_cases(data, events() + [extra])
        data['unassigned_event_ids'] = ['u3']
        self.assertEqual(len(psr_report.validate_cases(data, events() + [extra])), 1)
        data['unassigned_event_ids'] = ['outside']
        with self.assertRaisesRegex(ValueError, 'reference_outside_window'):
            psr_report.validate_cases(data, events() + [extra])
        data['unassigned_event_ids'] = ['u1']
        with self.assertRaisesRegex(ValueError, 'assigned_and_unassigned'):
            psr_report.validate_cases(data, events())
        self.assertEqual(psr_report.validate_cases(
            {'cases': [], 'unassigned_event_ids': ['u1', 'a1', 't1', 'u2']}, events()), [])
        self.assertEqual(psr_report.validate_cases(
            {'cases': [], 'unassigned_event_ids': []}, []), [])

    def test_subrequests_share_events_without_merging(self):
        data = payload()
        data['cases'].append(dict(case(), case_id='c2', problem='Outro subpedido'))
        normalized = psr_report.validate_cases(data, events())
        self.assertEqual([c['case_id'] for c in normalized], ['c1', 'c2'])
        second_window = psr_report.validate_cases(payload(), events())
        self.assertEqual(second_window[0]['case_id'], 'c1')
        self.assertIsNot(normalized[0], second_window[0])

    def test_evidence_roles_and_empty_claims_never_become_success(self):
        mutations = [
            {'problem_event_ids': ['a1']}, {'problem_event_ids': []},
            {'solution_event_ids': ['u1']},
            {'solution': '', 'solution_event_ids': ['a1']},
            {'solution_event_ids': []},
            {'result_event_ids': ['a1']},
            {'result': ''}, {'result': '   '}, {'result_event_ids': []},
        ]
        for index, change in enumerate(mutations):
            data = payload(); data['cases'][0].update(change)
            # Cobertura continua explícita para isolar o requisito de autoria.
            assigned = set(sum((data['cases'][0][k] for k in (
                'problem_event_ids', 'solution_event_ids', 'result_event_ids')), []))
            data['unassigned_event_ids'] = sorted({'u1', 'a1', 't1', 'u2'} - assigned)
            with self.subTest(index=index), self.assertRaises(ValueError):
                psr_report.validate_cases(data, events())
        for status in ('unknown', 'partial'):
            data = payload()
            data['cases'][0].update(status=status, solution='', solution_event_ids=[],
                                    result='', result_event_ids=[])
            data['unassigned_event_ids'] = ['a1', 't1', 'u2']
            self.assertEqual(psr_report.validate_cases(data, events())[0]['status'], status)
        data = payload()
        data['cases'][0]['result_event_ids'] = ['t1']
        data['unassigned_event_ids'] = ['u2']
        self.assertEqual(psr_report.validate_cases(data, events())[0]['status'],
                         'reported_resolved')

    def test_chunk_ids_are_original_and_conflicting_event_identity_is_refused(self):
        source = events()
        source[0].update(part=1, total_parts=2)
        source.append(dict(source[0], part=2, text='Outra parte'))
        self.assertEqual(psr_report.validate_cases(payload(), source)[0]['problem_event_ids'], ['u1'])
        for change in ({'role': 'assistant'}, {'session_id': 'other'},
                       {'total_parts': 3}, {'part': 1}):
            broken = copy.deepcopy(source); broken[-1].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                psr_report.validate_cases(payload(), broken)
        invalid_sources = [None, {}, tuple(events()), [None]]
        for field in ('event_id', 'session_id', 'role'):
            for value in (None, True, [], ''):
                broken = events(); broken[0][field] = value; invalid_sources.append(broken)
            broken = events(); del broken[0][field]; invalid_sources.append(broken)
        for field, value in [('part', True), ('part', 0), ('part', 2),
                             ('total_parts', 0), ('total_parts', '2'), ('text', {})]:
            broken = events(); broken[0][field] = value; invalid_sources.append(broken)
        for index, source in enumerate(invalid_sources):
            with self.subTest(index=index), self.assertRaises(ValueError):
                psr_report.validate_cases(payload(), source)

    def test_unknown_can_describe_absent_confirmation_without_result_evidence(self):
        data = payload()
        data['cases'][0].update(status='unknown', result='Sem confirmação observada',
                                result_event_ids=[])
        data['unassigned_event_ids'] = ['u2']
        self.assertEqual(psr_report.validate_cases(data, events())[0]['status'], 'unknown')

    def test_normalizes_with_sessions_without_copying_source_text(self):
        source = events()
        data = payload()
        before = copy.deepcopy((source, data))
        normalized = psr_report.validate_cases(data, source)
        self.assertEqual(normalized, [{**case(), 'session_ids': ['sessão-sintética']}])
        self.assertEqual((source, data), before)
        normalized[0]['problem_event_ids'].append('not-an-event')
        self.assertEqual(data['cases'][0]['problem_event_ids'], ['u1'])


def report():
    return dict(objective='Organizar histórico disponível',
                scope={'partial': True, 'limitations': ['Janela limitada']},
                cases=psr_report.validate_cases(payload(), events()),
                windows=[{'window_id': 'w1', 'status': 'ok', 'elapsed_seconds': 1.25},
                         {'window_id': 'w2', 'status': 'error', 'elapsed_seconds': 2,
                          'reason': 'Saída inválida'},
                         {'window_id': 'w3', 'status': 'not_processed', 'elapsed_seconds': None}],
                models=[{'model': 'modelo-sintético', 'elapsed_seconds': 1.25}],
                limitations=['Sem qualificação humana'])


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.tags = []
        self.text = []
        self.details_depth = 0
        self.refs = []
        self.skip = 0
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        if tag in ('style', 'script'):
            self.skip += 1
        if tag == 'details':
            self.details_depth += 1

    def handle_endtag(self, tag):
        if tag in ('style', 'script'):
            self.skip -= 1
        if tag == 'details':
            self.details_depth -= 1

    def handle_data(self, data):
        if not self.skip:
            self.text.append(data)
            if self.details_depth:
                self.refs.append(data)


class RenderTests(unittest.TestCase):
    def test_conservative_coverage_counts_and_human_review(self):
        data = report()
        data['cases'].extend([dict(case(), status='unknown'), dict(case(), status='partial')])
        text = ' '.join(Page(psr_report.render(data)).text)
        for phrase in ('EXPERIMENTAL', 'PARCIAL', 'revisão humana pendente',
                       'TODAS as interações disponíveis', data['objective'],
                       'Casos: 3', 'Janelas válidas: 1', 'Janelas com erro: 1',
                       'Janelas não processadas: 1', 'Desconhecido: 1', 'Parcial: 1',
                       'Resolução relatada: 1', 'Sem qualificação humana', 'Janela limitada',
                       'Saída inválida'):
            self.assertIn(phrase, text)
        self.assertNotIn('histórico completo', text.lower())
        for status in ('partial', 'error', 'not_processed', 'unknown'):
            data['scope'] = {'status': status}
            self.assertIn('PARCIAL', ' '.join(Page(psr_report.render(data)).text))
        empty = dict(report(), cases=[], windows=[], scope={})
        text = ' '.join(Page(psr_report.render(empty)).text)
        self.assertIn('Casos: 0', text)
        self.assertIn('Janelas válidas: 0', text)
        self.assertIn('Sem casos nesta seleção', text)
        self.assertIn('PARCIAL', text)

    def test_observed_latency_and_scope_flags_do_not_qualify_model(self):
        data = report()
        data['scope'].update(source_scope='Seleção sintética delimitada',
                             source_truncated=True, context_missing=True,
                             unprocessed_sources=2)
        data['models'][0].update(prompt_tokens=21, generated_tokens=8,
                                 accuracy=0.99, success_rate=100)
        text = ' '.join(Page(psr_report.render(data)).text)
        for phrase in ('modelo-sintético', '1.25', 'Latência observada',
                       'não comprova qualificação', 'Tokens de entrada', '21',
                       'Tokens gerados', '8', 'Seleção sintética delimitada',
                       'Fonte truncada', 'Contexto ausente', 'Fontes não processadas'):
            self.assertIn(phrase, text)
        self.assertNotIn('99%', text)
        self.assertNotIn('100%', text)
        self.assertNotIn('accuracy', text)
        self.assertNotIn('success_rate', text)

    def test_html_escapes_data_and_never_exports_raw_or_unknown_fields(self):
        attack = '<script src="https://example.invalid/a">alert(1)</script>&\"'
        data = report()
        data['objective'] = attack
        data['limitations'] = [attack]
        data['scope'].update(source_scope=attack, text='RAW-SCOPE-SENTINEL')
        data['cases'][0].update({key: attack for key in ('case_id', 'problem', 'solution', 'result')})
        for key in ('problem_event_ids', 'solution_event_ids', 'result_event_ids', 'session_ids'):
            data['cases'][0][key] = [attack]
        data['cases'][0].update(window_id=attack, text='RAW-CASE-SENTINEL',
                                 events=[{'text': 'RAW-EVENT-SENTINEL'}])
        data['windows'][0].update(window_id=attack, reason=attack, raw='RAW-WINDOW-SENTINEL')
        data['models'][0].update(model=attack, response='RAW-MODEL-SENTINEL')
        data['raw'] = 'RAW-REPORT-SENTINEL'
        html = psr_report.render(data)
        page = Page(html)
        self.assertNotIn(attack, html)
        self.assertIn('&lt;script', html)
        self.assertIn('&quot;', html)
        self.assertIn(attack, ' '.join(page.text))
        self.assertNotIn('RAW-', html)
        self.assertFalse(any(tag in ('script', 'link', 'img', 'iframe', 'object', 'embed')
                             for tag, _ in page.tags))
        self.assertFalse(any(key in ('src', 'href') or key.startswith('on')
                             for _, attrs in page.tags for key in attrs))
        self.assertIn('Janela de origem: ' + attack, ' '.join(page.refs))

    def test_unanchored_result_narrative_is_flagged_without_rewriting_draft(self):
        data=report()
        data['cases'][0].update(status='unknown',result='Hipótese de desfecho',result_event_ids=[])
        before=copy.deepcopy(data)
        text=' '.join(Page(psr_report.render(data)).text)
        self.assertIn('Resultado sem referência específica',text)
        self.assertIn('Hipótese de desfecho',text)
        self.assertEqual(data,before)

    def test_unassigned_coverage_is_explicit_without_counting_same_event_twice(self):
        data=report()
        data['windows'][0]['unassigned_event_ids']=['orphan1','orphan2']
        data['windows'][1]['unassigned_event_ids']=['orphan1']
        text=' '.join(Page(psr_report.render(data)).text)
        self.assertIn('Eventos com trecho não atribuído: 2',text)

    def test_portuguese_case_cards_and_collapsed_references(self):
        data = report()
        before = copy.deepcopy(data)
        html = psr_report.render(data)
        page = Page(html)
        text = ' '.join(page.text)
        self.assertIn(('html', {'lang': 'pt-BR'}), page.tags)
        self.assertEqual(sum(tag == 'article' for tag, _ in page.tags), 1)
        self.assertLess(text.index('Problema'), text.index('Solução'))
        self.assertLess(text.index('Solução'), text.index('Resultado'))
        for field in ('problem', 'solution', 'result'):
            self.assertIn(case()[field], text)
        for ref in ('c1', 'u1', 'a1', 't1', 'u2', 'sessão-sintética'):
            self.assertIn(ref, ' '.join(page.refs))
        self.assertTrue(all('open' not in attrs for tag, attrs in page.tags if tag == 'details'))
        self.assertEqual(data, before)
        self.assertEqual(html, psr_report.render(data))


if __name__ == '__main__':
    unittest.main()
