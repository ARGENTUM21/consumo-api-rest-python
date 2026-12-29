# Consumo de API REST em Python

![Consumo de API REST](docs/capa.svg)

![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12-blue) [![testes](https://github.com/ARGENTUM21/consumo-api-rest-python/actions/workflows/testes.yml/badge.svg)](https://github.com/ARGENTUM21/consumo-api-rest-python/actions/workflows/testes.yml) ![licença MIT](https://img.shields.io/badge/licen%C3%A7a-MIT-green) ![testes](https://img.shields.io/badge/testes-26%20testes-brightgreen)

Script que busca a cotação USD/BRL numa API pública
([AwesomeAPI](https://docs.awesomeapi.com.br/api-de-moedas), sem chave),
trata erros — com retry e backoff nas falhas transitórias — e salva o
histórico em **CSV e SQLite**.

Projeto de estudo/portfólio: o esqueleto de uma integração típica —
buscar → validar → persistir — do tipo que uso em automações e projetos
freelance. Sou desenvolvedor Python (ADS, Estácio), de Aracaju/SE, focado
em automação de processos, APIs e IA aplicada.

## Como rodar

```bash
pip install -r requirements.txt
python cotacao.py               # USD-BRL
python cotacao.py --par EUR-BRL # outro par (formato AAA-BBB)
```

Saída (valores ilustrativos):

```text
USD-BRL: compra R$ 5.4321 | venda R$ 5.4330 | variação +0.35%
Salvo em cotacoes.csv e cotacoes.db
```

Cada execução acrescenta uma linha ao CSV e um registro ao SQLite, então
rodar em agendamento (cron/Agendador de Tarefas) monta um histórico.

### JSON, histórico e logs

```bash
python cotacao.py --json         # imprime só o JSON da cotação (e salva)
python cotacao.py --historico 5  # últimas 5 do SQLite, sem chamar a API
python cotacao.py --verbose      # logs detalhados, incl. as repetições
python cotacao.py --help         # todas as opções (--par/--csv/--db/...)
```

`--json` imprime apenas o JSON no stdout (pronto para outro programa
consumir); a cotação continua sendo salva em CSV/SQLite:

```json
{
  "par": "USD-BRL",
  "compra": 5.4321,
  "venda": 5.433,
  "maxima": 5.45,
  "minima": 5.41,
  "variacao_pct": 0.35,
  "coletado_em": "2026-12-19T10:00:00+00:00"
}
```

`--historico N` lista as últimas N cotações já salvas, da mais recente
para a mais antiga, sem nenhuma chamada de rede. Se o banco ainda não
existir, o script avisa e pede para rodar uma coleta primeiro:

```text
$ python cotacao.py --historico 3
2026-12-19T10:00:00+00:00  USD-BRL: compra R$ 5.4321 | venda R$ 5.4330 | variação +0.35%
2026-12-18T10:00:00+00:00  USD-BRL: compra R$ 5.4100 | venda R$ 5.4110 | variação +0.12%
```

Combinando `--historico N --json`, o histórico sai como lista JSON.

## O que o script faz

1. Valida o formato do par (`AAA-BBB`, ex.: `USD-BRL`; minúsculas são
   normalizadas) antes de qualquer chamada de rede;
2. Chama a API com timeout e `raise_for_status()`;
3. **Retry com backoff:** erro de rede/timeout ou HTTP 5xx é repetido até
   3 vezes, esperando 0,5s, depois 1s (dobra a cada tentativa). Erro
   HTTP 4xx — ex.: par inexistente — **não** é repetido, porque repetir
   não mudaria a resposta. Cada repetição é registrada em log
   (`--verbose` mostra os detalhes);
4. Converte erro de rede, HTTP ou resposta inesperada numa exceção própria
   (`ErroCotacao`) com mensagem clara e código de saída 1;
5. Normaliza os campos (`bid`/`ask`/`high`/`low`/`pctChange`) para números;
6. Persiste em CSV (com cabeçalho só na primeira vez) e em SQLite, e sabe
   reler o histórico do SQLite (`ler_historico`) sem chamar a API.

## API REST (FastAPI)

Além de consumir API, o projeto também **expõe** uma: CRUD de itens com
autenticação JWT, reaproveitando o `buscar_cotacao` no endpoint
`/cotacao`. Banco via SQLAlchemy: Postgres pela variável `DATABASE_URL`
(produção/Docker) e SQLite como fallback local/testes.

```bash
pip install -r requirements-api.txt
export JWT_SECRET="troque-por-um-segredo-forte"
uvicorn api.main:app --reload   # docs interativas em http://localhost:8000/docs
```

Ou tudo de uma vez (API + Postgres, com healthcheck):

```bash
JWT_SECRET=um-segredo-longo docker compose up --build
```

| Método | Rota | Descrição |
|---|---|---|
| `GET` | `/health` | saúde do serviço (público) |
| `POST` | `/auth/register` | cadastra usuário (`email`/`senha`) |
| `POST` | `/auth/login` | devolve o JWT (`access_token`) |
| `GET`/`POST` | `/itens` | lista/cria itens do usuário logado |
| `GET`/`PUT`/`DELETE` | `/itens/{id}` | lê/atualiza/remove (item de outro dono → 404) |
| `GET` | `/cotacao?par=USD-BRL` | cotação via `cotacao.buscar_cotacao` (erro → 502) |

Rotas de itens/cotação exigem `Authorization: Bearer <token>`. Senhas são
guardadas com PBKDF2-HMAC (biblioteca padrão); a API recusa subir sem `JWT_SECRET`
definido no ambiente. Testes da API (TestClient + SQLite em
memória, cotação mockada por injeção de dependência):

```bash
python -m pytest api/ -v
```

## Testes

```bash
pip install -r requirements.txt -r requirements-api.txt
python -m pytest -q
```

São **26 testes** (18 do script + 8 da API), todos sem rede: usam uma sessão falsa (a espera do
retry também é injetada, então nenhum teste dorme de verdade). Cobrem
resposta ok, erro de rede, erro HTTP, resposta inválida, retry que
depois funciona (rede e 5xx), retry que esgota as tentativas, 4xx sem
repetição, par inválido/minúsculo, persistência em CSV/SQLite, leitura
do histórico (incl. banco inexistente) e a CLI (`--json`, `--historico`,
par inválido).

## Estrutura

```text
consumo-api-rest-python/
├── cotacao.py                  # CLI + buscar_cotacao/salvar_*/ler_historico
├── test_cotacao.py             # 18 testes (unittest, sem rede)
├── api/main.py                 # FastAPI: CRUD itens + JWT + /cotacao
├── api/test_api.py             # 8 testes (pytest + TestClient)
├── requirements.txt            # requests>=2.31
├── requirements-api.txt        # fastapi/uvicorn/sqlalchemy/PyJWT/psycopg
├── Dockerfile                  # imagem da API (usuário não-root, healthcheck)
├── docker-compose.yml          # api + postgres:16 (volume + healthcheck)
├── pyproject.toml              # pacote v1.1.0, comando `cotacao`
├── LICENSE                     # MIT
└── README.md
```

Instalando o pacote (`pip install .`), o mesmo script vira o comando
`cotacao` no terminal.

## Stack

Python · requests · SQLite (biblioteca padrão) · FastAPI · SQLAlchemy ·
PostgreSQL · JWT (PyJWT) · Docker

## Licença

MIT — veja [LICENSE](LICENSE).
