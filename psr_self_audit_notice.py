"""Quiet, derived-artifact-only completion notice for an authorized local PSR run."""
import json
import os
from pathlib import Path

BASE=(Path.home() / '.local/share/hermes-outcome-ledger')


def compose(progress, dashboard):
    state=progress.get('state','')
    if state=='processing_complete_with_review_pending':
        return ('**Outcome Ledger: etapa automática encerrada; revisão ainda pendente.**\n\n'
                f"Recorte: {progress.get('event_count',0)} eventos. "
                f"Janelas interpretadas localmente: {progress.get('model_windows',0)}; "
                f"somente contabilizadas como não atribuídas: {progress.get('accounting_only_windows',0)}. "
                f"Erros: {progress.get('error_windows',0)}; pendentes: {progress.get('pending_windows',0)}.\n\n"
                'Isso não comprova interpretação de cada evidência, reconciliação entre conversas nem resolução das demandas. '
                'O dashboard mantém essas diferenças explícitas.\n\nMEDIA:'+str(dashboard))
    if state in ('blocked','completed_with_errors','processing_complete_with_errors'):
        return ('**Outcome Ledger: execução bloqueada; não concluída.**\n\n'
                f"Janelas ainda pendentes: {progress.get('pending_windows',0)}; "
                f"com erro: {progress.get('error_windows',0)}. "
                'Os resultados aceitos permanecem preservados. É necessária verificação do bloqueio antes da continuação.\n\n'
                'MEDIA:'+str(dashboard))
    return ''


def main():
    os.umask(0o077)
    active=BASE/'active-self-audit.json'
    if not active.exists():return
    config=json.loads(active.read_text())
    work=Path(config['work']).resolve(strict=True)
    if work.parent!=BASE.resolve(strict=True):raise ValueError('invalid_notice_artifact_root')
    path=work/'progress.json'
    if not path.exists():return
    progress=json.loads(path.read_text())
    dashboard=work/'dashboard-executivo.html'
    if not dashboard.is_file():return
    text=compose(progress,dashboard)
    if not text:return
    marker=work/'notice-emitted.json'
    key=progress['state']
    old=json.loads(marker.read_text()) if marker.exists() else {}
    if old.get('state')==key:return
    # Emission marker is NOT transport delivery confirmation.
    from psr_run import write_atomic
    write_atomic(marker,{'state':key,'transport_receipt_confirmed':False})
    print(text)


if __name__=='__main__':main()
