# Consumo de API REST em Python

Script que busca a cotação USD/BRL numa API pública
([AwesomeAPI](https://docs.awesomeapi.com.br/api-de-moedas), sem chave),
trata erros e salva o histórico em **CSV e SQLite**.

Projeto de estudo/portfólio: o esqueleto de uma integração típica —
buscar → validar → persistir — do tipo que uso em automações e projetos
freelance. Sou desenvolvedor Python (ADS, Estácio), de Aracaju/SE, focado
em automação de processos, APIs e IA aplicada.

## Como rodar

```bash
pip install -r requirements.txt
python cotacao.py               # USD-BRL
python cotacao.py --par EUR-BRL # outro par
```

Saída (valores ilustrativos):

```text
USD-BRL: compra R$ 5.4321 | venda R$ 5.4330 | variação +0.35%
Salvo em cotacoes.csv e cotacoes.db
```

Cada execução acrescenta uma linha ao CSV e um registro ao SQLite, então
rodar em agendamento (cron/Agendador de Tarefas) monta um histórico.

## O que o script faz

1. Chama a API com timeout e `raise_for_status()`;
2. Converte erro de rede, HTTP ou resposta inesperada numa exceção própria
   (`ErroCotacao`) com mensagem clara e código de saída 1;
3. Normaliza os campos (`bid`/`ask`/`high`/`low`/`pctChange`) para números;
4. Persiste em CSV (com cabeçalho só na primeira vez) e em SQLite.

## Testes

```bash
python -m unittest -v
```

Os testes usam uma sessão falsa — não dependem de rede — e cobrem resposta
ok, erro de rede, erro HTTP, resposta inválida e a persistência.

## Stack

Python · requests · SQLite (biblioteca padrão)
