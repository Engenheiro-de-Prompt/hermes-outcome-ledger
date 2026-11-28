"""Private offline PSR presentation. Pure functions: no source, network or model access.

The caller persists the returned HTML/Markdown privately, beside its JSON report.
Only allowlisted summary fields are projected; raw transcripts are never exported.
"""
from collections import Counter
from html import escape
import json
import re


STATUS = {
    "reported_resolved": "Resultado relatado/com evidência, revisão local",
    "partial": "Avanço sem confirmação",
    "unknown": "Desfecho desconhecido",
}
CAUTION = "Ausência de confirmação não comprova fracasso. Revisão humana pendente."


def _text(value, default="Não informado"):
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, default=str)
    return str(value)


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _items(value):
    return value if isinstance(value, (list, tuple)) else ([] if value is None else [value])


def safe_count(value):
    """Normalize counts or selected-ID collections; unknown is not a measured zero."""
    if isinstance(value, (list, tuple, set, dict)):
        return len(value)
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _count(value):
    return _text(safe_count(value))


def _refs(value):
    return ", ".join(_text(item) for item in _items(value)) or "Sem referências"


def _cases(report):
    return [case for case in _items(report.get("cases")) if isinstance(case, dict)]


def _status(case):
    status = case.get("status")
    return status if isinstance(status, str) and status in STATUS else "unknown"


def _complete(report):
    coverage = _mapping(report.get("coverage"))
    if coverage.get("complete") is not True or _items(report.get("errors")):
        return False
    if report.get("state") not in ("complete", "completed", "done"):
        return False
    for prefix in ("map", "synthesis"):
        done, total = (safe_count(coverage.get(prefix + suffix)) for suffix in ("_done", "_total"))
        if done is None or total is None or done != total:
            return False
    return True


def _overview(report):
    scope = _mapping(report.get("scope"))
    coverage = _mapping(report.get("coverage"))
    timing = _mapping(report.get("timing"))
    validation = _mapping(report.get("validation"))
    profile = _mapping(report.get("profile"))
    cases = _cases(report)
    counts = Counter(_status(case) for case in cases)
    resultless = sum(not _items(case.get("result_event_ids")) for case in cases)
    sections = [
        ("Leitura executiva", [
            "Cada ficha representa um pedido ou subpedido identificado: preserva pequenas demandas e ganhos parciais, sem reduzir a análise a erros.",
            f"Casos sintetizados: {len(cases)}",
            *[f"{label}: {counts[key]}" for key, label in STATUS.items()],
            "Contagens por rótulo do modelo, não certificações de êxito. Referências indicam rastreabilidade, não fidelidade semântica.",
            "Janelas processadas não equivalem a resultados de negócio validados.", CAUTION]),
        ("Escopo e seleção", [
            f"De: {_text(scope.get('since'))}", f"Até: {_text(scope.get('until'))}",
            "Referência temporal: America/Sao_Paulo; horários e offsets preservados como recebidos, sem conversão implícita.",
            "Seleção de sessões inteiras por capacidade; a seleção é um recorte, não todo o histórico. Sessões excluídas ficam fora desta análise.",
            f"Política informada: {_text(scope.get('selection_policy'))}",
            f"Sessões disponíveis: {_count(scope.get('available_sessions'))}",
            f"Sessões selecionadas: {_count(scope.get('selected_sessions'))}",
            f"Sessões excluídas: {_count(scope.get('excluded_sessions'))}",
            f"Eventos disponíveis: {_count(scope.get('available_events'))}",
            f"Eventos selecionados: {_count(scope.get('selected_events'))}",
            f"Janelas selecionadas: {_count(scope.get('selected_chunks'))}",
            "Disponível não significa selecionado; selecionado não significa processado. Quantidade de eventos processados não é inferida de janelas."]),
        ("Progresso e execução", [
            "Processamento declarado completo" if _complete(report) else "Ainda em execução ou incompleto",
            f"Estado informado: {_text(report.get('state'))}",
            f"Mapeamento: {_count(coverage.get('map_done'))} / {_count(coverage.get('map_total'))}",
            f"Síntese: {_count(coverage.get('synthesis_done'))} / {_count(coverage.get('synthesis_total'))}",
            f"Completude declarada: {_text(coverage.get('complete'))}",
            f"Tempo decorrido (s): {_text(timing.get('elapsed_seconds'))}",
            f"Duração das chamadas (s): {_text(timing.get('call_seconds'))}",
            f"Tempo restante estimado (s): {_text(timing.get('estimated_remaining_seconds'))}",
            "Estimativa não é compromisso de término; pendências e erros impedem afirmar conclusão integral."]),
        ("Lentes de comportamento • derivadas das fichas", [
            f"Avanços sem confirmação registrados: {counts['partial']}",
            f"Casos sem referência de resultado: {resultless}",
            "Essas lentes descrevem somente os casos apresentados, não a personalidade do usuário ou a qualidade global do agente.",
            "Sem rubrica específica, não calculamos assertividade nem satisfação. Não há benchmark externo nesta análise."]),
        ("Validação e proveniência", [
            f"Modelo declarado: {_text(profile.get('model'))}",
            f"Referências válidas (declaração do pipeline): {_text(validation.get('references_valid'))}",
            f"Revisão semântica declarada: {_text(validation.get('semantic_review'))}",
            "Interpretação local provisória; revisão humana pendente mesmo quando a validação estrutural é positiva.",
            "IDs de casos, sessões e eventos são consultáveis nos campos cases do JSON privado que acompanha este HTML; não há transcrições embutidas."]),
    ]
    categories = Counter(_text(case['category']) for case in cases if case.get('category'))
    if categories:
        sections.append(("Categorias informadas • sem inferência de clusters", [
            *[f"{category}: {count}" for category, count in sorted(categories.items())],
            "Somente casos com campo category; agrupamento não comprova que sejam a mesma demanda."]))
    sections.append(("Observações informadas", [_text(item) for item in _items(report.get('observations'))]
                     or ["Nenhuma observação informada."]))
    sections.append(("Erros e pendências", [_text(item) for item in _items(report.get('errors'))]
                     or ["Nenhum erro informado; isso não comprova completude."]))
    return sections


def _case_fields(case):
    fields = [
        ("Origem • sessões", _refs(case.get("session_ids"))),
        ("Problema / o que pediu", _text(case.get("problem"))),
        ("Referências do pedido", _refs(case.get("problem_event_ids"))),
        ("Solução / o que fez", _text(case.get("solution"))),
        ("Referências da solução", _refs(case.get("solution_event_ids"))),
    ]
    if _items(case.get("result_event_ids")):
        fields.append(("Resultado / o que demonstrou (interpretação provisória)", _text(case.get("result"))))
    else:
        fields.append(("Resultado", "Resultado ainda não demonstrado"))
    fields.extend([
        ("Referências do resultado", _refs(case.get("result_event_ids"))),
        ("Limitações", _refs(case.get("limitations")) if _items(case.get("limitations"))
         else "Não informadas; ausência de ressalvas não comprova validade."),
    ])
    for key, label in (("source", "Fonte informada"), ("origin", "Origem informada"),
                       ("category", "Categoria informada"), ("dates", "Linha do tempo • datas informadas")):
        if case.get(key) is not None:
            fields.append((label, _text(case[key])))
    return fields


def _md(value):
    """Escape supplied HTML and Markdown syntax, including Telegram-style links."""
    value = escape(_text(value), quote=True)
    for char in "\\`*[]":
        value = value.replace(char, "\\" + char)
    # Intraword underscores are literal in Markdown (IDs and model names).
    value = re.sub(r"(?<!\w)_|_(?!\w)", r"\\_", value)
    value = value.replace("\n", " ").replace("\r", " ")
    return re.sub(r"^(\s*)([-+#])", r"\1\\\2", value)


def report_markdown(report: dict) -> str:
    """Portuguese plain Markdown handoff; never represents inference as certification."""
    report = _mapping(report)
    lines = ["# PSR • Balanço da análise", CAUTION]
    # Titles and fixed labels are controlled locally; supplied content is escaped.
    for title, paragraphs in _overview(report):
        lines.append("## " + title)
        lines.extend(_md(paragraph) for paragraph in paragraphs)
    for case in _cases(report):
        lines.extend(["## Caso " + _md(case.get("case_id")), STATUS[_status(case)]])
        lines.extend(f"{label}: {_md(value)}" for label, value in _case_fields(case))
        if not _items(case.get("result_event_ids")) and case.get("result"):
            lines.append("Hipótese (não comprovada): " + _md(case['result']))
    if not _cases(report):
        lines.append("Nenhum caso disponível; não significa ausência de pedidos ou resultados.")
    return "\n\n".join(lines)


_CSS = """
:root{color-scheme:light;--ink:#18313c;--muted:#526c76;--paper:#f3f6f5;--line:#d9e4e4}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.65 system-ui,sans-serif}
main{max-width:1180px;margin:auto;padding:32px 22px 64px}header{background:#123d49;color:#fff;padding:36px;border-radius:24px}
.eyebrow{font-size:.8rem;letter-spacing:.14em;text-transform:uppercase;color:#b1e7db}h1{font-size:clamp(2rem,5vw,3.4rem);line-height:1.12;margin:16px 0}
h2{font-size:1.35rem;line-height:1.35}p{margin:.65em 0;white-space:pre-wrap;overflow-wrap:anywhere}.notice{padding:16px 20px;border-left:5px solid #d0a34a;background:#fff4d9;border-radius:8px;margin:22px 0}
.overview,.cases{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:18px;margin:24px 0}
section.panel,article{background:#fff;border:1px solid var(--line);border-radius:18px;padding:24px;box-shadow:0 5px 20px #123d4905}
.panel p{font-size:.94rem;color:var(--muted)}.panel:first-child{border-top:5px solid #238c78}.filters{display:flex;gap:16px;flex-wrap:wrap;align-items:end;background:#e4eeec;padding:20px;border-radius:14px}
label{display:grid;gap:5px;flex:1;min-width:210px}input,select{width:100%;font:inherit;padding:10px;border:1px solid #92aaa9;border-radius:8px;background:white;color:var(--ink)}
.badge{display:inline-block;font-size:.86rem;background:#e7f2f0;padding:5px 11px;border-radius:9px}article[data-status=unknown] .badge{background:#eef0f3}article[data-status=partial] .badge{background:#fff3d9}
dt{font-weight:650;font-size:.9rem;margin-top:16px}dd{margin:4px 0;overflow-wrap:anywhere;white-space:pre-wrap}details{background:#f5f3ec;padding:12px;border-radius:10px;margin-top:18px}summary{cursor:pointer;font-weight:600}
[hidden]{display:none!important}footer{color:var(--muted);font-size:.9rem;margin-top:30px}#visible-count{min-width:150px}
@media(max-width:720px){main{padding:16px 12px 40px}.overview,.cases{grid-template-columns:1fr}header{padding:24px}article,section.panel{padding:20px}}
@media print{body{background:white}.filters{display:none}main{max-width:none}.overview,.cases{display:block}section.panel,article{break-inside:avoid;margin:15px 0;box-shadow:none}}
"""
_JS = """
'use strict';
const search = document.getElementById('search');
const status = document.getElementById('status');
const cards = Array.from(document.querySelectorAll('article[data-status]'));
function filterCases() {
  const query = search.value.toLocaleLowerCase('pt-BR');
  let visible = 0;
  for (const card of cards) {
    const match = (!status.value || card.dataset.status === status.value) &&
      card.dataset.search.toLocaleLowerCase('pt-BR').includes(query);
    card.hidden = !match;
    if (match) visible += 1;
  }
  document.getElementById('visible-count').textContent = visible + ' caso(s) visível(is)';
}
search.addEventListener('input', filterCases);
status.addEventListener('change', filterCases);
filterCases();
"""


def render_html(report: dict) -> str:
    """Return responsive self-contained HTML. No dynamic data enters script content."""
    report = _mapping(report)
    out = ['<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width, initial-scale=1">',
           '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
           'style-src \'unsafe-inline\'; script-src \'unsafe-inline\'; connect-src \'none\'; '
           'img-src \'none\'; base-uri \'none\'; form-action \'none\'">',
           '<meta name="referrer" content="no-referrer">',
           '<title>PSR • Balanço da análise</title><style>', _CSS, '</style></head><body><main>',
           '<header><div class="eyebrow">Privado • offline • interpretação local</div>',
           '<h1>Do pedido à evidência</h1><p>Balanço PSR · demandas, intervenções e desfechos</p>',
           '<p>O que foi pedido, o que foi feito e o que está demonstrado — com lacunas à vista.</p></header>',
           '<div class="notice">', escape(CAUTION), '</div><div class="overview">']
    for title, paragraphs in _overview(report):
        out.extend(['<section class="panel"><h2>', escape(title), '</h2>'])
        out.extend('<p>' + escape(paragraph) + '</p>' for paragraph in paragraphs)
        out.append('</section>')
    out.extend(['</div><h2>Fichas de pedidos e subpedidos</h2>',
                '<div class="filters"><label>Buscar texto ou ID',
                '<input id="search" type="search" placeholder="Pedido, solução, evento, sessão…"></label>',
                '<label>Filtrar por status<select id="status"><option value="">Todos os status</option>'])
    out.extend(f'<option value="{key}">{escape(label)}</option>' for key, label in STATUS.items())
    out.append('</select></label><p id="visible-count" role="status" aria-live="polite"></p></div><div class="cases">')
    for case in _cases(report):
        fields = _case_fields(case)
        search = ' '.join([_text(case.get('case_id')), STATUS[_status(case)], *[value for _, value in fields],
                           _text(case.get('result'), '')])
        out.extend([f'<article data-status="{_status(case)}" data-search="{escape(search, quote=True)}">',
                    '<h2>Caso ', escape(_text(case.get('case_id'))), '</h2>',
                    '<p class="badge">', escape(STATUS[_status(case)]), '</p><dl>'])
        for label, value in fields:
            out.extend(['<dt>', escape(label), '</dt><dd>', escape(value), '</dd>'])
        out.append('</dl>')
        if not _items(case.get('result_event_ids')) and case.get('result'):
            out.extend(['<details><summary>Hipótese (não comprovada)</summary><p>',
                        escape(_text(case['result'])), '</p></details>'])
        out.append('</article>')
    if not _cases(report):
        out.append('<p>Nenhum caso disponível; não significa ausência de pedidos ou resultados.</p>')
    out.extend(['</div><footer>Documento privado, autocontido e sem conexões de rede. ',
                'Consulte as referências no JSON privado original. Não contém transcrições. ',
                escape(CAUTION), '</footer></main><script>', _JS, '</script></body></html>'])
    return ''.join(out)
