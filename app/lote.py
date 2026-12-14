"""Consulta em lote de NCM: lista digitada ou planilha importada.

Entradas aceitas:
  * texto livre - um NCM por linha, com ou sem mascara; o que vier depois do
    codigo na mesma linha e guardado como referencia do item (codigo interno,
    descricao do produto etc.);
  * planilha .xlsx/.xlsm - procura a coluna cujo cabecalho contenha "NCM"; se nao
    houver cabecalho reconhecivel, varre as celulas atras de codigos validos;
  * arquivo .csv/.txt - mesma logica, detectando separador e codificacao.

Da planilha sai tambem, quando houver, o **codigo do produto** - a coluna cujo
cabecalho fala de codigo, SKU ou referencia. Ele nao serve a consulta (que so
precisa do NCM), e sim ao catalogo: e a chave que faz o segundo upload
atualizar os produtos em vez de duplicar todos. Sem codigo o lote continua
valendo como consulta; so nao pode virar catalogo. Texto digitado nunca tem
codigo - o que vem depois do NCM na linha e descricao, nao chave -, e inventar
um a partir dela falsificaria um de-para fiscal.

A saida traz, para cada NCM, o enquadramento candidato (anexo da LC 214/2025,
cClassTrib, CST e reducoes) e o que exige conferencia: codigos nao localizados,
bens do Imposto Seletivo e citacoes em clausula de excecao.
"""

from __future__ import annotations

import csv
import io
import re
from collections import Counter

from .dados import base
from .ncm import CCLASSTRIB_PADRAO, consultar, formata_ncm
from .ncm import linhas_detalhe as linhas_ncm

# Teto do lote, em NCM distintos. 5000 e o mesmo teto que o catalogo usa em
# `catalogo.listar`, e cabe no armazenamento: ~1,3 KB por item guardado, ~6 MB
# no lote cheio, numa tabela que e de todos os usuarios.
LIMITE_ITENS = 5000

# Ate aqui o lote e processado no mesmo request, como sempre foi: ~0,9 s, nao
# vale a pena a ida e volta da barra de progresso. Acima disso a tela pede
# confirmacao (a cota em jogo deixa de ser pequena) e processa por partes.
LIMITE_DIRETO = 500

# Cada parte custa ~0,9 s, longe de qualquer limite de tempo de request.
TAMANHO_PARTE = 500

# 8 digitos, aceitando 1234.56.78 / 1234.5678 / 12345678
RE_NCM = re.compile(r"(?<![\d.])(\d{4}\.?\d{2}\.?\d{2})(?![\d.])")

# Cabecalhos que denunciam a coluna do codigo do produto, do mais especifico
# para o menos. Palavra generica ("item", "produto") fica de fora de proposito:
# costuma ser numero da linha ou descricao, e um palpite errado aqui vira
# produto duplicado no catalogo do cliente.
PISTAS_CODIGO = ("sku", "cod. interno", "codigo interno", "cód. interno",
                 "código interno", "codigo do produto", "código do produto",
                 "codigo", "código", "cod.", "cód.", "referencia", "referência",
                 "ref.")

# Cabecalhos que denunciam a coluna da descricao do produto. Aqui palavra
# generica ("produto", "nome") entra, ao contrario da lista do codigo: errar a
# descricao poe um nome feio na tela, enquanto errar o codigo duplica produto
# no catalogo do cliente.
PISTAS_DESCRICAO = ("descricao do produto", "descricao do item", "nome do produto",
                    "descricao", "discriminacao", "especificacao", "mercadoria",
                    "produto", "nome")


def _digitos(valor: str) -> str:
    return re.sub(r"\D", "", valor or "")


def _limpa(valor) -> str:
    if valor is None:
        return ""
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    return re.sub(r"\s+", " ", str(valor)).strip()


# ------------------------------------------------------------------- entradas


def de_texto(texto: str) -> list[dict]:
    """Cada linha vira {ncm, referencia}; o resto da linha e a referencia."""
    itens: list[dict] = []
    for linha in (texto or "").replace(";", "\n").replace(",", "\n").splitlines():
        achado = RE_NCM.search(linha)
        if not achado:
            continue
        resto = (linha[: achado.start()] + " " + linha[achado.end():]).strip(" -–—\t|")
        itens.append({"ncm": _digitos(achado.group(1)),
                      "referencia": _limpa(resto),
                      "codigo": ""})
    return itens


def _linhas_de_planilha(dados: bytes) -> list[list[str]]:
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(dados), read_only=True, data_only=True)
    linhas: list[list[str]] = []
    for aba in wb.worksheets:
        for linha in aba.iter_rows(values_only=True):
            linhas.append([_limpa(c) for c in linha])
    return linhas


def _linhas_de_csv(dados: bytes) -> list[list[str]]:
    texto = None
    for codificacao in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            texto = dados.decode(codificacao)
            break
        except UnicodeDecodeError:
            continue
    if texto is None:
        return []
    amostra = texto[:4000]
    separador = ";" if amostra.count(";") >= amostra.count(",") else ","
    return [[_limpa(c) for c in linha] for linha in csv.reader(io.StringIO(texto),
                                                               delimiter=separador)]


def _sem_acento(texto: str) -> str:
    return (texto.lower()
            .replace("ó", "o").replace("ô", "o").replace("é", "e")
            .replace("ê", "e").replace("í", "i").replace("á", "a")
            .replace("ã", "a").replace("ç", "c").replace("ú", "u"))


def _coluna_pedida(cabecalho: list[str], pedido: str) -> int | None:
    """Coluna que o usuario indicou: pelo titulo, pela letra ou pelo numero."""
    pedido = (pedido or "").strip()
    if not pedido:
        return None
    alvo = _sem_acento(pedido)

    # 1. titulo exato
    for indice, titulo in enumerate(cabecalho):
        if titulo and _sem_acento(titulo) == alvo:
            return indice

    # 2. letra do Excel ou numero da coluna. Vem antes da busca por pedaco do
    # titulo porque uma letra sozinha casa com quase qualquer palavra - "A"
    # acharia "Descricao" e o codigo sairia da coluna errada, sem erro nenhum.
    if re.fullmatch(r"[A-Za-z]{1,2}", pedido):
        numero = 0
        for letra in pedido.upper():
            numero = numero * 26 + (ord(letra) - 64)
        return numero - 1
    if pedido.isdigit() and int(pedido) > 0:
        return int(pedido) - 1

    # 3. pedaco do titulo
    for indice, titulo in enumerate(cabecalho):
        if titulo and alvo in _sem_acento(titulo):
            return indice
    return None


def _coluna_do_codigo(cabecalho: list[str], col_ncm: int | None) -> int | None:
    """Palpite da coluna do codigo, pelo cabecalho.

    Coluna cujo titulo cita NCM esta fora: "Codigo NCM" e a coluna do NCM, nao
    a do produto. Havendo empate, vale a mais a esquerda.
    """
    melhor: tuple[int, int] | None = None
    for indice, titulo in enumerate(cabecalho):
        if indice == col_ncm or not titulo:
            continue
        limpo = _sem_acento(titulo)
        if "ncm" in limpo:
            continue
        for posicao, pista in enumerate(PISTAS_CODIGO):
            if _sem_acento(pista) in limpo:
                if melhor is None or posicao < melhor[0]:
                    melhor = (posicao, indice)
                break
    return melhor[1] if melhor else None


def _coluna_da_descricao(cabecalho: list[str], col_ncm: int | None,
                         col_codigo: int | None) -> int | None:
    """Palpite da coluna da descricao do produto, pelo cabecalho.

    Mesma logica do codigo, com duas exclusoes: a coluna do NCM - cujo titulo
    costuma ser "Descricao NCM", que e outra coisa - e a que ja ficou com o
    codigo.
    """
    melhor: tuple[int, int] | None = None
    for indice, titulo in enumerate(cabecalho):
        if indice in (col_ncm, col_codigo) or not titulo:
            continue
        limpo = _sem_acento(titulo)
        if "ncm" in limpo:
            continue
        for posicao, pista in enumerate(PISTAS_DESCRICAO):
            if _sem_acento(pista) in limpo:
                if melhor is None or posicao < melhor[0]:
                    melhor = (posicao, indice)
                break
    return melhor[1] if melhor else None


def de_planilha(nome_arquivo: str, dados: bytes, coluna_codigo: str = "",
                coluna_descricao: str = "",
                manter_sem_ncm: bool = False) -> tuple[list[dict], list[str], dict]:
    """Devolve (itens, avisos, leitura). Reconhece .xlsx/.xlsm e .csv/.txt.

    `coluna_codigo` permite ao usuario indicar a coluna do codigo do produto
    pelo titulo, pela letra do Excel ou pelo numero; em branco, vale o palpite
    pelo cabecalho. `leitura` conta o que foi reconhecido, para a tela poder
    dizer de qual coluna cada coisa saiu.

    `manter_sem_ncm` guarda tambem a linha que tem codigo de produto mas nao
    tem NCM legivel, com `ncm` vazio. A consulta em lote nao tem o que fazer
    com ela, mas a conciliacao tem: o produto existe na planilha, e descarta-lo
    o faria aparecer como "so no catalogo".
    """
    avisos: list[str] = []
    nome = (nome_arquivo or "").lower()

    if nome.endswith((".xlsx", ".xlsm")):
        linhas = _linhas_de_planilha(dados)
    elif nome.endswith((".csv", ".txt")):
        linhas = _linhas_de_csv(dados)
    elif nome.endswith(".xls"):
        raise ValueError(
            "Formato .xls (Excel antigo) não é lido: salve como .xlsx ou .csv."
        )
    else:
        raise ValueError("Envie uma planilha .xlsx ou um arquivo .csv.")

    leitura = {"cabecalho": [], "coluna_ncm": None, "coluna_codigo": None,
               "titulo_codigo": "", "com_codigo": 0, "sem_codigo": 0,
               "coluna_descricao": None, "titulo_descricao": "", "com_descricao": 0,
               "sem_ncm": 0}

    if not linhas:
        return [], ["A planilha está vazia."], leitura

    # procura a coluna de NCM pelo cabecalho, nas primeiras linhas
    col_ncm = None
    cabecalho: list[str] = []
    cols_ref: list[int] = []
    linha_cabecalho = -1
    for numero, linha in enumerate(linhas[:10]):
        for indice, celula in enumerate(linha):
            if "ncm" in celula.lower() and len(celula) <= 40:
                col_ncm = indice
                break
        if col_ncm is not None:
            cabecalho = list(linha)
            linha_cabecalho = numero
            # demais colunas de texto viram a referencia do item (codigo interno,
            # descricao do produto); duas bastam para identificar a linha
            cols_ref = [
                i for i, c in enumerate(linha)
                if i != col_ncm and c and not c.isdigit()
            ][:2]
            break

    col_codigo = _coluna_pedida(cabecalho, coluna_codigo)
    if coluna_codigo and col_codigo is None:
        avisos.append(
            f"Não encontrei a coluna “{coluna_codigo}” na planilha; o código do "
            f"produto foi procurado pelo cabeçalho."
        )
    if col_codigo is None:
        col_codigo = _coluna_do_codigo(cabecalho, col_ncm)
    if col_codigo == col_ncm:
        avisos.append(
            "A coluna indicada para o código do produto é a mesma do NCM; "
            "o código foi ignorado."
        )
        col_codigo = None

    col_descricao = _coluna_pedida(cabecalho, coluna_descricao)
    if coluna_descricao and col_descricao is None:
        avisos.append(
            f"Não encontrei a coluna “{coluna_descricao}” na planilha; a descrição "
            f"do produto foi procurada pelo cabeçalho."
        )
    if col_descricao is None:
        col_descricao = _coluna_da_descricao(cabecalho, col_ncm, col_codigo)
    if col_descricao is not None and col_descricao in (col_ncm, col_codigo):
        avisos.append(
            "A coluna indicada para a descrição do produto é a mesma do NCM ou a do "
            "código; a descrição foi ignorada."
        )
        col_descricao = None

    leitura.update({
        "cabecalho": cabecalho,
        "coluna_ncm": col_ncm,
        "coluna_codigo": col_codigo,
        "coluna_descricao": col_descricao,
        "titulo_descricao": (cabecalho[col_descricao]
                             if col_descricao is not None
                             and col_descricao < len(cabecalho) else ""),
        "titulo_codigo": (cabecalho[col_codigo]
                          if col_codigo is not None and col_codigo < len(cabecalho)
                          else ""),
    })

    itens: list[dict] = []
    if col_ncm is not None:
        for numero, linha in enumerate(linhas):
            if numero <= linha_cabecalho:
                continue  # o proprio cabecalho nao e produto
            achado = (RE_NCM.search(linha[col_ncm])
                      if col_ncm < len(linha) else None)
            codigo = (linha[col_codigo]
                      if col_codigo is not None and col_codigo < len(linha) else "")
            if not achado:
                # Sem NCM legivel a linha so interessa a quem casa por codigo.
                if not (manter_sem_ncm and codigo.strip()):
                    continue
                leitura["sem_ncm"] += 1
            referencia = " · ".join(
                linha[i] for i in cols_ref if i < len(linha) and linha[i]
            )
            descricao = (linha[col_descricao]
                         if col_descricao is not None
                         and col_descricao < len(linha) else "")
            itens.append({"ncm": _digitos(achado.group(1)) if achado else "",
                          "referencia": referencia,
                          "codigo": codigo, "descricao": descricao})
    else:
        avisos.append(
            "Nenhuma coluna com cabeçalho 'NCM' foi encontrada; os códigos foram "
            "reconhecidos pelo formato, célula a célula."
        )
        for linha in linhas:
            for celula in linha:
                achado = RE_NCM.search(celula)
                if achado:
                    itens.append(
                        {"ncm": _digitos(achado.group(1)), "referencia": "",
                         "codigo": "", "descricao": ""}
                    )
                    break

    leitura["com_codigo"] = sum(1 for i in itens if i["codigo"])
    leitura["sem_codigo"] = len(itens) - leitura["com_codigo"]
    leitura["com_descricao"] = sum(1 for i in itens if i.get("descricao"))

    if col_codigo is None and itens:
        avisos.append(
            "Nenhuma coluna de código de produto foi reconhecida: o lote serve "
            "como consulta, mas não pode ser salvo no catálogo. Indique a coluna "
            "do código e envie de novo."
        )
    elif leitura["sem_codigo"]:
        avisos.append(
            f"{leitura['sem_codigo']} linha(s) estão sem código do produto na "
            f"coluna “{leitura['titulo_codigo']}”: elas não entram no catálogo."
        )

    if leitura["sem_ncm"]:
        avisos.append(
            f"{leitura['sem_ncm']} linha(s) têm código de produto mas nenhum NCM "
            f"legível: o NCM delas não foi comparado, só o nome."
        )

    return itens, avisos, leitura


# ---------------------------------------------------------------- processamento


def _classes_do_resultado(consulta: dict) -> list[dict]:
    """cClassTrib candidatos, do regime mais especifico ao padrao."""
    classes: list[dict] = []
    vistos: set[str] = set()
    for regime in consulta["regimes"]:
        for classe in regime["cclasstrib"]:
            if classe["cclasstrib"] in vistos:
                continue
            vistos.add(classe["cclasstrib"])
            classes.append({**classe, "anexo": regime["anexo"], "item": regime["item"]})
    if not classes:
        padrao = base().por_cclasstrib.get(CCLASSTRIB_PADRAO, {})
        classes.append({**padrao, "anexo": "", "item": ""})
    return classes


def processar(itens: list[dict], cota: int | None = None) -> dict:
    """Consulta cada NCM uma vez e monta o resultado do lote.

    Cada codigo consultado consome uma consulta da cota do usuario. Quando `cota`
    e informada (usuario com limite), o lote e cortado no saldo disponivel e o
    que ficou de fora e relatado nos avisos - a exportacao sai com o que coube.

    A consulta e por NCM (NCM repetido custa uma consulta so), mas o catalogo e
    por produto: dois produtos diferentes com o mesmo NCM sao duas linhas la.
    Por isso o resultado carrega tambem `produtos`, a lista de (codigo, ncm) da
    planilha - e o que permite, depois, casar cada produto com o resultado do
    seu NCM sem reprocessar nada.
    """
    fila = preparar(itens, cota=cota)
    return montar(fila, consultar_fila(fila["fila"]))


def preparar(itens: list[dict], cota: int | None = None) -> dict:
    """A fila do lote: o que vai ser consultado, sem consultar nada ainda.

    Separada de `consultar_fila` por causa da cota: a tela precisa dizer
    "sao 4.812 consultas, voce tem 5.000" ANTES de gastar a primeira. Enquanto
    so se monta a fila, nada e debitado.

    Deduplica por NCM (NCM repetido custa uma consulta so), aplica o teto e o
    saldo da cota, e ja resolve `produtos` - a lista de (codigo, ncm) da
    planilha -, porque os NCM que sobrevivem aos dois cortes sao exatamente os
    que terao resultado.
    """
    avisos: list[str] = []
    vistos: dict[str, dict] = {}
    duplicados = 0

    for item in itens:
        codigo = item["ncm"]
        if codigo in vistos:
            duplicados += 1
            if item["referencia"] and not vistos[codigo]["referencia"]:
                vistos[codigo]["referencia"] = item["referencia"]
            continue
        vistos[codigo] = dict(item)

    if len(vistos) > LIMITE_ITENS:
        avisos.append(
            f"O lote tem {len(vistos)} códigos; foram processados os primeiros "
            f"{LIMITE_ITENS}. Divida o arquivo para conferir o restante."
        )
        vistos = dict(list(vistos.items())[:LIMITE_ITENS])
    if duplicados:
        avisos.append(f"{duplicados} código(s) repetido(s) foram consultados uma vez só.")

    fora_da_cota = 0
    if cota is not None and len(vistos) > cota:
        fora_da_cota = len(vistos) - cota
        avisos.append(
            f"Sua cota permite mais {cota} consulta(s): foram processados os "
            f"{cota} primeiros códigos e {fora_da_cota} ficaram de fora — a planilha "
            f"exportada traz apenas os processados."
        )
        vistos = dict(list(vistos.items())[:cota])

    # produtos da planilha cujo NCM chegou a ser consultado; os cortados pelo
    # limite ou pela cota ficam de fora, porque nao ha resultado para eles.
    # Basta ter codigo OU descricao: planilha que traz so o nome do produto
    # tambem tem produto, e antes ela saia daqui vazia - a descricao se perdia.
    produtos = [
        {"codigo": (item.get("codigo") or "").strip(), "ncm": item["ncm"],
         "referencia": item.get("referencia", ""),
         "descricao": (item.get("descricao") or "").strip()}
        for item in itens
        if ((item.get("codigo") or "").strip()
            or (item.get("descricao") or "").strip())
        and item["ncm"] in vistos
    ]

    return {
        "fila": list(vistos.values()),
        "total": len(vistos),
        "avisos": avisos,
        "fora_da_cota": fora_da_cota,
        "produtos": produtos,
    }


def consultar_fila(pedaco: list[dict]) -> list[dict]:
    """Consulta uma fatia da fila. Chamada uma vez, ou uma vez por parte."""
    resultados: list[dict] = []
    for item in pedaco:
        codigo = item["ncm"]
        consulta = consultar(codigo)
        if consulta is None:
            resultados.append(
                {
                    "ncm": codigo,
                    "formatado": formata_ncm(codigo),
                    "referencia": item["referencia"],
                    "encontrado": False,
                    "descricao": "",
                    "vigente": False,
                    "enquadramento": "Não localizado",
                    "anexos": [],
                    "cclasstrib": [],
                    "imposto_seletivo": False,
                    "excecoes": False,
                    "alertas": ["Código não encontrado na tabela NCM vigente."],
                }
            )
            continue

        classes = _classes_do_resultado(consulta)
        resultados.append(
            {
                "ncm": codigo,
                "formatado": consulta["formatado"],
                "referencia": item["referencia"],
                "encontrado": True,
                "descricao": consulta["descricao"],
                "vigente": consulta["vigente"],
                "enquadramento": "Regime diferenciado" if consulta["regimes"]
                                 else "Tributação integral",
                "anexos": [
                    f"Anexo {r['anexo']} item {r['item']}" for r in consulta["regimes"]
                ],
                "cclasstrib": classes,
                "imposto_seletivo": bool(consulta["regimes_seletivo"]),
                "excecoes": bool(consulta["regimes_excluidos"]),
                "alertas": consulta["alertas"],
            }
        )
    return resultados


def montar(fila: dict, resultados: list[dict]) -> dict:
    """Junta fila e resultados no lote que o resto do sistema ja espera.

    Pode receber menos resultados do que a fila tinha: a cota do usuario pode
    acabar no meio, gasta em outra aba. Nesse caso o lote sai dizendo quantos
    ficaram de fora, e a lista de produtos encolhe junto - produto cujo NCM nao
    chegou a ser consultado nao tem o que gravar no catalogo, e deixa-lo na
    lista faria a tela prometer um numero que `itens_para_catalogo` depois
    descartaria em silencio.
    """
    consultados = {r["ncm"] for r in resultados}
    produtos = [p for p in fila["produtos"] if p["ncm"] in consultados]

    avisos = list(fila["avisos"])
    fora_da_cota = fila["fora_da_cota"]
    faltaram = fila["total"] - len(resultados)
    if faltaram > 0:
        fora_da_cota += faltaram
        avisos.append(
            f"A cota acabou durante a conferência: {len(resultados)} de "
            f"{fila['total']} código(s) foram conferidos e {faltaram} ficaram de "
            f"fora. O que está na tela e no arquivo é só o que foi conferido."
        )

    return {
        "resultados": resultados,
        "avisos": avisos,
        "resumo": resumo(resultados),
        "consultas": len(resultados),   # o que sera debitado da cota
        "fora_da_cota": fora_da_cota,
        "produtos": produtos,
    }


def produtos_com_codigo(lote: dict) -> list[dict]:
    """Os produtos que o catalogo aceita: ele e indexado por codigo.

    `produtos` aceita produto so com nome, para a exportacao por produto. Quem
    decide botao, contagem e gravacao do catalogo pergunta aqui - senao a tela
    promete salvar o que o catalogo vai recusar, e a conta sai inflada.
    """
    return [p for p in lote.get("produtos", []) if (p.get("codigo") or "").strip()]


def itens_para_catalogo(lote: dict) -> list[dict]:
    """Casa cada produto da planilha com o resultado do seu NCM.

    Saida no formato que `catalogo.gravar_lote` espera. Produto repetido na
    planilha sai repetido aqui de proposito: quem recusa o lote por codigo
    duplicado e o catalogo, com a mensagem certa, em vez de este modulo
    escolher em silencio qual das duas linhas vale.
    """
    por_ncm = {r["ncm"]: r for r in lote.get("resultados", [])}
    return [
        {"codigo": produto["codigo"],
         "descricao": produto.get("descricao", ""),
         "resultado": por_ncm[produto["ncm"]]}
        for produto in produtos_com_codigo(lote)
        if produto["ncm"] in por_ncm
    ]


def resumo(resultados: list[dict]) -> dict:
    def reducao(resultado: dict, alvo: str) -> bool:
        return any(c.get("p_red_ibs") == alvo for c in resultado["cclasstrib"])

    anexos = Counter(
        a.split(" item ")[0] for r in resultados for a in r["anexos"]
    )
    return {
        "total": len(resultados),
        "encontrados": sum(1 for r in resultados if r["encontrado"]),
        "nao_localizados": sum(1 for r in resultados if not r["encontrado"]),
        "com_regime": sum(1 for r in resultados if r["enquadramento"] == "Regime diferenciado"),
        "integral": sum(1 for r in resultados if r["enquadramento"] == "Tributação integral"),
        "aliquota_zero": sum(1 for r in resultados if reducao(r, "100")),
        "reducao_60": sum(1 for r in resultados if reducao(r, "60")),
        "reducao_30": sum(1 for r in resultados if reducao(r, "30")),
        "imposto_seletivo": sum(1 for r in resultados if r["imposto_seletivo"]),
        "excecoes": sum(1 for r in resultados if r["excecoes"]),
        "nao_vigentes": sum(1 for r in resultados if r["encontrado"] and not r["vigente"]),
        "por_anexo": [
            {"anexo": anexo, "ncms": qtd} for anexo, qtd in anexos.most_common(10)
        ],
    }


# --------------------------------------------------------------------- saidas

COLUNAS_RESUMO = [
    "NCM", "Referência", "Descrição", "Vigente", "Enquadramento",
    "Anexos da LC 214/2025", "cClassTrib", "CST IBS/CBS",
    "Redução IBS (%)", "Redução CBS (%)", "Imposto Seletivo", "Exceção em anexo",
]


def linhas_resumo(lote: dict) -> list[dict]:
    """Uma linha por NCM - visao gerencial do lote."""
    linhas = []
    for r in lote["resultados"]:
        linhas.append(
            {
                "NCM": r["formatado"],
                "Referência": r["referencia"],
                "Descrição": r["descricao"],
                "Vigente": "" if not r["encontrado"] else ("Sim" if r["vigente"] else "Não"),
                "Enquadramento": r["enquadramento"],
                "Anexos da LC 214/2025": " | ".join(r["anexos"]),
                "cClassTrib": " | ".join(c["cclasstrib"] for c in r["cclasstrib"] if c.get("cclasstrib")),
                "CST IBS/CBS": " | ".join(
                    dict.fromkeys(c["cst"] for c in r["cclasstrib"] if c.get("cst"))
                ),
                "Redução IBS (%)": " | ".join(
                    dict.fromkeys(str(c.get("p_red_ibs", "")) for c in r["cclasstrib"])
                ),
                "Redução CBS (%)": " | ".join(
                    dict.fromkeys(str(c.get("p_red_cbs", "")) for c in r["cclasstrib"])
                ),
                "Imposto Seletivo": "Sim" if r["imposto_seletivo"] else "",
                "Exceção em anexo": "Sim" if r["excecoes"] else "",
            }
        )
    return linhas


COLUNAS_PRODUTOS = [
    "Código", "Produto", "NCM", "Descrição do NCM", "Vigente", "Enquadramento",
    "Anexos da LC 214/2025", "cClassTrib", "CST IBS/CBS",
    "Redução IBS (%)", "Redução CBS (%)", "Imposto Seletivo", "Exceção em anexo",
]


def linhas_produtos(lote: dict) -> list[dict]:
    """Uma linha por produto da planilha - a visao do cliente, nao do NCM.

    As abas por NCM deduplicam, e e proposital: NCM repetido custa uma consulta
    so. Mas quem envia 19.474 linhas recebe 733, e dois produtos diferentes no
    mesmo NCM viram uma linha, com a descricao do primeiro. Aqui cada linha da
    planilha reaparece com a classificacao do seu NCM.

    Os campos da classificacao saem de `linhas_resumo`, para as duas abas nunca
    divergirem. "Descrição do NCM" diz de quem e a descricao, porque nesta aba
    ela divide espaco com a do produto.
    """
    resumo_por_ncm = {
        r["ncm"]: linha
        for r, linha in zip(lote.get("resultados", []), linhas_resumo(lote))
    }
    linhas = []
    for produto in lote.get("produtos", []):
        base = resumo_por_ncm.get(produto["ncm"])
        if base is None:
            continue    # NCM cortado pelo teto ou pela cota: nao ha resultado
        linha = {
            "Código": produto.get("codigo", ""),
            "Produto": produto.get("descricao", ""),
            "Descrição do NCM": base["Descrição"],
        }
        for coluna in COLUNAS_PRODUTOS:
            if coluna not in linha:
                linha[coluna] = base.get(coluna, "")
        linhas.append(linha)
    return linhas


def linhas_detalhe(lote: dict) -> list[dict]:
    """Uma linha por NCM x cClassTrib - mesma estrutura da consulta individual.

    A consulta completa nao fica guardada no lote: ela respondia por 3,1 KB dos
    5,8 KB de cada item, e so esta funcao precisa dela. Guardar 5000 itens com
    ela custaria 27 MB numa linha de um banco que e de todos os usuarios; sem
    ela sao 6 MB. Aqui ela e remontada por `consultar`, que tem cache - depois
    de processar o lote isso sai de graca no mesmo processo.

    Lote antigo, guardado antes dessa mudanca, ainda traz a chave: ela e usada
    quando estiver la, para o relatorio nao quebrar durante os dois dias em que
    o trabalho anterior ainda vale.
    """
    linhas: list[dict] = []
    for r in lote["resultados"]:
        consulta = r["consulta"] if "consulta" in r else (
            consultar(r["ncm"]) if r.get("encontrado") else None
        )
        if not consulta:
            linhas.append(
                {
                    "Referência": r["referencia"],
                    "NCM": r["formatado"],
                    "Descrição NCM": "Código não encontrado na tabela NCM vigente",
                    "Regime": "Não localizado",
                }
            )
            continue
        for linha in linhas_ncm(consulta):
            linhas.append({"Referência": r["referencia"], **linha})
    return linhas
