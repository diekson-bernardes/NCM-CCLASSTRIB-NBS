"""Carga e indexacao dos datasets normalizados (pasta data/)."""

from __future__ import annotations

import json
import os
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
DATA = RAIZ / "data"

# Secoes CNAE (IBGE) predominantemente de operacoes com BENS.
SECOES_BENS = {"A", "B", "C", "G"}

STOPWORDS = {
    "de", "da", "do", "das", "dos", "e", "a", "o", "as", "os", "em", "para", "por",
    "com", "sem", "no", "na", "nos", "nas", "ou", "ao", "aos", "um", "uma", "que",
    "outros", "outras", "nao", "especificados", "anteriormente", "qualquer",
    "natureza", "congeneres", "atividades", "atividade", "servicos", "servico",
    "inclusive", "exceto", "quaisquer", "seus", "sua", "suas", "pelo", "pela",
}


def normaliza(texto: str) -> str:
    texto = unicodedata.normalize("NFKD", texto or "")
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return texto.lower()


def tokens(texto: str) -> list[str]:
    limpo = "".join(c if c.isalnum() else " " for c in normaliza(texto))
    return [t for t in limpo.split() if len(t) > 2 and t not in STOPWORDS]


def _ler(nome: str):
    caminho = DATA / nome
    if not caminho.exists():
        raise FileNotFoundError(
            f"Dataset ausente: {caminho}. Rode: python scripts/build_dataset.py"
        )
    return json.loads(caminho.read_text(encoding="utf-8"))


class Base:
    """Datasets carregados uma unica vez, com indices prontos para consulta."""

    def __init__(self) -> None:
        self.lc116: list[dict] = _ler("lc116.json")
        self.nbs: list[dict] = _ler("nbs.json")
        self.nebs: list[dict] = _ler("nebs.json")
        self.indop: list[dict] = _ler("indop.json")
        self.cclasstrib: list[dict] = _ler("cclasstrib.json")
        self.cst: list[dict] = _ler("cst.json")
        self.anexo_viii: list[dict] = _ler("anexo_viii.json")
        self.cnae: list[dict] = _ler("cnae.json")
        self.cnae_lc116: list[dict] = _ler("cnae_lc116.json")
        self.ncm: list[dict] = _ler("ncm.json")
        self.lc214_anexos: list[dict] = _ler("lc214_anexos.json")
        self.ctribnac: list[dict] = _ler("ctribnac.json")
        self.municipios: dict = _ler("municipios_servicos.json")
        self.manifesto: dict = _ler("manifesto.json")

        self.por_cnae = {c["cnae"]: c for c in self.cnae}
        self.por_item = {i["item"]: i for i in self.lc116}
        self.por_indop = {i["indop"]: i for i in self.indop}
        self.por_cclasstrib = {c["cclasstrib"]: c for c in self.cclasstrib}
        self.por_nbs = {n["nbs"]: n for n in self.nbs}
        self.por_nebs = {n["nbs"]: n for n in self.nebs}

        self.itens_por_cnae: dict[str, list[dict]] = {}
        for vinculo in self.cnae_lc116:
            self.itens_por_cnae.setdefault(vinculo["cnae"], []).append(vinculo)

        self.anexo_por_item: dict[str, list[dict]] = {}
        for registro in self.anexo_viii:
            self.anexo_por_item.setdefault(registro["item"], []).append(registro)

        # Codigos de tributacao nacional por item da LC 116. O 990101 ("sem a
        # incidencia de ISSQN e ICMS") nao tem item e fica so na lista geral.
        self.ctribnac_por_item: dict[str, list[dict]] = {}
        self.por_ctribnac = {c["ctribnac"]: c for c in self.ctribnac}
        for codigo in self.ctribnac:
            if codigo["na_lc116"]:
                self.ctribnac_por_item.setdefault(codigo["item"], []).append(codigo)

        # (ibge, cTribNac) -> linhas da tabela do municipio. E lista porque a
        # relacao e muitos-para-muitos: um codigo nacional pode ter varios
        # municipais, e o mesmo municipal servir a varios nacionais.
        self.municipal_por_ctribnac: dict[tuple[str, str], list[dict]] = {}
        for ibge, municipio in self.municipios.items():
            for servico in municipio["servicos"]:
                chave = (ibge, servico["ctribnac"])
                self.municipal_por_ctribnac.setdefault(chave, []).append(servico)

        self.por_ncm = {n["ncm"]: n for n in self.ncm}

        # cClassTrib citados por anexo da LC 214/2025 (ex.: "(Anexo IV)")
        self.cclasstrib_por_anexo: dict[str, list[dict]] = {}
        for classe in self.cclasstrib:
            for m in re.finditer(
                r"Anexo\s+([IVXL]+)", f"{classe['nome']} {classe['descricao']}"
            ):
                lista = self.cclasstrib_por_anexo.setdefault(m.group(1), [])
                if classe not in lista:
                    lista.append(classe)

        self._indice_tfidf()

    # ------------------------------------------------------------- similaridade
    def _indice_tfidf(self) -> None:
        """Indice TF-IDF simples sobre as descricoes dos itens da LC 116/2003."""
        import math

        self._docs: list[tuple[str, dict[str, float], float]] = []
        docs_tokens = [(i["item"], tokens(i["descricao"])) for i in self.lc116]
        n = len(docs_tokens) or 1
        freq_doc: dict[str, int] = {}
        for _, tks in docs_tokens:
            for t in set(tks):
                freq_doc[t] = freq_doc.get(t, 0) + 1
        self._idf = {t: math.log(n / (1 + df)) + 1.0 for t, df in freq_doc.items()}

        for item, tks in docs_tokens:
            pesos: dict[str, float] = {}
            for t in tks:
                pesos[t] = pesos.get(t, 0.0) + self._idf.get(t, 1.0)
            norma = math.sqrt(sum(v * v for v in pesos.values())) or 1.0
            self._docs.append((item, pesos, norma))

    def itens_semelhantes(self, texto: str, limite: int = 3) -> list[tuple[str, float]]:
        import math

        consulta: dict[str, float] = {}
        for t in tokens(texto):
            consulta[t] = consulta.get(t, 0.0) + self._idf.get(t, 1.0)
        if not consulta:
            return []
        norma_q = math.sqrt(sum(v * v for v in consulta.values())) or 1.0

        pontuacoes = []
        for item, pesos, norma in self._docs:
            produto = sum(peso * consulta[t] for t, peso in pesos.items() if t in consulta)
            if produto:
                pontuacoes.append((item, produto / (norma * norma_q)))
        pontuacoes.sort(key=lambda x: x[1], reverse=True)
        return pontuacoes[:limite]

    # ----------------------------------------------------------------------- NCM
    def hierarquia_ncm(self, digitos: str) -> list[dict]:
        """Capitulo, posicao, subposicao e item que contem o codigo informado."""
        niveis = [
            n for n in self.ncm
            if digitos.startswith(n["ncm"]) and len(n["ncm"]) <= len(digitos)
        ]
        return sorted(niveis, key=lambda n: len(n["ncm"]))

    def buscar_ncm(self, termo: str, limite: int = 60) -> list[dict]:
        digitos = re.sub(r"\D", "", termo)
        if digitos:
            achados = [n for n in self.ncm if n["ncm"].startswith(digitos)]
        else:
            chave = normaliza(termo)
            achados = [n for n in self.ncm if chave in normaliza(n["descricao"])]
        achados.sort(key=lambda n: (not n["vigente"], -n["nivel"] == 8, n["ncm"]))
        return achados[:limite]

    # ------------------------------------------------------------------ auxiliar
    def indops_para_bens(self) -> list[dict]:
        return [
            i
            for i in self.indop
            if i["usa_nfe"] and normaliza(i["tipo_operacao"]).startswith("bem movel")
        ]

    def notas_nbs(self, codigo: str) -> list[dict]:
        """Notas explicativas (NEBS) do codigo, da mais especifica a mais geral.

        O PDF das NEBS traz as notas ate a subposicao (1.1502.10), enquanto a
        tabela usa o item (1.1502.10.00): a ligacao e feita por prefixo, e as
        notas dos niveis superiores entram como contexto.
        """
        partes = (codigo or "").split(".")
        candidatos: list[str] = []
        for i in range(len(partes), 0, -1):
            candidatos.append(".".join(partes[:i]))
            ultimo = partes[i - 1]
            if len(ultimo) == 2:  # subposicao 1.0102.61 -> agrupamento 1.0102.6
                candidatos.append(".".join(partes[: i - 1] + [ultimo[0]]))

        notas, vistos = [], set()
        for chave in candidatos:
            nota = self.por_nebs.get(chave)
            if nota and nota["nbs"] not in vistos:
                vistos.add(nota["nbs"])
                notas.append(nota)
        return notas

    def descricao_nbs(self, codigo: str) -> str:
        registro = self.por_nbs.get(codigo)
        return registro["descricao"] if registro else ""

    def versao_fontes(self) -> list[dict]:
        return self.manifesto.get("fontes", [])

    def estatisticas(self) -> dict:
        """Numeros de cobertura usados na pagina de apresentacao."""
        return {
            "ncm": len(self.ncm),
            "ncm_vigentes": sum(
                1 for n in self.ncm if n.get("nivel") == 8 and n.get("vigente")
            ),
            "cnae": len(self.cnae),
            "lc116": len(self.lc116),
            "nbs": len(self.nbs),
            "cclasstrib": len(self.cclasstrib),
            "cst": len(self.cst),
            "indop": len(self.indop),
            "anexo_viii": len(self.anexo_viii),
            "anexo_viii_itens": len({r["item"] for r in self.anexo_viii}),
            "vinculos_cnae": len(self.cnae_lc116),
            "cnaes_vinculados": len(self.itens_por_cnae),
            "anexos_itens": len(self.lc214_anexos),
            "anexos_ncm": sum(len(i["ncm_incluidos"]) for i in self.lc214_anexos),
            "anexos_excecoes": sum(len(i["ncm_excecoes"]) for i in self.lc214_anexos),
            "fontes": len(self.versao_fontes()),
            "gerado_em": self.manifesto.get("gerado_em", "")[:10],
        }


# Municipio cuja tabela de servico a ferramenta mostra. Enquanto houver um so,
# nao vale um seletor na tela; trocar e questao de variavel de ambiente.
MUNICIPIO_PADRAO = "1506807"  # Santarem/PA


def municipio_ativo() -> dict | None:
    """Municipio configurado, ou None quando nao ha tabela dele carregada.

    Devolver None em vez de levantar e proposital: sem a camada municipal a
    classificacao nacional continua valendo, e a tela e que avisa.
    """
    ibge = (os.environ.get("RTC_MUNICIPIO") or MUNICIPIO_PADRAO).strip()
    return base().municipios.get(ibge)


@lru_cache(maxsize=1)
def base() -> Base:
    return Base()
