"""Testes da API com TestClient + SQLite em memória (sem rede/Postgres).

Rodar: ``python -m pytest api/ -v``
"""

import os

os.environ.setdefault("JWT_SECRET", "segredo-ficticio-de-teste")

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from api import main
from cotacao import ErroCotacao


@pytest.fixture()
def client():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    main.Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine, autoflush=False)

    def db_teste():
        with sessao() as db:
            yield db

    main.app.dependency_overrides[main.get_db] = db_teste
    with TestClient(main.app) as c:
        yield c
    main.app.dependency_overrides.clear()


def _token(client, email="ana@exemplo.com", senha="segredo1"):
    assert client.post(
        "/auth/register", json={"email": email, "senha": senha}
    ).status_code == 201
    resp = client.post("/auth/login", json={"email": email, "senha": senha})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_health_publico(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_register_duplicado_409_e_login_errado_401(client):
    dados = {"email": "ana@exemplo.com", "senha": "segredo1"}
    assert client.post("/auth/register", json=dados).status_code == 201
    assert client.post("/auth/register", json=dados).status_code == 409
    errado = {"email": "ana@exemplo.com", "senha": "outra-senha"}
    assert client.post("/auth/login", json=errado).status_code == 401


def test_itens_exigem_token(client):
    assert client.get("/itens").status_code == 401
    assert client.get(
        "/itens", headers={"Authorization": "Bearer lixo"}
    ).status_code == 401


def test_crud_completo(client):
    h = _token(client)
    criado = client.post(
        "/itens", json={"nome": "Teclado", "preco": 199.9, "quantidade": 3}, headers=h
    )
    assert criado.status_code == 201
    item_id = criado.json()["id"]

    assert client.get("/itens", headers=h).json()[0]["nome"] == "Teclado"
    assert client.get(f"/itens/{item_id}", headers=h).json()["quantidade"] == 3

    atualizado = client.put(
        f"/itens/{item_id}",
        json={"nome": "Teclado mecânico", "preco": 249.9, "quantidade": 2},
        headers=h,
    )
    assert atualizado.json()["nome"] == "Teclado mecânico"

    assert client.delete(f"/itens/{item_id}", headers=h).status_code == 204
    assert client.get(f"/itens/{item_id}", headers=h).status_code == 404


def test_item_de_outro_dono_e_404(client):
    h_ana = _token(client)
    item_id = client.post("/itens", json={"nome": "Mouse"}, headers=h_ana).json()["id"]
    h_bia = _token(client, email="bia@exemplo.com")
    assert client.get("/itens", headers=h_bia).json() == []
    assert client.get(f"/itens/{item_id}", headers=h_bia).status_code == 404
    assert client.delete(f"/itens/{item_id}", headers=h_bia).status_code == 404


def test_validacao_422(client):
    h = _token(client)
    assert client.post("/itens", json={"nome": ""}, headers=h).status_code == 422
    assert client.post(
        "/itens", json={"nome": "X", "preco": -1}, headers=h
    ).status_code == 422


def test_cotacao_mockada(client):
    h = _token(client)
    main.app.dependency_overrides[main.get_buscar_cotacao] = lambda: (
        lambda par: {"par": par, "compra": 5.43}
    )
    resp = client.get("/cotacao", params={"par": "EUR-BRL"}, headers=h)
    assert resp.status_code == 200
    assert resp.json() == {"par": "EUR-BRL", "compra": 5.43}


def test_cotacao_erro_vira_502(client):
    h = _token(client)

    def falha(_par):
        raise ErroCotacao("sem rede")

    main.app.dependency_overrides[main.get_buscar_cotacao] = lambda: falha
    assert client.get("/cotacao", headers=h).status_code == 502
