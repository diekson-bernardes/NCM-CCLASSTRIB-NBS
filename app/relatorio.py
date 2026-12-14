"""Geracao dos arquivos de saida (XLSX, CSV e JSON) da correlacao."""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .correlacao import linhas_detalhe, resumo
from .dados import base

CABECALHO = [
    "CNAE", "Tipo", "Descrição CNAE", "Seção CNAE", "Natureza",
    "Item LC 116/03", "Descrição item",
    "cTribNac", "Município", "Código municipal", "Alíquota ISS (%)",
    "NBS", "Descrição NBS",
    "indOP", "Descrição indOP", "Local de incidência",
    "cClassTrib", "Nome cClassTrib", "CST IBS/CBS",
    "Confiança", "Origem", "Alertas",
]

# Largura por nome de coluna, e nao por indice: assim acrescentar coluna no meio
# do CABECALHO nao desloca a largura de todas as seguintes em silencio.
LARGURAS = {
    "CNAE": 12, "Tipo": 11, "Descrição CNAE": 45, "Seção CNAE": 30, "Natureza": 20,
    "Item LC 116/03": 13, "Descrição item": 45,
    "cTribNac": 14, "Município": 16, "Código municipal": 26, "Alíquota ISS (%)": 14,
    "NBS": 15, "Descrição NBS": 45, "indOP": 10, "Descrição indOP": 40,
    "Local de incidência": 32, "cClassTrib": 12, "Nome cClassTrib": 40,
    "CST IBS/CBS": 12, "Confiança": 12, "Origem": 45, "Alertas": 60,
}

_AZUL = PatternFill("solid", fgColor="1F3864")
_CINZA = PatternFill("solid", fgColor="F2F2F2")


def _ajusta(ws, larguras: dict[int, int]) -> None:
    for col, largura in larguras.items():
        ws.column_dimensions[get_column_letter(col)].width = largura


def gerar_xlsx(cartao: dict, resultados: list[dict]) -> bytes:
    wb = Workbook()

    ws = wb.active
    ws.title = "Correlacao"
    ws.append(CABECALHO)
    for celula in ws[1]:
        celula.font = Font(bold=True, color="FFFFFF")
        celula.fill = _AZUL
        celula.alignment = Alignment(vertical="center", wrap_text=True)
    for linha in linhas_detalhe(resultados):
        ws.append([linha.get(c, "") for c in CABECALHO])
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    _ajusta(ws, {i: LARGURAS.get(nome, 20) for i, nome in enumerate(CABECALHO, 1)})

    wsr = wb.create_sheet("Resumo")
    r = resumo(resultados)
    dados = [
        ("Gerado em", datetime.now().strftime("%d/%m/%Y %H:%M")),
        ("CNPJ", cartao.get("cnpj", "")),
        ("Nome empresarial", cartao.get("nome_empresarial", "")),
        ("Nome fantasia", cartao.get("nome_fantasia", "")),
        ("Municipio/UF", f"{cartao.get('municipio','')} / {cartao.get('uf','')}"),
        ("Natureza juridica", cartao.get("natureza_juridica", "")),
        ("Situacao cadastral", cartao.get("situacao", "")),
        ("", ""),
        ("CNAEs analisados", r["cnaes"]),
        ("CNAEs de servico (vinculo oficial)", r["servicos"]),
        ("CNAEs de servico (sugestao a validar)", r["servicos_sugeridos"]),
        ("CNAEs de operacao com bens", r["bens"]),
        ("Itens da LC 116/03 distintos", r["itens_lc116"]),
        ("Codigos NBS distintos", r["nbs"]),
        ("Codigos cClassTrib distintos", r["cclasstrib"]),
    ]
    for chave, valor in dados:
        wsr.append([chave, valor])
    for linha in wsr.iter_rows(min_col=1, max_col=1):
        linha[0].font = Font(bold=True)
    _ajusta(wsr, {1: 40, 2: 60})

    wsf = wb.create_sheet("Fontes")
    wsf.append(["Arquivo (KB)", "Titulo", "Orgao", "Versao", "URL", "SHA-256", "Baixado em"])
    for celula in wsf[1]:
        celula.font = Font(bold=True)
        celula.fill = _CINZA
    for fonte in base().versao_fontes():
        wsf.append([
            fonte.get("arquivo", ""), fonte.get("titulo", ""), fonte.get("orgao", ""),
            fonte.get("versao", ""), fonte.get("url", ""), fonte.get("sha256", "")[:16],
            fonte.get("baixado_em", ""),
        ])
    _ajusta(wsf, {1: 55, 2: 55, 3: 35, 4: 28, 5: 70, 6: 20, 7: 20})

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


CABECALHO_NCM = [
    "NCM", "Descrição NCM", "Vigente", "Regime", "Anexo LC 214/2025",
    "Item do anexo", "Texto do anexo", "cClassTrib", "Nome cClassTrib",
    "CST IBS/CBS", "Descrição CST", "Redução IBS (%)", "Redução CBS (%)",
    "Base legal", "indOP aplicáveis", "Observação",
]


def gerar_xlsx_ncm(consulta: dict) -> bytes:
    from .ncm import linhas_detalhe as linhas_ncm

    wb = Workbook()
    ws = wb.active
    ws.title = "NCM"
    ws.append(CABECALHO_NCM)
    for celula in ws[1]:
        celula.font = Font(bold=True, color="FFFFFF")
        celula.fill = _AZUL
        celula.alignment = Alignment(vertical="center", wrap_text=True)
    for linha in linhas_ncm(consulta):
        ws.append([linha.get(c, "") for c in CABECALHO_NCM])
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    _ajusta(ws, {1: 14, 2: 50, 3: 9, 4: 26, 5: 18, 6: 14, 7: 70, 8: 12, 9: 45,
                 10: 12, 11: 28, 12: 14, 13: 14, 14: 20, 15: 26, 16: 45})

    wsi = wb.create_sheet("indOP")
    wsi.append(["indOP", "Tipo de operação", "Característica", "Local do fornecimento",
                "Dispositivo LC 214/2025"])
    for celula in wsi[1]:
        celula.font = Font(bold=True)
        celula.fill = _CINZA
    for indop in consulta["indops"]:
        wsi.append([indop["indop"], indop["tipo_operacao"], indop["caracteristica"],
                    indop["local_fornecimento"], indop["dispositivo_lc214"]])
    _ajusta(wsi, {1: 10, 2: 30, 3: 55, 4: 55, 5: 25})

    wsh = wb.create_sheet("Hierarquia e alertas")
    wsh.append(["Nível", "Código", "Descrição"])
    for celula in wsh[1]:
        celula.font = Font(bold=True)
        celula.fill = _CINZA
    for nivel in consulta["hierarquia"]:
        wsh.append([nivel["nivel"], nivel["codigo"], nivel["descricao"]])
    wsh.append([])
    wsh.append(["Alertas"])
    for alerta in consulta["alertas"]:
        wsh.append(["", alerta])
    _ajusta(wsh, {1: 8, 2: 16, 3: 90})

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def gerar_csv_ncm(consulta: dict) -> bytes:
    from .ncm import linhas_detalhe as linhas_ncm

    buffer = io.StringIO()
    escritor = csv.DictWriter(buffer, fieldnames=CABECALHO_NCM, delimiter=";",
                              extrasaction="ignore")
    escritor.writeheader()
    for linha in linhas_ncm(consulta):
        escritor.writerow(linha)
    return buffer.getvalue().encode("utf-8-sig")


def gerar_json_ncm(consulta: dict) -> bytes:
    payload = {
        "gerado_em": datetime.now().isoformat(timespec="seconds"),
        "consulta": consulta,
        "fontes": base().versao_fontes(),
    }
    return json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8")


def gerar_csv(resultados: list[dict]) -> bytes:
    buffer = io.StringIO()
    escritor = csv.DictWriter(buffer, fieldnames=CABECALHO, delimiter=";", extrasaction="ignore")
    escritor.writeheader()
    for linha in linhas_detalhe(resultados):
        escritor.writerow(linha)
    return buffer.getvalue().encode("utf-8-sig")


def gerar_json(cartao: dict, resultados: list[dict]) -> bytes:
    payload = {
        "gerado_em": datetime.now().isoformat(timespec="seconds"),
        "empresa": cartao,
        "resumo": resumo(resultados),
        "correlacoes": resultados,
        "fontes": base().versao_fontes(),
    }
    return json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8")


# ------------------------------------------------------------------ cesta

def _aba_fontes(wb) -> None:
    ws = wb.create_sheet("Fontes")
    ws.append(["Arquivo (KB)", "Título", "Órgão", "Versão", "URL", "SHA-256", "Baixado em"])
    for celula in ws[1]:
        celula.font = Font(bold=True)
        celula.fill = _CINZA
    for fonte in base().versao_fontes():
        ws.append([
            fonte.get("arquivo", ""), fonte.get("titulo", ""), fonte.get("orgao", ""),
            fonte.get("versao", ""), fonte.get("url", ""), fonte.get("sha256", "")[:16],
            fonte.get("baixado_em", ""),
        ])
    _ajusta(ws, {1: 55, 2: 55, 3: 35, 4: 28, 5: 70, 6: 20, 7: 20})


def gerar_xlsx_cesta(cesta: dict) -> bytes:
    """Planilha consolidada da cesta: linhas, resumo, consultas e fontes."""
    from .cesta import COLUNAS, linhas as linhas_cesta, resumo as resumo_cesta

    wb = Workbook()
    ws = wb.active
    ws.title = "Consolidado"
    ws.append(COLUNAS)
    for celula in ws[1]:
        celula.font = Font(bold=True, color="FFFFFF")
        celula.fill = _AZUL
        celula.alignment = Alignment(vertical="center", wrap_text=True)
    for linha in linhas_cesta(cesta):
        ws.append([linha.get(c, "") for c in COLUNAS])
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    _ajusta(ws, {1: 26, 2: 16, 3: 14, 4: 45, 5: 14, 6: 15, 7: 45, 8: 22, 9: 12,
                 10: 42, 11: 12, 12: 13, 13: 13, 14: 22, 15: 60, 16: 22, 17: 60})

    r = resumo_cesta(cesta)
    wsr = wb.create_sheet("Resumo")
    for chave, valor in [
        ("Gerado em", datetime.now().strftime("%d/%m/%Y %H:%M")),
        ("Cesta criada em", cesta.get("criada_em", "")),
        ("", ""),
        ("Consultas", r["consultas"]),
        ("  cartão CNPJ / CNAE", r["consultas_cnae"]),
        ("  NCM", r["consultas_ncm"]),
        ("Linhas consolidadas", r["linhas"]),
        ("Códigos distintos", r["codigos"]),
        ("cClassTrib distintos", r["cclasstrib"]),
        ("", ""),
        ("Linhas com alíquota zero (redução 100%)", r["aliquota_zero"]),
        ("Linhas com redução de 60%", r["reducao_60"]),
        ("Linhas com redução de 30%", r["reducao_30"]),
        ("Linhas de tributação integral (CST 000)", r["integral"]),
        ("Linhas a validar (similaridade)", r["a_validar"]),
        ("Linhas com Imposto Seletivo", r["imposto_seletivo"]),
        ("Linhas em cláusula de exceção", r["excecoes"]),
    ]:
        wsr.append([chave, valor])
    wsr.append([])
    wsr.append(["CST", "Descrição", "Linhas"])
    for celula in wsr[wsr.max_row]:
        celula.font = Font(bold=True)
        celula.fill = _CINZA
    for grupo in r["top_cst"]:
        wsr.append([grupo["cst"], grupo["descricao"], grupo["linhas"]])
    wsr.append([])
    wsr.append(["cClassTrib", "Nome", "Linhas"])
    for celula in wsr[wsr.max_row]:
        celula.font = Font(bold=True)
        celula.fill = _CINZA
    for grupo in r["top_cclasstrib"]:
        wsr.append([grupo["cclasstrib"], grupo["nome"], grupo["linhas"]])
    for linha in wsr.iter_rows(min_col=1, max_col=1):
        if linha[0].value and str(linha[0].value)[0].isupper():
            linha[0].font = Font(bold=True)
    _ajusta(wsr, {1: 42, 2: 60, 3: 12})

    wsc = wb.create_sheet("Consultas")
    wsc.append(["#", "Tipo", "Consulta", "Descrição", "Detalhe", "Adicionada em"])
    for celula in wsc[1]:
        celula.font = Font(bold=True)
        celula.fill = _CINZA
    for ordem, item in enumerate(cesta["itens"], start=1):
        wsc.append([
            ordem,
            "Cartão CNPJ" if item["tipo"] == "cnae" else "NCM",
            item["rotulo"], item["titulo"], item["detalhe"], item["adicionado_em"],
        ])
    _ajusta(wsc, {1: 5, 2: 14, 3: 26, 4: 55, 5: 30, 6: 18})

    _aba_fontes(wb)

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def gerar_csv_cesta(cesta: dict) -> bytes:
    from .cesta import COLUNAS, linhas as linhas_cesta

    buffer = io.StringIO()
    escritor = csv.DictWriter(buffer, fieldnames=COLUNAS, delimiter=";",
                              extrasaction="ignore")
    escritor.writeheader()
    for linha in linhas_cesta(cesta):
        escritor.writerow(linha)
    return buffer.getvalue().encode("utf-8-sig")


def gerar_json_cesta(cesta: dict) -> bytes:
    from .cesta import linhas as linhas_cesta, resumo as resumo_cesta

    payload = {
        "gerado_em": datetime.now().isoformat(timespec="seconds"),
        "cesta": {
            "criada_em": cesta.get("criada_em", ""),
            "consultas": [
                {k: v for k, v in item.items() if k != "linhas"}
                for item in cesta["itens"]
            ],
        },
        "resumo": resumo_cesta(cesta),
        "linhas": linhas_cesta(cesta),
        "fontes": base().versao_fontes(),
    }
    return json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8")


# ------------------------------------------------------------- lote de NCM

CABECALHO_LOTE = ["Referência"] + CABECALHO_NCM


def gerar_xlsx_lote(lote: dict) -> bytes:
    """Planilha do lote: visao por NCM, detalhamento, indicadores e fontes."""
    from .lote import (COLUNAS_PRODUTOS, COLUNAS_RESUMO,
                       linhas_detalhe as detalhe, linhas_produtos, linhas_resumo)

    wb = Workbook()
    ws = wb.active
    ws.title = "Resumo por NCM"
    ws.append(COLUNAS_RESUMO)
    for celula in ws[1]:
        celula.font = Font(bold=True, color="FFFFFF")
        celula.fill = _AZUL
        celula.alignment = Alignment(vertical="center", wrap_text=True)
    for linha in linhas_resumo(lote):
        ws.append([linha.get(c, "") for c in COLUNAS_RESUMO])
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    _ajusta(ws, {1: 14, 2: 32, 3: 50, 4: 9, 5: 22, 6: 34, 7: 26, 8: 14,
                 9: 14, 10: 14, 11: 16, 12: 16})

    wsd = wb.create_sheet("Detalhado")
    wsd.append(CABECALHO_LOTE)
    for celula in wsd[1]:
        celula.font = Font(bold=True, color="FFFFFF")
        celula.fill = _AZUL
        celula.alignment = Alignment(vertical="center", wrap_text=True)
    for linha in detalhe(lote):
        wsd.append([linha.get(c, "") for c in CABECALHO_LOTE])
    wsd.freeze_panes = "A2"
    wsd.auto_filter.ref = wsd.dimensions
    _ajusta(wsd, {1: 30, 2: 14, 3: 50, 4: 9, 5: 26, 6: 18, 7: 14, 8: 70, 9: 12,
                  10: 45, 11: 12, 12: 28, 13: 14, 14: 14, 15: 26, 16: 45, 17: 45})

    # Aba por produto: so existe quando a planilha trouxe produto (codigo ou
    # nome). As abas acima deduplicam por NCM; esta devolve cada linha da
    # planilha, que e o que o cliente reconhece como "os meus produtos".
    produtos = linhas_produtos(lote)
    if produtos:
        wsp = wb.create_sheet("Produtos da planilha")
        wsp.append(COLUNAS_PRODUTOS)
        for celula in wsp[1]:
            celula.font = Font(bold=True, color="FFFFFF")
            celula.fill = _AZUL
            celula.alignment = Alignment(vertical="center", wrap_text=True)
        for linha in produtos:
            wsp.append([linha.get(c, "") for c in COLUNAS_PRODUTOS])
        wsp.freeze_panes = "A2"
        wsp.auto_filter.ref = wsp.dimensions
        _ajusta(wsp, {1: 18, 2: 46, 3: 14, 4: 50, 5: 9, 6: 22, 7: 34, 8: 26,
                      9: 14, 10: 14, 11: 14, 12: 16, 13: 16})

    r = lote["resumo"]
    wsi = wb.create_sheet("Indicadores")
    for chave, valor in [
        ("Gerado em", datetime.now().strftime("%d/%m/%Y %H:%M")),
        ("", ""),
        ("NCMs consultados", r["total"]),
        ("Localizados na tabela vigente", r["encontrados"]),
        ("Não localizados", r["nao_localizados"]),
        ("Com vigência encerrada", r["nao_vigentes"]),
        ("", ""),
        ("Com regime diferenciado", r["com_regime"]),
        ("Tributação integral", r["integral"]),
        ("Com alíquota zero (redução 100%)", r["aliquota_zero"]),
        ("Com redução de 60%", r["reducao_60"]),
        ("Com redução de 30%", r["reducao_30"]),
        ("", ""),
        ("Sujeitos ao Imposto Seletivo", r["imposto_seletivo"]),
        ("Citados em cláusula de exceção", r["excecoes"]),
    ]:
        wsi.append([chave, valor])
    wsi.append([])
    wsi.append(["Anexo da LC 214/2025", "NCMs"])
    for celula in wsi[wsi.max_row]:
        celula.font = Font(bold=True)
        celula.fill = _CINZA
    for grupo in r["por_anexo"]:
        wsi.append([grupo["anexo"], grupo["ncms"]])
    if lote["avisos"]:
        wsi.append([])
        wsi.append(["Avisos da importação"])
        for aviso in lote["avisos"]:
            wsi.append(["", aviso])
    for linha in wsi.iter_rows(min_col=1, max_col=1):
        if linha[0].value:
            linha[0].font = Font(bold=True)
    _ajusta(wsi, {1: 40, 2: 70})

    _aba_fontes(wb)

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def gerar_csv_lote(lote: dict) -> bytes:
    from .lote import COLUNAS_RESUMO, linhas_resumo

    buffer = io.StringIO()
    escritor = csv.DictWriter(buffer, fieldnames=COLUNAS_RESUMO, delimiter=";",
                              extrasaction="ignore")
    escritor.writeheader()
    for linha in linhas_resumo(lote):
        escritor.writerow(linha)
    return buffer.getvalue().encode("utf-8-sig")


def gerar_json_lote(lote: dict) -> bytes:
    from .lote import linhas_detalhe as detalhe, linhas_resumo

    payload = {
        "gerado_em": datetime.now().isoformat(timespec="seconds"),
        "resumo": lote["resumo"],
        "avisos": lote["avisos"],
        "ncms": linhas_resumo(lote),
        "linhas": detalhe(lote),
        "fontes": base().versao_fontes(),
    }
    return json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8")


# ------------------------------------------------------ catalogo de produtos


def gerar_xlsx_catalogo(produtos: list[dict], cliente: dict | None = None) -> bytes:
    """Planilha do catalogo de um cliente: produtos, situacao e procedencia."""
    from .catalogo import COLUNAS_PLANILHA, SITUACAO, linhas_para_planilha

    wb = Workbook()
    ws = wb.active
    ws.title = "Catálogo"
    ws.append(COLUNAS_PLANILHA)
    for celula in ws[1]:
        celula.font = Font(bold=True, color="FFFFFF")
        celula.fill = _AZUL
        celula.alignment = Alignment(vertical="center", wrap_text=True)
    for linha in linhas_para_planilha(produtos):
        ws.append([linha.get(c, "") for c in COLUNAS_PLANILHA])
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    _ajusta(ws, {1: 18, 2: 46, 3: 14, 4: 13, 5: 13, 6: 15, 7: 15, 8: 18,
                 9: 14, 10: 26, 11: 24, 12: 12, 13: 45, 14: 18, 15: 18, 16: 18})

    wsi = wb.create_sheet("Indicadores")
    contagem: dict[str, int] = {}
    for produto in produtos:
        contagem[produto.get("status", "")] = contagem.get(produto.get("status", ""), 0) + 1
    for chave, valor in [
        ("Gerado em", datetime.now().strftime("%d/%m/%Y %H:%M")),
        ("Cliente", (cliente or {}).get("razao_social", "")),
        ("CNPJ", (cliente or {}).get("cnpj", "")),
        ("", ""),
        ("Produtos no catálogo", len(produtos)),
    ]:
        wsi.append([chave, valor])
    wsi.append([])
    wsi.append(["Situação", "Produtos"])
    for celula in wsi[wsi.max_row]:
        celula.font = Font(bold=True)
        celula.fill = _CINZA
    for status, rotulo in SITUACAO.items():
        wsi.append([rotulo, contagem.get(status, 0)])
    wsi.append([])
    wsi.append(["Versão das tabelas", "Produtos"])
    for celula in wsi[wsi.max_row]:
        celula.font = Font(bold=True)
        celula.fill = _CINZA
    versoes: dict[str, int] = {}
    for produto in produtos:
        versoes[produto.get("versao_tabela", "")] = \
            versoes.get(produto.get("versao_tabela", ""), 0) + 1
    for versao, quantos in sorted(versoes.items()):
        wsi.append([versao, quantos])
    _ajusta(wsi, {1: 36, 2: 50})

    _aba_fontes(wb)

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def gerar_csv_catalogo(produtos: list[dict], cliente: dict | None = None) -> bytes:
    from .catalogo import COLUNAS_PLANILHA, linhas_para_planilha

    buffer = io.StringIO()
    escritor = csv.DictWriter(buffer, fieldnames=COLUNAS_PLANILHA, delimiter=";",
                              extrasaction="ignore")
    escritor.writeheader()
    for linha in linhas_para_planilha(produtos):
        escritor.writerow(linha)
    return buffer.getvalue().encode("utf-8-sig")


def gerar_json_catalogo(produtos: list[dict], cliente: dict | None = None) -> bytes:
    from .catalogo import linhas_para_planilha

    payload = {
        "gerado_em": datetime.now().isoformat(timespec="seconds"),
        "cliente": {"razao_social": (cliente or {}).get("razao_social", ""),
                    "cnpj": (cliente or {}).get("cnpj", "")},
        "produtos": linhas_para_planilha(produtos),
        "fontes": base().versao_fontes(),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")


# ------------------------------------------------- conciliacao do catalogo


def gerar_xlsx_conciliacao(resultado: dict, cliente: dict | None = None) -> bytes:
    """Planilha da conciliacao: o que diverge, o que falta e o que sobra.

    Uma aba so, com a coluna "Situacao" dizendo de qual grupo a linha veio - e
    o formato que se leva ao cliente para ele conferir e responder.
    """
    from .conciliacao import COLUNAS_PLANILHA, linhas_para_planilha

    wb = Workbook()
    ws = wb.active
    ws.title = "Conciliação"
    ws.append(COLUNAS_PLANILHA)
    for celula in ws[1]:
        celula.font = Font(bold=True, color="FFFFFF")
        celula.fill = _AZUL
        celula.alignment = Alignment(vertical="center", wrap_text=True)
    for linha in linhas_para_planilha(resultado):
        ws.append([linha.get(c, "") for c in COLUNAS_PLANILHA])
    ws.freeze_panes = "A2"
    if ws.max_row > 1:
        ws.auto_filter.ref = ws.dimensions
    _ajusta(ws, {1: 16, 2: 20, 3: 16, 4: 16, 5: 42, 6: 42, 7: 16})

    wsi = wb.create_sheet("Resumo")
    wsi.append(["Conciliação do catálogo", ""])
    wsi["A1"].font = Font(bold=True, size=13)
    wsi.append(["Cliente", (cliente or {}).get("razao_social", "")])
    wsi.append(["CNPJ", (cliente or {}).get("cnpj", "")])
    wsi.append(["Gerada em", datetime.now().strftime("%d/%m/%Y %H:%M")])
    wsi.append(["", ""])
    wsi.append(["Produtos na planilha", resultado.get("total_planilha", 0)])
    wsi.append(["Produtos no catálogo", resultado.get("total_catalogo", 0)])
    wsi.append(["Conferem", resultado.get("iguais", 0)])
    wsi.append(["Divergentes", len(resultado.get("divergentes", []))])
    wsi.append(["Só na planilha", len(resultado.get("so_na_planilha", []))])
    wsi.append(["Só no catálogo", len(resultado.get("so_no_catalogo", []))])
    for aviso in resultado.get("avisos", []):
        wsi.append(["Aviso", aviso])
    _ajusta(wsi, {1: 26, 2: 70})

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def gerar_csv_conciliacao(resultado: dict, cliente: dict | None = None) -> bytes:
    from .conciliacao import COLUNAS_PLANILHA, linhas_para_planilha

    buffer = io.StringIO()
    escritor = csv.DictWriter(buffer, fieldnames=COLUNAS_PLANILHA, delimiter=";",
                              extrasaction="ignore")
    escritor.writeheader()
    for linha in linhas_para_planilha(resultado):
        escritor.writerow(linha)
    return buffer.getvalue().encode("utf-8-sig")
