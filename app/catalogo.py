"""Catalogo de produtos classificados, na plataforma do escritorio (Supabase).

Este modulo NAO fala com o mesmo banco do resto da ferramenta. Sao dois:

    DATABASE_URL        estado do proprio Classificador (usuarios, cota,
                        trabalho em andamento) - ver `armazenamento`.
    RTC_CATALOGO_URL    plataforma DataLakeNFSe, onde vivem clientes, notas,
                        itens - e agora `produtos` e `produtos_revisoes`.

A diferenca importa porque o acesso tambem e diferente. No banco da ferramenta
o Flask e dono e filtra o que quiser. Na plataforma, nao: cada tabela tem Row
Level Security por cliente, como nos outros aplicativos do escritorio, e quem
decide o que uma pessoa enxerga e o banco, nao este codigo.

Para isso a conexao usa **impersonacao por transacao**:

    set local role authenticated;
    select set_config('request.jwt.claims', '{"sub": "<uuid>"}', true);

`auth.uid()` le exatamente esse parametro, e as politicas resolvem o resto por
`pode_acessar_cliente()`. Tres consequencias praticas:

1.  O papel de login (`classificador`) e NOINHERIT: antes do `set role` ele nao
    enxerga nada. Esquecer o preambulo da erro 42501, em vez de rodar com
    acesso amplo em silencio.
2.  `SET LOCAL` (e nao `SET`) e obrigatorio: e o que faz isso funcionar atras
    do pooler em transaction mode, onde nada de estado de sessao sobrevive de
    uma transacao para a seguinte.
3.  O uuid vem do cadastro do Classificador (`auth.identidade`), nunca de uma
    consulta feita ja sob impersonacao - sob RLS essa consulta volta vazia, o
    claim sai nulo e o efeito e nao enxergar nada, sem erro nenhum.

Prepared statements ficam desligados (`prepare_threshold=None`): o pooler em
transaction mode nao os aceita, e o psycopg 3 passa a usa-los sozinho depois de
algumas execucoes - o erro apareceria so sob uso, de forma intermitente.
"""

from __future__ import annotations

import json
import os
import re
import uuid as _uuid
from contextlib import contextmanager

from .dados import base

TABELA = "public.produtos"
TABELA_REVISOES = "public.produtos_revisoes"
ESPERA_CONEXAO = 10  # segundos

# Status que representam decisao humana: o reprocessamento de um lote nao os
# derruba. Classificacao conferida por gente nao e sobrescrita por maquina.
PROTEGIDOS = ("validado", "ajustado")

# Colunas gravadas na importacao de lote, na ordem do INSERT.
COLUNAS_LOTE = (
    "cliente_id", "codigo", "descricao", "ncm", "cclasstrib", "cst",
    "p_red_ibs", "p_red_cbs", "anexo", "item_anexo", "regime",
    "status", "confianca", "motivo", "fundamentos", "alertas", "candidatos",
    "origem", "versao_tabela",
)

# Quantos produtos por ida ao banco. O limite real do protocolo e 65535
# parametros; 200 linhas x 19 colunas deixa folga e mantem o uso de memoria
# previsivel em lote grande.
LOTE_POR_VEZ = 200

# Colunas jsonb: o parametro sai do Python como texto JSON e precisa de
# conversao explicita no SQL. Sem o ::jsonb o Postgres recusa ("column is of
# type jsonb but expression is of type text") - e so em producao, porque o
# dado de teste passaria por literal.
COLUNAS_JSON = ("fundamentos", "alertas", "candidatos")


# Regimes que `clientes_regime_check` aceita. Escolha de dois, nao texto livre.
REGIMES = {
    "normal": "Normal (lucro real ou presumido)",
    "simples": "Simples Nacional",
}


class ErroCatalogo(Exception):
    """Falha ao falar com o catalogo - mensagem ja pronta para a tela."""


# --------------------------------------------------------------- configuracao


def _url() -> str:
    url = (os.environ.get("RTC_CATALOGO_URL") or "").strip()
    if url.startswith("postgres://"):  # forma antiga, recusada pelo psycopg 3
        url = "postgresql://" + url[len("postgres://"):]
    return url


def disponivel() -> bool:
    return bool(_url())


def situacao() -> dict:
    """Resumo para a tela do administrador."""
    return {
        "ligado": disponivel(),
        "destino": "plataforma do escritório (Supabase)" if disponivel() else "—",
        "detalhe": _host() if disponivel() else
                   "Defina RTC_CATALOGO_URL para gravar os produtos classificados",
    }


def _host() -> str:
    """Host da URL, sem usuario nem senha - a URL inteira nunca vai para a tela."""
    achado = re.search(r"@([^/?]+)", _url())
    return achado.group(1) if achado else "destino configurado"


def versao_das_tabelas() -> str:
    """Versao da base usada na classificacao, para datar cada produto gravado.

    Sai do manifesto dos dados: e o que permite perguntar depois quantos
    produtos de um cliente foram classificados com tabela antiga. Sem isso o
    catalogo envelhece em silencio, que e o pior defeito de um de-para fiscal.
    """
    gerado = (base().manifesto.get("gerado_em") or "").strip()
    return gerado[:10] or "desconhecida"


# ------------------------------------------------------------------- conexao


def _abrir():
    url = _url()
    if not url:
        raise ErroCatalogo(
            "O catálogo de produtos não está configurado: defina RTC_CATALOGO_URL."
        )
    try:
        import psycopg  # noqa: PLC0415
        from psycopg.rows import dict_row  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover - depende do ambiente
        raise ErroCatalogo(
            "O catálogo exige o psycopg 3 (psycopg[binary] no requirements.txt)."
        ) from exc

    opcoes = {
        "row_factory": dict_row,
        "prepare_threshold": None,
        "connect_timeout": ESPERA_CONEXAO,
    }
    try:
        return psycopg.connect(url, **opcoes)
    except Exception as exc:
        raise ErroCatalogo(f"não foi possível conectar ao catálogo: {exc}") from exc


def _claim(identidade: str) -> str:
    """Monta o claim do uuid, conferindo o formato antes de mandar ao banco."""
    try:
        confirmado = str(_uuid.UUID(str(identidade).strip()))
    except (ValueError, AttributeError, TypeError):
        raise ErroCatalogo(
            "Este usuário não tem identificador no Supabase: sem ele não há "
            "identidade para gravar no catálogo. Preencha o campo no cadastro."
        )
    return json.dumps({"sub": confirmado, "role": "authenticated"})


@contextmanager
def transacao(identidade: str):
    """Abre uma transacao ja impersonando `identidade`, e entrega o cursor.

    Sai com commit; qualquer excecao desfaz tudo. O `set local` vale ate o fim
    da transacao e nao vaza para a proxima - que e o que torna isso seguro com
    conexao compartilhada por pooler.
    """
    claim = _claim(identidade)
    conexao = _abrir()
    try:
        with conexao.transaction():
            with conexao.cursor() as cursor:
                cursor.execute("select set_config('request.jwt.claims', %s, true)",
                               (claim,))
                cursor.execute("set local role authenticated")
                yield cursor
    except ErroCatalogo:
        raise
    except Exception as exc:
        raise ErroCatalogo(_traduz(exc)) from exc
    finally:
        conexao.close()


def _traduz(exc: Exception) -> str:
    """Erro do banco em portugues, com o caso comum explicado."""
    texto = str(exc).strip()
    codigo = getattr(getattr(exc, "diag", None), "sqlstate", "") or ""
    if codigo == "42501":
        return (
            "o banco recusou a operação: esta conta não tem vínculo com o "
            "cliente informado. Confira o cadastro do usuário na plataforma."
        )
    if codigo == "23505":
        # Duas chaves unicas diferentes caem aqui. Sem olhar qual, o cadastro de
        # cliente responderia "ja existe produto com esse codigo", que e mentira.
        restricao = getattr(getattr(exc, "diag", None), "constraint_name", "") or ""
        if "cnpj" in restricao:
            return "este CNPJ já está cadastrado neste escritório."
        return "já existe produto com esse código para este cliente."
    if codigo == "23503":
        return "o cliente informado não existe na plataforma."
    return f"falha no catálogo: {texto}"


# -------------------------------------------------------------------- leitura


def clientes(identidade: str) -> list[dict]:
    """Clientes que esta identidade enxerga. O RLS e quem filtra, nao o SQL."""
    with transacao(identidade) as cursor:
        cursor.execute(
            "select id, cnpj, razao_social, regime from public.clientes "
            "order by razao_social"
        )
        return [dict(linha) for linha in cursor.fetchall()]


def escritorios(identidade: str) -> list[dict]:
    """Escritorios de que esta identidade e membro. O RLS e quem filtra.

    `escritorios_select` e `eh_membro(id)`, entao o SQL nao precisa de filtro
    nenhum: o banco so devolve os que a conta pode ver.
    """
    with transacao(identidade) as cursor:
        cursor.execute("select id, nome from public.escritorios order by nome")
        return [dict(linha) for linha in cursor.fetchall()]


def cnpj_valido(cnpj: str) -> bool:
    """Confere os dois digitos verificadores.

    O banco exige so 14 digitos (`clientes_cnpj_check`). Conferir o verificador
    aqui evita cadastrar cliente com CNPJ digitado errado, que depois nao casa
    com nota nenhuma e ninguem entende por que.
    """
    numero = re.sub(r"\D", "", cnpj or "")
    if len(numero) != 14 or numero == numero[0] * 14:
        return False
    for corte, pesos in ((12, (5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2)),
                         (13, (6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2))):
        resto = sum(int(d) * p for d, p in zip(numero[:corte], pesos)) % 11
        if int(numero[corte]) != (0 if resto < 2 else 11 - resto):
            return False
    return True


def criar_cliente(identidade: str, escritorio_id: str, cnpj: str,
                  razao_social: str, regime: str) -> dict:
    """Cadastra um cliente na plataforma - so o minimo que o banco exige.

    CNAE, criterio da base e os regimes especiais continuam no painel da
    plataforma, que e a dona do cadastro. Duplicar aqui criaria dois lugares
    para manter em sincronia, e o segundo sempre atrasa.

    O RLS exige `eh_membro(escritorio_id)` para inserir: escritorio que nao e
    da conta e recusado pelo banco, nao por este codigo.
    """
    numero = re.sub(r"\D", "", cnpj or "")
    razao_social = " ".join((razao_social or "").split())
    regime = (regime or "").strip()

    if not str(escritorio_id or "").strip():
        raise ErroCatalogo("Escolha o escritório em que o cliente será cadastrado.")
    if not cnpj_valido(numero):
        raise ErroCatalogo(
            "CNPJ inválido: confira os 14 dígitos, porque o dígito verificador "
            "não confere."
        )
    if not razao_social:
        raise ErroCatalogo("Informe a razão social do cliente.")
    if regime not in REGIMES:
        raise ErroCatalogo("Escolha o regime do cliente: normal ou Simples Nacional.")

    with transacao(identidade) as cursor:
        cursor.execute(
            "insert into public.clientes (escritorio_id, cnpj, razao_social, regime) "
            "values (%s, %s, %s, %s) returning id, cnpj, razao_social, regime",
            (str(escritorio_id), numero, razao_social, regime),
        )
        return dict(cursor.fetchone())


def listar(identidade: str, cliente_id: str, status: str = "",
           busca: str = "", limite: int = 500) -> list[dict]:
    """Produtos de um cliente, do mais recente para o mais antigo."""
    sql = [f"select * from {TABELA} where cliente_id = %s"]
    parametros: list = [cliente_id]
    if status:
        sql.append("and status = %s")
        parametros.append(status)
    if busca:
        sql.append("and (codigo ilike %s or descricao ilike %s or ncm like %s)")
        alvo = f"%{busca}%"
        parametros += [alvo, alvo, f"{re.sub(r'[^0-9]', '', busca)}%"]
    sql.append("order by updated_at desc limit %s")
    parametros.append(max(1, min(int(limite), 5000)))

    with transacao(identidade) as cursor:
        cursor.execute(" ".join(sql), tuple(parametros))
        return [dict(linha) for linha in cursor.fetchall()]


def listar_tudo(identidade: str, cliente_id: str, pagina: int = 2000) -> list[dict]:
    """O catalogo inteiro do cliente, em paginas.

    `listar` corta em 5000 e ordena por updated_at: serve para a tela, onde o
    recorte recente e o que importa. Quem compara o catalogo com uma planilha
    precisa dele todo, senao produto antigo vira "so na planilha" em silencio.
    A ordem aqui e por codigo porque offset so e estavel sobre chave que nao
    muda durante a leitura.
    """
    pagina = max(1, min(int(pagina), 5000))
    produtos: list[dict] = []
    while True:
        with transacao(identidade) as cursor:
            cursor.execute(
                f"select * from {TABELA} where cliente_id = %s "
                f"order by codigo limit %s offset %s",
                (cliente_id, pagina, len(produtos)),
            )
            lote = [dict(linha) for linha in cursor.fetchall()]
        produtos.extend(lote)
        if len(lote) < pagina:
            return produtos


def contar_por_status(identidade: str, cliente_id: str) -> dict[str, int]:
    with transacao(identidade) as cursor:
        cursor.execute(
            f"select status, count(*) as quantos from {TABELA} "
            "where cliente_id = %s group by status",
            (cliente_id,),
        )
        return {linha["status"]: linha["quantos"] for linha in cursor.fetchall()}


def desatualizados(identidade: str, cliente_id: str, versao: str = "") -> int:
    """Quantos produtos deste cliente vieram de uma versao antiga das tabelas."""
    atual = versao or versao_das_tabelas()
    with transacao(identidade) as cursor:
        cursor.execute(
            f"select count(*) as quantos from {TABELA} "
            "where cliente_id = %s and versao_tabela <> %s",
            (cliente_id, atual),
        )
        return cursor.fetchone()["quantos"]


def revisoes(identidade: str, cliente_id: str, codigo: str = "",
             limite: int = 200) -> list[dict]:
    sql = [f"select * from {TABELA_REVISOES} where cliente_id = %s"]
    parametros: list = [cliente_id]
    if codigo:
        sql.append("and codigo = %s")
        parametros.append(codigo)
    sql.append("order by criado_em desc limit %s")
    parametros.append(max(1, min(int(limite), 2000)))
    with transacao(identidade) as cursor:
        cursor.execute(" ".join(sql), tuple(parametros))
        return [dict(linha) for linha in cursor.fetchall()]


# -------------------------------------------------- do resultado para a linha


def _numero(valor):
    """Percentual de reducao: texto vazio vira nulo, nao zero.

    Zero e uma informacao ("sem reducao"); vazio e outra ("nao se aplica").
    Trocar um pelo outro falsifica o de-para.
    """
    if valor in (None, "", "-"):
        return None
    try:
        return float(str(valor).replace("%", "").replace(",", ".").strip())
    except (TypeError, ValueError):
        return None


def _confianca(resultado: dict) -> str:
    """Palpite de confianca, para a conferencia humana comecar pelo pior.

    Heuristica, nao verdade: um unico cClassTrib candidato para NCM vigente e o
    caso tranquilo; varios candidatos exigem escolher; NCM nao encontrado ou
    com vigencia encerrada e o que precisa de gente olhando.
    """
    if not resultado.get("encontrado") or not resultado.get("vigente"):
        return "baixa"
    if len(resultado.get("cclasstrib") or []) > 1:
        return "media"
    return "alta"


def linha_do_resultado(resultado: dict, codigo: str, cliente_id: str,
                       versao: str = "", origem: str = "lote",
                       descricao: str = "") -> dict:
    """Converte um item de `lote.processar` na linha de `produtos`.

    Levanta ValueError quando o item nao pode virar produto - e o chamador
    relata, em vez de o banco recusar o lote inteiro no meio.
    """
    codigo = (codigo or "").strip()
    if not codigo:
        raise ValueError("produto sem código: indique a coluna do código na planilha.")
    if len(codigo) > 120:
        raise ValueError(f"código “{codigo[:30]}…” é longo demais para ser um código.")

    ncm = re.sub(r"\D", "", resultado.get("ncm") or "")
    if len(ncm) != 8:
        raise ValueError(
            f"“{codigo}”: o catálogo exige NCM de 8 dígitos; este tem "
            f"{len(ncm) or 'nenhum'}."
        )

    classes = list(resultado.get("cclasstrib") or [])
    escolhida = classes[0] if classes else {}

    return {
        "cliente_id": cliente_id,
        "codigo": codigo,
        # O nome do produto vem da planilha do cliente quando ela traz um. Sem
        # isso sobra a descricao oficial do NCM, generica demais para reconhecer
        # o produto na tela ("Outros", "Partes e acessorios").
        "descricao": ((descricao or "").strip()
                      or (resultado.get("descricao") or ""))[:2000],
        "ncm": ncm,
        "cclasstrib": escolhida.get("cclasstrib") or None,
        "cst": escolhida.get("cst") or None,
        "p_red_ibs": _numero(escolhida.get("p_red_ibs")),
        "p_red_cbs": _numero(escolhida.get("p_red_cbs")),
        "anexo": escolhida.get("anexo") or None,
        "item_anexo": escolhida.get("item") or None,
        "regime": resultado.get("enquadramento") or None,
        "status": "sugerido",
        "confianca": _confianca(resultado),
        "motivo": "",
        "fundamentos": json.dumps(resultado.get("anexos") or [], ensure_ascii=False),
        "alertas": json.dumps(resultado.get("alertas") or [], ensure_ascii=False),
        "candidatos": json.dumps(classes[1:], ensure_ascii=False),
        "origem": origem,
        "versao_tabela": versao or versao_das_tabelas(),
    }


# -------------------------------------------------------------------- escrita


def _sql_do_lote(quantas: int) -> str:
    colunas = ", ".join(COLUNAS_LOTE)
    marca = "(" + ", ".join(
        "%s::jsonb" if c in COLUNAS_JSON else "%s" for c in COLUNAS_LOTE
    ) + ")"
    valores = ", ".join([marca] * quantas)
    atualiza = ", ".join(
        f"{c} = excluded.{c}" for c in COLUNAS_LOTE
        if c not in ("cliente_id", "codigo", "status", "motivo")
    )
    protegidos = ", ".join(f"'{s}'" for s in PROTEGIDOS)
    # Sem linha devolvida = o produto ja existia com decisao humana e foi
    # preservado. xmax = 0 distingue insercao de atualizacao.
    return (
        f"insert into {TABELA} ({colunas}) values {valores} "
        f"on conflict (cliente_id, codigo) do update set {atualiza}, "
        f"updated_at = now() "
        f"where {TABELA}.status not in ({protegidos}) "
        f"returning codigo, (xmax = 0) as inserido"
    )


def gravar_lote(identidade: str, cliente_id: str, itens: list[dict],
                versao: str = "", origem: str = "lote") -> dict:
    """Grava no catalogo o resultado de uma consulta em lote.

    `itens` sao dicionarios {"codigo": ..., "resultado": <item de
    lote.processar>}. Devolve o que entrou, o que foi atualizado, o que foi
    preservado por ter decisao humana, e o que nem chegou ao banco.

    A gravacao inteira e uma transacao: ou o lote entra, ou nada entra. Meio
    catalogo gravado e pior que nenhum, porque ninguem sabe o que falta.
    """
    versao = versao or versao_das_tabelas()
    linhas: list[dict] = []
    recusados: list[dict] = []

    for item in itens:
        try:
            linhas.append(
                linha_do_resultado(item.get("resultado") or {}, item.get("codigo", ""),
                                   cliente_id, versao, origem,
                                   item.get("descricao", ""))
            )
        except ValueError as exc:
            recusados.append({"codigo": item.get("codigo", ""), "motivo": str(exc)})

    repetidos = _repetidos([linha["codigo"] for linha in linhas])
    if repetidos:
        raise ErroCatalogo(
            "a planilha traz o mesmo código mais de uma vez "
            f"({', '.join(repetidos[:5])}{'…' if len(repetidos) > 5 else ''}): "
            "cada produto precisa de um código único para a atualização funcionar."
        )

    if not linhas:
        return {"gravados": 0, "atualizados": 0, "preservados": [],
                "recusados": recusados, "versao": versao}

    inseridos = atualizados = 0
    tocados: set[str] = set()

    with transacao(identidade) as cursor:
        for inicio in range(0, len(linhas), LOTE_POR_VEZ):
            parte = linhas[inicio:inicio + LOTE_POR_VEZ]
            parametros: list = []
            for linha in parte:
                parametros.extend(linha[coluna] for coluna in COLUNAS_LOTE)
            cursor.execute(_sql_do_lote(len(parte)), tuple(parametros))
            for devolvida in cursor.fetchall():
                tocados.add(devolvida["codigo"])
                if devolvida["inserido"]:
                    inseridos += 1
                else:
                    atualizados += 1

        preservados = _preservados(
            cursor, cliente_id,
            [linha for linha in linhas if linha["codigo"] not in tocados],
        )

    return {
        "gravados": inseridos,
        "atualizados": atualizados,
        "preservados": preservados,
        "recusados": recusados,
        "versao": versao,
    }


def _repetidos(codigos: list[str]) -> list[str]:
    vistos: set[str] = set()
    repetidos: list[str] = []
    for codigo in codigos:
        if codigo in vistos and codigo not in repetidos:
            repetidos.append(codigo)
        vistos.add(codigo)
    return repetidos


def _preservados(cursor, cliente_id: str, linhas: list[dict]) -> list[dict]:
    """O que ficou como estava, com a divergencia para conferencia.

    Nao grava nada: so mostra lado a lado o que esta no catalogo e o que a
    ferramenta sugeriria agora. Quem decide trocar e a pessoa.
    """
    if not linhas:
        return []
    codigos = [linha["codigo"] for linha in linhas]
    cursor.execute(
        f"select codigo, status, cclasstrib, cst, ncm, versao_tabela from {TABELA} "
        "where cliente_id = %s and codigo = any(%s::text[])",
        (cliente_id, codigos),
    )
    atuais = {linha["codigo"]: linha for linha in cursor.fetchall()}
    saida = []
    for linha in linhas:
        atual = atuais.get(linha["codigo"])
        if not atual:
            continue  # sumiu entre o upsert e esta leitura; nada a relatar
        saida.append({
            "codigo": linha["codigo"],
            "status": atual["status"],
            "no_catalogo": {"ncm": atual["ncm"], "cclasstrib": atual["cclasstrib"],
                            "cst": atual["cst"], "versao": atual["versao_tabela"]},
            "sugerido_agora": {"ncm": linha["ncm"], "cclasstrib": linha["cclasstrib"],
                               "cst": linha["cst"], "versao": linha["versao_tabela"]},
            "diverge": (atual["cclasstrib"] != linha["cclasstrib"]
                        or atual["cst"] != linha["cst"]
                        or atual["ncm"] != linha["ncm"]),
        })
    return saida


AJUSTAVEIS = ("ncm", "cclasstrib", "cst", "p_red_ibs", "p_red_cbs",
              "anexo", "item_anexo", "regime", "descricao")


def ajustar(identidade: str, cliente_id: str, codigo: str,
            mudancas: dict, motivo: str) -> dict:
    """Altera a classificacao a mao e registra a revisao na mesma transacao.

    Motivo e obrigatorio: ajuste sem justificativa vira decisao sem explicacao
    seis meses depois, quando ninguem lembra por que aquele produto saiu do
    regime. O banco tambem exige (produtos_motivo_check) - aqui a mensagem
    chega antes, em portugues.
    """
    motivo = (motivo or "").strip()
    if not motivo:
        raise ErroCatalogo("Explique o motivo do ajuste: ele fica na trilha de revisão.")

    campos = {c: v for c, v in (mudancas or {}).items() if c in AJUSTAVEIS}
    if not campos:
        raise ErroCatalogo("Nada a ajustar: nenhum campo alterável foi informado.")
    if "ncm" in campos:
        campos["ncm"] = re.sub(r"\D", "", str(campos["ncm"]))
        if len(campos["ncm"]) != 8:
            raise ErroCatalogo("O NCM do catálogo precisa ter 8 dígitos.")

    with transacao(identidade) as cursor:
        cursor.execute(
            f"select * from {TABELA} where cliente_id = %s and codigo = %s",
            (cliente_id, codigo),
        )
        antes = cursor.fetchone()
        if not antes:
            raise ErroCatalogo(f"Produto “{codigo}” não está no catálogo deste cliente.")

        de = {c: antes[c] for c in campos}
        atribuicoes = ", ".join(f"{c} = %s" for c in campos)
        cursor.execute(
            f"update {TABELA} set {atribuicoes}, status = 'ajustado', motivo = %s, "
            "updated_at = now() where cliente_id = %s and codigo = %s returning *",
            tuple(campos.values()) + (motivo, cliente_id, codigo),
        )
        depois = cursor.fetchone()

        cursor.execute(
            f"insert into {TABELA_REVISOES} "
            "(produto_id, cliente_id, codigo, de, para, motivo) "
            "values (%s, %s, %s, %s::jsonb, %s::jsonb, %s)",
            (antes["id"], cliente_id, codigo,
             json.dumps(_texto(de), ensure_ascii=False),
             json.dumps(_texto(campos), ensure_ascii=False), motivo),
        )
    return dict(depois)


def apagar_catalogo(identidade: str, cliente_id: str) -> dict:
    """Apaga todos os produtos de um cliente. A trilha de revisoes permanece.

    `produtos_revisoes.produto_id` e ON DELETE SET NULL: a revisao perde o
    vinculo com a linha apagada, mas guarda cliente, codigo, de, para, motivo e
    autor. O catalogo some e a prova do que foi conferido fica - e e isso que
    permite apagar em bloco numa ferramenta fiscal sem destruir o historico.

    Nao poupa `validado` nem `ajustado`: quem apaga o catalogo inteiro quer o
    catalogo inteiro fora. A tela diz quantos deles existem antes de perguntar.
    """
    with transacao(identidade) as cursor:
        cursor.execute(f"delete from {TABELA} where cliente_id = %s", (cliente_id,))
        apagados = cursor.rowcount
        cursor.execute(
            f"select count(*) as quantos from {TABELA_REVISOES} where cliente_id = %s",
            (cliente_id,),
        )
        linha = cursor.fetchone()
    return {"apagados": apagados, "revisoes": (linha or {}).get("quantos", 0)}


def validar(identidade: str, cliente_id: str, codigos: list[str]) -> int:
    """Marca produtos como conferidos por gente. Devolve quantos mudaram.

    `validado_por` e `validado_em` sao exigidos pelo banco junto com o status
    (produtos_validacao_check), entao vao na mesma instrucao.
    """
    if not codigos:
        return 0
    with transacao(identidade) as cursor:
        cursor.execute(
            f"update {TABELA} set status = 'validado', validado_por = auth.uid(), "
            "validado_em = now(), updated_at = now() "
            "where cliente_id = %s and codigo = any(%s::text[]) "
            "and status <> 'validado'",
            (cliente_id, list(codigos)),
        )
        return cursor.rowcount


COLUNAS_PLANILHA = [
    "Código", "Descrição", "NCM", "cClassTrib", "CST IBS/CBS",
    "Redução IBS (%)", "Redução CBS (%)", "Anexo LC 214/2025", "Item do anexo",
    "Regime", "Situação", "Confiança", "Motivo do ajuste", "Versão das tabelas",
    "Classificado em", "Validado em",
]

SITUACAO = {
    "sugerido": "Sugerido pela ferramenta",
    "validado": "Validado por conferência",
    "ajustado": "Ajustado manualmente",
}


def _data(valor) -> str:
    return valor.strftime("%d/%m/%Y %H:%M") if hasattr(valor, "strftime") else ""


def linhas_para_planilha(produtos: list[dict]) -> list[dict]:
    """Achata os produtos para exportacao, no mesmo estilo da cesta."""
    return [
        {
            "Código": p.get("codigo", ""),
            "Descrição": p.get("descricao", ""),
            "NCM": _formata_ncm(p.get("ncm", "")),
            "cClassTrib": p.get("cclasstrib") or "",
            "CST IBS/CBS": p.get("cst") or "",
            "Redução IBS (%)": "" if p.get("p_red_ibs") is None else p["p_red_ibs"],
            "Redução CBS (%)": "" if p.get("p_red_cbs") is None else p["p_red_cbs"],
            "Anexo LC 214/2025": p.get("anexo") or "",
            "Item do anexo": p.get("item_anexo") or "",
            "Regime": p.get("regime") or "",
            "Situação": SITUACAO.get(p.get("status", ""), p.get("status", "")),
            "Confiança": p.get("confianca") or "",
            "Motivo do ajuste": p.get("motivo") or "",
            "Versão das tabelas": p.get("versao_tabela", ""),
            "Classificado em": _data(p.get("classificado_em")),
            "Validado em": _data(p.get("validado_em")),
        }
        for p in produtos
    ]


def _formata_ncm(codigo: str) -> str:
    digitos = re.sub(r"\D", "", codigo or "")
    if len(digitos) != 8:
        return codigo or ""
    return f"{digitos[:4]}.{digitos[4:6]}.{digitos[6:]}"


def _texto(valores: dict) -> dict:
    """jsonb nao aceita Decimal nem date; a trilha guarda tudo como texto."""
    return {chave: (None if valor is None else str(valor))
            for chave, valor in valores.items()}
