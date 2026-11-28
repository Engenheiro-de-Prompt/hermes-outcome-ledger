"""Durable private self-audit orchestration; no transcript exports or remote inference.

The deterministic no-user rule only accounts for evidence. It does NOT interpret
or reconcile that evidence with an earlier request, and is reported separately.
"""
import argparse
from collections import Counter
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from html import escape
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time
import uuid

from psr_model import OllamaClient
from psr_run import analyze, frozen_windows, source_watermark, write_atomic, write_text_atomic
from psr_run import campaign_lock, checked_path, safe_output, campaign_marker, read_checkpoint, report_only, digest

ROOT = Path(__file__).resolve().parent
BASE = (Path.home() / '.local/share/hermes-outcome-ledger')
DB = (Path.home() / '.hermes/state.db')
CONFIG = BASE / 'active-self-audit.json'
CODE = ('psr_run.py', 'psr_model.py', 'psr_source.py', 'psr_report.py', 'psr_self_audit.py')


class AuditClient(OllamaClient):
    session_origins = None
    reuse_sources = None

    def confirmed_reuse_sources(self):
        return getattr(self, 'reuse_sources', None) or []

    def validate_reused_payload(self, payload, events):
        """Additional citation checks only; core owns normal payload validation.

        Reuse must never normalize IDs, repair references or rewrite a narrative.
        """
        roles = {e['event_id']: e['role'] for e in events}
        if type(payload) is not dict or type(payload.get('cases')) is not list:
            raise ValueError('invalid_reused_payload')
        for case in payload['cases']:
            if type(case) is not dict:
                raise ValueError('invalid_reused_payload')
            for field, allowed in (('problem_event_ids', ('user',)),
                                   ('solution_event_ids', ('assistant', 'tool'))):
                refs = case.get(field)
                if (type(refs) is not list or
                        (field == 'problem_event_ids' and not refs) or
                        any(type(ref) is not str or roles.get(ref) not in allowed for ref in refs)):
                    raise ValueError('invalid_reused_citation_role')
            if case.get('status') == 'reported_resolved':
                refs = case.get('result_event_ids')
                result = case.get('result')
                if (type(result) is not str or not result.strip() or
                        type(refs) is not list or not refs or
                        any(type(ref) is not str or roles.get(ref) not in ('user', 'tool') for ref in refs)):
                    raise ValueError('reported_resolution_requires_user_or_tool')

    def order_windows(self, plan):
        origins = self.session_origins or {}
        def priority(meta):
            sources = [origins.get(s) for s in meta['session_ids']]
            if sources and all(s == 'telegram' for s in sources):
                return 0
            if sources and all(s == 'subagent' for s in sources):
                return 2
            return 1
        return sorted(plan, key=priority)

    def _build_payload(self, events):
        payload = super()._build_payload(events)
        policy = ('\nREGRA DO INVENTÁRIO NESTA EXECUÇÃO: emita unassigned_event_ids como []. '
                  'O complemento será calculado pelo inventário. Cite somente eventos realmente pertinentes, '
                  'não force referências para completar cobertura. O pedido inicial não confirma seu próprio atendimento. '
                  'Não conclua fracasso geral pela ausência de fechamento nesta janela. Sem resultado demonstrado '
                  'neste recorte, deixe result e result_event_ids vazios; o restante do histórico pode conter continuação.\n')
        if 'messages' in payload:
            payload['messages'][0]['content'] += policy
        elif 'prompt' in payload:
            payload['prompt'] = payload['prompt'].replace('<|im_end|>', policy + '<|im_end|>', 1)
        schema = payload['format'] = deepcopy(payload['format'])
        template = schema['properties']['cases']['items']
        ids = lambda roles: list(dict.fromkeys(
            e['event_id'] for e in events if e['role'] in roles))
        variants = []
        for status in ('unknown', 'partial', 'reported_resolved'):
            for has_solution in (False, True):
                variant = deepcopy(template)
                fields = variant['properties']
                fields['status']['enum'] = [status]
                fields['problem_event_ids']['items']['enum'] = ids(('user',))
                fields['problem_event_ids']['minItems'] = 1
                fields['solution_event_ids']['items']['enum'] = ids(('assistant', 'tool'))
                if has_solution:
                    # Ollama's native regex converter rejects the equivalent \S pattern;
                    # minLength is portable and the domain validator retains the strip guard.
                    fields['solution'].update(minLength=1)
                    fields['solution_event_ids']['minItems'] = 1
                else:
                    fields['solution']['enum'] = ['']
                    fields['solution_event_ids']['maxItems'] = 0
                fields['result_event_ids']['items']['enum'] = (
                    ids(('user', 'tool')) if status == 'reported_resolved'
                    else list(dict.fromkeys(e['event_id'] for e in events)))
                if status == 'reported_resolved':
                    fields['result'].update(minLength=1)
                    fields['result_event_ids']['minItems'] = 1
                variants.append(variant)
        schema['properties']['cases']['items'] = {'anyOf': variants}
        schema['properties']['unassigned_event_ids']['maxItems'] = 0
        return payload

    def profile(self):
        return {**super().profile(), 'accounting_policy': 'no-user-no-inference-v1',
                'inference_citation_policy': 'citation-policy-v2',
                'case_id_policy': 'ordinal-only-v1',
                'inventory_reference_policy': 'derive-unassigned-v1',
                'native_schema_compatibility': 'portable-anyof-no-regex-v1',
                'confirmed_reuse_sources_sha256': digest(self.confirmed_reuse_sources()),
                'processing_order_policy': 'telegram-cli-aux-v1'}

    def accounting_only(self, events):
        if not any(e['role'] == 'user' for e in events):
            return {'payload': {'cases': [], 'unassigned_event_ids': list(dict.fromkeys(e['event_id'] for e in events))},
                    'processing_mode': 'accounting_only',
                    'elapsed_seconds': 0, 'load_seconds': 0, 'prompt_tokens': 0, 'generated_tokens': 0}
        return None

    def infer(self, events):
        accounting = self.accounting_only(events)
        if accounting is not None:
            return accounting
        generated = deepcopy(super().infer(events))
        payload = generated.get('payload')
        if type(payload) is dict and type(payload.get('cases')) is list:
            for ordinal, case in enumerate(payload['cases'], 1):
                if type(case) is dict:
                    case['case_id'] = f'c{ordinal}'
        return generated


def client_for(config):
    client = AuditClient(config['base_url'], config['model'], timeout=300,
                         num_ctx=config['num_ctx'], num_predict=config['num_predict'],
                         num_gpu=config['num_gpu'], num_thread=config['num_thread'])
    client.session_origins = config.get('source_metadata', {}).get('session_origins', {})
    client.reuse_sources = deepcopy(config.get('reuse_sources', []))
    return client


def collect_reuse_sources(prior):
    """Collect only private sibling checkpoint identities, never open a corpus."""
    base = checked_path(BASE, directory=True)
    sources, seen = [], set()
    work_value = prior.get('work') if prior else None
    while work_value is not None:
        if type(work_value) is not str or not work_value:
            raise ValueError('invalid_reuse_work')
        work = checked_path(work_value, directory=True)
        if work.parent != base or not work.is_dir():
            raise ValueError('reuse_requires_private_sibling')
        if work in seen:
            raise ValueError('reuse_chain_cycle')
        seen.add(work)
        if work.stat().st_uid != os.getuid() or work.stat().st_mode & 0o077:
            raise ValueError('reuse_requires_private_sibling')
        checkpoint = checked_path(work / 'checkpoint.json')
        manifest = checked_path(work / 'source-manifest.json')
        for artifact in (checkpoint, manifest):
            info = artifact.stat()
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError('reuse_requires_private_artifact')
        state = read_checkpoint(checkpoint)
        metadata = json.loads(manifest.read_text())
        if (metadata.get('work') != str(work) or
                metadata.get('checkpoint_contract') != state['contract']):
            reusable = any(row.get('status') == 'ok' and row.get('processing_mode') in
                           ('local_model', 'validated_reuse') for row in state['results'].values())
            if reusable:
                raise ValueError('reuse_manifest_contract_mismatch')
            # A zero-confirmation legacy experiment cannot supply cached evidence.
            # Preserve it, but do not promote an incompatible manifest to a source.
            work_value = metadata.get('prior_work_preserved')
            continue
        sources.append({'work': str(work), 'contract': state['contract'],
                        'checkpoint_sha256': hashlib.sha256(checkpoint.read_bytes()).hexdigest()})
        work_value = metadata.get('prior_work_preserved')
    return sources


def code_hashes():
    return {f: hashlib.sha256((ROOT / f).read_bytes()).hexdigest() for f in CODE}


def source_metadata(watermark):
    from psr_source import _snapshot, _columns, _TIMESTAMP_SQL
    with _snapshot(DB) as conn:
        roles = dict(conn.execute('SELECT role,count(*) FROM messages WHERE id<=? GROUP BY role', (watermark,)))
        origins = dict(conn.execute('SELECT DISTINCT s.id,s.source FROM sessions s JOIN messages m ON s.id=m.session_id WHERE m.id<=?', (watermark,)))
        sources = [dict(zip(('source', 'sessions', 'user_role_events'), row)) for row in conn.execute(
            "SELECT s.source,count(DISTINCT s.id),sum(CASE WHEN m.role='user' THEN 1 ELSE 0 END) FROM sessions s JOIN messages m ON s.id=m.session_id WHERE m.id<=? GROUP BY s.source", (watermark,))]
        dates = conn.execute(f"SELECT datetime(min({_TIMESTAMP_SQL}),'unixepoch'),datetime(max({_TIMESTAMP_SQL}),'unixepoch') FROM messages WHERE id<=?", (watermark,)).fetchone() if 'timestamp' in _columns(conn, 'messages') else (None, None)
        return {'roles': roles, 'sources': sources, 'session_origins': origins,
                'imported_prefix_sessions': sum(s.startswith('iso2_') for s in origins), 'range_utc': dates}



def case_origin(case, origins):
    sources = [origins.get(s) for s in case.get('session_ids', [])]
    if sources and all(s == 'subagent' for s in sources):
        return 'auxiliary'
    if sources and all(s == 'telegram' for s in sources):
        return 'registered'
    return 'indeterminate'


def summarize(report, config):
    counts = Counter(w['status'] for w in report['windows'])
    deterministic = sum(w.get('status') == 'ok' and w.get('processing_mode') == 'accounting_only' for w in report['windows'])
    modeled = sum(w.get('status') == 'ok' and w.get('processing_mode') == 'local_model' for w in report['windows'])
    reused = sum(w.get('status') == 'ok' and w.get('processing_mode') == 'validated_reuse' for w in report['windows'])
    origins = config['source_metadata']['session_origins']
    direct = [c for c in report['cases'] if case_origin(c, origins) == 'registered']
    return {'planned_windows': len(report['windows']), 'accepted_windows': counts['ok'],
            'model_windows': modeled, 'accounting_only_windows': deterministic,
            'reused_windows': reused,
            'unmarked_processing_windows': counts['ok'] - modeled - deterministic - reused,
            'error_windows': counts['error'], 'pending_windows': counts['pending'], 'uncertain_windows': counts['started'],
            'window_local_cases': len(report['cases']), 'direct_conversation_cases': len(direct),
            'auxiliary_cases': sum(case_origin(c, origins) == 'auxiliary' for c in report['cases']),
            'indeterminate_authorship_cases': sum(case_origin(c, origins) == 'indeterminate' for c in report['cases']),
            'direct_statuses': dict(Counter(c['status'] for c in direct)),
            'unassigned_events': len({v for w in report['windows'] for v in w.get('unassigned_event_ids', [])}),
            'event_count': report['scope']['event_count'], 'session_count': report['scope']['session_count'],
            'watermark': report['scope']['watermark'], 'semantically_complete': False,
            'attempted_windows': counts['ok'] + counts['error'] + counts['started'],
            'all_planned_accepted': counts['ok'] == len(report['windows']),
            'completed_with_errors': counts['error'] > 0 and counts['pending'] == 0 and counts['started'] == 0,
            'all_planned_attempted': counts['pending'] == 0 and counts['started'] == 0}


def executive_html(report, config, summary):
    h = lambda x: escape(str(x), quote=True)
    sources = ''.join('<tr><td>' + h(row['source']) + '</td><td>' + h(row['sessions']) + '</td><td>' + h(row['user_role_events']) + '</td></tr>' for row in config['source_metadata']['sources'])
    metrics = [('Eventos no recorte congelado', summary['event_count']), ('Sessões', summary['session_count']),
               ('Sessões importadas iso2_', config['source_metadata']['imported_prefix_sessions']),
               ('Janelas planejadas', summary['planned_windows']), ('Janelas interpretadas pelo modelo', summary['model_windows']),
               ('Janelas reutilizadas com validação', summary['reused_windows']),
               ('Janelas somente contabilizadas', summary['accounting_only_windows']), ('Janelas pendentes', summary['pending_windows']),
               ('Janelas aceitas sem marcador de processamento conhecido', summary['unmarked_processing_windows']),
               ('Janelas com erro', summary['error_windows']), ('Chamadas incertas', summary['uncertain_windows']),
               ('Fichas de conversas registradas', summary['direct_conversation_cases']), ('Fichas de trabalho auxiliar', summary['auxiliary_cases']),
               ('Fichas de autoria indeterminada', summary['indeterminate_authorship_cases']),
               ('Janelas tentadas', summary['attempted_windows']), ('Janelas aceitas', summary['accepted_windows']),
               ('Todas tentadas (não significa aceitas)', summary['all_planned_attempted']),
               ('Todas aceitas estruturalmente', summary['all_planned_accepted']),
               ('Concluída com erros', summary['completed_with_errors']),
               ('Estado operacional', summary.get('state', 'unknown')), ('Motivo', summary.get('reason') or 'nenhum'),
               ('Atualização UTC', summary.get('updated_utc', 'indisponível'))]
    cards = ''.join('<div class="metric"><strong>' + h(v) + '</strong><span>' + h(k) + '</span></div>' for k, v in metrics)
    labels = {'unknown': 'Desconhecido', 'partial': 'Parcial', 'reported_resolved': 'Resolução relatada com referência'}
    cases = []
    origins = config['source_metadata']['session_origins']
    for case in report['cases']:
        origin_label = {'auxiliary': 'Trabalho auxiliar · não é pedido direto seu', 'registered': 'Conversa registrada · origem telegram', 'indeterminate': 'Autoria indeterminada'}[case_origin(case, origins)]
        refs = ''.join('<p>' + h(label) + ': ' + h(', '.join(case.get(field, []))) + '</p>' for label, field in [('Pedido', 'problem_event_ids'), ('Intervenção', 'solution_event_ids'), ('Resultado', 'result_event_ids'), ('Sessão', 'session_ids')])
        cases.append('<article><p class="badge">' + h(origin_label) + '</p><h2>' + h(case['problem']) + '</h2><p><strong>Estado:</strong> ' + h(labels[case['status']]) + '</p><h3>Solução / intervenções</h3><p>' + h(case['solution']) + '</p><h3>Resultado</h3><p>' + (h(case['result']) if case['result_event_ids'] else 'Ainda não demonstrado neste recorte.') + '</p>' + ('<p class="warning">Resultado sem referência específica: não usar como prova.</p><details><summary>Hipótese não comprovada do extrator</summary><p>' + h(case['result']) + '</p></details>' if case['result'].strip() and not case['result_event_ids'] else '') + '<details><summary>Referências auditáveis</summary>' + refs + '<p>' + h(case['case_id']) + '</p></details></article>')
    return '''<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Atlas — autoanálise PSR</title><style>*{box-sizing:border-box}body{margin:0;background:#eef2f7;color:#17283d;font:16px/1.6 system-ui}main{max-width:1100px;margin:auto;padding:24px}header,section,article{padding:24px;margin-bottom:20px;border:1px solid #d2dce8;border-radius:14px;background:white;overflow-wrap:anywhere}header{border-top:6px solid #345688}h1{line-height:1.2}h2{font-size:1.3rem;color:#274b7c}h3{font-size:1rem}.badge,.warning{padding:8px;background:#fff1cb;color:#6b4500;border-radius:8px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px}.metric{padding:14px;background:#f1f5fa;border-radius:9px}.metric strong{display:block;font-size:1.7rem}.metric span{display:block}table{width:100%;border-collapse:collapse}th,td{text-align:left;border-bottom:1px solid #dce3ed;padding:9px}details{background:#f2f5f9;padding:12px;font-size:.85rem}@media(max-width:600px){main{padding:10px}header,section,article{padding:16px}.grid{grid-template-columns:1fr 1fr}.metric strong{font-size:1.4rem}}</style></head><body><main><header><p class="badge">AUTOANÁLISE REAL · PARCIAL · REVISÃO HUMANA PENDENTE</p><h1>Atlas: o que você pediu, o que eu fiz e o que ficou demonstrado</h1><p>Objetivo: todo o histórico autorizado disponível do principal e das importações iso2_. Não é uma análise de satisfação nem um placar de erros.</p><p>Primeira e última data disponíveis (UTC): ''' + h(' → '.join(str(date) if date is not None else 'data indisponível' for date in config['source_metadata']['range_utc'])) + '''.</p><p>O limite congelado exclui mensagens posteriores; ausência de histórico apagado não é comprovada.</p></header><section><h2>Cobertura e progresso</h2><div class="grid">''' + cards + '''</div><p class="warning">Contabilizado não significa interpretado. Janelas sem mensagem user recebem somente inventário sem nova inferência. Seus resultados e intervenções podem pertencer a pedidos de janelas anteriores: a reconciliação permanece pendente.</p></section><section><h2>De quem são as entradas</h2><table><thead><tr><th>Origem</th><th>Sessões</th><th>Eventos de papel user</th></tr></thead><tbody>''' + sources + '''</tbody></table><p>Entradas de subagentes são trabalho auxiliar do assistente, não pedidos humanos. CLI também pode conter automação; origem não prova autoria humana.</p></section><section><h2>Como avaliar meu comportamento</h2><ul><li>Separe intenção, tentativa, entrega e efeito verificado.</li><li>Meu “pronto” não comprova sucesso. Compare referências de resultado com as alegações.</li><li>Preserve conquistas e avanços parciais, não apenas correções e falhas.</li><li>Sem resultado referenciado, considere desconhecido; silêncio não é aprovação.</li><li>Fichas locais às janelas não são demandas únicas; sem fusão automática por tema.</li></ul><p>As interpretações são produzidas localmente, sem ferramentas ou autoridade para executar instruções históricas. Sínteses podem conter erro ou omissão: não foram homologadas por você.</p></section>''' + (''.join(cases) if cases else '<section><h2>Fichas</h2><p>Nenhuma interpretação aceita ainda. Não há resultado semântico a anunciar.</p></section>') + '''<section><h2>Limitações e pendências</h2><p>Recuperação incerta local: at-least-once, nunca exactly-once; recover_uncertain e retry_errors autorizam replay local sem ferramentas, com até 3 tentativas totais por janela. Pausa de recursos encerra a invocação e requer retomada explícita. Reconciliação entre janelas e sessões, deduplicação de cópias comprovadas e revisão de fidelidade ainda são necessárias. O registro mais antigo disponível não prova o início de todas as conversas. Fonte bruta não é incluída neste HTML. Uma janela com erro permanece explícita; não é convertida em caso bem-sucedido.</p></section></main></body></html>'''


def save_view(report, config, state='running', reason=None):
    work = Path(config['work'])
    summary = summarize(report, config)
    summary.update(state=state, updated_utc=datetime.now(timezone.utc).isoformat(), reason=reason)
    write_atomic(work / 'progress.json', summary)
    write_text_atomic(work / 'dashboard-executivo.html', executive_html(report, config, summary))
    return summary


@contextmanager
def coordinator_lock():
    base = checked_path(BASE, directory=True)
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    with campaign_lock(base / 'self-audit-coordinator'):
        yield


def initialize():
    with coordinator_lock():
        return _initialize()


def _initialize():
    before = code_hashes()
    # Preserve previous campaigns. A new contract/profile never rewrites their checkpoints.
    prior = json.loads(CONFIG.read_text()) if CONFIG.exists() else None
    reuse_sources = collect_reuse_sources(prior)
    work = BASE / ('self-audit-local-v2-' + uuid.uuid4().hex)
    config = {'work': str(work), 'base_url': 'http://127.0.0.1:11435', 'model': 'gemma-4-12b-qat-isolated:latest',
              'num_ctx': 32768, 'num_predict': 2400, 'num_gpu': 8, 'num_thread': 4, 'max_chars': 14000,
              'prior_work_preserved': prior.get('work') if prior else None,
              'reuse_sources': reuse_sources,
              'recovery_policy': 'local_tool_free_at_least_once',
              'recover_uncertain': True, 'retry_errors': True, 'retry_attempts': 3,
              'resource_pause_policy': 'persist_exit75_systemd_retry60s_errors_exit2_stop'}
    client = client_for(config)
    # No source text is saved. Reject profiles whose actual serialized request exceeds budget.
    watermark = source_watermark(DB)
    for limit in (14000, 10000, 7000, 4000):
        violations = 0
        with closing(frozen_windows(DB, None, limit, watermark)) as windows:
            for window in windows:
                if not any(e['role'] == 'user' for e in window['events']):
                    continue
                try:
                    client.validate_context(window['events'])
                except ValueError as exc:
                    if str(exc) != 'local_context_budget_exceeded':
                        raise
                    violations += 1
        if violations == 0:
            config['max_chars'] = limit
            break
    else:
        raise ValueError('no_safe_full_source_profile')
    report = analyze(DB, work, client, max_windows=0, max_chars=config['max_chars'])
    # Recheck the final frozen plan boundary if append happened during budget planning.
    with closing(frozen_windows(DB, None, config['max_chars'], report['scope']['watermark'])) as windows:
        for window in windows:
            if any(e['role'] == 'user' for e in window['events']):
                client.validate_context(window['events'])
    config['source_metadata'] = source_metadata(report['scope']['watermark'])
    if code_hashes() != before:
        raise ValueError('frozen_code_changed_during_initialization')
    config['frozen_code_sha256'] = before
    config['checkpoint_contract'] = read_checkpoint(work / 'checkpoint.json')['contract']
    config['source_watermark'] = report['scope']['watermark']
    write_atomic(work / 'source-manifest.json', config)
    summary = save_view(report, config, 'initialized')
    write_atomic(CONFIG, config)
    return summary


def resources_ok():
    import shutil
    if shutil.disk_usage(BASE).free < 512 * 1024 * 1024:
        return False
    values = dict(line.split(':', 1) for line in Path('/proc/meminfo').read_text().splitlines())
    available_kib = int(values['MemAvailable'].split()[0])
    if available_kib < 3 * 1024 * 1024:
        return False
    result = subprocess.run(['nvidia-smi', '--query-gpu=memory.free', '--format=csv,noheader,nounits'], capture_output=True, text=True, timeout=5)
    return result.returncode == 0 and int(result.stdout.splitlines()[0]) >= 3200


def persisted_report(config):
    """Completion is derived from validated durable intent/checkpoint, never progress."""
    work = safe_output(Path(config['work']))
    if code_hashes() != config['frozen_code_sha256']:
        raise ValueError('frozen_code_changed')
    with campaign_lock(work):
        marker = campaign_marker(work)
        state = read_checkpoint(work / 'checkpoint.json')
        sessions = state['scope']['selected_sessions']
        contract = digest({'policy': 'source_accounting_v2', 'plan': state['plan'],
                           'profile': state['profile'], 'max_chars': config['max_chars'],
                           'watermark': state['watermark'], 'source_path': str(DB.absolute()),
                           'sessions': sorted(sessions) if sessions is not None else None})
        if (marker is None or marker['contract'] != state['contract']
                or contract != state['contract']
                or state['contract'] != config['checkpoint_contract']
                or state['profile'] != client_for(config).profile()
                or state['watermark'] != config['source_watermark']):
            raise ValueError('campaign_state_lost_or_invalid')
    return report_only(work)


def operational_view(report, config):
    summary = summarize(report, config)
    # Fail closed on EVERY remaining inference/contract error, including future
    # transport codes. A terminal error must not advance through pending windows.
    if summary['error_windows']:
        state = 'completed_with_errors' if summary['completed_with_errors'] else 'blocked'
        return save_view(report, config, state, 'inference_or_case_contract_error')
    state = 'processing_complete_with_review_pending' if summary['all_planned_accepted'] else 'running'
    return save_view(report, config, state)


def run_batch(config, limit=16):
    with coordinator_lock():
        return _run_batch(config, limit)


def _run_batch(config, limit=16):
    previous = persisted_report(config)
    summary = summarize(previous, config)
    if summary['error_windows'] or summary['all_planned_accepted']:
        return operational_view(previous, config)
    report = analyze(DB, Path(config['work']), client_for(config), max_windows=limit, max_chars=config['max_chars'],
                     recover_uncertain=config['recover_uncertain'], retry_errors=config['retry_errors'],
                     retry_attempts=config['retry_attempts'])
    if code_hashes() != config['frozen_code_sha256']:
        raise ValueError('frozen_code_changed')
    return operational_view(report, config)


def blocked_view(config, reason):
    """Best effort durable sanitized failure, even when checkpoint is unavailable."""
    try:
        return save_view(persisted_report(config), config, 'blocked', reason)
    except Exception:
        summary = {'state': 'blocked', 'reason': reason,
                   'updated_utc': datetime.now(timezone.utc).isoformat(),
                   'all_planned_attempted': False, 'all_planned_accepted': False,
                   'semantically_complete': False, 'coverage_valid': False}
        try:
            work = safe_output(Path(config['work']))
            write_atomic(work / 'progress.json', summary)
            write_text_atomic(work / 'dashboard-executivo.html',
                              '<!doctype html><meta charset="utf-8"><h1>blocked</h1><p>' +
                              escape(reason) + '</p><p>' + escape(summary['updated_utc']) + '</p>')
        except Exception:
            summary['persistence_failed'] = True
        return summary


def _main_locked(args, config):
    work = safe_output(Path(config['work']))
    while True:
        report = persisted_report(config)
        summary = summarize(report, config)
        if summary['error_windows'] or summary['all_planned_accepted']:
            progress = operational_view(report, config)
            print(json.dumps(progress), flush=True)
            return 2 if summary['error_windows'] else 0
        if args.command == 'status':
            # Projection may preserve a pause annotation, but never authorizes
            # completion/replay: validated checkpoint above owns all counts.
            progress_path = work / 'progress.json'
            previous = json.loads(progress_path.read_text()) if progress_path.exists() else {}
            if (previous.get('state') == 'paused_resources' and previous.get('reason') in
                    ('insufficient_ram_or_vram', 'resource_probe_unavailable_or_invalid')):
                print(json.dumps(save_view(report, config, 'paused_resources', previous['reason'])), flush=True)
                return 2
            print(json.dumps(operational_view(report, config)), flush=True)
            return 1
        try:
            available = resources_ok()
            reason = 'insufficient_ram_vram_or_disk'
        except Exception:
            # No subprocess output or exception strings may reach artifacts.
            available = False
            reason = 'resource_probe_unavailable_or_invalid'
        if not available:
            progress = save_view(report, config, 'paused_resources', reason)
            print(json.dumps(progress), flush=True)
            return 75 if args.command == 'run' else 2  # run is restartable after resource recovery
        progress = _run_batch(config, args.max_windows)
        print(json.dumps(progress), flush=True)
        if progress['error_windows'] or progress['state'] in ('blocked', 'completed_with_errors'):
            return 2
        if progress['all_planned_accepted']:
            return 0
        if args.command == 'step' or args.max_windows == 0:
            return 1  # incomplete, not operational success


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('initialize', 'step', 'run', 'status'))
    parser.add_argument('--max-windows', type=int, default=16)
    args = parser.parse_args()
    import os
    os.umask(0o077)
    config = None
    try:
        with coordinator_lock():
            if args.command == 'initialize':
                print(json.dumps(_initialize()), flush=True)
                return 0
            config = json.loads(checked_path(CONFIG).read_text())
            try:
                return _main_locked(args, config)
            except Exception:
                print(json.dumps(blocked_view(config, 'source_profile_runtime_or_persistence_check')), flush=True)
                return 2
    except Exception:
        # Do not project outside the lock (a different coordinator owns it).
        print(json.dumps({'state': 'blocked', 'reason': 'coordinator_or_configuration_unavailable'}), flush=True)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
