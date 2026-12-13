"""Compara uma planilha nova com o catalogo ja guardado.

O cliente manda a lista atualizada de produtos e alguem precisa saber o que
mudou. Comparar a mao nao escala, e o que nao e comparado vira nota emitida com
NCM velho.

Este modulo e so a comparacao: sem Flask, sem banco, sem tela. Entram duas
listas de dicionarios e sai o diagnostico. Isso o torna testavel direto e
mantem a decisao de gravar - que mexe no catalogo do cliente - na rota, onde
ela pode ser conferida e registrada na trilha.
"""

import re

# Campos que a planilha pode corrigir no catalogo. Sao os dois que uma lista de
# produtos do cliente realmente carrega; o resto da classificacao (cClassTrib,
# CST, reducoes) vem da consulta ao NCM, nao de planilha de cliente.
COMPARAVEIS = ("ncm", "descricao")


def _chave(codigo: str) -> str:
    """Codigo normalizado so para casar as duas listas."""
    return " ".join((codigo or "").split()).casefold()


def _digitos(valor: str) -> str:
    return re.sub(r"\D", "", str(valor or ""))


def _texto(valor: str) -> str:
    return " ".join(str(valor or "").split())


def comparar(produtos: list[dict], itens: list[dict]) -> dict:
    """Confronta o catalogo (`produtos`) com a planilha nova (`itens`).

    Devolve quatro grupos. `divergentes` traz uma entrada por codigo, com todos
    os campos que diferem juntos - e nao uma entrada por campo -, porque aplicar
    metade da correcao deixaria o produto errado de outro jeito.

    A descricao so entra na comparacao quando a planilha traz uma: planilha sem
    coluna de descricao marcaria todo o catalogo como divergente.
    """
    por_codigo = {_chave(p.get("codigo", "")): p for p in produtos}
    avisos: list[str] = []

    vistos: dict[str, dict] = {}
    repetidos: list[str] = []
    for item in itens:
        chave = _chave(item.get("codigo", ""))
        if not chave:
            continue
        if chave in vistos:
            repetidos.append(item.get("codigo", ""))
            continue
        vistos[chave] = item
    if repetidos:
        mostra = ", ".join(sorted(set(repetidos))[:5])
        avisos.append(
            f"A planilha traz o mesmo código mais de uma vez ({mostra}"
            f"{'…' if len(set(repetidos)) > 5 else ''}): só a primeira linha de cada "
            f"foi considerada."
        )

    divergentes: list[dict] = []
    iguais = 0
    for chave, item in vistos.items():
        produto = por_codigo.get(chave)
        if produto is None:
            continue

        de: dict[str, str] = {}
        para: dict[str, str] = {}

        ncm_planilha = _digitos(item.get("ncm", ""))
        ncm_catalogo = _digitos(produto.get("ncm", ""))
        if ncm_planilha and ncm_planilha != ncm_catalogo:
            de["ncm"] = ncm_catalogo
            para["ncm"] = ncm_planilha

        nome_planilha = _texto(item.get("descricao", ""))
        nome_catalogo = _texto(produto.get("descricao", ""))
        if nome_planilha and nome_planilha != nome_catalogo:
            de["descricao"] = nome_catalogo
            para["descricao"] = nome_planilha

        if not para:
            iguais += 1
            continue
        divergentes.append({
            "codigo": produto.get("codigo", ""),
            "status": produto.get("status", ""),
            "de": de,
            "para": para,
            "campos": [c for c in COMPARAVEIS if c in para],
        })

    divergentes.sort(key=lambda d: d["codigo"])
    so_na_planilha = sorted(
        ({"codigo": item.get("codigo", ""),
          "ncm": _digitos(item.get("ncm", "")),
          "descricao": _texto(item.get("descricao", ""))}
         for chave, item in vistos.items() if chave not in por_codigo),
        key=lambda d: d["codigo"],
    )
    so_no_catalogo = sorted(
        ({"codigo": p.get("codigo", ""),
          "ncm": _digitos(p.get("ncm", "")),
          "descricao": _texto(p.get("descricao", "")),
          "status": p.get("status", "")}
         for chave, p in por_codigo.items() if chave not in vistos),
        key=lambda d: d["codigo"],
    )

    if not any(_texto(i.get("descricao", "")) for i in vistos.values()):
        avisos.append(
            "A planilha não trouxe descrição de produto: só os NCM foram comparados. "
            "Indique a coluna da descrição para conferir também os nomes."
        )

    return {
        "divergentes": divergentes,
        "so_na_planilha": so_na_planilha,
        "so_no_catalogo": so_no_catalogo,
        "iguais": iguais,
        "avisos": avisos,
        "total_planilha": len(vistos),
        "total_catalogo": len(por_codigo),
    }


def aplicaveis(resultado: dict, codigos: list[str]) -> list[dict]:
    """Entre os divergentes, os que a pessoa marcou para corrigir.

    Filtrar pelo que o proprio resultado guardou evita que um codigo enviado
    pelo formulario alcance produto que nao estava na comparacao.
    """
    marcados = {_chave(c) for c in codigos}
    return [d for d in resultado.get("divergentes", [])
            if _chave(d["codigo"]) in marcados]


COLUNAS_PLANILHA = ["Situação", "Código", "NCM no catálogo", "NCM na planilha",
                    "Descrição no catálogo", "Descrição na planilha",
                    "Status no catálogo"]

GRUPOS = {
    "divergentes": "Divergente",
    "so_na_planilha": "Só na planilha",
    "so_no_catalogo": "Só no catálogo",
}


def linhas_para_planilha(resultado: dict) -> list[dict]:
    """Achatamento dos tres grupos numa lista so, para exportar."""
    linhas: list[dict] = []
    for d in resultado.get("divergentes", []):
        linhas.append({
            "Situação": GRUPOS["divergentes"],
            "Código": d["codigo"],
            "NCM no catálogo": d["de"].get("ncm", ""),
            "NCM na planilha": d["para"].get("ncm", ""),
            "Descrição no catálogo": d["de"].get("descricao", ""),
            "Descrição na planilha": d["para"].get("descricao", ""),
            "Status no catálogo": d.get("status", ""),
        })
    for d in resultado.get("so_na_planilha", []):
        linhas.append({
            "Situação": GRUPOS["so_na_planilha"],
            "Código": d["codigo"],
            "NCM na planilha": d.get("ncm", ""),
            "Descrição na planilha": d.get("descricao", ""),
        })
    for d in resultado.get("so_no_catalogo", []):
        linhas.append({
            "Situação": GRUPOS["so_no_catalogo"],
            "Código": d["codigo"],
            "NCM no catálogo": d.get("ncm", ""),
            "Descrição no catálogo": d.get("descricao", ""),
            "Status no catálogo": d.get("status", ""),
        })
    return linhas
