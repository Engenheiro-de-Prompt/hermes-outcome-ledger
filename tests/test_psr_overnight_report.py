"""Synthetic-only checks for the private overnight presentation."""
import importlib
import unittest


def renderer():
    return importlib.import_module("psr_overnight_report")


def fixture():
    return {
        "scope": {"since": "2026-11-26T00:00:00-03:00", "until": "2026-11-27T07:00:00-03:00",
                  "selected_sessions": ["s1"], "available_sessions": 4,
                  "selected_events": 12, "available_events": 30, "selected_chunks": 3,
                  "excluded_sessions": 3, "selection_policy": "Sessões inteiras por capacidade"},
        "state": "running", "coverage": {"map_done": 2, "map_total": 3,
                   "synthesis_done": 0, "synthesis_total": 1, "complete": False},
        "cases": [{"case_id": "c1", "session_ids": ["s1"], "problem": "Preparar uma entrega",
                   "solution": "Criou um rascunho", "result": "Entrega aceita (hipótese)",
                   "status": "partial", "problem_event_ids": ["e1"],
                   "solution_event_ids": ["e2"], "result_event_ids": [],
                   "limitations": ["Sem confirmação do usuário"]}],
        "validation": {"references_valid": True, "semantic_review": "local_model_provisional"},
        "profile": {"model": "modelo-sintético"}, "errors": ["Síntese pendente"],
    }


class ReportTests(unittest.TestCase):
    def test_unproved_result_is_separated_and_refs_are_auditable(self):
        module = renderer()
        for output in (module.render_html(fixture()), module.report_markdown(fixture())):
            self.assertIn("Resultado ainda não demonstrado", output)
            self.assertIn("Hipótese", output)
            self.assertIn("Entrega aceita (hipótese)", output)
            self.assertIn("e1", output)
            self.assertIn("s1", output)
            self.assertIn("Preparar uma entrega", output)
            self.assertIn("Criou um rascunho", output)
            self.assertIn("Ausência de confirmação não comprova fracasso", output)
            self.assertIn("Revisão humana pendente", output)

    def test_scope_progress_counts_and_provisional_semantics(self):
        module = renderer()
        for output in (module.render_html(fixture()), module.report_markdown(fixture())):
            for expected in ("2026-11-27T07:00:00-03:00", "America/Sao_Paulo",
                             "Sessões selecionadas: 1", "Sessões disponíveis: 4",
                             "Sessões excluídas: 3", "Eventos selecionados: 12",
                             "Eventos disponíveis: 30", "Janelas selecionadas: 3",
                             "Mapeamento: 2 / 3", "Síntese: 0 / 1",
                             "Ainda em execução ou incompleto", "Síntese pendente",
                             "não equivalem a resultados de negócio validados",
                             "sessões inteiras", "local_model_provisional", "modelo-sintético"):
                self.assertIn(expected, output)
            self.assertNotIn("taxa de sucesso", output.lower())

    def test_safe_counts_and_missing_values(self):
        module = renderer()
        for value, expected in ((None, None), (3, 3), (["a", "b"], 2), (-1, None), (True, None)):
            self.assertEqual(module.safe_count(value), expected)
        for report in ({}, None, {"scope": None, "coverage": None, "cases": None,
                                  "validation": None, "errors": None, "profile": None,
                                  "timing": None, "observations": None}):
            self.assertIn("Não informado", module.render_html(report))
            self.assertIn("Revisão humana pendente", module.report_markdown(report))

    def test_static_scripts_filters_no_network_and_no_transcript_export(self):
        from html.parser import HTMLParser
        import re
        module = renderer()
        class Inspector(HTMLParser):
            def __init__(self):
                super().__init__()
                self.tags = []
            def handle_starttag(self, tag, attrs):
                self.tags.append((tag, dict(attrs)))
        report = fixture()
        report["transcripts"] = "RAW_TRANSCRIPT_MUST_NOT_APPEAR"
        hostile = '</script><img src=x onerror="alert(1)"> & \' onmouseover=bad'
        for key in ("problem", "solution", "result", "case_id", "category"):
            report["cases"][0][key] = hostile
        report["scope"]["since"] = hostile
        report["observations"] = [hostile]
        report["errors"] = [hostile]
        report["profile"]["model"] = hostile
        output = module.render_html(report)
        parsed = Inspector()
        parsed.feed(output)
        self.assertNotIn("RAW_TRANSCRIPT_MUST_NOT_APPEAR", output)
        self.assertNotIn("<img", output)
        self.assertIn("&lt;/script&gt;", output)
        self.assertTrue(any(tag == "input" and attrs.get("type") == "search" for tag, attrs in parsed.tags))
        self.assertTrue(any(tag == "select" for tag, _ in parsed.tags))
        for tag, attrs in parsed.tags:
            self.assertFalse(set(attrs) & {"src", "href", "onerror", "onclick", "onmouseover"})
        scripts = re.findall(r"<script[^>]*>(.*?)</script>", output, re.S)
        self.assertEqual(len(scripts), 1)
        self.assertNotIn(hostile, scripts[0])
        self.assertNotRegex(scripts[0], r"fetch\s*\(|XMLHttpRequest|innerHTML|eval\s*\(")
        clean_scripts = re.findall(r"<script[^>]*>(.*?)</script>", module.render_html(fixture()), re.S)
        self.assertEqual(scripts, clean_scripts)
        self.assertIn("JSON", output)
        self.assertIn("viewport", output)
        self.assertIn("Content-Security-Policy", output)

    def test_status_counts_category_timeline_and_data_only_behavior_lens(self):
        module = renderer()
        report = fixture()
        case = report["cases"][0]
        case.update(category="Entrega", dates={"since": "2026-11-26T01:00", "until": "2026-11-26T02:00"})
        report["cases"] += [dict(case, case_id="c2", status="reported_resolved", result_event_ids=["e3"]),
                            dict(case, case_id="c3", status="unknown")]
        report["coverage"] = {"map_done": 3, "map_total": 3, "synthesis_done": 1,
                              "synthesis_total": 1, "complete": True}
        report["state"] = "complete"
        report["timing"] = {"elapsed_seconds": 120, "call_seconds": [10, 20],
                             "estimated_remaining_seconds": 0}
        report["errors"] = []
        for output in (module.render_html(report), module.report_markdown(report)):
            for label in module.STATUS.values():
                self.assertIn(label + ": 1", output)
            for expected in ("Entrega", "2026-11-26T01:00", "Lentes de comportamento",
                             "assertividade", "satisfação", "rubrica", "120", "10", "20",
                             "Processamento declarado completo"):
                self.assertIn(expected, output)
        report["coverage"]["map_done"] = 2
        self.assertIn("Ainda em execução ou incompleto", module.render_html(report))

    def test_completion_requires_terminal_state_and_no_errors(self):
        module = renderer()
        report = fixture()
        report["coverage"] = {"map_done": 3, "map_total": 3, "synthesis_done": 1,
                              "synthesis_total": 1, "complete": True}
        report["errors"] = []
        for state in (None, "stopped", "running", "failed"):
            report["state"] = state
            self.assertIn("Ainda em execução ou incompleto", module.report_markdown(report))
        report["state"] = "complete"
        report["errors"] = ["Falha sintética"]
        self.assertIn("Ainda em execução ou incompleto", module.report_markdown(report))

    def test_pure_allowlisted_projection_and_no_invented_categories(self):
        import copy
        import ast
        from pathlib import Path
        module = renderer()
        report = fixture()
        report["cases"][0].update(problem=None, solution=None, result=None, limitations=None,
                                  session_ids=None, status=None, source="sessão importada sintética")
        report["cases"].extend([None, "not-a-case"])
        original = copy.deepcopy(report)
        for output in (module.render_html(report), module.report_markdown(report)):
            self.assertIn("sessão importada sintética", output)
            self.assertNotIn("Categorias informadas", output)
        self.assertEqual(report, original)
        self.assertIsNotNone(module.__file__)
        tree = ast.parse(Path(str(module.__file__)).read_text())
        imports = {node.names[0].name.split('.')[0] for node in ast.walk(tree)
                   if isinstance(node, ast.Import)}
        imports |= {node.module.split('.')[0] for node in ast.walk(tree)
                    if isinstance(node, ast.ImportFrom) and node.module}
        self.assertLessEqual(imports, {"collections", "html", "json", "re"})
        calls = {node.func.id for node in ast.walk(tree)
                 if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        self.assertFalse(calls & {"open", "eval", "exec", "compile"})

    def test_markdown_does_not_emit_active_html_or_links(self):
        module = renderer()
        report = fixture()
        report["cases"][0]["problem"] = '<img src=x> [abrir](https://example.invalid)\n# título'
        output = module.report_markdown(report)
        self.assertNotIn("<img", output)
        self.assertNotIn("[abrir]", output)
        self.assertIn("&lt;img", output)

    def test_embedded_javascript_filters_status_and_search_in_node(self):
        import re
        import shutil
        import subprocess
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node não disponível; HTML estático ainda é testado")
        script = re.findall(r"<script[^>]*>(.*?)</script>", renderer().render_html(fixture()), re.S)[0]
        harness = """
const elements = {
  search: {value: '', addEventListener: function(name, fn) {this.listener = fn;}},
  status: {value: '', addEventListener: function(name, fn) {this.listener = fn;}},
  'visible-count': {textContent: ''}
};
const rows = [
  {dataset: {status: 'partial', search: 'Entrega S1 e1'}, hidden: false},
  {dataset: {status: 'unknown', search: 'Configuração S2 e2'}, hidden: false}
];
global.document = {
  getElementById: (id) => elements[id], querySelectorAll: () => rows
};
"""
        checks = """
function check(condition) {if (!condition) throw Error('Filtro incorreto');}
check(rows.every(row => !row.hidden));
elements.status.value = 'partial'; elements.status.listener();
check(!rows[0].hidden && rows[1].hidden);
elements.search.value = 'NÃO EXISTE'; elements.search.listener();
check(rows.every(row => row.hidden));
elements.status.value = ''; elements.search.value = 'CONFIGURAÇÃO';
elements.search.listener(); check(rows[0].hidden && !rows[1].hidden);
check(elements['visible-count'].textContent === '1 caso(s) visível(is)');
console.log('Filtros status + busca executados: OK');
"""
        result = subprocess.run([str(node), "-e", harness + script + checks],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("executados: OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
