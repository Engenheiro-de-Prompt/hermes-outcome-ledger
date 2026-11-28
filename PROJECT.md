# Projeto — Hermes Outcome Ledger

Objetivo: organizar todo o histórico **disponível e autorizado** em pedidos e subpedidos com Problema → Solução → Resultado, preservando avanços parciais, conquistas, tentativas e desconhecidos. [Contrato de objetivo](design/OBJECTIVE.md).

## Arquitetura

- `psr_source.py`: SQLite somente leitura, eventos, partes, referências e hashes.
- `psr_model.py`: prompt, schema e orçamento conservador de contexto para Ollama.
- `psr_api.py`: transporte API explícito, consentimento e envelope fechado.
- `psr_run.py`: planejamento, checkpoint, retomada e relatório sem nova inferência.
- `psr_report.py`: validação semântica de referências e HTML offline.
- `psr_cli.py`: camada sintética de cobertura, não a CLI principal de análise real.

## Execução

Consultar [README](README.md) e [API PSR](docs/PSR_API.md). Selecionar explicitamente uma sessão ou `--all`; não presumir autorização sobre outros perfis. Fonte, modelo, transporte e parâmetros identificam a campanha. Não trocar perfil em um checkpoint existente.

## Definição de conclusão

Inventário, amostra, JSON válido, HTTP 200 ou testes passando não provam interpretação integral. Conclusão exige cobertura declarada, referências verificáveis, reconciliação entre janelas e revisão de fidelidade. Não transformar silêncio ou alegação do assistente em sucesso.

## Distribuição

Esta cópia não inclui histórico Git anterior, dados privados, credenciais ou registros de campanhas. O endpoint público de exemplo é fictício. [Política de publicação](docs/PUBLICATION.md).
