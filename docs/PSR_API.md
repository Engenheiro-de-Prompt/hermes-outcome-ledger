# Análise PSR via API

## Configuração

`psr_run.py analyze --transport openai` executa a interpretação no servidor dos modelos. O consumidor usa Python 3.11+, uma fonte SQLite Hermes autorizada e credencial CLIENT. A CLI PSR é Linux/POSIX; no Windows use WSL.

`https://api.example.invalid/v1` é **ilustrativo**. Substitua pela sua API. O projeto não distribui acesso ao servidor de origem, conta de provedor ou chave. Loopback (`http://127.0.0.1:8765/v1`, por exemplo) refere-se à máquina que executa o cliente; outra máquina exige o endereço real do servidor ou relay autorizado.

- Use ID de modelo literal do catálogo do servidor. Para manter um Gemma 12B, confirme pesos/quantização, alias e runtime; o nome sozinho não prova equivalência.
- Chave CLIENT por `--key-file` ou caminho em `HERMES_PSR_API_KEY_FILE`; nunca o valor da chave em argv ou commits.
- Arquivo privado, regular, do usuário, sem hardlink/symlink e modo `0600`. Nenhuma chave é carregada de configurações do Hermes/provedor como fallback.
- HTTPS remoto exige `--allow-relay` antes de ler a chave ou acessar a rede. Autorizações não são inferidas do histórico.

## Executar

```bash
python3 -B psr_run.py analyze \
  --db /CAMINHO/DO/PERFIL/state.db --session ID_EXATO_DA_SESSAO \
  --work /PASTA_PRIVADA_FORA_DO_CHECKOUT/psr-api-nova \
  --transport openai --base-url https://api.example.invalid/v1 \
  --key-file /CAMINHO_PRIVADO/client.key \
  --model ID_EXATO_DO_CATALOGO \
  --num-ctx 16384 --num-predict 800 --max-chars 6000 \
  --max-windows 3 --allow-relay
```

`--session` é repetível. Somente com autorização integral, substitua por `--all`. `--max-windows` limita trabalho desta execução, não elimina pendências. O limite de caracteres provoca divisão contabilizada, não corte silencioso.

Para continuar, repita o comando com a mesma fonte, pasta e perfil. Resultados confirmados não geram novas inferências. Não apague checkpoints para contornar falhas ou chamadas incertas. Troca de modelo/transporte exige campanha distinta e decisão explícita sobre eventual replay.

```bash
# Relatórios sem banco, chave ou inferência:
python3 -B psr_run.py report --work /PASTA_PRIVADA_FORA_DO_CHECKOUT/psr-api-nova
```

Saídas: `checkpoint.json`, `report.json`, `dashboard.html`, intenção de campanha e lock, fora do checkout. Não há publicação ou envio automático. A CLI lê SQLite; `ApiPSRClient.infer(events)` aceita eventos em memória, mas não fornece implicitamente importador JSON/ZIP.

## Contrato

- `POST /chat/completions`, modelo explícito, sem streaming, ferramentas ou fallback.
- Prompt, eventos serializados, schema e orçamento conservador do cliente `psr_model.py`.
- `response_format.type=json_schema`, temperatura 0, seed 17, `think:false`, `keep_alive:0`, contexto e limite de saída explícitos.
- Uma resposta assistant do modelo solicitado, `finish_reason=stop`, JSON estrito; truncamento, tool calls e campos duplicados são recusados.
- Referências precisam pertencer à janela e respeitar autoria. Alegação assistant não comprova resolução.
- HTTPS exige `Cache-Control: no-store` e `X-Relay-Content-Deleted: true`; loopback exige `no-store`. Ausência falha fechada.
- Sem proxies de ambiente, redirects, retries automáticos ou fila de ócio/48h.

Um endpoint OpenAI-compatible genérico **não basta**: precisa implementar também esse contrato de inferência e privacidade. HTTP local só admite o literal `127.0.0.1` nos caminhos validados pelo cliente.

## Contexto e qualidade

O adaptador aceita contexto **512 a 16384**; não reduz 32K silenciosamente. O padrão é **8192**; janelas maiores podem exigir 16K e são recusadas se não couberem. `--num-gpu` e `--num-thread` são recusados na API porque esse contrato não oferece overrides ao consumidor. Nativo 32K/GPU8 não é equivalente a API 16K. Contextos pequenos podem não comportar o próprio prompt e reserva de saída.

Timeout do cliente não amplia o prazo do servidor. O relay possui prazo próprio; o cliente compartilhado anuncia no máximo 120 segundos síncronos. Não há replay automático de inferências remotas incertas; `--recover-uncertain` e `--retry-errors` são recusados nesse transporte.

Testes verdes não comprovam qualidade do modelo, fidelidade integral nem funcionamento de uma segunda máquina. Valide semanticamente com dados autorizados no consumidor real.

## Privacidade e testes

Eventos e prompts ficam em memória; sínteses e referências persistidas também podem ser privadas. O cliente PSR não promete sanitizar todo segredo antes do envio. Revise fonte e destino. Headers de exclusão não auditam backups ou provedor; não há garantia de anonimização, ausência de swap, E2EE ou apagamento físico.

```bash
python3 -B -m unittest discover -s tests -p 'test_psr_api*.py' -v
python3 -B -m unittest discover -s tests -q
```

Testes usam fontes e HTTP sintéticos, não endpoint ou credenciais reais.
