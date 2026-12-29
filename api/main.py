"""API REST (FastAPI): CRUD de itens com auth JWT + cotação reaproveitada.

Banco via ``DATABASE_URL`` (Postgres em produção/Docker); sem a variável,
cai para SQLite local — o que também serve aos testes. Senhas com
PBKDF2-HMAC da biblioteca padrão (sem dependência extra de hashing).

Rodar: ``uvicorn api.main:app --reload`` (docs interativas em ``/docs``).
"""

import hashlib
import hmac
import os
import secrets
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import jwt
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import Float, ForeignKey, Integer, String, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from cotacao import ErroCotacao, buscar_cotacao

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./api.db")
# Provedores costumam entregar "postgres://"; SQLAlchemy quer o dialeto explícito.
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg://", 1)

JWT_SECRET = os.environ.get("JWT_SECRET")
if not JWT_SECRET:
    raise RuntimeError(
        "Defina a variável de ambiente JWT_SECRET (segredo forte e único) "
        "antes de subir a API."
    )
JWT_EXPIRA_MIN = 60

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {},
)
SessionLocal = sessionmaker(bind=engine, autoflush=False)


class Base(DeclarativeBase):
    pass


class Usuario(Base):
    __tablename__ = "usuarios"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    senha_hash: Mapped[str] = mapped_column(String(255))


class Item(Base):
    __tablename__ = "itens"

    id: Mapped[int] = mapped_column(primary_key=True)
    nome: Mapped[str] = mapped_column(String(255))
    descricao: Mapped[str] = mapped_column(String(1000), default="")
    preco: Mapped[float] = mapped_column(Float, default=0.0)
    quantidade: Mapped[int] = mapped_column(Integer, default=0)
    dono_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"), index=True)


# --- schemas ---------------------------------------------------------------
class Credenciais(BaseModel):
    email: str = Field(min_length=3, pattern=r"^[^@\s]+@[^@\s]+$")
    senha: str = Field(min_length=6)


class ItemEntrada(BaseModel):
    nome: str = Field(min_length=1, max_length=255)
    descricao: str = Field(default="", max_length=1000)
    preco: float = Field(default=0.0, ge=0)
    quantidade: int = Field(default=0, ge=0)


class ItemSaida(ItemEntrada):
    id: int


# --- senha (PBKDF2) e JWT ---------------------------------------------------
def _hash_senha(senha: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", senha.encode(), bytes.fromhex(salt), 200_000)
    return f"{salt}${digest.hex()}"


def _senha_confere(senha: str, guardado: str) -> bool:
    salt, _, _ = guardado.partition("$")
    return hmac.compare_digest(_hash_senha(senha, salt), guardado)


def _criar_token(usuario: Usuario) -> str:
    agora = datetime.now(UTC)
    payload = {
        "sub": str(usuario.id),
        "email": usuario.email,
        "iat": agora,
        "exp": agora + timedelta(minutes=JWT_EXPIRA_MIN),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


# --- dependências -----------------------------------------------------------
def get_db():
    with SessionLocal() as db:
        yield db


_bearer = HTTPBearer(auto_error=False)


def usuario_atual(
    cred: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: Session = Depends(get_db),
) -> Usuario:
    erro = HTTPException(status.HTTP_401_UNAUTHORIZED, "Token ausente ou inválido")
    if cred is None:
        raise erro
    try:
        payload = jwt.decode(cred.credentials, JWT_SECRET, algorithms=["HS256"])
        usuario = db.get(Usuario, int(payload["sub"]))
    except (jwt.PyJWTError, KeyError, ValueError):
        raise erro from None
    if usuario is None:
        raise erro
    return usuario


def get_buscar_cotacao():
    """Dependência substituível nos testes (mock sem rede)."""
    return buscar_cotacao


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(engine)
    yield


app = FastAPI(title="Itens + Cotação", lifespan=lifespan)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/auth/register", status_code=status.HTTP_201_CREATED)
def register(dados: Credenciais, db: Session = Depends(get_db)):
    if db.scalar(select(Usuario).where(Usuario.email == dados.email)):
        raise HTTPException(status.HTTP_409_CONFLICT, "E-mail já cadastrado")
    usuario = Usuario(email=dados.email, senha_hash=_hash_senha(dados.senha))
    db.add(usuario)
    db.commit()
    db.refresh(usuario)
    return {"id": usuario.id, "email": usuario.email}


@app.post("/auth/login")
def login(dados: Credenciais, db: Session = Depends(get_db)):
    usuario = db.scalar(select(Usuario).where(Usuario.email == dados.email))
    if usuario is None or not _senha_confere(dados.senha, usuario.senha_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "E-mail ou senha inválidos")
    return {"access_token": _criar_token(usuario), "token_type": "bearer"}


def _item_do_dono(db: Session, item_id: int, dono: Usuario) -> Item:
    # Item de outro dono responde 404 (não vaza existência).
    item = db.scalar(select(Item).where(Item.id == item_id, Item.dono_id == dono.id))
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Item não encontrado")
    return item


@app.get("/itens", response_model=list[ItemSaida])
def listar_itens(db: Session = Depends(get_db), dono: Usuario = Depends(usuario_atual)):
    return db.scalars(
        select(Item).where(Item.dono_id == dono.id).order_by(Item.id)
    ).all()


@app.post("/itens", response_model=ItemSaida, status_code=status.HTTP_201_CREATED)
def criar_item(
    dados: ItemEntrada,
    db: Session = Depends(get_db),
    dono: Usuario = Depends(usuario_atual),
):
    item = Item(**dados.model_dump(), dono_id=dono.id)
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@app.get("/itens/{item_id}", response_model=ItemSaida)
def obter_item(
    item_id: int, db: Session = Depends(get_db), dono: Usuario = Depends(usuario_atual)
):
    return _item_do_dono(db, item_id, dono)


@app.put("/itens/{item_id}", response_model=ItemSaida)
def atualizar_item(
    item_id: int,
    dados: ItemEntrada,
    db: Session = Depends(get_db),
    dono: Usuario = Depends(usuario_atual),
):
    item = _item_do_dono(db, item_id, dono)
    for campo, valor in dados.model_dump().items():
        setattr(item, campo, valor)
    db.commit()
    db.refresh(item)
    return item


@app.delete("/itens/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def remover_item(
    item_id: int, db: Session = Depends(get_db), dono: Usuario = Depends(usuario_atual)
):
    db.delete(_item_do_dono(db, item_id, dono))
    db.commit()


@app.get("/cotacao")
def cotacao(
    par: str = "USD-BRL",
    buscar=Depends(get_buscar_cotacao),
    _dono: Usuario = Depends(usuario_atual),
):
    """Reaproveita ``cotacao.buscar_cotacao`` (retry/backoff inclusos)."""
    try:
        return buscar(par)
    except ErroCotacao as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
