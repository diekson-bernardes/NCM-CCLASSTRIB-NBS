"""Normaliza as fontes oficiais da pasta KB em datasets JSON usados pelo app.

Uso:
    python scripts/build_dataset.py

Entradas (KB/):
    nfse-rtc/AnexoVIII-...xlsx      Correlacao Item LC116 x NBS x indOP x cClassTrib
    nfse-rtc/AnexoVII-IndOp...xlsx  Tabela de indicadores de operacao (cIndOp)
    nfe-rtc/Tabela_Classificacao_Tributaria_IBS_CBS_*.xlsx
    nfe-rtc/Tabela_Codigos_Item_Lista_Servicos.xlsx
    nbs/NBS_2.0_tabela.csv
    cnae/ibge_cnae_subclasses.json
    cnae-lc116/Santarem_*.md        Relacao CNAE x Subitem de Santarem-PA (KB Markdown)
    nfse-rtc/anexo_b-*.xlsx         Lista de Servico Nacional (cTribNac) do Anexo B
    cnae-lc116/servicos_*.xlsx      Tabela de servicos de uma prefeitura (cTribNac x
                                    codigo municipal x aliquota)

Saidas (data/):
    lc116.json, nbs.json, indop.json, cclasstrib.json, cst.json,
    anexo_viii.json, cnae.json, cnae_lc116.json, ctribnac.json,
    municipios_servicos.json, manifesto.json
"""

from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import re
import sys
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

import openpyxl

RAIZ = Path(__file__).resolve().parents[1]
KB = RAIZ / "KB"
DATA = RAIZ / "data"


def _txt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return re.sub(r"\s+", " ", str(v)).strip()


def _sha256(caminho: Path) -> str:
    h = hashlib.sha256()
    with caminho.open("rb") as fh:
        for bloco in iter(lambda: fh.read(1 << 20), b""):
            h.update(bloco)
    return h.hexdigest()


def _unico(caminho_glob: str) -> Path:
    achados = sorted(KB.glob(caminho_glob))
    if not achados:
        raise SystemExit(f"Fonte nao encontrada em KB: {caminho_glob}")
    return achados[-1]


# ---------------------------------------------------------------- LC 116/2003


def build_lc116() -> list[dict]:
    arq = _unico("nfe-rtc/Tabela_Codigos_Item_Lista_Servicos.xlsx")
    ws = openpyxl.load_workbook(arq, read_only=True).worksheets[0]
    itens = []
    for linha in ws.iter_rows(values_only=True):
        codigo, desc = _txt(linha[0]), _txt(linha[1] if len(linha) > 1 else "")
        if not re.fullmatch(r"\d{2}\.\d{2}", codigo):
            continue
        itens.append({"item": codigo, "descricao": desc})
    return itens


# ----------------------------------------------------------------------- NBS


def build_nbs() -> list[dict]:
    arq = _unico("nbs/NBS_2.0_tabela.csv")
    texto = arq.read_bytes().decode("latin-1")
    itens = []
    for linha in csv.reader(io.StringIO(texto), delimiter=";"):
        if len(linha) < 2:
            continue
        codigo, desc = _txt(linha[0]), _txt(linha[1])
        if not re.fullmatch(r"[\d.]+", codigo):
            continue
        itens.append(
            {
                "nbs": codigo,
                "descricao": desc,
                "nivel": "item" if codigo.count(".") == 3 else "agrupamento",
            }
        )
    return itens


# ---------------------------------------------------------------------- NEBS


# cabecalho de nota: "1.0102.61 Servicos de construcao de usinas..."
RE_NEBS = re.compile(r"^(\d\.\d{2}(?:\d{2})?(?:\.\d{1,2}){0,2})\s+(\S.*)$")
# inicios tipicos do corpo da nota (nao sao continuacao de titulo)
RE_CORPO = re.compile(
    r"^(Est[aeã]\w*|Inclui|Exclu\w+|Compreende|Observa\w+|[-–•]|\d+\s*[-–])",
    re.IGNORECASE,
)


def build_nebs() -> list[dict]:
    """Le as Notas Explicativas (NEBS) do PDF, uma entrada por codigo NBS.

    O texto de cada codigo vai do seu cabecalho ate o cabecalho seguinte. Os
    codigos do PDF vao ate a subposicao (ex.: 1.0102.61), enquanto a tabela da
    NBS usa o item completo (1.0102.61.00) - a ligacao entre os dois e feita na
    consulta, por prefixo.
    """
    import pdfplumber

    arq = _unico("nbs/NEBS_2.0_AnexoII_notas_explicativas.pdf")
    notas: list[dict] = []
    atual: dict | None = None

    with pdfplumber.open(arq) as pdf:
        for pagina in pdf.pages:
            for linha in (pagina.extract_text() or "").splitlines():
                linha = linha.strip()
                if not linha or linha.startswith("(Fl."):
                    continue

                achado = RE_NEBS.match(linha)
                # um codigo citado no meio da frase pode cair no inicio da linha
                # seguinte; cabecalho de verdade sempre abre com maiuscula
                if achado and not achado.group(2)[:1].isupper():
                    achado = None
                if achado:
                    atual = {
                        "nbs": achado.group(1),
                        "titulo": _txt(achado.group(2)),
                        "paragrafos": [],
                        "pagina": pagina.page_number,
                    }
                    notas.append(atual)
                    continue

                if atual is None:
                    continue  # texto de apresentacao, antes da primeira nota

                # titulo quebrado em duas linhas: completa o cabecalho
                if not atual["paragrafos"] and not RE_CORPO.match(linha) and len(linha) < 70:
                    atual["titulo"] = _txt(f"{atual['titulo']} {linha}")
                    continue

                atual["paragrafos"].append(linha)

    for nota in notas:
        nota["texto"] = "\n".join(nota.pop("paragrafos")).strip()

    return [n for n in notas if n["texto"]]


# --------------------------------------------------------------- indOP / RTC


def build_indop() -> list[dict]:
    arq = _unico("nfse-rtc/AnexoVII-IndOp_IBSCBS_*.xlsx")
    ws = openpyxl.load_workbook(arq, read_only=True).worksheets[0]
    linhas = list(ws.iter_rows(values_only=True))
    itens = []
    for linha in linhas[1:]:
        codigo = _txt(linha[0])
        if not re.fullmatch(r"\d{6}", codigo):
            continue
        itens.append(
            {
                "indop": codigo,
                "tipo_operacao": _txt(linha[1]),
                "caracteristica": _txt(linha[2]),
                "local_fornecimento": _txt(linha[3]),
                "dispositivo_lc214": _txt(linha[4]),
                "observacao": _txt(linha[5]),
                "usa_nfe": _txt(linha[6]).upper() == "S",
                "usa_nfse": _txt(linha[7]).upper() == "S",
            }
        )
    return itens


def build_cclasstrib() -> tuple[list[dict], list[dict]]:
    arq = _unico("nfe-rtc/Tabela_Classificacao_Tributaria_IBS_CBS_*.xlsx")
    wb = openpyxl.load_workbook(arq, read_only=True)

    aba_cst = next(ws for ws in wb.worksheets if ws.title.lower().startswith("cst"))
    cst = []
    for linha in list(aba_cst.iter_rows(values_only=True))[1:]:
        codigo = _txt(linha[0])
        if not re.fullmatch(r"\d{3}", codigo):
            continue
        cst.append({"cst": codigo, "descricao": _txt(linha[1])})

    aba = next(ws for ws in wb.worksheets if ws.title.lower().startswith("cclass"))
    linhas = list(aba.iter_rows(values_only=True))
    cabecalho = [_txt(c) for c in linhas[0]]
    idx = {nome: i for i, nome in enumerate(cabecalho) if nome}

    def col(linha, nome, padrao=""):
        i = idx.get(nome)
        return _txt(linha[i]) if i is not None and i < len(linha) else padrao

    classes = []
    for linha in linhas[1:]:
        codigo = col(linha, "cClassTrib")
        if not re.fullmatch(r"\d{6}", codigo):
            continue
        classes.append(
            {
                "cclasstrib": codigo,
                "cst": col(linha, "CST-IBS/CBS"),
                "cst_descricao": col(linha, "Descrição CST-IBS/CBS"),
                "nome": col(linha, "Nome cClassTrib"),
                "descricao": col(linha, "Descrição cClassTrib"),
                "lc214": col(linha, "LC 214/25"),
                "tipo_aliquota": col(linha, "Tipo de Alíquota"),
                "p_red_ibs": col(linha, "pRedIBS"),
                "p_red_cbs": col(linha, "pRedCBS"),
                "vigencia_inicio": col(linha, "dIniVig")[:10],
                "vigencia_fim": col(linha, "dFimVig")[:10],
                "atualizado_em": col(linha, "DataAtualização")[:10],
                "usa_nfe": col(linha, "indNFe") == "1",
                "usa_nfce": col(linha, "indNFCe") == "1",
                "usa_nfse": col(linha, "indNFSe") == "1",
                "usa_nfcom": col(linha, "indNFCom") == "1",
                "usa_cte": col(linha, "indCTe") == "1",
                "anexo_lc214": col(linha, "ANEXO"),
                "link": col(linha, "Link"),
            }
        )
    return classes, cst


# ----------------------------------------------------------------- Anexo VIII


def _linhas_com_mescla(arq: Path, filtro_aba) -> list[list[str]]:
    """Le uma aba propagando o valor das celulas mescladas para todas as linhas."""
    wb = openpyxl.load_workbook(arq)
    aba = next(ws for ws in wb.worksheets if filtro_aba(ws.title))
    grade = [[_txt(c.value) for c in linha] for linha in aba.iter_rows()]
    for faixa in aba.merged_cells.ranges:
        valor = _txt(aba.cell(faixa.min_row, faixa.min_col).value)
        if not valor:
            continue
        for r in range(faixa.min_row, faixa.max_row + 1):
            for c in range(faixa.min_col, faixa.max_col + 1):
                grade[r - 1][c - 1] = valor
    return grade


def build_anexo_viii() -> list[dict]:
    """Le a aba 'tabela geral' do Anexo VIII.

    A planilha usa celulas mescladas: item da LC 116, NBS, cClassTrib, local de
    incidencia e onerosidade valem para todas as linhas da mescla. Propagados esses
    valores, cada linha vira a tupla completa
    (item, NBS, indOP, local, onerosidade, cClassTrib).

    O resultado agrupa, por item e cClassTrib, as NBS que compartilham o mesmo
    conjunto de indOP - assim um item de saude, por exemplo, aparece uma vez com os
    tres indicadores aplicaveis (presencial, nao presencial e a distancia).
    """
    arq = _unico("nfse-rtc/AnexoVIII-CorrelacaoItemNBSIndOpCClassTrib_IBSCBS_*.xlsx")
    grade = _linhas_com_mescla(arq, lambda t: "geral" in t.lower())

    # (item, cClassTrib, NBS) -> dados agregados
    combinacoes: dict[tuple, dict] = {}
    for linha in grade[1:]:
        c = (linha + [""] * 10)[:10]
        item, item_desc, nbs, nbs_desc = c[0], c[1], c[2], c[3]
        ps, adq, indop, local, cclass, cclass_nome = c[4:10]
        if not item or not cclass:
            continue
        chave = (item, cclass, nbs)
        registro = combinacoes.setdefault(
            chave,
            {
                "item": item,
                "item_descricao": item_desc,
                "cclasstrib": cclass,
                "cclasstrib_nome": cclass_nome,
                "nbs": nbs,
                "nbs_descricao": nbs_desc,
                "indops": [],
            },
        )
        if indop and indop not in [i["indop"] for i in registro["indops"]]:
            registro["indops"].append(
                {
                    "indop": indop,
                    "local_incidencia": local,
                    "ps_onerosa": ps,
                    "adquirido_exterior": adq,
                }
            )

    # agrupa NBS que compartilham item, cClassTrib e conjunto de indOP
    agrupado: dict[tuple, dict] = {}
    for registro in combinacoes.values():
        chave = (
            registro["item"],
            registro["cclasstrib"],
            tuple(sorted(i["indop"] for i in registro["indops"])),
        )
        alvo = agrupado.get(chave)
        if alvo is None:
            alvo = agrupado[chave] = {
                "item": registro["item"],
                "item_descricao": registro["item_descricao"],
                "cclasstrib": registro["cclasstrib"],
                "cclasstrib_nome": registro["cclasstrib_nome"],
                "indops": registro["indops"],
                "local_incidencia": " / ".join(
                    dict.fromkeys(
                        i["local_incidencia"] for i in registro["indops"] if i["local_incidencia"]
                    )
                ),
                "nbs": [],
            }
        if registro["nbs"] and registro["nbs"] not in [n["nbs"] for n in alvo["nbs"]]:
            alvo["nbs"].append(
                {"nbs": registro["nbs"], "descricao": registro["nbs_descricao"]}
            )

    return list(agrupado.values())


# ----------------------------------------------------------------------- NCM


def build_ncm() -> list[dict]:
    """Nomenclatura Comum do Mercosul (tabela do Portal Unico Siscomex)."""
    arq = _unico("ncm/siscomex_nomenclatura_ncm.json")
    bruto = json.loads(arq.read_text(encoding="utf-8"))
    hoje = datetime.now().date()
    itens = []
    for registro in bruto.get("Nomenclaturas", []):
        codigo = _txt(registro.get("Codigo"))
        digitos = re.sub(r"\D", "", codigo)
        if not digitos:
            continue
        try:
            fim = datetime.strptime(_txt(registro.get("Data_Fim")), "%d/%m/%Y").date()
        except ValueError:
            fim = None
        itens.append(
            {
                "ncm": digitos,
                "codigo": codigo,
                # a fonte traz marcacao HTML no meio da descricao (ex.: <i>UHT</i>)
                "descricao": _txt(
                    html.unescape(re.sub(r"<[^>]+>", "", str(registro.get("Descricao") or "")))
                ).lstrip("- ").strip(),
                "nivel": len(digitos),
                "vigente": fim is None or fim >= hoje,
                "data_inicio": _txt(registro.get("Data_Inicio")),
                "data_fim": _txt(registro.get("Data_Fim")),
                "ato": " ".join(
                    filter(
                        None,
                        [
                            _txt(registro.get("Tipo_Ato_Ini")),
                            _txt(registro.get("Numero_Ato_Ini")),
                            _txt(registro.get("Ano_Ato_Ini")),
                        ],
                    )
                ),
            }
        )
    return itens


# ------------------------------------------------- Anexos da LC 214/2025 (NCM)

RE_REF_NCM = re.compile(r"(?<![\d.,])(\d{2}\.\d{2}(?:\.\d{1,2}){0,2}|\d{4}\.\d{1,2}(?:\.\d{1,2})?)(?![\d])")
RE_POSICAO_SECA = re.compile(r"(?<![\d.,/])(\d{4})(?![\d/]|\.\d)")
TERMOS_EXCECAO = ("exceto", "excluid", "excluíd", "ressalvad", "salvo")


class _LeitorAnexos(HTMLParser):
    """Coleta paragrafos e linhas de tabela do texto da LC 214/2025, em ordem."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.eventos: list[tuple[str, object]] = []
        self._pilha_tabela = 0
        self._celulas: list[str] | None = None
        self._buffer: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._pilha_tabela += 1
        elif tag == "tr" and self._pilha_tabela:
            self._celulas = []
        elif tag in ("td", "th") and self._celulas is not None:
            self._descarrega_celula()
        elif tag == "p" and self._celulas is None:
            self._descarrega_paragrafo()
        elif tag == "br":
            self._buffer.append(" ")

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._celulas is not None:
            self._descarrega_celula()
        elif tag == "tr" and self._celulas is not None:
            if any(c for c in self._celulas):
                self.eventos.append(("linha", self._celulas))
            self._celulas = None
        elif tag == "table":
            self._pilha_tabela = max(0, self._pilha_tabela - 1)
        elif tag == "p" and self._celulas is None:
            self._descarrega_paragrafo()

    def handle_data(self, data):
        self._buffer.append(data)

    def _texto(self) -> str:
        texto = _txt("".join(self._buffer))
        self._buffer = []
        return texto

    def _descarrega_celula(self) -> None:
        texto = self._texto()
        if self._celulas is not None and texto:
            self._celulas.append(texto)

    def _descarrega_paragrafo(self) -> None:
        texto = self._texto()
        if texto:
            self.eventos.append(("paragrafo", texto))


def _coluna_de_codigos(celula: str) -> bool:
    """Diz se a celula e a coluna 'NCM/SH' (so codigos, sem texto corrido)."""
    if not celula:
        return False
    resto = RE_REF_NCM.sub(" ", celula)
    resto = re.sub(r"[\s;,.eE/()\-]|\bex\b", "", resto)
    return bool(RE_REF_NCM.search(celula)) and len(resto) <= 3


def _referencias_ncm(texto: str) -> tuple[list[str], list[str]]:
    """Separa as referencias de NCM citadas como incluidas e como excecao.

    Alem dos codigos pontuados (1006.40.00, 0306.1, 87.03), aceita posicoes
    "secas" de 4 digitos (ex.: "8802, exceto o codigo 8802.60.00") quando o
    trecho ja contem alguma referencia pontuada - assim numeros soltos de outros
    contextos nao viram NCM.
    """
    incluidas: list[str] = []
    excluidas: list[str] = []

    def classifica(inicio: int, digitos: str) -> None:
        anterior = texto[max(0, inicio - 260):inicio].lower()
        corte = max(anterior.rfind(";"), anterior.rfind(":"))
        trecho = anterior[corte + 1:]
        alvo = excluidas if any(t in trecho for t in TERMOS_EXCECAO) else incluidas
        if digitos not in alvo:
            alvo.append(digitos)

    achou_pontuado = False
    for m in RE_REF_NCM.finditer(texto):
        digitos = m.group(1).replace(".", "")
        if len(digitos) < 4:
            continue
        achou_pontuado = True
        classifica(m.start(), digitos)

    # listas do tipo "2401; 2402; 2403" tambem sao posicoes da NCM
    lista_de_posicoes = re.search(r"\d{4}\s*;\s*\d{4}", texto) is not None
    if achou_pontuado or lista_de_posicoes:
        for m in RE_POSICAO_SECA.finditer(texto):
            classifica(m.start(), m.group(1))

    return incluidas, excluidas


def build_lc214_anexos() -> list[dict]:
    """Extrai os itens dos anexos da LC 214/2025 e as referencias de NCM."""
    arq = _unico("legislacao/LC_214_2025_camara.html")
    leitor = _LeitorAnexos()
    leitor.feed(arq.read_text(encoding="utf-8", errors="replace"))

    itens: list[dict] = []
    anexo = titulo = rotulo = ""
    aguardando_titulo = False
    for tipo, conteudo in leitor.eventos:
        if tipo == "paragrafo":
            texto = str(conteudo)
            m = re.fullmatch(r"ANEXO\s+([IVXL]+)\s*(?:\(.*\))?", texto)
            if m:
                anexo, titulo, aguardando_titulo = m.group(1), "", True
            elif aguardando_titulo and len(texto) > 20:
                titulo = texto
                aguardando_titulo = False
            continue

        celulas = list(conteudo)  # type: ignore[arg-type]
        if not anexo or not celulas:
            continue
        if len(celulas) == 1:
            # anexos de coluna unica (ex.: XVII): a linha alterna rotulo e lista
            unica = celulas[0]
            tem_codigo = RE_REF_NCM.search(unica) or re.search(r"\d{4}\s*;\s*\d{4}", unica)
            if not tem_codigo:
                rotulo = unica[:60]
                continue
            celulas = [rotulo, unica]
        if re.fullmatch(r"\d{1,3}(?:\.\d{1,3})*", celulas[0]):
            ordem, corpo = celulas[0], celulas[1:]
        else:
            # anexos cuja primeira coluna e um rotulo (ex.: Anexo XVII)
            ordem, corpo = celulas[0][:60], celulas

        descricao = " ".join(corpo)
        if len(corpo) >= 2 and _coluna_de_codigos(corpo[-1]):
            # layout "ITEM | DESCRICAO | NCM/SH": a coluna de codigos e a inclusao;
            # a descricao so contribui com as excecoes que ela enumera.
            incluidas, _ = _referencias_ncm(corpo[-1])
            _, excluidas = _referencias_ncm(" ".join(corpo[:-1]))
            excluidas = [d for d in excluidas if d not in incluidas]
        else:
            incluidas, excluidas = _referencias_ncm(descricao)
        if not incluidas and not excluidas:
            continue
        itens.append(
            {
                "anexo": anexo,
                "anexo_titulo": titulo,
                "item": ordem,
                "descricao": descricao,
                "ncm_incluidos": incluidas,
                "ncm_excecoes": excluidas,
            }
        )
    return itens


# ---------------------------------------------------------------------- CNAE

SECOES_BENS = {"A", "B", "C", "G"}
SECOES_SERVICO = set("DEFHIJKLMNOPQRSU")


def build_cnae() -> list[dict]:
    arq = _unico("cnae/ibge_cnae_subclasses.json")
    bruto = json.loads(arq.read_text(encoding="utf-8"))
    itens = []
    for sub in bruto:
        classe = sub.get("classe") or {}
        grupo = classe.get("grupo") or {}
        divisao = grupo.get("divisao") or {}
        secao = divisao.get("secao") or {}
        codigo = re.sub(r"\D", "", str(sub["id"]))
        itens.append(
            {
                "cnae": codigo,
                "cnae_formatado": f"{codigo[0:4]}-{codigo[4]}/{codigo[5:7]}",
                "descricao": _txt(sub.get("descricao")),
                "classe": _txt(classe.get("id")),
                "classe_descricao": _txt(classe.get("descricao")),
                "divisao": _txt(divisao.get("id")),
                "divisao_descricao": _txt(divisao.get("descricao")),
                "secao": _txt(secao.get("id")),
                "secao_descricao": _txt(secao.get("descricao")),
                "observacoes": [_txt(o) for o in (sub.get("observacoes") or [])],
            }
        )
    return itens


# --------------------------------------------------- CNAE x item da LC 116/03


def _itens_de_texto(texto: str) -> list[str]:
    """Extrai codigos de item LC116 ('1.01', '01.01', '0101') normalizados."""
    achados = []
    for m in re.finditer(r"\b(\d{1,2})[.\-]?(\d{2})\b", texto):
        item = f"{int(m.group(1)):02d}.{m.group(2)}"
        achados.append(item)
    return achados


def parse_santarem_md(caminho: Path) -> list[tuple[str, str]]:
    """Relacao CNAE x Subitem de Santarem-PA, ja convertida em Markdown.

    Le a tabela '## Vinculos' de KB/cnae-lc116/Santarem_*.md (gerada por
    scripts/gerar_kb_markdown.py): CNAE | desc | subitem municipal | item LC116 | desc.
    """
    pares = []
    for linha in caminho.read_text(encoding="utf-8").splitlines():
        celulas = [c.strip() for c in linha.strip().strip("|").split("|")]
        if len(celulas) < 5:
            continue
        cnae = re.sub(r"\D", "", celulas[0])
        if len(cnae) != 7 or not re.fullmatch(r"\d{2}\.\d{2}", celulas[3]):
            continue
        pares.append((cnae, celulas[3]))
    return pares


def build_cnae_lc116(itens_validos: set[str]) -> list[dict]:
    """De-para CNAE x item LC 116 a partir apenas da base de Santarem-PA."""
    rotulo = "Santarem-PA (SEMFIN, Relacao CNAE x Subitem)"
    pares = parse_santarem_md(_unico("cnae-lc116/Santarem_*.md"))
    mapa: set[tuple[str, str]] = set()
    validos = 0
    for cnae, item in pares:
        if item not in itens_validos:
            continue
        mapa.add((cnae, item))
        validos += 1
    print(f"  {rotulo}: {validos} vinculos aproveitados de {len(pares)} lidos")
    return [{"cnae": cnae, "item": item, "fontes": [rotulo]} for cnae, item in sorted(mapa)]


# ---------------------------------------------------------------------- main


# ------------------------------------- cTribNac e tabelas municipais de servico


# Nome e UF por codigo IBGE. Municipio novo entra aqui junto com a planilha dele:
# e so o que o build nao consegue deduzir do arquivo.
MUNICIPIOS = {
    "1506807": ("Santarém", "PA"),
}

# servicos_stm-producao-1506807-2026-12-04.xlsx -> ("1506807", "2026-12-04")
RE_PLANILHA_MUNICIPAL = re.compile(r"-(\d{7})-(\d{4}-\d{2}-\d{2})\.xlsx$", re.I)


def build_ctribnac(itens_validos: set[str]) -> list[dict]:
    """Codigos de tributacao nacional (cTribNac) da aba LISTA.SERV.NAC. do Anexo B.

    So as linhas de desdobro tem codigo; as de item e subitem sao agrupadores. O
    codigo e montado a partir das colunas ITEM/SUBITEM/DESDOBRO, e nao lido da
    coluna do codigo, porque la o zero a esquerda ja se perdeu: a celula vem como
    numero e 010101 chega como 10101.
    """
    arq = _unico("nfse-rtc/anexo_b-*.xlsx")
    wb = openpyxl.load_workbook(arq, read_only=True, data_only=True)
    aba = next((w for w in wb.worksheets if "serv" in w.title.lower()), None)
    if aba is None:
        raise SystemExit(f"Aba da lista de servico nacional nao encontrada em {arq.name}")

    registros, vistos = [], set()
    for linha in aba.iter_rows(min_row=2, values_only=True):
        c = (list(linha) + [""] * 5)[:5]
        item, subitem, desdobro, descricao = _txt(c[1]), _txt(c[2]), _txt(c[3]), _txt(c[4])
        if not (item.isdigit() and subitem.isdigit() and desdobro.isdigit()):
            continue
        if int(desdobro) == 0:  # agrupador, nao tem cTribNac
            continue
        codigo = f"{int(item):02d}{int(subitem):02d}{int(desdobro):02d}"
        item_lc116 = f"{int(item):02d}.{int(subitem):02d}"
        if len(codigo) != 6:
            raise SystemExit(f"cTribNac fora do formato de 6 digitos: {codigo}")
        if codigo in vistos:
            continue
        vistos.add(codigo)
        registros.append(
            {
                "ctribnac": codigo,
                "item": item_lc116,
                "descricao": descricao,
                # 990101 ("servicos sem a incidencia de ISSQN e ICMS") e nacional
                # mas nao tem item na LC 116 - por definicao. Marcar em vez de
                # recusar: e a correlacao por CNAE que nunca deve alcanca-lo.
                "na_lc116": item_lc116 in itens_validos,
            }
        )
    if not registros:
        raise SystemExit(f"Nenhum cTribNac lido de {arq.name}")
    fora = [r["ctribnac"] for r in registros if not r["na_lc116"]]
    if fora:
        print(f"    {len(fora)} cTribNac sem item na LC 116: {', '.join(sorted(fora))}")
    return registros


def build_municipios_servicos(ctribnac_validos: set[str]) -> dict:
    """Tabelas de servico das prefeituras: cTribNac -> codigo municipal e aliquota.

    A relacao e muitos-para-muitos nos dois sentidos: um codigo nacional pode ter
    varios municipais e vice-versa, entao nada aqui e indexado como se fosse unico.
    """
    municipios: dict[str, dict] = {}
    for arq in sorted(KB.glob("cnae-lc116/servicos_*.xlsx")):
        achado = RE_PLANILHA_MUNICIPAL.search(arq.name)
        if not achado:
            raise SystemExit(
                f"{arq.name}: o nome precisa terminar em -<ibge 7 digitos>-<AAAA-MM-DD>.xlsx"
            )
        ibge, emissao = achado.group(1), achado.group(2)
        if ibge not in MUNICIPIOS:
            raise SystemExit(f"Municipio {ibge} desconhecido: acrescente-o em MUNICIPIOS")
        nome, uf = MUNICIPIOS[ibge]

        wb = openpyxl.load_workbook(arq, read_only=True, data_only=True)
        servicos, orfaos = [], []
        for linha in wb.active.iter_rows(min_row=2, values_only=True):
            c = (list(linha) + [""] * 6)[:6]
            nacional, municipal, descricao = _txt(c[0]), _txt(c[1]), _txt(c[2])
            situacao, aliquota = _txt(c[3]), _txt(c[4])
            if not nacional or not municipal:
                continue
            nacional = nacional.zfill(6)
            if nacional not in ctribnac_validos:
                orfaos.append(nacional)
                continue
            servicos.append(
                {
                    "ctribnac": nacional,
                    "codigo_municipal": municipal,
                    "descricao": descricao,
                    "aliquota": aliquota,
                    "situacao": situacao,
                }
            )
        if orfaos:
            # Divergencia entre a tabela do municipio e a nacional: nao e para
            # adivinhar qual esta certa, e sim para alguem olhar.
            raise SystemExit(
                f"{arq.name}: {len(orfaos)} codigo(s) nacional(is) fora do Anexo B, "
                f"por exemplo {sorted(set(orfaos))[:5]}"
            )
        municipios[ibge] = {
            "ibge": ibge,
            "nome": nome,
            "uf": uf,
            "emissao": emissao,
            "arquivo": str(arq.relative_to(RAIZ)).replace("\\", "/"),
            "servicos": servicos,
        }
    return municipios


def gravar(nome: str, dados) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    caminho = DATA / nome
    caminho.write_text(
        json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    tamanho = len(dados) if isinstance(dados, list) else "-"
    print(f"  {nome}: {tamanho} registros")


def main() -> int:
    print("Gerando datasets a partir de KB/ ...")

    lc116 = build_lc116()
    gravar("lc116.json", lc116)

    gravar("nbs.json", build_nbs())
    print("Lendo as notas explicativas da NBS (PDF) ...")
    gravar("nebs.json", build_nebs())
    gravar("indop.json", build_indop())

    classes, cst = build_cclasstrib()
    gravar("cclasstrib.json", classes)
    gravar("cst.json", cst)

    gravar("anexo_viii.json", build_anexo_viii())
    gravar("cnae.json", build_cnae())
    gravar("ncm.json", build_ncm())
    gravar("lc214_anexos.json", build_lc214_anexos())

    print("Lendo tabelas municipais CNAE x LC 116 ...")
    gravar("cnae_lc116.json", build_cnae_lc116({i["item"] for i in lc116}))

    ctribnac = build_ctribnac({i["item"] for i in lc116})
    gravar("ctribnac.json", ctribnac)
    municipios = build_municipios_servicos({c["ctribnac"] for c in ctribnac})
    gravar("municipios_servicos.json", municipios)
    for ibge, dados in municipios.items():
        print(f"    {dados['nome']}/{dados['uf']} ({ibge}): {len(dados['servicos'])} servicos")

    catalogo = {}
    catalogo_arq = KB / "fontes.json"
    if catalogo_arq.exists():
        for f in json.loads(catalogo_arq.read_text(encoding="utf-8")):
            catalogo[f["arquivo"]] = f

    fontes = []
    for p in sorted(KB.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in {".xlsx", ".csv", ".pdf", ".json", ".html", ".md"}:
            continue
        if p.name in {"fontes.json", "SOURCES.md"} or p.name.startswith("~$"):  # ~$: trava do Excel
            continue
        rel = str(p.relative_to(RAIZ)).replace("\\", "/")
        registro = dict(catalogo.get(rel, {"arquivo": rel}))
        try:
            registro["sha256"] = _sha256(p)
        except PermissionError:
            registro["sha256"] = "indisponivel"
        registro["bytes"] = p.stat().st_size
        registro["baixado_em"] = datetime.fromtimestamp(p.stat().st_mtime).isoformat(
            timespec="seconds"
        )
        registro["catalogado"] = rel in catalogo
        fontes.append(registro)

    manifesto = {
        "gerado_em": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "fontes": fontes,
    }
    gravar("manifesto.json", manifesto)
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
