"""Consumo de API REST pública: cotação USD/BRL (AwesomeAPI, sem chave).

Busca a cotação atual do dólar, trata erros de rede/HTTP/resposta inválida
(com retry e backoff em falhas transitórias) e salva o histórico em CSV e
SQLite — o esqueleto típico de uma integração: buscar -> validar -> persistir.

Uso:
    python cotacao.py                  # busca e salva em cotacoes.csv/.db
    python cotacao.py --par EUR-BRL    # outro par suportado pela API
    python cotacao.py --json           # imprime só o JSON da cotação
    python cotacao.py --historico 5    # últimas 5 do SQLite, sem chamar a API
    python cotacao.py --verbose        # logs detalhados (stderr)
"""

import argparse
import csv
import json
import logging
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

UTC = timezone.utc
API_URL = "https://economia.awesomeapi.com.br/json/last/{par}"
TIMEOUT = 10

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())  # quem configura a saída é o main()

# Par no formato AAA-BBB (ex.: USD-BRL, EUR-BRL).
_PADRAO_PAR = re.compile(r"^[A-Z]{3}-[A-Z]{3}$")


class ErroCotacao(Exception):
    """Erro esperado ao buscar/interpretar a cotação."""


def validar_par(par: str) -> str:
    """Valida e normaliza o par (``usd-brl`` vira ``USD-BRL``).

    Levanta :class:`ErroCotacao` se o formato não for ``AAA-BBB``,
    antes de qualquer chamada de rede.
    """
    normalizado = par.strip().upper() if isinstance(par, str) else ""
    if not _PADRAO_PAR.match(normalizado):
        raise ErroCotacao(
            f"Par inválido: {par!r}. Use o formato AAA-BBB (ex.: USD-BRL)."
        )
    return normalizado


def buscar_cotacao(
    par: str = "USD-BRL",
    sessao=None,
    tentativas: int = 3,
    espera=time.sleep,
    atraso_base: float = 0.5,
) -> dict:
    """Busca a cotação do par e devolve um dict normalizado.

    Falhas transitórias (erro de rede/timeout ou HTTP 5xx) são repetidas
    até ``tentativas`` vezes, com backoff exponencial: espera
    ``atraso_base``, depois ``2 * atraso_base``, ``4 * atraso_base``...
    entre as tentativas. Erros HTTP 4xx (ex.: par inexistente) não são
    repetidos, pois repetir não mudaria a resposta.

    ``espera`` é injetável para os testes não dormirem de verdade:
    basta passar uma função que recebe os segundos (ex.: ``lambda s: None``).
    """
    par = validar_par(par)
    if tentativas < 1:
        raise ErroCotacao(f"tentativas deve ser >= 1 (recebido: {tentativas}).")

    get = (sessao or requests).get
    resposta = None
    for tentativa in range(1, tentativas + 1):
        try:
            logger.debug(
                "GET %s (tentativa %d/%d)",
                API_URL.format(par=par), tentativa, tentativas,
            )
            resposta = get(API_URL.format(par=par), timeout=TIMEOUT)
            resposta.raise_for_status()
            break
        except requests.HTTPError as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status is None:
                status = getattr(resposta, "status_code", None)
            if status is not None and 500 <= status < 600 and tentativa < tentativas:
                _aguardar(tentativa, tentativas, atraso_base, espera,
                          f"HTTP {status}")
                continue
            raise ErroCotacao(f"Falha ao chamar a API: {exc}") from exc
        except (requests.ConnectionError, requests.Timeout) as exc:
            if tentativa < tentativas:
                _aguardar(tentativa, tentativas, atraso_base, espera, str(exc))
                continue
            raise ErroCotacao(f"Falha ao chamar a API: {exc}") from exc
        except requests.RequestException as exc:
            raise ErroCotacao(f"Falha ao chamar a API: {exc}") from exc

    try:
        dados = resposta.json()
        item = dados[par.replace("-", "")]
        cotacao = {
            "par": par,
            "compra": float(item["bid"]),
            "venda": float(item["ask"]),
            "maxima": float(item["high"]),
            "minima": float(item["low"]),
            "variacao_pct": float(item["pctChange"]),
            "coletado_em": datetime.now(UTC).isoformat(timespec="seconds"),
        }
    except (ValueError, KeyError, TypeError) as exc:
        raise ErroCotacao(f"Resposta inesperada da API: {exc}") from exc

    logger.info(
        "%s: compra %.4f | venda %.4f", par, cotacao["compra"], cotacao["venda"]
    )
    return cotacao


def _aguardar(tentativa, tentativas, atraso_base, espera, motivo) -> None:
    """Loga a falha transitória e espera o backoff antes de repetir."""
    atraso = atraso_base * (2 ** (tentativa - 1))
    logger.warning(
        "Falha transitória (%s) na tentativa %d/%d; "
        "repetindo em %.1fs...",
        motivo, tentativa, tentativas, atraso,
    )
    espera(atraso)


def salvar_csv(cotacao: dict, caminho: Path) -> None:
    novo = not caminho.exists()
    with caminho.open("a", newline="", encoding="utf-8") as arq:
        escritor = csv.DictWriter(arq, fieldnames=list(cotacao))
        if novo:
            escritor.writeheader()
        escritor.writerow(cotacao)
    logger.debug("Cotação acrescentada ao CSV %s", caminho)


def salvar_sqlite(cotacao: dict, caminho: Path) -> None:
    with sqlite3.connect(caminho) as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS cotacoes (
                   par TEXT, compra REAL, venda REAL, maxima REAL,
                   minima REAL, variacao_pct REAL, coletado_em TEXT)"""
        )
        conn.execute(
            "INSERT INTO cotacoes VALUES (:par, :compra, :venda, :maxima,"
            " :minima, :variacao_pct, :coletado_em)",
            cotacao,
        )
    logger.debug("Cotação salva no SQLite %s", caminho)


def ler_historico(db, limite: int = 10) -> list:
    """Devolve as últimas ``limite`` cotações salvas, da mais recente à mais antiga.

    Não chama a API. Levanta :class:`ErroCotacao` com mensagem clara se o
    banco não existir (rode o script sem ``--historico`` primeiro, para
    coletar a primeira cotação), se a tabela ainda não existir ou se
    ``limite`` não for positivo.
    """
    caminho = Path(db)
    if limite < 1:
        raise ErroCotacao(f"--historico deve ser >= 1 (recebido: {limite}).")
    if not caminho.exists():
        raise ErroCotacao(
            f"Banco de dados não encontrado: {caminho}. "
            "Rode o script sem --historico primeiro para coletar cotações."
        )
    try:
        with sqlite3.connect(caminho) as conn:
            conn.row_factory = sqlite3.Row
            linhas = conn.execute(
                "SELECT par, compra, venda, maxima, minima, variacao_pct,"
                " coletado_em FROM cotacoes ORDER BY rowid DESC LIMIT ?",
                (limite,),
            ).fetchall()
    except sqlite3.Error as exc:
        raise ErroCotacao(
            f"Não foi possível ler o histórico de {caminho}: {exc}. "
            "Rode o script sem --historico primeiro para coletar cotações."
        ) from exc
    return [dict(linha) for linha in linhas]


def _formatar(cotacao: dict) -> str:
    return (
        f"{cotacao['par']}: compra R$ {cotacao['compra']:.4f} | "
        f"venda R$ {cotacao['venda']:.4f} | "
        f"variação {cotacao['variacao_pct']:+.2f}%"
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--par", default="USD-BRL", help="Par de moedas (ex.: USD-BRL)")
    parser.add_argument("--csv", default="cotacoes.csv")
    parser.add_argument("--db", default="cotacoes.db")
    parser.add_argument(
        "--json", action="store_true",
        help="Imprime só o JSON da cotação (a cotação continua sendo salva)",
    )
    parser.add_argument(
        "--historico", type=int, default=None, metavar="N",
        help="Lista as últimas N cotações do SQLite, sem chamar a API",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true",
        help="Mostra logs detalhados (inclui as repetições do retry)",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )

    if args.historico is not None:
        try:
            historico = ler_historico(Path(args.db), args.historico)
        except ErroCotacao as exc:
            print(f"Erro: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(historico, ensure_ascii=False, indent=2))
        elif not historico:
            print(f"Nenhuma cotação registrada em {args.db} ainda.")
        else:
            for cotacao in historico:
                print(f"{cotacao['coletado_em']}  {_formatar(cotacao)}")
        return 0

    try:
        cotacao = buscar_cotacao(args.par)
    except ErroCotacao as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1

    salvar_csv(cotacao, Path(args.csv))
    salvar_sqlite(cotacao, Path(args.db))
    if args.json:
        print(json.dumps(cotacao, ensure_ascii=False, indent=2))
    else:
        print(_formatar(cotacao))
        print(f"Salvo em {args.csv} e {args.db}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
