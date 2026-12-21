"""Testes do consumo de API (sem rede: sessão falsa). Rodar: python -m unittest -v"""

import csv
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import requests

import cotacao as modulo
from cotacao import (
    ErroCotacao,
    buscar_cotacao,
    ler_historico,
    main,
    salvar_csv,
    salvar_sqlite,
)

RESPOSTA_OK = {
    "USDBRL": {
        "bid": "5.4321", "ask": "5.4330", "high": "5.4500",
        "low": "5.4100", "pctChange": "0.35",
    }
}


def sem_espera(_segundos):
    """Espera injetável: os testes de retry não dormem de verdade."""


class RespostaFalsa:
    def __init__(self, dados, erro_http=False, status_code=None):
        self._dados = dados
        if status_code is not None:
            self.status_code = status_code
        else:
            self.status_code = 404 if erro_http else 200

    def raise_for_status(self):
        if self.status_code >= 400:
            erro = requests.HTTPError(str(self.status_code))
            erro.response = self
            raise erro

    def json(self):
        return self._dados


class SessaoFalsa:
    def __init__(self, resposta=None, excecao=None):
        self.resposta = resposta
        self.excecao = excecao
        self.chamadas = 0

    def get(self, url, timeout=None):
        self.chamadas += 1
        if self.excecao:
            raise self.excecao
        return self.resposta


class SessaoSequencia:
    """Devolve/levanta os itens da lista, um por chamada (para o retry)."""

    def __init__(self, itens):
        self.itens = list(itens)
        self.chamadas = 0

    def get(self, url, timeout=None):
        self.chamadas += 1
        item = self.itens.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class TestBuscarCotacao(unittest.TestCase):
    def test_normaliza_resposta(self):
        cot = buscar_cotacao("USD-BRL", sessao=SessaoFalsa(RespostaFalsa(RESPOSTA_OK)))
        self.assertEqual(cot["compra"], 5.4321)
        self.assertEqual(cot["variacao_pct"], 0.35)

    def test_erro_de_rede_vira_erro_cotacao(self):
        sessao = SessaoFalsa(excecao=requests.ConnectionError("sem rede"))
        with self.assertRaises(ErroCotacao):
            buscar_cotacao(sessao=sessao, espera=sem_espera)

    def test_erro_http_vira_erro_cotacao(self):
        sessao = SessaoFalsa(RespostaFalsa({}, erro_http=True))
        with self.assertRaises(ErroCotacao):
            buscar_cotacao(sessao=sessao, espera=sem_espera)

    def test_resposta_invalida_vira_erro_cotacao(self):
        sessao = SessaoFalsa(RespostaFalsa({"outra": "coisa"}))
        with self.assertRaises(ErroCotacao):
            buscar_cotacao(sessao=sessao)


class TestRetry(unittest.TestCase):
    def test_retry_erro_de_rede_depois_ok(self):
        sessao = SessaoSequencia([
            requests.ConnectionError("caiu"),
            requests.Timeout("demorou"),
            RespostaFalsa(RESPOSTA_OK),
        ])
        esperas = []
        cot = buscar_cotacao(sessao=sessao, espera=esperas.append)
        self.assertEqual(cot["compra"], 5.4321)
        self.assertEqual(sessao.chamadas, 3)
        # Backoff exponencial a partir de atraso_base=0.5.
        self.assertEqual(esperas, [0.5, 1.0])

    def test_retry_http_5xx_depois_ok(self):
        sessao = SessaoSequencia([
            RespostaFalsa({}, status_code=503),
            RespostaFalsa(RESPOSTA_OK),
        ])
        esperas = []
        cot = buscar_cotacao(sessao=sessao, espera=esperas.append)
        self.assertEqual(cot["venda"], 5.4330)
        self.assertEqual(sessao.chamadas, 2)
        self.assertEqual(esperas, [0.5])

    def test_retry_esgota_tentativas(self):
        sessao = SessaoFalsa(excecao=requests.ConnectionError("sem rede"))
        esperas = []
        with self.assertRaises(ErroCotacao):
            buscar_cotacao(sessao=sessao, tentativas=3, espera=esperas.append)
        self.assertEqual(sessao.chamadas, 3)
        self.assertEqual(esperas, [0.5, 1.0])  # não espera depois da última

    def test_http_4xx_nao_repete(self):
        sessao = SessaoFalsa(RespostaFalsa({}, status_code=404))
        esperas = []
        with self.assertRaises(ErroCotacao):
            buscar_cotacao(sessao=sessao, espera=esperas.append)
        self.assertEqual(sessao.chamadas, 1)
        self.assertEqual(esperas, [])


class TestValidacaoPar(unittest.TestCase):
    def test_par_invalido_sem_chamar_api(self):
        for par in ("USD", "USDBRL", "USD/BRL", "US-BRL", "USD-BRLX", "", "123-456"):
            with self.subTest(par=par):
                sessao = SessaoFalsa(RespostaFalsa(RESPOSTA_OK))
                with self.assertRaises(ErroCotacao):
                    buscar_cotacao(par, sessao=sessao)
                self.assertEqual(sessao.chamadas, 0)

    def test_par_minusculo_e_normalizado(self):
        cot = buscar_cotacao(
            "usd-brl", sessao=SessaoFalsa(RespostaFalsa(RESPOSTA_OK))
        )
        self.assertEqual(cot["par"], "USD-BRL")


class TestPersistencia(unittest.TestCase):
    def test_csv_e_sqlite(self):
        cot = buscar_cotacao(sessao=SessaoFalsa(RespostaFalsa(RESPOSTA_OK)))
        with tempfile.TemporaryDirectory() as tmp:
            csv_path, db_path = Path(tmp) / "c.csv", Path(tmp) / "c.db"
            salvar_csv(cot, csv_path)
            salvar_csv(cot, csv_path)  # segunda vez: sem repetir cabeçalho
            salvar_sqlite(cot, db_path)
            with csv_path.open(encoding="utf-8") as arq:
                linhas = list(csv.DictReader(arq))
            self.assertEqual(len(linhas), 2)
            with sqlite3.connect(db_path) as conn:
                total = conn.execute("SELECT COUNT(*) FROM cotacoes").fetchone()[0]
            self.assertEqual(total, 1)


def _cotacao(compra, coletado_em):
    return {
        "par": "USD-BRL", "compra": compra, "venda": compra + 0.001,
        "maxima": compra + 0.02, "minima": compra - 0.02,
        "variacao_pct": 0.35, "coletado_em": coletado_em,
    }


class TestHistorico(unittest.TestCase):
    def test_ler_historico_ultimas_n_mais_recente_primeiro(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "c.db"
            for compra, quando in (
                (5.40, "2026-12-17T10:00:00+00:00"),
                (5.41, "2026-12-18T10:00:00+00:00"),
                (5.43, "2026-12-19T10:00:00+00:00"),
            ):
                salvar_sqlite(_cotacao(compra, quando), db_path)
            historico = ler_historico(db_path, 2)
            self.assertEqual([c["compra"] for c in historico], [5.43, 5.41])
            self.assertEqual(historico[0]["par"], "USD-BRL")

    def test_ler_historico_banco_inexistente(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ErroCotacao, "não encontrado"):
                ler_historico(Path(tmp) / "nada.db", 5)

    def test_ler_historico_limite_invalido(self):
        with self.assertRaises(ErroCotacao):
            ler_historico("qualquer.db", 0)


class TestMain(unittest.TestCase):
    def test_main_historico_sem_chamar_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "c.db"
            salvar_sqlite(_cotacao(5.40, "2026-12-18T10:00:00+00:00"), db_path)
            salvar_sqlite(_cotacao(5.43, "2026-12-19T10:00:00+00:00"), db_path)
            saida = io.StringIO()
            with patch.object(
                modulo, "buscar_cotacao",
                side_effect=AssertionError("não deveria chamar a API"),
            ), redirect_stdout(saida):
                codigo = main(["--historico", "1", "--db", str(db_path)])
            self.assertEqual(codigo, 0)
            self.assertIn("USD-BRL: compra R$ 5.4300", saida.getvalue())
            self.assertNotIn("5.4000", saida.getvalue())

    def test_main_historico_banco_inexistente_mensagem_clara(self):
        with tempfile.TemporaryDirectory() as tmp:
            erro = io.StringIO()
            with redirect_stderr(erro):
                codigo = main(["--historico", "5", "--db", str(Path(tmp) / "x.db")])
            self.assertEqual(codigo, 1)
            self.assertIn("não encontrado", erro.getvalue())
            self.assertIn("sem --historico", erro.getvalue())

    def test_main_json_imprime_so_json_e_salva(self):
        cot = _cotacao(5.4321, "2026-12-19T10:00:00+00:00")
        with tempfile.TemporaryDirectory() as tmp:
            csv_path, db_path = Path(tmp) / "c.csv", Path(tmp) / "c.db"
            saida = io.StringIO()
            with patch.object(modulo, "buscar_cotacao", return_value=cot), \
                    redirect_stdout(saida):
                codigo = main([
                    "--json", "--csv", str(csv_path), "--db", str(db_path),
                ])
            self.assertEqual(codigo, 0)
            self.assertEqual(json.loads(saida.getvalue()), cot)
            self.assertTrue(csv_path.exists())
            self.assertEqual(len(ler_historico(db_path, 5)), 1)

    def test_main_par_invalido_retorna_1_sem_rede(self):
        erro = io.StringIO()
        with redirect_stderr(erro):
            codigo = main(["--par", "dolar"])
        self.assertEqual(codigo, 1)
        self.assertIn("Par inválido", erro.getvalue())


if __name__ == "__main__":
    unittest.main()
