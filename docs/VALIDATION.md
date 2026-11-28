# Validação reproduzível

Em Linux/POSIX, crie um ambiente isolado e instale as dependências de teste:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-test.txt
python3 -B -m unittest discover -s tests -q
python3 -B tools/check_publication.py
```

Os testes usam fontes, chaves e servidores HTTP sintéticos em loopback. Não leem históricos reais nem precisam de API externa. A cópia sanitizada passou **501 testes** localmente. O CI executa a validação em Linux/Python 3.11; consulte a conclusão associada ao commit publicado.

A CLI PSR exige Linux/POSIX. Não há promessa de suporte Windows nativo para todo o projeto.

Testes estruturais não homologam qualidade de modelo, cobertura de histórico real ou execução em segunda máquina. Registros de campanhas reais e recibos privados foram excluídos desta distribuição.
