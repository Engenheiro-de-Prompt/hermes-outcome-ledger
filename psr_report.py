"""Validação e relatório PSR puros; conteúdo histórico é dado, nunca código."""
from html import escape
import math


def _display(value):
    """Só escalares JSON; nunca invoca métodos de objetos fornecidos pelo chamador."""
    if value is None:
        return 'Não informado'
    if type(value) is bool:
        return 'Sim' if value else 'Não'
    if type(value) is float and not math.isfinite(value):
        raise ValueError('nonfinite_report_value')
    if type(value) not in (str, int, float):
        raise ValueError('invalid_report_scalar')
    return escape(str(value))


def render(report: dict) -> str:
    """Gera HTML sem I/O, a partir de sínteses derivadas, nunca de transcrições."""
    windows = report['windows']
    valid = sum(w['status'] in ('ok', 'valid') for w in windows)
    errors = sum(w['status'] in ('error', 'invalid', 'failed') for w in windows)
    unassigned = len({event_id for w in windows for event_id in w.get('unassigned_event_ids', [])})
    overview = ('<header><p class="badge">EXPERIMENTAL · PARCIAL · revisão humana pendente</p>'
                '<h1>Registro de problemas, soluções e resultados</h1>'
                '<p>Objetivo final: TODAS as interações disponíveis, não apenas esta seleção.</p>'
                '<p>' + escape(report['objective']) + '</p></header>'
                '<section><h2>Cobertura e leitura dos números</h2>'
                '<p>Casos: ' + str(len(report['cases'])) + '</p>'
                '<p>Eventos com trecho não atribuído: ' + str(unassigned) + '</p>'
                '<p>Janelas válidas: ' + str(valid) + '</p>'
                '<p>Janelas com erro: ' + str(errors) + '</p>'
                '<p>Janelas não processadas: ' + str(len(windows) - valid - errors) + '</p>'
                '<p>Validade da janela significa contrato aceito, não fidelidade semântica.</p>')
    labels = {'unknown': 'Desconhecido', 'partial': 'Parcial',
              'reported_resolved': 'Resolução relatada'}
    for status, label in labels.items():
        overview += '<p>' + label + ': ' + str(sum(
            c['status'] == status for c in report['cases'])) + '</p>'
    overview += ('<p>Fichas locais às janelas; não são uma contagem de demandas únicas '
                 'no histórico. Sem fusão automática por tema ou case_id.</p>')
    scope_labels = {'status': 'Estado da fonte', 'source_scope': 'Escopo declarado',
                    'partial': 'Fonte parcial', 'source_truncated': 'Fonte truncada',
                    'context_missing': 'Contexto ausente', 'unprocessed_sources': 'Fontes não processadas',
                    'source_errors': 'Erros de fonte', 'event_count': 'Eventos selecionados',
                    'session_count': 'Sessões selecionadas', 'imported_sessions': 'Sessões importadas',
                    'window_count': 'Janelas previstas', 'truncated': 'Truncamento',
                    'max_events': 'Limite de eventos', 'max_sessions': 'Limite de sessões',
                    'max_chars': 'Limite de caracteres', 'max_windows': 'Limite de janelas'}
    for field, label in scope_labels.items():
        if field in report['scope']:
            overview += '<p>' + label + ': ' + _display(report['scope'][field]) + '</p>'
    overview += '</section>'
    metrics = ('<section><h2>Modelos e observações de execução</h2>'
               '<p>Latência observada não comprova qualificação. Tempos e tokens descrevem '
               'somente esta execução; não medem acurácia ou resolução real.</p>')
    metric_labels = {'model': 'Modelo', 'model_id': 'Modelo', 'status': 'Estado da execução',
                     'elapsed_seconds': 'Latência observada (segundos)',
                     'load_seconds': 'Carregamento (segundos)', 'prompt_tokens': 'Tokens de entrada',
                     'generated_tokens': 'Tokens gerados', 'valid_windows': 'Janelas válidas',
                     'error_windows': 'Janelas com erro'}
    for model in report['models']:
        metrics += '<dl>'
        for field, label in metric_labels.items():
            if field in model:
                metrics += '<dt>' + label + '</dt><dd>' + _display(model[field]) + '</dd>'
        metrics += '</dl>'
    metrics += '</section>'
    cards = []
    for index, item in enumerate(report['cases'], 1):
        sections = ''.join('<h3>' + label + '</h3><p>' + escape(item[field]) + '</p>'
                           for field, label in (('problem', 'Problema'),
                                                ('solution', 'Solução'), ('result', 'Resultado')))
        if item['result'].strip() and not item.get('result_event_ids'):
            sections += ('<p class="badge">Resultado sem referência específica: '
                         'descrição provisória, revisar antes de usar como evidência.</p>')
        refs = '<p>Caso: ' + escape(item['case_id']) + '</p>'
        if 'window_id' in item:
            refs += '<p>Janela de origem: ' + escape(item['window_id']) + '</p>'
        for field, label in (('problem_event_ids', 'Pedido'),
                             ('solution_event_ids', 'Intervenção'),
                             ('result_event_ids', 'Resultado'), ('session_ids', 'Sessões')):
            refs += '<p>' + label + ': ' + ', '.join(escape(v) for v in item.get(field, [])) + '</p>'
        cards.append('<article><h2>Ficha ' + str(index) + '</h2><p>'
                     + labels.get(item['status'], 'Desconhecido') + ' · interpretação provisória</p>'
                     + sections + '<details><summary>IDs e referências</summary>'
                     + refs + '</details></article>')
    window_details = '<section><h2>Janelas de análise</h2>'
    for index, window in enumerate(windows, 1):
        window_details += ('<p>Janela ' + str(index) + ': ' + escape(window['status'])
                           + ' · Latência observada (segundos): ' + _display(window.get('elapsed_seconds'))
                           + (' — ' + escape(window['reason']) if window.get('reason') else '')
                           + '</p><details><summary>ID da janela</summary><p>'
                           + escape(window['window_id']) + '</p></details>')
    window_details += '</section>'
    limitations = list(report['limitations']) + list(report['scope'].get('limitations', []))
    limits = ('<section><h2>Limitações e revisão</h2><p>Cobertura restrita à seleção declarada. '
              'Fontes parciais, erros e itens não processados permanecem pendentes; '
              'a disponibilidade de todo o histórico não está comprovada.</p><ul>'
              + ''.join('<li>' + escape(value) + '</li>' for value in limitations) + '</ul></section>')
    return ('<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>Registro PSR</title><style>'
            '*{box-sizing:border-box}body{margin:0;background:#f2f5f9;color:#152438;'
            'font:16px/1.6 system-ui,sans-serif}main{max-width:920px;margin:auto;padding:24px}'
            'header,section,article{background:white;border:1px solid #d7e0eb;border-radius:14px;'
            'padding:24px;margin:0 0 20px;overflow-wrap:anywhere}header{border-top:6px solid #284f83}'
            'h1{font-size:1.9rem;line-height:1.2}h2{font-size:1.35rem;color:#284f83}'
            'h3{font-size:1rem;margin-bottom:4px}h3+p{margin-top:0}article{border-left:5px solid #758da9}'
            '.badge{font-size:.78rem;font-weight:750;color:#7e4d03;background:#fff4d6;'
            'display:inline-block;padding:6px 10px;border-radius:8px}details{font-size:.83rem;'
            'color:#46596d;background:#f5f7fa;padding:10px;border-radius:6px}summary{cursor:pointer}'
            'dt{font-weight:650}dd{margin:0 0 10px}li{margin:8px 0}'
            '@media(max-width:600px){main{padding:12px}header,section,article{padding:17px}h1{font-size:1.5rem}}'
            '</style></head><body><main>' + overview
            + (''.join(cards) if cards else '<p>Sem casos nesta seleção.</p>')
            + window_details + metrics + limits + '</main></body></html>')


_CASE_FIELDS = frozenset(('case_id', 'problem', 'solution', 'result', 'status',
                          'problem_event_ids', 'solution_event_ids', 'result_event_ids'))
_STATUSES = ('unknown', 'partial', 'reported_resolved')


def _identifier(value):
    if type(value) is not str or not value.strip():
        raise ValueError('invalid_identifier')


def _identifiers(value):
    if type(value) is not list:
        raise ValueError('invalid_reference_list')
    for entry in value:
        _identifier(entry)
    if len(set(value)) != len(value):
        raise ValueError('duplicate_reference')


def validate_cases(payload, events):
    """Normaliza dados JSON já decodificados; erros não repetem conteúdo privado.

    O parser JSON do chamador deve recusar chaves repetidas antes de construir dicts.
    IDs e evidências são locais à janela, não identidades globais de tarefas.
    """
    if type(payload) is not dict or set(payload) != {'cases', 'unassigned_event_ids'}:
        raise ValueError('invalid_payload_fields')
    if type(payload['cases']) is not list:
        raise ValueError('invalid_cases')
    _identifiers(payload['unassigned_event_ids'])
    if type(events) is not list:
        raise ValueError('invalid_events')
    identities = {}
    parts = set()
    for event in events:
        if type(event) is not dict or not {'event_id', 'session_id', 'role'} <= set(event):
            raise ValueError('invalid_event_fields')
        for field in ('event_id', 'session_id', 'role'):
            _identifier(event[field])
        if 'text' in event and type(event['text']) is not str:
            raise ValueError('invalid_event_text')
        part, total = event.get('part', 1), event.get('total_parts', 1)
        if type(part) is not int or type(total) is not int or not 1 <= part <= total:
            raise ValueError('invalid_event_part')
        identity = (event['session_id'], event['role'], total)
        event_id = event['event_id']
        if event_id in identities and identities[event_id] != identity:
            raise ValueError('conflicting_event_identity')
        if (event_id, part) in parts:
            raise ValueError('duplicate_event_part')
        identities[event_id] = identity
        parts.add((event_id, part))
    event_ids = set(identities)
    roles = {key: value[1] for key, value in identities.items()}
    unassigned = set(payload['unassigned_event_ids'])
    if not unassigned <= event_ids:
        raise ValueError('reference_outside_window')
    assigned = set()
    seen = set()
    normalized = []
    for item in payload['cases']:
        if type(item) is not dict or set(item) != _CASE_FIELDS:
            raise ValueError('invalid_case_fields')
        for field in ('case_id', 'problem', 'solution', 'result', 'status'):
            if type(item[field]) is not str:
                raise ValueError('invalid_case_text')
        _identifier(item['case_id'])
        _identifier(item['problem'])
        if item['case_id'] in seen:
            raise ValueError('duplicate_case_id')
        seen.add(item['case_id'])
        if item['status'] not in _STATUSES:
            raise ValueError('invalid_case_status')
        for field in ('problem_event_ids', 'solution_event_ids', 'result_event_ids'):
            _identifiers(item[field])
        result = {key: list(value) if isinstance(value, list) else value
                  for key, value in item.items()}
        refs = set(item['problem_event_ids'] + item['solution_event_ids']
                   + item['result_event_ids'])
        if not refs <= event_ids:
            raise ValueError('reference_outside_window')
        if not any(roles[ref] == 'user' for ref in item['problem_event_ids']):
            raise ValueError('problem_requires_user')
        if bool(item['solution'].strip()) != bool(item['solution_event_ids']):
            raise ValueError('claim_evidence_mismatch')
        if any(roles[ref] not in ('assistant', 'tool')
               for ref in item['solution_event_ids']):
            raise ValueError('solution_requires_assistant_or_tool')
        if item['status'] == 'reported_resolved':
            if not item['result'].strip() or not any(
                    roles[ref] in ('user', 'tool') for ref in item['result_event_ids']):
                raise ValueError('reported_resolution_requires_user_or_tool')
        assigned.update(refs)
        result['session_ids'] = sorted({e['session_id'] for e in events
                                        if e['event_id'] in refs})
        normalized.append(result)
    if assigned & unassigned:
        raise ValueError('assigned_and_unassigned')
    if assigned | unassigned != event_ids:
        raise ValueError('unaccounted_event')
    return normalized
