"""Experimental PSR coverage CLI. Explicit synthetic snapshots only; no API/profile access."""
import argparse
from collections import Counter
import hashlib
from html import escape
import json
import os
from pathlib import Path
import sys


def validate(data):
    def exact(value, keys):
        if not isinstance(value, dict) or set(value) != set(keys.split()):
            raise ValueError('invalid_fields')

    def identifier(value):
        if not isinstance(value, str) or not value.strip():
            raise ValueError('invalid_identifier')

    def array(value):
        if not isinstance(value, list):
            raise ValueError('invalid_array')

    exact(data, 'schema_version synthetic expected_sources sources')
    if type(data['schema_version']) is not int or data['schema_version'] != 1 or data['synthetic'] is not True:
        raise ValueError('synthetic_v1_required')
    array(data['expected_sources'])
    if not data['expected_sources']:
        raise ValueError('empty_scope')
    for name in data['expected_sources']:
        identifier(name)
    if len(set(data['expected_sources'])) != len(data['expected_sources']):
        raise ValueError('duplicate_expected_source')
    array(data['sources'])
    for source in data['sources']:
        exact(source, 'id expected_parts parts')
        identifier(source['id'])
        if type(source['expected_parts']) is not int or source['expected_parts'] < 1:
            raise ValueError('invalid_expected_parts')
        array(source['parts'])
        for part in source['parts']:
            exact(part, 'index events')
            if type(part['index']) is not int or not 1 <= part['index'] <= source['expected_parts']:
                raise ValueError('invalid_part_index')
            array(part['events'])
            for event in part['events']:
                exact(event, 'id session_id role text')
                identifier(event['id'])
                identifier(event['session_id'])
                if event['role'] not in ('user', 'assistant', 'tool') or not isinstance(event['text'], str):
                    raise ValueError('invalid_event')


def inventory(data):
    validate(data)
    catalog = []
    expected = set(data['expected_sources'])
    observed = {s['id'] for s in data['sources']}
    issues = [{'code': 'missing_source', 'source_id': name} for name in sorted(expected - observed)]
    issues.extend({'code': 'unexpected_source', 'source_id': name} for name in sorted(observed - expected))
    source_counts = Counter(s['id'] for s in data['sources'])
    issues.extend({'code': 'duplicate_source', 'source_id': name} for name, n in source_counts.items() if n > 1)
    parts_coverage = []
    for source_ordinal, source in enumerate(data['sources'], 1):
        present = {p['index'] for p in source['parts']}
        part_counts = Counter(p['index'] for p in source['parts'])
        issues.extend({'code': 'duplicate_part', 'source_id': source['id'], 'part': n}
                      for n, count in part_counts.items() if count > 1)
        wanted = set(range(1, source['expected_parts'] + 1))
        issues.extend({'code': 'missing_part', 'source_id': source['id'], 'part': n}
                      for n in sorted(wanted - present))
        parts_coverage.append({'source_id': source['id'], 'observed': len(present),
                               'expected': source['expected_parts']})
        for part_ordinal, part in sorted(enumerate(source['parts'], 1), key=lambda pair: pair[1]['index']):
            for position, event in enumerate(part['events'], 1):
                catalog.append({'source_id': source['id'], 'part': part['index'],
                                'source_ordinal': source_ordinal, 'part_ordinal': part_ordinal,
                                'session_id': event['session_id'], 'event_id': event['id'],
                                'position': position, 'role': event['role'],
                                'text_chars': len(event['text']),
                                'text_sha256': hashlib.sha256(event['text'].encode()).hexdigest()})
    seen = {}
    for event in catalog:
        key = (event['source_id'], event['session_id'], event['event_id'])
        signature = (event['role'], event['text_sha256'])
        if key in seen:
            issues.append({'code': 'repeated_identity' if seen[key] == signature else 'identity_conflict',
                           'source_id': key[0], 'session_id': key[1], 'event_id': key[2]})
        else:
            seen[key] = signature
    report = {'schema_version': 1, 'synthetic': True,
              'acquisition_status': 'partial' if issues else 'complete_for_declared_manifest',
              'source_coverage': {'observed': len(expected & observed), 'expected': len(expected)},
              'parts_coverage': parts_coverage,
              'psr_status': 'not_started', 'outcome_count': None,
              'events_by_role': dict(Counter(e['role'] for e in catalog)),
              'event_count': len(catalog), 'issues': issues}
    return catalog, report


def render(report, catalog):
    rows = ''.join('<tr>' + ''.join('<td>' + escape(str(event[k])) + '</td>'
                   for k in ('source_id', 'session_id', 'part', 'event_id', 'role', 'text_chars')) + '</tr>'
                   for event in catalog)
    role_labels = {'user': 'Usuário', 'assistant': 'Hermes', 'tool': 'Ferramentas'}
    roles = ' · '.join(role_labels[k] + ': ' + str(v) for k, v in report['events_by_role'].items())
    issue_labels = {'missing_source': 'Fonte ausente', 'missing_part': 'Parte ausente',
                    'unexpected_source': 'Fonte não prevista', 'duplicate_source': 'Fonte repetida',
                    'duplicate_part': 'Parte repetida', 'identity_conflict': 'Identidade com conteúdo divergente',
                    'repeated_identity': 'Identidade repetida; ocorrências preservadas'}
    issues = ''.join('<li><strong>' + issue_labels[i['code']] + '</strong>: ' + escape(i['source_id']) +
                     (' — parte ' + str(i['part']) if 'part' in i else '') +
                     '<details><summary>Referência técnica</summary><code>' +
                     escape(json.dumps(i, ensure_ascii=False)) + '</code></details></li>' for i in report['issues'])
    if not issues:
        issues = '<li>Sem lacunas detectadas no manifesto sintético declarado. Isso não comprova cobertura de todo o histórico.</li>'
    sources = report['source_coverage']
    coverage = str(sources['observed']) + ' de ' + str(sources['expected']) + ' fontes previstas presentes.'
    coverage += ''.join('<p>' + escape(p['source_id']) + ': ' + str(p['observed']) + ' de ' +
                        str(p['expected']) + ' partes previstas presentes.</p>' for p in report['parts_coverage'])
    status = 'PARCIAL — resolver lacunas antes de interpretar resultados.' if report['issues'] else 'Manifesto declarado coberto; análise PSR ainda pendente.'
    return '''<!doctype html><html lang="pt-BR"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Hermes Outcome Ledger — cobertura sintética</title>
<style>body{font:17px system-ui;line-height:1.6;background:#101827;color:#e8eef8;margin:0}
main{max-width:1100px;margin:auto;padding:32px}h1{line-height:1.2}section{background:#19273b;padding:24px;margin:22px 0;border-radius:14px}
.badge{color:#ffd883;font-weight:bold}table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:left;padding:9px;border-bottom:1px solid #53627a;overflow-wrap:anywhere}.scroll{overflow-x:auto}summary{cursor:pointer}code{overflow-wrap:anywhere}</style>
<main><p class="badge">SINTÉTICO · PARCIAL · análise PSR não iniciada</p>
<h1>Registro de Problemas, Soluções e Resultados</h1>
<p>Primeira fatia: antes de interpretar o histórico, tornar visíveis os eventos disponíveis e as lacunas.</p>
<section><h2>O que já é possível decidir</h2><p>Conferir se a aquisição atende ao manifesto declarado. Não é uma análise pessoal nem prova de que todas as suas conversas foram encontradas.</p>
<p>Demandas, soluções e resultados: <strong>ainda não analisados</strong>. Nenhum sucesso ou fracasso é inferido da contagem de mensagens.</p></section>
<section><h2>Cobertura de aquisição declarada</h2><p><strong>''' + status + '''</strong></p><div>''' + coverage + '''</div><p>Eventos físicos catalogados: ''' + str(report['event_count']) + '''</p><p>''' + roles + '''</p></section>
<section><h2>Lacunas e pendências</h2><ul>''' + issues + '''</ul></section>
<section><h2>Catálogo auditável</h2><p>Texto integral considerado no hash, sem copiar seu conteúdo para este painel. Não há deduplicação nem união automática de casos.</p>
<details><summary>Ver metadados dos eventos</summary><div class="scroll"><table><thead><tr><th>Fonte</th><th>Sessão</th><th>Parte</th><th>Evento</th><th>Papel</th><th>Caracteres</th></tr></thead><tbody>''' + rows + '''</tbody></table></div></details></section>
<section><h2>Limites desta demonstração</h2><p>Somente fixture sintética. Sem leitura de state.db, coleta SQLite/WAL, extração por IA, reconciliação entre sessões, ledger narrativo real ou qualificação semântica. Integridade não equivale a fidelidade. A data mais antiga disponível não comprova primeira instalação.</p></section></main></html>'''


def unique_fields(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError('duplicate_json_field')
        obj[key] = value
    return obj


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    coverage = commands.add_parser('coverage', help='Inventory an explicit synthetic v1 snapshot')
    coverage.add_argument('--input', type=Path, required=True)
    coverage.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        source_bytes = args.input.read_bytes()
        catalog, report = inventory(json.loads(source_bytes, object_pairs_hook=unique_fields))
        report['input_sha256'] = hashlib.sha256(source_bytes).hexdigest()
        html = render(report, catalog)
        out = args.output.resolve()
        out.mkdir(mode=0o700)
        for name, value in [('catalog.json', catalog), ('coverage.json', report)]:
            (out / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        (out / 'coverage.html').write_text(html, encoding='utf-8')
        print(json.dumps({'psr_status': report['psr_status'], 'acquisition_status': report['acquisition_status'],
                          'artifacts': {'dashboard_html': str(out / 'coverage.html'),
                                        'coverage_json': str(out / 'coverage.json'),
                                        'catalog_json': str(out / 'catalog.json')}}))
        return 1 if report['issues'] else 0
    except (OSError, ValueError, KeyError, TypeError):
        print('PSR coverage refused: invalid synthetic snapshot or unavailable new output directory.', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
