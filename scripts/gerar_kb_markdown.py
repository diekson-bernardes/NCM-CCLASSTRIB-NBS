"""Converte fontes em PDF/XLSX da pasta KB em bases de conhecimento Markdown.

Uso:
    python scripts/gerar_kb_markdown.py

Entradas (KB/):
    cnae-lc116/Relação_Prefeitura_Santarem.pdf
    nfse-rtc/anexo_b-nbs2-lista_servico_nacional-snnfse-*.xlsx

Saidas (KB/):
    cnae-lc116/Santarem_Relacao_CNAE_x_Subitem.md
    nfse-rtc/AnexoB_Lista_Servico_Nacional_NBS2.md

O Markdown preserva a redacao e a ordem do documento de origem (so as quebras de
linha do PDF sao desfeitas) e passa a ser a fonte lida por build_dataset.py. O
original continua na pasta para conferencia; o hash dele fica no cabecalho do .md,
de modo que uma troca do PDF/planilha sem regenerar o Markdown e detectavel.
"""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

import openpyxl

RAIZ = Path(__file__).resolve().parents[1]
KB = RAIZ / "KB"

SANTAREM_PDF = KB / "cnae-lc116" / "Relação_Prefeitura_Santarem.pdf"
SANTAREM_MD = KB / "cnae-lc116" / "Santarem_Relacao_CNAE_x_Subitem.md"
ANEXO_B_GLOB = "nfse-rtc/anexo_b-nbs2-lista_servico_nacional-snnfse-*.xlsx"
ANEXO_B_MD = KB / "nfse-rtc" / "AnexoB_Lista_Servico_Nacional_NBS2.md"

CABECALHO_SANTAREM = {
    "PREFEITURA DE SANTARÉM",
    "SECRETARIA MUNICIPAL DE FINANÇAS",
    "COORDENADORIA DA RECEITA MUNICIPAL",
    "DIVISÃO DE FISCALIZAÇÃO TRIBUTÁRIA",
    "RELAÇÃO CNAE X SUBITEM",
}
RE_CNAE = re.compile(r"^(\d{4}-\d/\d{2}) - (.*)$")
RE_SUBITEM = re.compile(r"^(\d{2})\.(\d{2})\.(\d{2}) - (.*)$")


def _sha256(caminho: Path) -> str:
    return hashlib.sha256(caminho.read_bytes()).hexdigest()


def _cel(texto) -> str:
    """Texto seguro para uma celula de tabela Markdown."""
    if texto is None:
        return ""
    return re.sub(r"\s+", " ", str(texto)).strip().replace("|", "\\|")


# ------------------------------------------------------------------ Santarem


def ler_santarem(pdf_path: Path) -> tuple[list[dict], str]:
    """Le a 'Relação CNAE x Subitem' de Santarem-PA.

    O relatorio e texto corrido: uma linha 'NNNN-N/NN - descricao' abre o CNAE e
    as linhas 'NN.NN.NN - DESCRICAO' seguintes sao os subitens vinculados a ele.
    Descricoes longas quebram em linhas sem codigo, que sao emendadas na anterior.
    """
    import pdfplumber

    registros: list[dict] = []
    emitido = ""
    cnae_atual: dict | None = None
    ultimo: dict | None = None  # o que recebe as linhas de continuacao
    with pdfplumber.open(pdf_path) as pdf:
        for pagina in pdf.pages:
            for linha in (pagina.extract_text() or "").splitlines():
                linha = linha.strip()
                if not linha or linha in CABECALHO_SANTAREM:
                    continue
                if linha.startswith("Em ") and " as " in linha:
                    emitido = emitido or linha
                    continue
                if re.fullmatch(r"P.g \d+", linha):
                    continue
                m = RE_CNAE.match(linha)
                if m:
                    cnae_atual = {"cnae": m.group(1), "descricao": m.group(2), "subitens": []}
                    registros.append(cnae_atual)
                    ultimo = cnae_atual
                    continue
                m = RE_SUBITEM.match(linha)
                if m and cnae_atual is not None:
                    sub = {
                        "subitem": f"{m.group(1)}.{m.group(2)}.{m.group(3)}",
                        "item": f"{m.group(1)}.{m.group(2)}",
                        "descricao": m.group(4),
                    }
                    cnae_atual["subitens"].append(sub)
                    ultimo = sub
                    continue
                if ultimo is None:
                    raise SystemExit(f"Linha fora de contexto no PDF de Santarem: {linha!r}")
                ultimo["descricao"] = f"{ultimo['descricao']} {linha}"
    return registros, emitido


def escrever_santarem(registros: list[dict], emitido: str, origem: Path) -> None:
    pares = [(r, s) for r in registros for s in r["subitens"]]
    sem_subitem = [r for r in registros if not r["subitens"]]
    subitens = {s["subitem"] for _, s in pares}
    itens = {s["item"] for _, s in pares}
    linhas = [
        "# Santarém/PA — Relação CNAE × Subitem da lista de serviços",
        "",
        "Base de conhecimento gerada por `scripts/gerar_kb_markdown.py` a partir do",
        "relatório oficial da prefeitura. Não editar à mão: regenere a partir do PDF.",
        "",
        "| Campo | Valor |",
        "|---|---|",
        "| Órgão | Prefeitura de Santarém/PA — Secretaria Municipal de Finanças, Coordenadoria da Receita Municipal, Divisão de Fiscalização Tributária |",
        "| Documento | Relação CNAE x Subitem |",
        f"| Emissão | {_cel(emitido)} |",
        f"| Arquivo de origem | `{origem.relative_to(RAIZ).as_posix()}` |",
        f"| SHA-256 da origem | `{_sha256(origem)}` |",
        f"| CNAEs listados | {len(registros)} |",
        f"| Vínculos CNAE × subitem | {len(pares)} |",
        f"| Subitens municipais distintos | {len(subitens)} |",
        f"| Itens da LC 116/03 distintos | {len(itens)} |",
        "",
        "## Como ler",
        "",
        "- **Subitem municipal** tem três níveis (`NN.NN.NN`): os dois primeiros são o",
        "  item da LC 116/2003; o terceiro é o desdobramento do município (`00` quando",
        "  não há desdobramento). Esse desdobramento **não** é o desdobro nacional da",
        "  NFS-e (cTribNac).",
        "- **Item LC 116** é a chave usada pela ferramenta para chegar a NBS, indOP e",
        "  cClassTrib (Anexo VIII).",
        "- A descrição do subitem é a do município, em caixa alta como no relatório.",
        "  Erros de digitação do original foram mantidos.",
        "",
    ]
    if sem_subitem:
        linhas += [
            "CNAEs listados sem subitem no relatório: "
            + ", ".join(r["cnae"] for r in sem_subitem),
            "",
        ]
    linhas += [
        "## Vínculos",
        "",
        "| CNAE | Descrição do CNAE | Subitem municipal | Item LC 116 | Descrição do subitem |",
        "|---|---|---|---|---|",
    ]
    for r, s in pares:
        linhas.append(
            f"| {r['cnae']} | {_cel(r['descricao'])} | {s['subitem']} | {s['item']} | {_cel(s['descricao'])} |"
        )
    SANTAREM_MD.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    print(f"  {SANTAREM_MD.relative_to(RAIZ)}: {len(registros)} CNAEs, {len(pares)} vinculos")


# ------------------------------------------------------------------- Anexo B


def _ctribnac(item: int, subitem: int, desdobro: int) -> str:
    return f"{item:02d}{subitem:02d}{desdobro:02d}"


def escrever_anexo_b(xlsx: Path) -> None:
    wb = openpyxl.load_workbook(xlsx, read_only=True, data_only=True)
    lista = wb["LISTA.SERV.NAC."]
    nbs = wb["LISTA.NBS_v2.0"]

    servicos = []
    for cod, item, sub, desd, desc in lista.iter_rows(min_row=2, values_only=True):
        if item is None:
            continue
        item, sub, desd = int(item), int(sub), int(desd)
        if sub == 0:
            nivel = "item"
        elif desd == 0:
            nivel = "subitem"
        else:
            nivel = "desdobro"
        codigo = _ctribnac(item, sub, desd)
        if cod is not None and int(cod) != int(codigo):
            raise SystemExit(f"cTribNac divergente na planilha: {cod} x {codigo}")
        servicos.append((codigo if nivel == "desdobro" else "", item, sub, desd, nivel, desc))

    codigos_nbs = []
    for cod, desc in nbs.iter_rows(min_row=2, values_only=True):
        if cod is None:
            continue
        cod = str(cod)
        if re.fullmatch(r"\d{5}", cod):  # a planilha grava '1.0101' como numero 10101
            cod = f"{cod[0]}.{cod[1:]}"
        codigos_nbs.append((cod, desc))

    desdobros = [s for s in servicos if s[4] == "desdobro"]
    sub_com_varios = {}
    for s in desdobros:
        sub_com_varios.setdefault((s[1], s[2]), []).append(s)
    multiplos = sum(1 for v in sub_com_varios.values() if len(v) > 1)

    linhas = [
        "# Anexo B da NFS-e — Lista de Serviço Nacional e NBS 2.0",
        "",
        "Base de conhecimento gerada por `scripts/gerar_kb_markdown.py` a partir da",
        "planilha oficial do Sistema Nacional NFS-e. Não editar à mão: regenere a",
        "partir do XLSX.",
        "",
        "| Campo | Valor |",
        "|---|---|",
        "| Órgão | Receita Federal / Sistema Nacional NFS-e |",
        "| Documento | Anexo B — NBS 2.0 e Lista de Serviço Nacional (SNNFSe), v1.01 de 22/01/2026 |",
        f"| Arquivo de origem | `{xlsx.relative_to(RAIZ).as_posix()}` |",
        f"| SHA-256 da origem | `{_sha256(xlsx)}` |",
        f"| Itens / subitens / desdobros | {sum(s[4]=='item' for s in servicos)} / {sum(s[4]=='subitem' for s in servicos)} / {len(desdobros)} |",
        f"| Subitens com mais de um desdobro | {multiplos} |",
        f"| Códigos NBS 2.0 | {len(codigos_nbs)} |",
        "",
        "## Como ler",
        "",
        "- **cTribNac** (código de tributação nacional, 6 dígitos) = item (2) +",
        "  subitem (2) + desdobro nacional (2). É o código informado na DPS/NFS-e.",
        "  Só as linhas de desdobro têm cTribNac; item e subitem são agrupadores.",
        "- O subitem corresponde ao item da LC 116/2003 usado no Anexo VIII",
        "  (ex.: cTribNac `010301` → item LC 116 `01.03`).",
        "- O Anexo B **não** traz CNAE. A associação CNAE × cTribNac é proposta em",
        "  `Docs/analise/` e depende de revisão humana.",
        "",
        "## 1. Lista de Serviço Nacional (aba LISTA.SERV.NAC.)",
        "",
        "| cTribNac | Item LC 116 | Nível | Descrição |",
        "|---|---|---|---|",
    ]
    for cod, item, sub, desd, nivel, desc in servicos:
        item_lc = f"{item:02d}" if nivel == "item" else f"{item:02d}.{sub:02d}"
        linhas.append(f"| {cod} | {item_lc} | {nivel} | {_cel(desc)} |")
    linhas += [
        "",
        "## 2. NBS 2.0 (aba LISTA.NBS_v2.0)",
        "",
        "| Código NBS | Descrição |",
        "|---|---|",
    ]
    for cod, desc in codigos_nbs:
        linhas.append(f"| {cod} | {_cel(desc)} |")
    ANEXO_B_MD.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    print(
        f"  {ANEXO_B_MD.relative_to(RAIZ)}: {len(desdobros)} cTribNac, {len(codigos_nbs)} NBS"
    )


def main() -> int:
    print("Gerando bases Markdown a partir de KB/ ...")
    registros, emitido = ler_santarem(SANTAREM_PDF)
    escrever_santarem(registros, emitido, SANTAREM_PDF)
    achados = sorted(KB.glob(ANEXO_B_GLOB))
    achados = [a for a in achados if not a.name.startswith("~$")]
    if not achados:
        raise SystemExit(f"Fonte nao encontrada em KB: {ANEXO_B_GLOB}")
    escrever_anexo_b(achados[-1])
    return 0


if __name__ == "__main__":
    sys.exit(main())
