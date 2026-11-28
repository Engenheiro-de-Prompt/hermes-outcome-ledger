# Hermes Outcome Ledger

Organiza interações autorizadas com o Hermes em **Problema → Solução → Resultado (PSR)**, com referências auditáveis, resultados parciais e lacunas explícitas.

**Distribuição sanitizada:** código, documentação e exemplos sintéticos. Não inclui conversas, bancos, chaves, configurações de implantação, resultados privados ou histórico Git da instalação de origem.

## Recursos e limites

- SQLite somente leitura e divisão de eventos sem truncamento silencioso.
- Interpretação por Ollama ou API OpenAI-compatible com modelo explícito.
- Validação de JSON, referências e autoria: alegação do assistente não comprova resolução.
- Checkpoints privados e retomada sem repetir inferências confirmadas.
- Relatório JSON e dashboard HTML offline.

Fichas locais às janelas não equivalem à reconciliação integral de demandas entre sessões. Testes verdes não homologam qualidade semântica de um modelo.

## Requisitos

Python **3.11+**, Linux/POSIX; no Windows, usar WSL para a CLI PSR. O núcleo PSR usa a biblioteca padrão. O kit legado pode precisar dos dados IANA de `requirements-timezones.txt` em ambiente virtual. O consumidor não instala modelos ou serviços.

## Começar

```bash
git clone https://github.com/Engenheiro-de-Prompt/hermes-outcome-ledger.git
cd hermes-outcome-ledger
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-test.txt
python3 -B psr_run.py --help
python3 -B -m unittest discover -s tests -q
python3 -B tools/check_publication.py
```

### Modelo local

```bash
python3 -B psr_run.py inventory --db /CAMINHO/DO/PERFIL/state.db
python3 -B psr_run.py analyze \
  --db /CAMINHO/DO/PERFIL/state.db --session ID_DA_SESSAO \
  --work /PASTA_PRIVADA_FORA_DO_REPOSITORIO/campanha-local \
  --base-url http://127.0.0.1:11434 --model MODELO_INSTALADO \
  --num-ctx 16384 --max-windows 3
```

### API de modelos

```bash
python3 -B psr_run.py analyze \
  --db /CAMINHO/DO/PERFIL/state.db --session ID_DA_SESSAO \
  --work /PASTA_PRIVADA_FORA_DO_REPOSITORIO/campanha-api \
  --transport openai --base-url https://api.example.invalid/v1 \
  --key-file /CAMINHO_PRIVADO/client.key --model ID_EXATO_DO_CATALOGO \
  --num-ctx 16384 --num-predict 800 --max-chars 6000 \
  --max-windows 3 --allow-relay
```

**`api.example.invalid` é um placeholder, não um serviço fornecido pelo projeto.** Configure sua própria API e credencial CLIENT. O contrato inclui controles adicionais de privacidade: não é compatível indiscriminadamente com qualquer endpoint OpenAI. [Guia completo](docs/PSR_API.md).

## Documentação

- [Projeto e arquitetura](PROJECT.md)
- [Objetivo e limites](design/OBJECTIVE.md)
- [API PSR](docs/PSR_API.md)
- [Privacidade](docs/PRIVACY.md) e [segurança](SECURITY.md)
- [Sanitização e publicação](docs/PUBLICATION.md)
- [Validação reproduzível](docs/VALIDATION.md)
- [Kit legado: finalidade/feedback](docs/USAGE.md) e [extensão modular](docs/MODULAR.md)

O kit de finalidade/feedback foi preservado por compatibilidade e não substitui PSR. Módulos `psr_overnight*` e `psr_self_audit*` são experimentais, não iniciados automaticamente. Revise configurações, serviços e escopo antes de executar seus utilitários.

## Privacidade

Eventos, prompts e sínteses podem conter dados sensíveis. Autorize fonte e destino antes de enviar conteúdo à API. Headers de exclusão não comprovam apagamento físico ou ausência de backups. Mantenha fontes e resultados fora do repositório; nunca versione credenciais.

## Licença

Nenhuma licença open-source foi selecionada. Visibilidade pública não concede automaticamente uma licença de redistribuição ou modificação.
