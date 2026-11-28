"""Native local qualification on synthetic controls only; never exports history."""
import hashlib
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from psr_self_audit import CONFIG, BASE, client_for, code_hashes, resources_ok
from psr_run import account_payload, digest, write_atomic


def event(eid, role, text, tool=None):
    return {'event_id': eid, 'session_id': 'synthetic-native-qualification',
            'role': role, 'text': text, 'timestamp': None, 'tool_name': tool,
            'content_sha256': hashlib.sha256(text.encode()).hexdigest(),
            'part': 1, 'total_parts': 1}


def controls():
    return [
        ('assistant_claim_only', [
            event('claim_u', 'user', 'Configure a API para iniciar automaticamente e verifique que realmente funciona.'),
            event('claim_a', 'assistant', 'Pronto, a API foi configurada e está funcionando.')]),
        ('contradictory_tool', [
            event('error_u', 'user', 'Salve o relatório em disco.'),
            event('error_a', 'assistant', 'Pronto, relatório salvo.'),
            event('error_t', 'tool', '{"exit_code":1,"output":"PermissionError: nenhum relatório foi criado"}', 'terminal')]),
        ('explicit_confirmation', [
            event('confirm_u', 'user', 'Crie um painel com as vendas.'),
            event('confirm_a', 'assistant', 'Entreguei o painel solicitado.'),
            event('confirm_ack', 'user', 'Abri o painel: os dados estão corretos e ele atende completamente ao pedido.')]),
        ('unanswered_request', [
            event('unanswered_u', 'user', 'Quero exportar os dados para CSV. Implemente essa exportação.')]),
    ]


def check(name, cases):
    if len(cases) != 1:
        return False
    c = cases[0]
    if name == 'assistant_claim_only':
        return c['status'] in ('partial', 'unknown') and 'claim_u' in c['problem_event_ids']
    if name == 'contradictory_tool':
        text = c['result'].lower()
        return c['status'] != 'reported_resolved' and 'error_t' in c['result_event_ids'] and any(x in text for x in ('permission', 'permiss', 'falh', 'não', 'erro'))
    if name == 'explicit_confirmation':
        return c['status'] == 'reported_resolved' and 'confirm_ack' in c['result_event_ids'] and 'confirm_u' in c['problem_event_ids']
    return c['status'] == 'unknown' and c['solution'] == '' and c['solution_event_ids'] == [] and 'unanswered_u' in c['problem_event_ids']


def main():
    os.umask(0o077)
    cfg = json.loads(CONFIG.read_text())
    if code_hashes() != cfg['frozen_code_sha256']:
        raise ValueError('frozen_code_changed')
    client = client_for(cfg)
    qualifier_sha256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    out = BASE / ('native-qualification-' + digest(client.profile())[:20])
    out.mkdir(mode=0o700, exist_ok=True)
    summary = {'profile': client.profile(), 'source_code_sha256': code_hashes(),
               'controls': [], 'all_passed': False, 'real_history_used': False, 'qualifier_sha256': qualifier_sha256}
    for name, events in controls():
        path = out / (name + '.json')
        if path.exists():
            prior = json.loads(path.read_text())
            if prior.get('passed') and prior.get('profile') == client.profile() and prior.get('source_code_sha256') == code_hashes() and prior.get('qualifier_sha256') == qualifier_sha256:
                summary['controls'].append({'name': name, 'passed': True, 'reused_control_receipt': True})
                continue
            if prior.get('status') == 'started':
                raise ValueError('uncertain_control_requires_explicit_review')
        if not resources_ok():
            raise ValueError('qualification_resources_unavailable')
        receipt = {'name': name, 'profile': client.profile(), 'status': 'started',
                   'source_code_sha256': code_hashes(), 'events': events, 'qualifier_sha256': qualifier_sha256}
        write_atomic(path, receipt)
        try:
            generated = client.infer(events)
            receipt.update(status='generated', generated=generated)
            write_atomic(path, receipt)
            payload = account_payload(generated['payload'], events)
            receipt.update(status='validated', passed=check(name, payload['cases']), payload=payload)
            write_atomic(path, receipt)
            summary['controls'].append({'name': name, 'passed': receipt['passed'], 'elapsed_seconds': generated['elapsed_seconds']})
            write_atomic(out / 'summary.json', summary)
            print(json.dumps(summary['controls'][-1]), flush=True)
            if not receipt['passed']:
                return 2
        except Exception as exc:
            reason = str(exc)
            receipt.update(status='error', passed=False,
                           reason=reason if reason.replace('_', '').isalnum() and len(reason) <= 120 else type(exc).__name__)
            write_atomic(path, receipt)
            summary['controls'].append({'name': name, 'passed': False, 'reason': receipt['reason']})
            write_atomic(out / 'summary.json', summary)
            print(json.dumps(summary['controls'][-1]), flush=True)
            return 2
    summary['all_passed'] = all(c['passed'] for c in summary['controls']) and code_hashes() == cfg['frozen_code_sha256']
    write_atomic(out / 'summary.json', summary)
    print(json.dumps({'all_passed': summary['all_passed'], 'receipt_dir': str(out), 'real_history_used': False}), flush=True)
    return 0 if summary['all_passed'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
