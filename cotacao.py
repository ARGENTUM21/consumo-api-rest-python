"""Consumo de API REST pública: cotação USD/BRL (AwesomeAPI, sem chave).

Busca a cotação atual do dólar, trata erros de rede/HTTP/resposta inválida
e salva o histórico em CSV e SQLite — o esqueleto típico de uma integração:
buscar -> validar -> persistir.

Uso:
    python cotacao.py                  # busca e salva em cotacoes.csv/.db
    python cotacao.py --par EUR-BRL    # outro par suportado pela API
"""

import argparse
import csv
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests

API_URL = "https://economia.awesomeapi.com.br/json/last/{par}"
TIMEOUT = 10


class ErroCotacao(Exception):
    """Erro esperado ao buscar/interpretar a cotação."""


def buscar_cotacao(par: str = "USD-BRL", sessao=None) -> dict:
    """Busca a cotação do par e devolve um dict normalizado."""
    get = (sessao or requests).get
    try:
        resposta = get(API_URL.format(par=par), timeout=TIMEOUT)
        resposta.raise_for_status()
    except requests.RequestException as exc:
        raise ErroCotacao(f"Falha ao chamar a API: {exc}") from exc

    try:
        dados = resposta.json()
        item = dados[par.replace("-", "")]
        return {
            "par": par,
            "compra": float(item["bid"]),
            "venda": float(item["ask"]),
            "maxima": float(item["high"]),
            "minima": float(item["low"]),
            "variacao_pct": float(item["pctChange"]),
            "coletado_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    except (ValueError, KeyError, TypeError) as exc:
        raise ErroCotacao(f"Resposta inesperada da API: {exc}") from exc


def salvar_csv(cotacao: dict, caminho: Path) -> None:
    novo = not caminho.exists()
    with caminho.open("a", newline="", encoding="utf-8") as arq:
        escritor = csv.DictWriter(arq, fieldnames=list(cotacao))
        if novo:
            escritor.writeheader()
        escritor.writerow(cotacao)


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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--par", default="USD-BRL", help="Par de moedas (ex.: USD-BRL)")
    parser.add_argument("--csv", default="cotacoes.csv")
    parser.add_argument("--db", default="cotacoes.db")
    args = parser.parse_args()

    try:
        cotacao = buscar_cotacao(args.par)
    except ErroCotacao as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1

    salvar_csv(cotacao, Path(args.csv))
    salvar_sqlite(cotacao, Path(args.db))
    print(
        f"{cotacao['par']}: compra R$ {cotacao['compra']:.4f} | "
        f"venda R$ {cotacao['venda']:.4f} | variação {cotacao['variacao_pct']:+.2f}%"
    )
    print(f"Salvo em {args.csv} e {args.db}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
