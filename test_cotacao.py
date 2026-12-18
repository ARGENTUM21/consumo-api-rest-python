"""Testes do consumo de API (sem rede: sessão falsa). Rodar: python -m unittest -v"""

import csv
import sqlite3
import tempfile
import unittest
from pathlib import Path

import requests

from cotacao import ErroCotacao, buscar_cotacao, salvar_csv, salvar_sqlite

RESPOSTA_OK = {
    "USDBRL": {
        "bid": "5.4321", "ask": "5.4330", "high": "5.4500",
        "low": "5.4100", "pctChange": "0.35",
    }
}


class RespostaFalsa:
    def __init__(self, dados, erro_http=False):
        self._dados = dados
        self._erro_http = erro_http

    def raise_for_status(self):
        if self._erro_http:
            raise requests.HTTPError("404")

    def json(self):
        return self._dados


class SessaoFalsa:
    def __init__(self, resposta=None, excecao=None):
        self.resposta = resposta
        self.excecao = excecao

    def get(self, url, timeout=None):
        if self.excecao:
            raise self.excecao
        return self.resposta


class TestBuscarCotacao(unittest.TestCase):
    def test_normaliza_resposta(self):
        cot = buscar_cotacao("USD-BRL", sessao=SessaoFalsa(RespostaFalsa(RESPOSTA_OK)))
        self.assertEqual(cot["compra"], 5.4321)
        self.assertEqual(cot["variacao_pct"], 0.35)

    def test_erro_de_rede_vira_erro_cotacao(self):
        sessao = SessaoFalsa(excecao=requests.ConnectionError("sem rede"))
        with self.assertRaises(ErroCotacao):
            buscar_cotacao(sessao=sessao)

    def test_erro_http_vira_erro_cotacao(self):
        sessao = SessaoFalsa(RespostaFalsa({}, erro_http=True))
        with self.assertRaises(ErroCotacao):
            buscar_cotacao(sessao=sessao)

    def test_resposta_invalida_vira_erro_cotacao(self):
        sessao = SessaoFalsa(RespostaFalsa({"outra": "coisa"}))
        with self.assertRaises(ErroCotacao):
            buscar_cotacao(sessao=sessao)


class TestPersistencia(unittest.TestCase):
    def test_csv_e_sqlite(self):
        cot = buscar_cotacao(sessao=SessaoFalsa(RespostaFalsa(RESPOSTA_OK)))
        with tempfile.TemporaryDirectory() as tmp:
            csv_path, db_path = Path(tmp) / "c.csv", Path(tmp) / "c.db"
            salvar_csv(cot, csv_path)
            salvar_csv(cot, csv_path)  # segunda vez: sem repetir cabeçalho
            salvar_sqlite(cot, db_path)
            linhas = list(csv.DictReader(csv_path.open(encoding="utf-8")))
            self.assertEqual(len(linhas), 2)
            with sqlite3.connect(db_path) as conn:
                total = conn.execute("SELECT COUNT(*) FROM cotacoes").fetchone()[0]
            self.assertEqual(total, 1)


if __name__ == "__main__":
    unittest.main()
