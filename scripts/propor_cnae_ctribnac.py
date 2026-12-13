"""Propõe o código de tributação nacional (cTribNac) de cada vínculo CNAE x item LC 116.

Uso:
    python scripts/propor_cnae_ctribnac.py

PROPOSTA PARA REVISAO HUMANA: nada aqui alimenta o app. A saida e uma planilha de
trabalho em Docs/analise/ com uma coluna de decisao a ser preenchida pelo revisor.

Fonte unica: a base Markdown de Santarem-PA. Nenhuma outra tabela municipal
ou estadual entra na analise (nem o de-para combinado de data/cnae_lc116.json).
    KB/cnae-lc116/Santarem_*.md (CNAE -> subitem municipal -> item LC 116)
    KB/nfse-rtc/AnexoB_*.md     (item LC 116 -> desdobros nacionais / cTribNac)

Regras (o cTribNac sempre respeita os 4 primeiros digitos do item LC 116 de
Santarem: subitem municipal 04.01.xx -> cTribNac 0401DD, DD = desdobro nacional):
    - item com um so desdobro: o cTribNac sai direto (papel "unico");
    - item com varios desdobros: o mesmo CNAE e correlacionado a TODOS os
      desdobros do item, ranqueados por similaridade TF-IDF (radicais de 5 letras)
      com (a) a descricao do subitem municipal e (b) a descricao do CNAE, como
      Santarem as escreve (pesos 0,6/0,4; 0,3/0,7 quando o subitem municipal e o
      generico NN.NN.00). O mais
      semelhante a cada subitem municipal e o "principal"; os demais sao
      "complementar". Codigo municipal NN.NN.DD igual ao cTribNac soma evidencia.
      Empate: desempata pela similaridade com o CNAE e depois pela ordem do Anexo B;
    - subitem municipal sem item correspondente na LC 116: "sem_desdobro".
"""

from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from app.dados import tokens  # noqa: E402  (mesma tokenizacao da similaridade do app)

KB = RAIZ / "KB"
SAIDA = RAIZ / "Docs" / "analise"
ANEXO_B_MD = KB / "nfse-rtc" / "AnexoB_Lista_Servico_Nacional_NBS2.md"
SANTAREM_MD = KB / "cnae-lc116" / "Santarem_Relacao_CNAE_x_Subitem.md"

# Pesos (texto municipal, texto do CNAE). Subitem municipal generico (NN.NN.00)
# repete o subitem inteiro da LC 116 e nao distingue os desdobros: o CNAE decide.
PESOS_DESDOBRADO = (0.6, 0.4)
PESOS_GENERICO = (0.3, 0.7)
BONUS_CODIGO = 0.15


def _linhas_tabela(caminho: Path, colunas: int):
    for linha in caminho.read_text(encoding="utf-8").splitlines():
        if not linha.startswith("| "):
            continue
        celulas = [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", linha.strip())[1:-1]]
        if len(celulas) == colunas:
            yield celulas


def ler_desdobros() -> dict[str, list[dict]]:
    """item LC 116 'NN.NN' -> lista de desdobros {ctribnac, descricao}."""
    por_item: dict[str, list[dict]] = {}
    for cod, item, nivel, desc in _linhas_tabela(ANEXO_B_MD, 4):
        if nivel == "desdobro":
            por_item.setdefault(item, []).append({"ctribnac": cod, "descricao": desc})
    return por_item


def ler_santarem() -> list[dict]:
    """Vinculos da Relacao CNAE x Subitem de Santarem, na ordem do documento."""
    vinculos = []
    for cnae, desc, subitem, item, desc_sub in _linhas_tabela(SANTAREM_MD, 5):
        if not re.fullmatch(r"\d{4}-\d/\d{2}", cnae):
            continue
        vinculos.append({"cnae": cnae, "descricao_cnae": desc, "item": item,
                         "subitem": subitem, "descricao_municipal": desc_sub})
    return vinculos


RADICAL = 5  # "medica" e "medicina" -> "medic": aproxima flexoes sem dicionario


def _radicais(texto: str) -> list[str]:
    return [t[:RADICAL] for t in tokens(texto)]


class Similaridade:
    """TF-IDF sobre os radicais das descricoes dos desdobros nacionais."""

    def __init__(self, textos: list[str]):
        n = len(textos) or 1
        df: dict[str, int] = {}
        for t in textos:
            for tk in set(_radicais(t)):
                df[tk] = df.get(tk, 0) + 1
        self.idf = {t: math.log(n / (1 + f)) + 1.0 for t, f in df.items()}

    def _vetor(self, texto: str) -> dict[str, float]:
        v: dict[str, float] = {}
        for t in _radicais(texto):
            v[t] = v.get(t, 0.0) + self.idf.get(t, 1.0)
        return v

    def cosseno(self, a: str, b: str) -> float:
        va, vb = self._vetor(a), self._vetor(b)
        if not va or not vb:
            return 0.0
        prod = sum(p * vb[t] for t, p in va.items() if t in vb)
        na = math.sqrt(sum(p * p for p in va.values()))
        nb = math.sqrt(sum(p * p for p in vb.values()))
        return prod / (na * nb)


def _nota(sim: Similaridade, vinculo: dict, opcao: dict) -> tuple[float, float, float, bool]:
    s_mun = sim.cosseno(vinculo["descricao_municipal"], opcao["descricao"])
    s_cnae = sim.cosseno(vinculo["descricao_cnae"], opcao["descricao"])
    peso_mun, peso_cnae = PESOS_GENERICO if vinculo["subitem"].endswith(".00") else PESOS_DESDOBRADO
    nota = peso_mun * s_mun + peso_cnae * s_cnae
    codigo_igual = vinculo["subitem"].replace(".", "") == opcao["ctribnac"]
    if codigo_igual and s_mun > 0:
        nota += BONUS_CODIGO
    return min(nota, 1.0), s_mun, s_cnae, codigo_igual


def propor() -> tuple[list[dict], dict]:
    desdobros = ler_desdobros()
    vinculos = ler_santarem()
    sim = Similaridade([d["descricao"] for lst in desdobros.values() for d in lst])

    grupos: dict[tuple[str, str], list[dict]] = {}
    for v in vinculos:
        grupos.setdefault((v["cnae"], v["item"]), []).append(v)

    linhas = []
    for (cnae, item), municipais in grupos.items():
        opcoes = desdobros.get(item, [])
        base = {
            "cnae": cnae,
            "descricao_cnae": municipais[0]["descricao_cnae"],
            "item": item,
            "qtd_desdobros": len(opcoes),
        }
        if not opcoes:
            for v in municipais:
                linhas.append({**base, "subitem_municipal": v["subitem"],
                               "descricao_municipal": v["descricao_municipal"],
                               "ctribnac": "", "descricao_ctribnac": "", "papel": "sem_desdobro",
                               "ranking": "", "pontuacao": 0.0,
                               "criterio": "subitem municipal sem correspondente na LC 116 / Anexo B"})
            continue

        subitens = "; ".join(v["subitem"] for v in municipais)
        descricoes = "; ".join(v["descricao_municipal"] for v in municipais)
        if len(opcoes) == 1:
            o = opcoes[0]
            linhas.append({**base, "subitem_municipal": subitens, "descricao_municipal": descricoes,
                           "ctribnac": o["ctribnac"], "descricao_ctribnac": o["descricao"],
                           "papel": "unico", "ranking": 1, "pontuacao": 1.0,
                           "criterio": "item com um único desdobro nacional"})
            continue

        ordem_anexo = {o["ctribnac"]: i for i, o in enumerate(opcoes)}
        avaliacao: dict[str, dict] = {}  # cTribNac -> melhor avaliacao entre os subitens municipais
        principais: set[str] = set()
        empatados: set[str] = set()
        for v in municipais:
            notas = []
            for o in opcoes:
                nota, s_mun, s_cnae, codigo_igual = _nota(sim, v, o)
                notas.append((nota, s_cnae, -ordem_anexo[o["ctribnac"]], o))
                atual = avaliacao.get(o["ctribnac"])
                if atual is None or nota > atual["nota"]:
                    avaliacao[o["ctribnac"]] = {"nota": nota, "s_mun": s_mun, "s_cnae": s_cnae,
                                                "codigo_igual": codigo_igual, "opcao": o}
            notas.sort(key=lambda x: x[:3], reverse=True)
            principais.add(notas[0][3]["ctribnac"])
            if notas[0][0] == notas[1][0]:
                empatados.add(notas[0][3]["ctribnac"])

        ranqueados = sorted(
            avaliacao.values(),
            key=lambda a: (a["opcao"]["ctribnac"] in principais, a["nota"], a["s_cnae"],
                           -ordem_anexo[a["opcao"]["ctribnac"]]),
            reverse=True,
        )
        for posicao, a in enumerate(ranqueados, start=1):
            o = a["opcao"]
            criterio = f"texto municipal {a['s_mun']:.2f} · CNAE {a['s_cnae']:.2f}"
            if a["codigo_igual"]:
                criterio += " · código municipal = cTribNac"
            if o["ctribnac"] in empatados:
                criterio += " · empate, desempatado pelo CNAE / ordem do Anexo B"
            linhas.append({**base, "subitem_municipal": subitens, "descricao_municipal": descricoes,
                           "ctribnac": o["ctribnac"], "descricao_ctribnac": o["descricao"],
                           "papel": "principal" if o["ctribnac"] in principais else "complementar",
                           "ranking": posicao, "pontuacao": round(a["nota"], 3),
                           "criterio": criterio})

    resumo: dict = {
        "fonte": "Santarém/PA - Relação CNAE x Subitem (KB Markdown)",
        "vinculos_santarem": len(vinculos),
        "cnaes": len({l["cnae"] for l in linhas}),
        "pares_cnae_item": len(grupos),
        "linhas": len(linhas),
    }
    for linha in linhas:
        resumo[linha["papel"]] = resumo.get(linha["papel"], 0) + 1
    resumo["empates"] = sum(1 for l in linhas if "empate" in l["criterio"])
    resumo["cnaes_com_varios_desdobros"] = len(
        {l["cnae"] for l in linhas if l["papel"] in ("principal", "complementar")}
    )
    resumo["ctribnac_distintos"] = len({l["ctribnac"] for l in linhas if l["ctribnac"]})
    resumo["desdobros_total"] = sum(len(x) for x in desdobros.values())
    return linhas, resumo


COLUNAS = [
    ("CNAE", "cnae", 11),
    ("Descrição do CNAE", "descricao_cnae", 45),
    ("Item LC 116", "item", 9),
    ("Subitem Santarém", "subitem_municipal", 11),
    ("Descrição Santarém", "descricao_municipal", 40),
    ("Nº desdobros do item", "qtd_desdobros", 10),
    ("cTribNac", "ctribnac", 10),
    ("Descrição do cTribNac", "descricao_ctribnac", 50),
    ("Papel", "papel", 13),
    ("Ranking no item", "ranking", 9),
    ("Pontuação", "pontuacao", 9),
    ("Critério", "criterio", 40),
]
COLUNAS_REVISAO = [("DECISÃO", 14), ("Revisor / observação", 40)]
ORDEM_PAPEL = {"principal": 0, "unico": 0, "complementar": 1, "sem_desdobro": 2}


def gravar_xlsx(linhas: list[dict], resumo: dict, caminho: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "CNAE x cTribNac"
    cab = [c[0] for c in COLUNAS] + [c[0] for c in COLUNAS_REVISAO]
    ws.append(cab)
    for linha in sorted(linhas, key=lambda l: (l["cnae"], l["item"], ORDEM_PAPEL[l["papel"]],
                                               l["ranking"] or 0)):
        ws.append([linha[c[1]] for c in COLUNAS] + [""] * len(COLUNAS_REVISAO))
    negrito = Font(bold=True)
    amarelo = PatternFill("solid", fgColor="FFF2CC")
    for i, largura in enumerate([c[2] for c in COLUNAS] + [c[1] for c in COLUNAS_REVISAO], start=1):
        letra = ws.cell(row=1, column=i).column_letter
        ws.column_dimensions[letra].width = largura
        ws.cell(row=1, column=i).font = negrito
        ws.cell(row=1, column=i).alignment = Alignment(wrap_text=True, vertical="top")
    primeira_rev = len(COLUNAS) + 1
    for col in range(primeira_rev, primeira_rev + len(COLUNAS_REVISAO)):
        for row in range(1, ws.max_row + 1):
            ws.cell(row=row, column=col).fill = amarelo
    letra_dec = ws.cell(row=1, column=primeira_rev).column_letter
    dv = DataValidation(type="list", formula1='"Aprovar,Rejeitar"', allow_blank=True)
    dv.add(f"{letra_dec}2:{letra_dec}{ws.max_row}")
    ws.add_data_validation(dv)
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = ws.dimensions

    r = wb.create_sheet("Resumo")
    r.append(["Indicador", "Valor"])
    r.append(["Fonte única da análise", resumo["fonte"]])
    for chave, rotulo in [
        ("vinculos_santarem", "Vínculos CNAE × subitem de Santarém lidos"),
        ("cnaes", "CNAEs"),
        ("pares_cnae_item", "Pares CNAE × item LC 116"),
        ("linhas", "Linhas CNAE × cTribNac"),
        ("unico", "Papel 'unico' (item com um só desdobro)"),
        ("principal", "Papel 'principal' (desdobro mais semelhante)"),
        ("complementar", "Papel 'complementar' (demais desdobros do mesmo item)"),
        ("sem_desdobro", "Subitem municipal sem correspondente na LC 116 / Anexo B"),
        ("empates", "Principais escolhidos por desempate"),
        ("cnaes_com_varios_desdobros", "CNAEs com item de vários desdobros"),
        ("ctribnac_distintos", "cTribNac distintos correlacionados"),
        ("desdobros_total", "cTribNac existentes no Anexo B"),
    ]:
        r.append([rotulo, resumo.get(chave, 0)])
    r.column_dimensions["A"].width = 50
    r.cell(row=1, column=1).font = negrito
    r.cell(row=1, column=2).font = negrito
    caminho.parent.mkdir(parents=True, exist_ok=True)
    wb.save(caminho)


def main() -> int:
    linhas, resumo = propor()
    destino = SAIDA / "PROPOSTA_CNAE_x_cTribNac_Santarem.xlsx"
    gravar_xlsx(linhas, resumo, destino)
    (SAIDA / "proposta_cnae_ctribnac_santarem_resumo.json").write_text(
        json.dumps(resumo, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    print(f"  {destino.relative_to(RAIZ)}: {len(linhas)} linhas")
    for k, v in resumo.items():
        print(f"    {k}: {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
