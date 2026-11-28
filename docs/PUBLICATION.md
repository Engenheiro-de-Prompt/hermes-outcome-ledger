# Sanitização e publicação

Exportação por lista de arquivos, sem copiar `.git` da instalação de trabalho.

## Incluído

- Módulos Python, testes sintéticos, rubricas e exemplos artificiais.
- Guias públicos de uso, privacidade e contratos.
- CI Linux sem credenciais do usuário, permissões somente leitura e ações fixadas por hash.

## Excluído ou substituído

- Histórico Git e metadados de commits anteriores.
- Corpus, bancos, transcrições, áudio/vídeo, checkpoints, relatórios privados e recibos reais.
- Credenciais, configuração local e arquivos de ambiente.
- Registros internos de campanhas e relatórios de trabalho em `design/`.
- Utilitário de uma instalação que dependia de scripts externos privados.
- Endpoint original substituído por `https://api.example.invalid/v1` (placeholder).
- Caminhos da máquina de origem substituídos por configuração ou diretório do usuário atual.

O checkout de trabalho original permanece inalterado. Atualizações precisam ser exportadas e auditadas novamente: não publicar indiscriminadamente seu histórico privado.

## Verificar antes de publicar

```bash
python3 -B tools/check_publication.py
python3 -B tools/check_publication.py --staged
python3 -B -m unittest discover -s tests -q
git diff --cached --check
```

O scanner relata caminhos/linhas/regras, não conteúdo encontrado. Revisão inclui inventário e conteúdo, não somente extensões. Scanners e revisão reduzem risco, mas não provam ausência universal de informação sensível. Arquivos ignorados podem ser adicionados à força: audite também os blobs staged.

A distribuição não inclui acesso à API do proprietário e não concede automaticamente licença open-source.
