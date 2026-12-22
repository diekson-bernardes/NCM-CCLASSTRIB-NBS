"""App web local: correlacao CNAE x NBS x cClassTrib x indOP x item da LC 116/03.

Execucao:
    python -m app.main            (http://127.0.0.1:5000)
"""

from __future__ import annotations

import os
import re
import secrets
from datetime import date

from flask import (Flask, Response, abort, g, jsonify, redirect, render_template,
                   request, session, url_for)
from werkzeug.middleware.proxy_fix import ProxyFix

from . import armazenamento, auth
from . import catalogo as mod_catalogo
from . import conciliacao as mod_conciliacao
from . import supabase_auth as mod_supabase_auth
from . import cesta as mod_cesta
from . import lote as mod_lote
from . import pgdas as mod_pgdas
from .correlacao import correlacionar, linhas_detalhe, resumo
from .dados import base, municipio_ativo, normaliza
from .ncm import consultar as consultar_ncm
from .parser_cnpj import CartaoCNPJ, cnaes_de_texto_livre, ler_cartao, texto_do_pdf
from .relatorio import (gerar_csv, gerar_csv_catalogo, gerar_csv_cesta,
                        gerar_csv_conciliacao, gerar_csv_lote, gerar_csv_ncm,
                        gerar_json, gerar_json_catalogo, gerar_json_cesta,
                        gerar_json_lote, gerar_json_ncm, gerar_xlsx,
                        gerar_xlsx_catalogo, gerar_xlsx_cesta,
                        gerar_xlsx_conciliacao, gerar_xlsx_lote, gerar_xlsx_ncm)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024

COOKIE_CESTA = "rtc_cesta"
# o cookie dura o mesmo que a cesta guardada: vencendo antes, o visitante perde
# o acesso a um relatorio que ainda existe; vencendo depois, o cookie aponta
# para uma cesta ja apagada
DIAS_CESTA = armazenamento.TRABALHO["cesta"][1]

# Hospedado (Render e afins), a aplicacao fica atras de um proxy que termina o
# HTTPS: sem isso o Flask monta as URLs como http e marca o cookie da cesta como
# inseguro.
if os.environ.get("RTC_ATRAS_DE_PROXY", "1") != "0":
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

# Sessao de login. Em servidor, defina RTC_SECRET_KEY para que as sessoes
# sobrevivam a um reinicio; sem ela, cada start invalida os logins abertos.
app.secret_key = os.environ.get("RTC_SECRET_KEY") or secrets.token_hex(32)

# Telas abertas (sem login) e acoes que consomem cota de consulta
LIVRES = {"entrar", "sair", "static", "senha_recuperar", "senha_nova"}
CONSOME_COTA = {"analisar", "ncm_detalhe", "ncm_lote", "detalhe_cnae",
                "pgdas_registrar"}

# Cada endpoint pertence a uma rotina; a liberacao e definida pelo administrador
# no cadastro do usuario. Endpoints fora deste mapa (ex.: /usuarios) tem regra
# propria.
ROTINA_DO_ENDPOINT = {
    "inicio": "cartao", "analisar": "cartao", "detalhe_cnae": "cartao",
    "download": "cartao",
    "ncm_busca": "ncm", "ncm_detalhe": "ncm", "download_ncm": "ncm",
    "ncm_lote": "lote", "download_lote": "lote",
    "ncm_lote_confirmar": "lote", "ncm_lote_parte": "lote",
    "ncm_lote_resultado": "lote",
    "catalogo": "catalogo", "catalogo_salvar": "catalogo",
    "catalogo_ajustar": "catalogo", "catalogo_ajustar_salvar": "catalogo",
    "catalogo_validar": "catalogo", "download_catalogo": "catalogo",
    "catalogo_apagar": "catalogo",
    "clientes_novo": "clientes",
    "catalogo_conciliar": "catalogo", "catalogo_conciliar_comparar": "catalogo",
    "catalogo_conciliar_aplicar": "catalogo", "download_conciliacao": "catalogo",
    "pgdas": "pgdas", "pgdas_ferramenta": "pgdas", "pgdas_registrar": "pgdas",
    "cesta_ver": "cesta", "cesta_adicionar": "cesta", "cesta_remover": "cesta",
    "cesta_limpar": "cesta", "cesta_download": "cesta",
    "consulta": "tabelas",
    "fontes": "fontes",
    "apresentacao": "apresentacao",
}


def primeira_tela(usuario: dict) -> str:
    """Primeira rotina liberada - para onde mandar quem nao pode ver a inicial."""
    liberadas = auth.rotinas_do_usuario(usuario)
    if not liberadas:
        return url_for("sair")
    return url_for(auth.ROTINAS[liberadas[0]]["rota"])


def _modo_de_acesso() -> str:
    """Por onde se entra agora: pelo Supabase ou pelos usuarios de fabrica."""
    return "supabase" if mod_supabase_auth.configurado() else "local"


@app.before_request
def _exige_login():
    endpoint = request.endpoint or ""
    if endpoint in LIVRES:
        return None

    usuario = auth.obter(session.get("login", ""))
    if usuario and session.get("modo") != _modo_de_acesso():
        # A forma de entrar mudou depois que esta sessao nasceu. Como a
        # RTC_SECRET_KEY e fixa de proposito, o cookie sobrevive ao deploy -
        # sem esta checagem, um admin de fabrica ja logado continuaria dentro
        # depois de o Supabase assumir, que e justamente o que ligar o
        # Supabase deveria impedir.
        usuario = None
    if not usuario:
        session.clear()
        if request.method == "POST" or endpoint.startswith("download"):
            return redirect(url_for("entrar"))
        return redirect(url_for("entrar", proxima=request.full_path.rstrip("?")))

    g.usuario = usuario

    if endpoint == "nbs_detalhe":
        # a nota explicativa e alcancada tanto pela consulta de tabelas quanto
        # pelo resultado do cartao CNPJ: basta uma das duas rotinas
        if not any(auth.pode_acessar(usuario, r) for r in ("tabelas", "cartao")):
            return render_template(
                "sem_permissao.html", rotina=auth.ROTINAS["tabelas"],
                liberadas=[auth.ROTINAS[r] for r in auth.rotinas_do_usuario(usuario)],
            ), 403
        rotina = None
    else:
        rotina = ROTINA_DO_ENDPOINT.get(endpoint)
    if rotina and not auth.pode_acessar(usuario, rotina):
        if endpoint == "inicio":
            return redirect(primeira_tela(usuario))
        return render_template(
            "sem_permissao.html", rotina=auth.ROTINAS[rotina],
            liberadas=[auth.ROTINAS[r] for r in auth.rotinas_do_usuario(usuario)],
        ), 403

    # a consulta em lote so cobra cota no envio; a tela em si e livre
    cobra = endpoint in CONSOME_COTA and not (
        endpoint == "ncm_lote" and request.method == "GET"
    )
    if cobra and not auth.pode_consultar(usuario["login"]):
        return render_template("limite.html", usuario=usuario,
                               consumo=auth.consumo(usuario["login"])), 403

    g.cobrar_consulta = cobra
    return None


@app.after_request
def _cobra_consulta(resposta):
    """Debita a cota apenas quando a consulta foi de fato executada.

    A quantidade e 1 por padrao; a consulta em lote define g.consultas com o
    numero de NCMs efetivamente processados.
    """
    if getattr(g, "cobrar_consulta", False) and resposta.status_code < 400:
        auth.registrar_consulta(g.usuario["login"], getattr(g, "consultas", 1))
        g.cobrar_consulta = False
    return resposta


@app.context_processor
def _injeta_usuario():
    usuario = getattr(g, "usuario", None)
    endpoint = request.endpoint or ""
    # A aba em destaque segue a rotina da tela; /usuarios e a nota explicativa
    # (alcancada pela consulta de tabelas) ficam fora do mapa das rotinas.
    rotina_atual = ROTINA_DO_ENDPOINT.get(endpoint, "")
    if not rotina_atual:
        if endpoint.startswith("usuarios"):
            rotina_atual = "usuarios"
        elif endpoint == "nbs_detalhe":
            rotina_atual = "tabelas"
    return {
        "usuario": usuario,
        "consultas_restantes": auth.restante(usuario["login"]) if usuario else None,
        "pode": lambda rotina: auth.pode_acessar(usuario, rotina),
        "rotina_atual": rotina_atual,
        "ano": date.today().year,
    }


@app.route("/entrar", methods=["GET", "POST"])
def entrar():
    # Com o Supabase Auth ligado, quem entra se identifica por e-mail; sem ele,
    # pelos logins de fabrica. O rotulo do campo acompanha.
    por_email = mod_supabase_auth.configurado()
    if request.method == "GET":
        if (auth.obter(session.get("login", ""))
                and session.get("modo") == _modo_de_acesso()):
            return redirect(url_for("inicio"))
        return render_template("login.html", proxima=request.args.get("proxima", ""),
                               por_email=por_email)

    try:
        usuario = auth.autenticar(request.form.get("login", ""),
                                  request.form.get("senha", ""))
    except mod_supabase_auth.ServicoIndisponivel:
        # Nao e senha errada: dizer que e mandaria todo mundo trocar a senha a
        # toa quando o problema e a plataforma ou a configuracao.
        return render_template(
            "login.html",
            erro="A plataforma não respondeu agora. Tente de novo em instantes; "
                 "se persistir, avise o administrador.",
            login=request.form.get("login", ""),
            proxima=request.form.get("proxima", ""),
            por_email=por_email,
        ), 503
    if not usuario:
        return render_template(
            "login.html",
            erro="E-mail ou senha inválidos." if por_email
                 else "Usuário ou senha inválidos.",
            login=request.form.get("login", ""),
            proxima=request.form.get("proxima", ""),
            por_email=por_email,
        ), 401

    session.clear()
    session["login"] = usuario["login"]
    session["modo"] = _modo_de_acesso()
    session.permanent = False

    destino = request.form.get("proxima", "")
    if destino.startswith("/") and not destino.startswith("//"):
        return redirect(destino)
    return redirect(primeira_tela(usuario))


@app.get("/sair")
def sair():
    session.clear()
    return redirect(url_for("entrar"))


@app.route("/senha/recuperar", methods=["GET", "POST"])
def senha_recuperar():
    """Pede ao Supabase o e-mail de recuperacao. So existe no modo Supabase."""
    if not mod_supabase_auth.configurado():
        # No modo local quem troca senha e o administrador; nao ha o que pedir.
        abort(404)
    if request.method == "GET":
        return render_template("senha_recuperar.html")

    email = request.form.get("email", "")
    try:
        mod_supabase_auth.recuperar(
            email, destino=url_for("senha_nova", _external=True))
    except mod_supabase_auth.LimiteExcedido:
        return render_template(
            "senha_recuperar.html", email=email,
            erro="Já houve um pedido há pouco. Espere um minuto e tente de novo."
        ), 429
    except mod_supabase_auth.ServicoIndisponivel:
        return render_template(
            "senha_recuperar.html", email=email,
            erro="A plataforma não respondeu agora. Tente de novo em instantes."
        ), 503

    # A mesma resposta exista ou nao a conta: dizer que nao existe entregaria a
    # lista de quem tem conta na plataforma.
    return render_template("senha_recuperar.html", enviado=True)


@app.get("/senha/nova")
def senha_nova():
    """Onde o link do e-mail cai, para gravar a senha nova.

    O token vem no fragmento da URL (#access_token=...), que o navegador nao
    manda ao servidor - por isso esta tela grava a senha pelo navegador, falando
    direto com o Supabase. Sem JavaScript ela explica e manda trocar no painel
    da plataforma.
    """
    if not mod_supabase_auth.configurado():
        abort(404)
    return render_template(
        "senha_nova.html",
        supabase_url=mod_supabase_auth.endereco(),
        supabase_chave=mod_supabase_auth.chave_publica(),
    )


def _so_administrador():
    if g.usuario["papel"] != "administrador":
        abort(403)


def _tela_usuarios(erro: str = "", criado: str = "", formulario: dict | None = None,
                   status: int = 200, alterado: str = ""):
    return render_template(
        "usuarios.html",
        linhas=auth.painel(),
        opcoes=auth.opcoes_de_limite(),
        rotinas=auth.ROTINAS,
        armazenamento=armazenamento.situacao(),
        # O painel muda de conversa conforme a autoridade: no modo Supabase nao
        # ha usuario para criar nem senha para definir aqui.
        por_email=mod_supabase_auth.configurado(),
        emergencia=auth.emergencia_armada(),
        erro=erro,
        criado=criado,
        alterado=alterado,
        formulario=formulario or {},
    ), status


@app.get("/usuarios")
def usuarios():
    """Painel de usuarios e uso - restrito ao administrador."""
    _so_administrador()
    return _tela_usuarios(criado=request.args.get("criado", ""),
                          alterado=request.args.get("alterado", ""))


@app.post("/usuarios/criar")
def usuarios_criar():
    _so_administrador()
    login = request.form.get("login", "")
    limite = request.form.get("limite", "")
    try:
        novo = auth.criar_usuario(
            login=login,
            senha=request.form.get("senha", ""),
            limite=None if limite == "ilimitado" else limite,
            nome=request.form.get("nome", ""),
            rotinas=request.form.getlist("rotinas"),
            supabase_user_id=request.form.get("supabase_user_id", ""),
        )
    except ValueError as exc:
        return _tela_usuarios(
            erro=str(exc),
            formulario={"login": login, "nome": request.form.get("nome", ""),
                        "limite": limite,
                        "rotinas": request.form.getlist("rotinas"),
                        "supabase_user_id": request.form.get("supabase_user_id", "")},
            status=400,
        )
    return redirect(url_for("usuarios", criado=novo["login"]))


@app.get("/usuarios/editar/<login>")
def usuarios_editar(login: str):
    _so_administrador()
    usuario = auth.obter(login)
    if not usuario:
        abort(404)
    return render_template(
        "usuario_editar.html",
        alvo=usuario,
        rotinas=auth.ROTINAS,
        opcoes=auth.opcoes_de_limite(),
        embutido=usuario["login"] in auth.EMBUTIDOS,
        consumo=auth.consumo(usuario["login"]),
    )


@app.post("/usuarios/editar/<login>")
def usuarios_salvar(login: str):
    _so_administrador()
    usuario = auth.obter(login)
    if not usuario:
        abort(404)
    limite = request.form.get("limite", "")
    try:
        auth.editar_usuario(
            login,
            nome=request.form.get("nome", ""),
            senha=request.form.get("senha", ""),
            limite=None if limite == "ilimitado" else limite,
            rotinas=request.form.getlist("rotinas"),
            supabase_user_id=request.form.get("supabase_user_id", ""),
        )
    except ValueError as exc:
        return render_template(
            "usuario_editar.html",
            alvo={**usuario, "nome": request.form.get("nome", usuario["nome"]),
                  "limite": limite, "rotinas": request.form.getlist("rotinas"),
                  "supabase_user_id": request.form.get("supabase_user_id", "")},
            rotinas=auth.ROTINAS,
            opcoes=auth.opcoes_de_limite(),
            embutido=usuario["login"] in auth.EMBUTIDOS,
            consumo=auth.consumo(usuario["login"]),
            erro=str(exc),
        ), 400
    return redirect(url_for("usuarios", alterado=usuario["login"]))


@app.post("/usuarios/remover/<login>")
def usuarios_remover(login: str):
    _so_administrador()
    try:
        auth.remover_usuario(login)
    except ValueError as exc:
        return _tela_usuarios(erro=str(exc), status=400)
    return redirect(url_for("usuarios"))


@app.post("/usuarios/zerar/<login>")
def usuarios_zerar(login: str):
    _so_administrador()
    auth.zerar(login)
    return redirect(url_for("usuarios"))

# O resultado de cada consulta fica guardado sob um token para que o botao de
# download, na requisicao seguinte, encontre o que ja foi calculado. Onde ele
# fica - memoria ou banco - quem decide e o armazenamento: sem servidor, a
# requisicao do download pode cair em outra instancia (ver armazenamento.trabalho).


def _guardar(colecao: str, dados: dict) -> str:
    """Guarda e devolve o token. Vazio quando a gravacao foi recusada.

    `gravar_trabalho` devolve False em vez de levantar: sem conferir, o token
    voltaria apontando para o nada e a tela seguinte diria que o trabalho
    expirou - quando na verdade ele nunca chegou a ser gravado.
    """
    token = secrets.token_urlsafe(9)
    if not armazenamento.trabalho().gravar_trabalho(colecao, token, dados):
        return ""
    return token


def _lote_sumiu(mensagem: str = "Lote expirado. Envie a planilha de novo."):
    """Resposta para token que nao esta mais la.

    Com o estado degradado a causa nao e expiracao nenhuma, e dizer que
    expirou manda a pessoa repetir um envio que vai falhar igual. E uma tela do
    sistema, nao o 404 cru do Flask, porque quem chega aqui chega de dentro da
    ferramenta.
    """
    degradado = _estado_degradado()
    recado = degradado or mensagem
    codigo = 503 if degradado else 404
    if request.headers.get("X-Requested-With") == "fetch":
        # O laco da barra pergunta em JSON; devolver HTML aqui cairia no catch
        # generico e a pessoa leria "a conferência parou" em vez do motivo.
        return jsonify({"feitos": 0, "total": 0, "pronto": False,
                        "destino": "", "erro": recado}), codigo
    return render_template(
        "ncm_lote.html", limite=mod_lote.LIMITE_ITENS, erro=recado,
    ), codigo


def _estado_degradado() -> str:
    """Por que o que for guardado agora pode nao estar la na proxima tela.

    Vazio quando esta tudo certo. `persistente` falso sozinho nao acusa nada:
    num processo so a memoria atende as requisicoes seguintes sem problema. O
    que denuncia a degradacao e a DATABASE_URL estar definida e o banco nao
    responder - alguem configurou um lugar compartilhado que nao esta
    funcionando, e em hospedagem sem servidor a requisicao seguinte cai em
    outra instancia, que nao viu nada do que a anterior guardou.
    """
    emprego = armazenamento.trabalho()
    if emprego.persistente:
        return ""
    erro = armazenamento.armazem().erro
    if not erro:
        return ""
    return (
        "O banco de dados da ferramenta não está respondendo, então o que é "
        f"guardado agora não chega à tela seguinte. ({erro}) "
        "Quem administra o sistema vê o diagnóstico na tela de Usuários."
    )


def _recuperar(colecao: str, token: str) -> dict | None:
    return armazenamento.trabalho().ler_trabalho(colecao, token)


def _descartar(colecao: str, token: str) -> None:
    armazenamento.trabalho().remover_trabalho(colecao, token)


def guardar(cartao: dict, resultados: list[dict]) -> str:
    return _guardar("analise", {"cartao": cartao, "resultados": resultados})


# --------------------------------------------------------------------- cesta


def cesta_do_visitante(criar: bool = False) -> dict | None:
    """Cesta ligada ao cookie do navegador; criada sob demanda.

    Uma leitura por requisicao: o menu pede a contagem em toda tela e a rota
    pede a cesta de novo. Com a cesta no banco, cada chamada seria uma ida a
    mais - por isso o resultado fica em `g` ate o fim da requisicao.
    """
    if "cesta_atual" not in g:
        ident = getattr(g, "cesta_id", None) or request.cookies.get(COOKIE_CESTA)
        g.cesta_atual = mod_cesta.obter(ident)
    if g.cesta_atual is None and criar:
        ident, g.cesta_atual = mod_cesta.nova_cesta()
        g.cesta_id = ident
        g.cesta_nova = True
    return g.cesta_atual


@app.after_request
def _grava_cookie_da_cesta(resposta):
    if getattr(g, "cesta_nova", False):
        resposta.set_cookie(
            COOKIE_CESTA, g.cesta_id, max_age=60 * 60 * 24 * DIAS_CESTA,
            httponly=True, samesite="Lax",
        )
    return resposta


@app.context_processor
def _injeta_cesta():
    cesta = cesta_do_visitante()
    return {"cesta_qtd": len(cesta["itens"]) if cesta else 0}


@app.context_processor
def _injeta_municipio():
    """O municipio da tabela de servico, em toda tela.

    Aliquota de ISS sem o municipio ao lado engana, entao nenhuma tela mostra
    uma sem poder dizer de quem e.
    """
    return {"municipio": municipio_ativo()}


@app.route("/")
def inicio():
    return render_template("index.html", manifesto=base().manifesto)


@app.post("/analisar")
def analisar():
    arquivo = request.files.get("cartao")
    manual = request.form.get("cnaes", "").strip()

    cartao = CartaoCNPJ()
    if arquivo and arquivo.filename:
        if not arquivo.filename.lower().endswith(".pdf"):
            return render_template(
                "index.html", erro="Envie o cartao CNPJ em PDF.", manifesto=base().manifesto
            ), 400
        try:
            cartao = ler_cartao(texto_do_pdf(arquivo.read()))
        except Exception as exc:  # pdf corrompido, protegido etc.
            return render_template(
                "index.html",
                erro=f"Nao foi possivel ler o PDF: {exc}",
                manifesto=base().manifesto,
            ), 400

    if manual:
        extras = cnaes_de_texto_livre(manual)
        existentes = {a.cnae for a in cartao.atividades}
        for atividade in extras:
            if atividade.cnae not in existentes:
                atividade.principal = atividade.principal and not cartao.atividades
                cartao.atividades.append(atividade)

    if not cartao.atividades:
        return render_template(
            "index.html",
            erro="Nenhum CNAE identificado. Envie o cartao CNPJ em PDF (com texto "
                 "selecionavel) ou digite os CNAEs no campo manual.",
            manifesto=base().manifesto,
        ), 400

    resultados = correlacionar(cartao.atividades)
    dados_cartao = cartao.como_dict()
    token = guardar(dados_cartao, resultados)

    return render_template(
        "resultado.html",
        cartao=dados_cartao,
        resultados=resultados,
        resumo=resumo(resultados),
        total_linhas=len(linhas_detalhe(resultados)),
        token=token,
    )


@app.get("/ncm")
def ncm_busca():
    termo = request.args.get("q", "").strip()
    if not termo:
        return render_template("ncm_busca.html", termo="", achados=[], total=0)

    digitos = re.sub(r"\D", "", termo)
    if len(digitos) >= 8 or (digitos and base().por_ncm.get(digitos)):
        return ncm_detalhe(digitos)

    achados = base().buscar_ncm(termo)
    return render_template("ncm_busca.html", termo=termo, achados=achados,
                           total=len(achados))


@app.get("/ncm/<codigo>")
def ncm_detalhe(codigo: str):
    consulta = consultar_ncm(codigo)
    if not consulta:
        return render_template(
            "ncm_busca.html", termo=codigo, achados=[], total=0,
            erro=f"NCM {codigo} não localizado na tabela vigente.",
        ), 404
    token = _guardar("ncm", consulta)
    return render_template("ncm.html", c=consulta, token=token)


@app.route("/ncm/lote", methods=["GET", "POST"])
def ncm_lote():
    """Consulta em lote: lista digitada ou planilha (.xlsx/.csv) com os NCM."""
    if request.method == "GET":
        return render_template("ncm_lote.html", limite=mod_lote.LIMITE_ITENS)

    itens: list[dict] = []
    avisos: list[str] = []
    arquivo = request.files.get("planilha")
    texto = request.form.get("ncms", "").strip()
    coluna_codigo = request.form.get("coluna_codigo", "").strip()
    coluna_descricao = request.form.get("coluna_descricao", "").strip()
    leitura: dict = {}

    if arquivo and arquivo.filename:
        try:
            do_arquivo, avisos_arquivo, leitura = mod_lote.de_planilha(
                arquivo.filename, arquivo.read(), coluna_codigo, coluna_descricao
            )
        except Exception as exc:
            return render_template(
                "ncm_lote.html", limite=mod_lote.LIMITE_ITENS, erro=str(exc),
                coluna_codigo=coluna_codigo, coluna_descricao=coluna_descricao
            ), 400
        itens += do_arquivo
        avisos += avisos_arquivo
    if texto:
        itens += mod_lote.de_texto(texto)

    if not itens:
        return render_template(
            "ncm_lote.html",
            limite=mod_lote.LIMITE_ITENS,
            erro="Nenhum NCM foi identificado. Cole os códigos no campo ou envie uma "
                 "planilha com uma coluna de NCM.",
            coluna_codigo=coluna_codigo, coluna_descricao=coluna_descricao,
        ), 400

    # Monta a fila sem consultar nada: ate aqui nenhuma cota foi gasta, e e
    # isso que permite mostrar o numero antes de cobrar.
    fila = mod_lote.preparar(itens, cota=auth.restante(g.usuario["login"]))
    fila["avisos"] = avisos + fila["avisos"]
    fila["leitura"] = leitura
    fila["coluna_codigo"] = coluna_codigo
    fila["coluna_descricao"] = coluna_descricao
    fila["feitos"] = 0

    if fila["total"] <= mod_lote.LIMITE_DIRETO:
        lote = mod_lote.montar(fila, mod_lote.consultar_fila(fila["fila"]))
        # debita aqui (e nao no after_request) para que a tela ja mostre o saldo novo
        auth.registrar_consulta(g.usuario["login"], lote["consultas"])
        g.cobrar_consulta = False
        return _tela_lote(lote, _guardar("lote", lote), leitura=leitura,
                          coluna_codigo=coluna_codigo,
                          coluna_descricao=coluna_descricao)

    # Lote grande: a cota em jogo deixa de ser pequena, entao a pessoa ve o
    # numero e decide. Nada foi consultado ainda - e nada pode ser debitado
    # aqui, nem a consulta avulsa que o after_request cobraria por padrao.
    g.cobrar_consulta = False

    # A conferencia em partes atravessa varias requisicoes. Com o estado
    # degradado ela nao tem como funcionar, e levar a pessoa ate a tela de
    # confirmacao para morrer no clique seguinte e pior do que dizer agora.
    degradado = _estado_degradado()
    token = "" if degradado else _guardar("lote_fila", fila)
    if not token:
        # Ou o estado esta degradado, ou a gravacao foi recusada agora. Nos dois
        # casos a fila nao chega a tela seguinte, e levar a pessoa ate a
        # confirmacao para morrer no clique seguinte e pior do que dizer aqui.
        motivo = degradado or (
            "A fila deste lote não pôde ser guardada. "
            f"({armazenamento.trabalho().erro or 'o banco recusou a gravação'})")
        return render_template(
            "ncm_lote.html",
            limite=mod_lote.LIMITE_ITENS,
            erro=(f"{motivo} Por isso a conferência em partes, que este lote "
                  f"de {fila['total']} códigos exige, não funcionaria agora. "
                  f"Até {mod_lote.LIMITE_DIRETO} códigos por vez a conferência "
                  "acontece de uma vez só e continua funcionando."),
            coluna_codigo=coluna_codigo, coluna_descricao=coluna_descricao,
        ), 503
    return render_template(
        "ncm_lote.html",
        limite=mod_lote.LIMITE_ITENS,
        confirmar=fila,
        token=token,
        restante=auth.restante(g.usuario["login"]),
        leitura=leitura,
        coluna_codigo=coluna_codigo,
        coluna_descricao=coluna_descricao,
    )


PAGINA_LOTE = 500


def _para_imprimir() -> bool:
    """A tela foi aberta pelo botao de PDF, e deve trazer tudo."""
    return request.args.get("imprimir") == "1"


def _tela_lote(lote: dict, token: str, pagina: int = 1, **extra):
    """O resultado do lote, uma pagina de cada vez.

    Ate 5000 NCM a tabela inteira numa pagina so deixaria o navegador lento
    para rolar e filtrar. A paginacao e so da tela: a exportacao e o envio ao
    catalogo continuam levando o lote inteiro.
    """
    total = len(lote["resultados"])
    paginas = max(1, -(-total // PAGINA_LOTE))
    pagina = min(max(1, pagina), paginas)
    inicio = (pagina - 1) * PAGINA_LOTE
    da_pagina = lote["resultados"][inicio:inicio + PAGINA_LOTE]

    # Para imprimir, a tabela inteira. A paginacao existe para a tela nao ficar
    # lenta, mas um PDF com os totais do lote todo e so a pagina 1 seria pior
    # que nenhum: parece completo e nao e.
    imprimir = _para_imprimir()
    if imprimir:
        da_pagina = lote["resultados"]
        inicio = 0

    # a lista de clientes so e buscada quando ha produto para salvar: sem
    # codigo na planilha, o botao do catalogo nem aparece e a ida ao banco da
    # plataforma seria desperdicio em toda consulta em lote
    clientes = []
    erro_catalogo = ""
    para_catalogo = mod_lote.produtos_com_codigo(lote)
    if para_catalogo and auth.pode_acessar(g.usuario, "catalogo") \
            and mod_catalogo.disponivel() and _identidade():
        try:
            clientes = mod_catalogo.clientes(_identidade())
        except mod_catalogo.ErroCatalogo as exc:
            erro_catalogo = str(exc)

    return render_template(
        "ncm_lote.html",
        limite=mod_lote.LIMITE_ITENS,
        lote=lote,
        para_catalogo=len(para_catalogo),
        itens_pagina=da_pagina,
        imprimir=imprimir,
        pagina=pagina,
        paginas=paginas,
        inicio=inicio,
        total_itens=total,
        token=token,
        clientes=clientes,
        erro_catalogo=erro_catalogo,
        **extra,
    )


@app.post("/ncm/lote/confirmar")
def ncm_lote_confirmar():
    """Abre a tela de progresso. Ainda nao consulta nada."""
    token = request.form.get("token", "")
    fila = _recuperar("lote_fila", token)
    if not fila:
        return _lote_sumiu()
    return render_template("ncm_lote.html", limite=mod_lote.LIMITE_ITENS,
                           progresso=fila, token=token)


@app.post("/ncm/lote/parte/<token>")
def ncm_lote_parte(token: str):
    """Consulta a proxima fatia da fila e devolve o andamento.

    Cada parte e gravada na sua propria chave: juntar tudo numa so reescreveria
    uma linha cada vez maior a cada chamada. A cota e debitada por parte, e nao
    no fim, porque as consultas ja aconteceram - lote abandonado no meio nao
    sai de graca.
    """
    fila = _recuperar("lote_fila", token)
    if not fila:
        if _recuperar("lote", token):   # ja terminou, provavelmente outra aba
            return _responde_parte(token, fila=None, pronto=True)
        return _lote_sumiu()

    trabalho = armazenamento.trabalho()
    feitos = fila["feitos"]

    # A fila ainda esta aqui com tudo conferido: a montagem anterior falhou.
    # Tentar de novo e melhor que consultar uma fatia vazia.
    if feitos >= fila["total"]:
        return _fecha_lote(token, fila)

    restante = auth.restante(g.usuario["login"])
    quantos = mod_lote.TAMANHO_PARTE
    if restante is not None:
        quantos = min(quantos, restante)
    if quantos <= 0:
        return _fecha_lote(token, fila)   # cota esgotada: fecha com o que deu

    pedaco = fila["fila"][feitos:feitos + quantos]

    # Reservar ANTES de consultar. Duas abas no mesmo lote leriam o mesmo
    # `feitos`, consultariam a mesma fatia e debitariam a cota duas vezes pela
    # mesma coisa. Quem perde a corrida devolve o andamento e nao consulta.
    # A chave da parte entra na fila aqui, e nao e recalculada na montagem:
    # quando a cota encurta uma fatia, o deslocamento deixa de ser multiplo do
    # tamanho da parte, e recalcular perderia essa parte em silencio.
    chave = f"{token}:{feitos:06d}"
    if not trabalho.reservar_fatia("lote_fila", token, feitos,
                                   feitos + len(pedaco), chave):
        return _responde_parte(token, _recuperar("lote_fila", token) or fila)

    resultados = mod_lote.consultar_fila(pedaco)
    trabalho.gravar_trabalho("lote_parte", chave, {"resultados": resultados})
    auth.registrar_consulta(g.usuario["login"], len(resultados))

    fila = _recuperar("lote_fila", token) or fila
    if fila["feitos"] >= fila["total"]:
        return _fecha_lote(token, fila)
    return _responde_parte(token, fila)


def _fecha_lote(token: str, fila: dict):
    """Monta o lote e responde. Montagem recusada nao vira lote pronto."""
    if _montar_lote(token, fila):
        return _responde_parte(token, fila, pronto=True)
    # O banco recusou a gravacao: nada foi apagado, entao a proxima chamada
    # remonta a partir das mesmas partes. Dizer "pronto" aqui mandaria a pessoa
    # para um 404.
    return _responde_parte(token, fila, erro=(
        "A conferência terminou, mas o resultado não pôde ser gravado. "
        "Use Continuar para tentar de novo."))


def _montar_lote(token: str, fila: dict) -> bool:
    """Junta as partes no lote final, sob o mesmo token, e recolhe o andaime.

    Devolve False quando o banco recusou a gravacao: nesse caso nada e apagado,
    e a proxima tentativa remonta a partir das mesmas partes.
    """
    trabalho = armazenamento.trabalho()
    chaves = fila.get("partes", [])
    resultados: list[dict] = []
    faltando = 0
    for chave in chaves:
        parte = trabalho.ler_trabalho("lote_parte", chave)
        if parte:
            resultados += parte["resultados"]
        else:
            faltando += 1

    lote = mod_lote.montar(fila, resultados)
    if faltando:
        # Parte que o armazenamento ja descartou: dizer o que falta e melhor do
        # que entregar um lote mais curto como se estivesse inteiro.
        lote["avisos"].append(
            f"{faltando} parte(s) do lote expiraram antes da montagem: o resultado "
            f"traz {len(resultados)} dos {fila['total']} códigos. Envie de novo "
            f"para conferir o restante."
        )
    # So recolher o andaime depois que o lote estiver gravado. `gravar_trabalho`
    # devolve False em vez de levantar: apagar as partes sem conferir destruiria
    # um lote ja cobrado, e o redirecionamento cairia num 404.
    if not trabalho.gravar_trabalho("lote", token, lote):
        return False
    for chave in chaves:
        trabalho.remover_trabalho("lote_parte", chave)
    trabalho.remover_trabalho("lote_fila", token)
    return True


def _responde_parte(token, fila, pronto=False, erro=""):
    """JSON para o laco da barra; a propria tela para quem esta sem script."""
    feitos = fila["feitos"] if fila else 0
    total = fila["total"] if fila else feitos
    destino = url_for("ncm_lote_resultado", token=token)
    if request.headers.get("X-Requested-With") == "fetch":
        return jsonify({"feitos": feitos, "total": total, "pronto": pronto,
                        "destino": destino, "erro": erro})
    if pronto:
        return redirect(destino)
    return render_template("ncm_lote.html", limite=mod_lote.LIMITE_ITENS,
                           progresso=fila, token=token, erro=erro)


@app.get("/ncm/lote/<token>")
def ncm_lote_resultado(token: str):
    """O lote montado, paginado."""
    lote = _recuperar("lote", token)
    if not lote:
        return _lote_sumiu()
    try:
        pagina = int(request.args.get("pagina", 1))
    except ValueError:
        pagina = 1
    return _tela_lote(lote, token, pagina=pagina)



# --------------------------------------------------- catalogo de produtos


def _identidade():
    """Uuid da conta na plataforma que o usuario desta requisicao representa."""
    return auth.identidade(g.usuario["login"])


def _tela_catalogo(**extra):
    """Monta a tela do catalogo, degradando quando falta configuracao.

    Tres estados fora do normal, todos com explicacao na tela em vez de erro:
    catalogo nao configurado, usuario sem identidade na plataforma, e banco
    recusando a conversa.
    """
    identidade = _identidade()
    contexto = {
        "situacao": mod_catalogo.situacao(),
        "tem_identidade": bool(identidade),
        "clientes": [],
        "cliente": None,
        "produtos": [],
        "contagem": {},
        "desatualizados": 0,
        "versao": mod_catalogo.versao_das_tabelas(),
        "status": request.args.get("status", ""),
        "busca": request.args.get("busca", "").strip(),
        "situacoes": mod_catalogo.SITUACAO,
        "imprimir": _para_imprimir(),
        **extra,
    }
    if not contexto["situacao"]["ligado"] or not identidade:
        return render_template("catalogo.html", **contexto), 200

    cliente_id = extra.get("cliente_id") or request.args.get("cliente", "")
    try:
        contexto["clientes"] = mod_catalogo.clientes(identidade)
        escolhido = next((c for c in contexto["clientes"]
                          if str(c["id"]) == cliente_id), None)
        contexto["cliente"] = escolhido
        if escolhido:
            # o PDF leva o catalogo inteiro; a tela segue no limite de 500
            contexto["produtos"] = (
                mod_catalogo.listar_tudo(identidade, cliente_id)
                if _para_imprimir() and not (contexto["status"] or contexto["busca"])
                else mod_catalogo.listar(
                    identidade, cliente_id, contexto["status"], contexto["busca"]
                )
            )
            contexto["contagem"] = mod_catalogo.contar_por_status(identidade, cliente_id)
            contexto["desatualizados"] = mod_catalogo.desatualizados(
                identidade, cliente_id, contexto["versao"]
            )
    except mod_catalogo.ErroCatalogo as exc:
        contexto["erro"] = contexto.get("erro") or str(exc)
    return render_template("catalogo.html", **contexto), 200


@app.get("/catalogo")
def catalogo():
    """De-para de produtos do cliente, guardado na plataforma do escritorio."""
    return _tela_catalogo()


@app.post("/catalogo/salvar")
def catalogo_salvar():
    """Salva no catalogo o resultado de uma consulta em lote."""
    token = request.form.get("token", "")
    cliente_id = request.form.get("cliente", "").strip()
    lote = _recuperar("lote", token)
    if not lote:
        abort(404, "Lote expirado. Refaça a consulta.")
    if not cliente_id:
        return _tela_catalogo(erro="Escolha o cliente antes de salvar o lote.")

    itens = mod_lote.itens_para_catalogo(lote)
    if not itens:
        return _tela_catalogo(
            cliente_id=cliente_id,
            erro="Este lote não tem código de produto: ele serve como consulta, "
                 "mas não pode virar catálogo. Reenvie a planilha indicando a "
                 "coluna do código.",
        )
    try:
        resultado = mod_catalogo.gravar_lote(_identidade(), cliente_id, itens)
    except mod_catalogo.ErroCatalogo as exc:
        return _tela_catalogo(cliente_id=cliente_id, erro=str(exc))
    return _tela_catalogo(cliente_id=cliente_id, gravacao=resultado)


@app.get("/catalogo/ajustar/<cliente_id>/<path:codigo>")
def catalogo_ajustar(cliente_id: str, codigo: str):
    identidade = _identidade()
    if not identidade:
        return _tela_catalogo()
    try:
        produtos = mod_catalogo.listar(identidade, cliente_id, busca=codigo, limite=50)
        historico = mod_catalogo.revisoes(identidade, cliente_id, codigo, limite=20)
    except mod_catalogo.ErroCatalogo as exc:
        return _tela_catalogo(cliente_id=cliente_id, erro=str(exc))
    alvo = next((p for p in produtos if p["codigo"] == codigo), None)
    if not alvo:
        abort(404, "Produto não encontrado no catálogo deste cliente.")
    return render_template("catalogo_ajustar.html", produto=alvo,
                           cliente_id=cliente_id, revisoes=historico,
                           situacoes=mod_catalogo.SITUACAO)


@app.post("/catalogo/ajustar/<cliente_id>/<path:codigo>")
def catalogo_ajustar_salvar(cliente_id: str, codigo: str):
    mudancas = {campo: request.form.get(campo, "").strip()
                for campo in mod_catalogo.AJUSTAVEIS
                if request.form.get(campo) is not None}
    try:
        mod_catalogo.ajustar(_identidade(), cliente_id, codigo, mudancas,
                             request.form.get("motivo", ""))
    except mod_catalogo.ErroCatalogo as exc:
        identidade = _identidade()
        produtos = (mod_catalogo.listar(identidade, cliente_id, busca=codigo, limite=50)
                    if identidade else [])
        alvo = next((p for p in produtos if p["codigo"] == codigo), None)
        if not alvo:
            abort(404)
        return render_template("catalogo_ajustar.html", produto={**alvo, **mudancas},
                               cliente_id=cliente_id, erro=str(exc),
                               revisoes=[], situacoes=mod_catalogo.SITUACAO), 400
    return redirect(url_for("catalogo", cliente=cliente_id, ajustado=codigo))


@app.post("/catalogo/validar")
def catalogo_validar():
    """Marca como conferidos os produtos marcados na lista."""
    cliente_id = request.form.get("cliente", "").strip()
    codigos = [c for c in request.form.getlist("codigos") if c]
    if not codigos:
        return _tela_catalogo(cliente_id=cliente_id,
                              erro="Marque ao menos um produto para validar.")
    try:
        quantos = mod_catalogo.validar(_identidade(), cliente_id, codigos)
    except mod_catalogo.ErroCatalogo as exc:
        return _tela_catalogo(cliente_id=cliente_id, erro=str(exc))
    return _tela_catalogo(cliente_id=cliente_id, validados=quantos)


@app.route("/clientes/novo", methods=["GET", "POST"])
def clientes_novo():
    """Cadastra um cliente na plataforma do escritorio."""
    identidade = _identidade()
    contexto = {
        "situacao": mod_catalogo.situacao(),
        "tem_identidade": bool(identidade),
        "escritorios": [],
        "regimes": mod_catalogo.REGIMES,
        "form": {"cnpj": "", "razao_social": "", "regime": "", "escritorio": ""},
    }
    if not contexto["situacao"]["ligado"] or not identidade:
        return render_template("cliente_novo.html", **contexto), 200

    try:
        contexto["escritorios"] = mod_catalogo.escritorios(identidade)
    except mod_catalogo.ErroCatalogo as exc:
        contexto["erro"] = str(exc)
        return render_template("cliente_novo.html", **contexto), 200

    if request.method == "GET":
        return render_template("cliente_novo.html", **contexto), 200

    # Com um escritorio so, nao ha o que perguntar: ele ja vem escolhido.
    unico = (contexto["escritorios"][0]["id"]
             if len(contexto["escritorios"]) == 1 else "")
    contexto["form"] = {
        "cnpj": request.form.get("cnpj", "").strip(),
        "razao_social": request.form.get("razao_social", "").strip(),
        "regime": request.form.get("regime", "").strip(),
        "escritorio": request.form.get("escritorio", "").strip() or str(unico),
    }
    try:
        criado = mod_catalogo.criar_cliente(
            identidade, contexto["form"]["escritorio"], contexto["form"]["cnpj"],
            contexto["form"]["razao_social"], contexto["form"]["regime"],
        )
    except mod_catalogo.ErroCatalogo as exc:
        contexto["erro"] = str(exc)
        return render_template("cliente_novo.html", **contexto), 400

    # Cadastrar e ver o catalogo sao rotinas separadas de proposito. Mandar
    # para o catalogo quem nao tem essa rotina trocaria a confirmacao por um
    # 403, como se o cadastro tivesse falhado.
    if auth.pode_acessar(g.usuario, "catalogo"):
        return redirect(url_for("catalogo", cliente=criado["id"],
                                criado=criado["razao_social"]))
    contexto["form"] = {"cnpj": "", "razao_social": "", "regime": "",
                        "escritorio": contexto["form"]["escritorio"]}
    contexto["criado"] = criado
    return render_template("cliente_novo.html", **contexto), 200


def _mesma_razao(digitada: str, cadastrada: str) -> bool:
    """Compara razao social ignorando caixa e espaco repetido, nada mais.

    Acento e pontuacao contam: a ideia e fazer a pessoa ler o nome do cliente,
    e aceitar qualquer aproximacao esvaziaria a trava.
    """
    def limpa(texto: str) -> str:
        return " ".join((texto or "").split()).casefold()
    return bool(limpa(digitada)) and limpa(digitada) == limpa(cadastrada)


@app.post("/catalogo/apagar")
def catalogo_apagar():
    """Apaga o catalogo inteiro de um cliente, mediante razao social digitada."""
    cliente_id = request.form.get("cliente", "").strip()
    identidade = _identidade()
    if not cliente_id or not identidade:
        return _tela_catalogo(erro="Escolha o cliente antes de apagar o catálogo.")

    try:
        alvo = next((c for c in mod_catalogo.clientes(identidade)
                     if str(c["id"]) == cliente_id), None)
    except mod_catalogo.ErroCatalogo as exc:
        return _tela_catalogo(cliente_id=cliente_id, erro=str(exc))
    if not alvo:
        abort(404, "Cliente não encontrado para esta conta.")

    # A razao social digitada e a trava. Apagar catalogo inteiro nao pode sair
    # de um clique errado, e ter de escrever o nome obriga a olhar em qual
    # cliente se esta mexendo.
    if not _mesma_razao(request.form.get("razao_social", ""), alvo["razao_social"]):
        return _tela_catalogo(
            cliente_id=cliente_id,
            erro="Para apagar, escreva a razão social exatamente como está no "
                 f"cadastro: “{alvo['razao_social']}”. Nada foi apagado.",
        )

    try:
        resultado = mod_catalogo.apagar_catalogo(identidade, cliente_id)
    except mod_catalogo.ErroCatalogo as exc:
        return _tela_catalogo(cliente_id=cliente_id, erro=str(exc))
    return _tela_catalogo(cliente_id=cliente_id, apagado=resultado)


# ------------------------------------------------- conciliacao do catalogo


def _tela_conciliacao(**extra):
    """Monta a tela do conciliador, degradando igual a do catalogo."""
    identidade = _identidade()
    contexto = {
        "situacao": mod_catalogo.situacao(),
        "tem_identidade": bool(identidade),
        "clientes": [],
        "cliente": None,
        "resultado": None,
        "token": "",
        "leitura": {},
        "coluna_codigo": "",
        "coluna_descricao": "",
        **extra,
    }
    codigo_http = contexto.pop("codigo_http", 200)
    if not contexto["situacao"]["ligado"] or not identidade:
        return render_template("catalogo_conciliar.html", **contexto), codigo_http

    cliente_id = extra.get("cliente_id") or request.values.get("cliente", "")
    try:
        contexto["clientes"] = mod_catalogo.clientes(identidade)
    except mod_catalogo.ErroCatalogo as exc:
        contexto["erro"] = contexto.get("erro") or str(exc)
        return render_template("catalogo_conciliar.html", **contexto), codigo_http
    contexto["cliente"] = next((c for c in contexto["clientes"]
                                if str(c["id"]) == str(cliente_id)), None)
    return render_template("catalogo_conciliar.html", **contexto), codigo_http


@app.get("/catalogo/conciliar")
def catalogo_conciliar():
    """Confere o catalogo guardado contra a planilha nova do cliente."""
    return _tela_conciliacao()


@app.post("/catalogo/conciliar")
def catalogo_conciliar_comparar():
    """Le a planilha, compara com o catalogo e guarda o diagnostico."""
    cliente_id = request.form.get("cliente", "").strip()
    coluna_codigo = request.form.get("coluna_codigo", "").strip()
    coluna_descricao = request.form.get("coluna_descricao", "").strip()
    arquivo = request.files.get("planilha")
    campos = {"cliente_id": cliente_id, "coluna_codigo": coluna_codigo,
              "coluna_descricao": coluna_descricao}

    if not cliente_id:
        return _tela_conciliacao(erro="Escolha o cliente antes de comparar.", **campos)
    if not (arquivo and arquivo.filename):
        return _tela_conciliacao(erro="Envie a planilha nova do cliente.", **campos)

    try:
        itens, avisos, leitura = mod_lote.de_planilha(
            arquivo.filename, arquivo.read(), coluna_codigo, coluna_descricao,
            # Produto sem NCM legivel continua sendo produto da planilha: aqui
            # o que casa com o catalogo e o codigo, nao o NCM.
            manter_sem_ncm=True,
        )
    except Exception as exc:
        return _tela_conciliacao(erro=str(exc), codigo_http=400, **campos)

    # Sem codigo do produto nao ha como casar linha com produto: a conciliacao
    # inteira depende dessa chave, diferente da consulta em lote, que funciona
    # so com o NCM.
    if leitura.get("coluna_codigo") is None:
        return _tela_conciliacao(
            leitura=leitura, codigo_http=400,
            erro="Esta planilha não tem coluna de código de produto, e sem ela não há "
                 "como casar as linhas com o catálogo. Indique a coluna do código.",
            **campos,
        )

    try:
        # Catalogo inteiro, nao os 5000 mais recentes: produto que ficasse de
        # fora viraria "so na planilha" sem ninguem perceber.
        produtos = mod_catalogo.listar_tudo(_identidade(), cliente_id)
    except mod_catalogo.ErroCatalogo as exc:
        return _tela_conciliacao(erro=str(exc), **campos)

    resultado = mod_conciliacao.comparar(produtos, itens)
    resultado["avisos"] = avisos + resultado["avisos"]
    resultado["arquivo"] = arquivo.filename
    token = _guardar("conciliacao", {"cliente": cliente_id, "resultado": resultado})
    return _tela_conciliacao(resultado=resultado, token=token, leitura=leitura,
                             **campos)


@app.post("/catalogo/conciliar/aplicar")
def catalogo_conciliar_aplicar():
    """Grava as divergencias marcadas; cada uma vira revisao na trilha."""
    token = request.form.get("token", "")
    guardado = _recuperar("conciliacao", token)
    if not guardado:
        abort(404, "Comparação expirada. Envie a planilha de novo.")

    cliente_id = guardado["cliente"]
    resultado = guardado["resultado"]
    motivo = request.form.get("motivo", "").strip()
    escolhidos = mod_conciliacao.aplicaveis(resultado, request.form.getlist("codigos"))

    def devolve(erro):
        return _tela_conciliacao(cliente_id=cliente_id, resultado=resultado,
                                 token=token, erro=erro)

    if not escolhidos:
        return devolve("Marque ao menos uma divergência para aplicar.")
    if not motivo:
        return devolve("Explique o motivo: ele fica na trilha de revisão de cada produto.")

    aplicados: list[str] = []
    falhas: list[dict] = []
    for item in escolhidos:
        try:
            mod_catalogo.ajustar(_identidade(), cliente_id, item["codigo"],
                                 item["para"], motivo)
            aplicados.append(item["codigo"])
        except mod_catalogo.ErroCatalogo as exc:
            falhas.append({"codigo": item["codigo"], "motivo": str(exc)})

    # A comparacao guardada ficou velha depois da gravacao: some com ela para
    # ninguem aplicar duas vezes o mesmo de-para. Sem isso, reenviar o
    # formulario pelo historico regravaria valores velhos por cima de uma
    # correcao mais nova.
    # Se nada foi gravado, nada envelheceu: manter a comparacao para a pessoa
    # tentar de novo sem reenviar a planilha.
    if aplicados:
        _descartar("conciliacao", token)
    return _tela_conciliacao(cliente_id=cliente_id,
                             aplicacao={"aplicados": aplicados, "falhas": falhas})


@app.get("/catalogo/conciliar/download/<token>/<formato>")
def download_conciliacao(token: str, formato: str):
    """Leva a conciliacao ao cliente, em planilha ou CSV."""
    guardado = _recuperar("conciliacao", token)
    if not guardado:
        abort(404, "Comparação expirada. Envie a planilha de novo.")
    identidade = _identidade()
    cliente = None
    if identidade:
        cliente = next((c for c in mod_catalogo.clientes(identidade)
                        if str(c["id"]) == str(guardado["cliente"])), None)
    resultado = guardado["resultado"]

    if formato == "xlsx":
        dados = gerar_xlsx_conciliacao(resultado, cliente)
        tipo = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    elif formato == "csv":
        dados = gerar_csv_conciliacao(resultado, cliente)
        tipo = "text/csv; charset=utf-8"
    else:
        abort(404)
    return Response(
        dados,
        mimetype=tipo,
        headers={"Content-Disposition": f'attachment; filename="conciliacao.{formato}"'},
    )


@app.get("/catalogo/download/<cliente_id>/<formato>")
def download_catalogo(cliente_id: str, formato: str):
    identidade = _identidade()
    if not identidade:
        abort(403, "Usuário sem identificador na plataforma.")
    try:
        produtos = mod_catalogo.listar(identidade, cliente_id,
                                       request.args.get("status", ""),
                                       request.args.get("busca", "").strip(),
                                       limite=5000)
        cliente = next((c for c in mod_catalogo.clientes(identidade)
                        if str(c["id"]) == cliente_id), None)
    except mod_catalogo.ErroCatalogo as exc:
        abort(502, str(exc))
    if formato == "xlsx":
        conteudo = gerar_xlsx_catalogo(produtos, cliente)
        tipo = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    elif formato == "csv":
        conteudo, tipo = gerar_csv_catalogo(produtos, cliente), "text/csv; charset=utf-8"
    elif formato == "json":
        conteudo, tipo = gerar_json_catalogo(produtos, cliente), "application/json"
    else:
        abort(404)
    return Response(
        conteudo,
        mimetype=tipo,
        headers={"Content-Disposition": f'attachment; filename="catalogo.{formato}"'},
    )


# ------------------------------------------------------------------ PGDAS-D


@app.get("/pgdas")
def pgdas():
    """Tela que apresenta a ferramenta de leitura da declaracao."""
    return render_template("pgdas.html")


@app.get("/pgdas/ferramenta")
def pgdas_ferramenta():
    """A ferramenta em si, servida sem passar pelo Jinja (ver app/pgdas.py)."""
    return Response(
        mod_pgdas.pagina(url_for("pgdas_registrar")),
        mimetype="text/html",
        headers={"Content-Type": "text/html; charset=utf-8"},
    )


@app.post("/pgdas/registrar")
def pgdas_registrar():
    """Debita uma consulta por declaracao lida.

    Chamada pela ferramenta antes de abrir o PDF. Com a cota esgotada o
    before_request ja respondeu 403 e a leitura nem comeca. O debito e feito aqui
    (e nao no after_request) para que a resposta leve o saldo atualizado.
    """
    auth.registrar_consulta(g.usuario["login"], 1)
    g.cobrar_consulta = False
    return {"restante": auth.restante(g.usuario["login"])}


@app.get("/download-lote/<token>/<formato>")
def download_lote(token: str, formato: str):
    lote = _recuperar("lote", token)
    if not lote:
        abort(404, "Lote expirado. Refaça a consulta.")
    if formato == "xlsx":
        conteudo = gerar_xlsx_lote(lote)
        tipo = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    elif formato == "csv":
        conteudo, tipo = gerar_csv_lote(lote), "text/csv; charset=utf-8"
    elif formato == "json":
        conteudo, tipo = gerar_json_lote(lote), "application/json"
    else:
        abort(404)
    return Response(
        conteudo,
        mimetype=tipo,
        headers={"Content-Disposition": f'attachment; filename="lote_ncm.{formato}"'},
    )


@app.get("/download-ncm/<token>/<formato>")
def download_ncm(token: str, formato: str):
    consulta = _recuperar("ncm", token)
    if not consulta:
        abort(404, "Consulta expirada. Refaça a busca do NCM.")
    if formato == "xlsx":
        conteudo = gerar_xlsx_ncm(consulta)
        tipo = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    elif formato == "csv":
        conteudo, tipo = gerar_csv_ncm(consulta), "text/csv; charset=utf-8"
    elif formato == "json":
        conteudo, tipo = gerar_json_ncm(consulta), "application/json"
    else:
        abort(404)
    return Response(
        conteudo,
        mimetype=tipo,
        headers={
            "Content-Disposition": f'attachment; filename="ncm_{consulta["ncm"]}.{formato}"'
        },
    )


@app.get("/download/<token>/<formato>")
def download(token: str, formato: str):
    analise = _recuperar("analise", token)
    if not analise:
        abort(404, "Analise expirada. Refaca o envio do cartao CNPJ.")
    cartao, resultados = analise["cartao"], analise["resultados"]
    apelido = (cartao.get("cnpj") or "correlacao").replace("/", "-").replace(".", "")

    if formato == "xlsx":
        conteudo = gerar_xlsx(cartao, resultados)
        tipo = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    elif formato == "csv":
        conteudo, tipo = gerar_csv(resultados), "text/csv; charset=utf-8"
    elif formato == "json":
        conteudo, tipo = gerar_json(cartao, resultados), "application/json"
    else:
        abort(404)

    return Response(
        conteudo,
        mimetype=tipo,
        headers={
            "Content-Disposition": f'attachment; filename="correlacao_{apelido}.{formato}"'
        },
    )


@app.get("/consulta")
def consulta():
    b = base()
    termo = request.args.get("q", "").strip()
    alvo = request.args.get("tipo", "cnae")
    achados: list[dict] = []

    if termo:
        chave = normaliza(termo)
        if alvo == "cnae":
            for c in b.cnae:
                if chave in normaliza(c["descricao"]) or chave in c["cnae"]:
                    achados.append({"codigo": c["cnae_formatado"], "descricao": c["descricao"],
                                    "extra": f"Secao {c['secao']} - {c['secao_descricao']}",
                                    "link": url_for("detalhe_cnae", cnae=c["cnae"])})
        elif alvo == "nbs":
            for n in b.nbs:
                if chave in normaliza(n["descricao"]) or chave in n["nbs"]:
                    notas = b.notas_nbs(n["nbs"])
                    achados.append({
                        "codigo": n["nbs"],
                        "descricao": n["descricao"],
                        "extra": n["nivel"] + (" · com nota explicativa" if notas else ""),
                        "link": url_for("nbs_detalhe", codigo=n["nbs"]),
                    })
        elif alvo == "lc116":
            for i in b.lc116:
                if chave in normaliza(i["descricao"]) or chave in i["item"]:
                    achados.append({"codigo": i["item"], "descricao": i["descricao"],
                                    "extra": "", "link": ""})
        elif alvo == "cclasstrib":
            for c in b.cclasstrib:
                if chave in normaliza(c["nome"]) or chave in c["cclasstrib"] or chave in normaliza(c["descricao"]):
                    achados.append({"codigo": c["cclasstrib"], "descricao": c["nome"],
                                    "extra": f"CST {c['cst']} - {c['cst_descricao']} | {c['lc214']}",
                                    "link": ""})
        elif alvo == "ncm":
            for n in b.buscar_ncm(termo, limite=200):
                achados.append({"codigo": n["codigo"], "descricao": n["descricao"],
                                "extra": ("vigente" if n["vigente"] else "revogado")
                                + f" · nível {n['nivel']} dígitos",
                                "link": url_for("ncm_detalhe", codigo=n["ncm"])})
        elif alvo == "indop":
            for i in b.indop:
                if chave in normaliza(i["caracteristica"]) or chave in i["indop"] or chave in normaliza(i["tipo_operacao"]):
                    achados.append({"codigo": i["indop"], "descricao": f"{i['tipo_operacao']} - {i['caracteristica']}",
                                    "extra": i["local_fornecimento"], "link": ""})
        elif alvo == "ctribnac":
            # Procura pelos dois lados: o codigo nacional e o municipal levam ao
            # mesmo lugar, e quem consulta costuma ter so um dos dois na mao.
            municipio = municipio_ativo()
            ibge = municipio["ibge"] if municipio else ""
            for c in b.ctribnac:
                municipais = b.municipal_por_ctribnac.get((ibge, c["ctribnac"]), [])
                alvos = [c["ctribnac"]] + [m["codigo_municipal"] for m in municipais]
                if not (chave in normaliza(c["descricao"]) or any(chave in x for x in alvos)):
                    continue
                if municipais:
                    onde = ", ".join(
                        f"{m['codigo_municipal']} ({m['aliquota']}%)" for m in municipais
                    )
                    extra = f"{municipio['nome']}/{municipio['uf']}: {onde}"
                elif municipio:
                    extra = f"não administrado por {municipio['nome']}/{municipio['uf']}"
                else:
                    extra = "nenhuma tabela municipal carregada"
                if c["na_lc116"]:
                    extra = f"Item LC 116 {c['item']} · {extra}"
                achados.append({"codigo": c["ctribnac"], "descricao": c["descricao"],
                                "extra": extra, "link": ""})

    return render_template("consulta.html", termo=termo, tipo=alvo, achados=achados[:200],
                           total=len(achados))


@app.get("/nbs/<codigo>")
def nbs_detalhe(codigo: str):
    """Codigo NBS com as notas explicativas (NEBS) correspondentes."""
    b = base()
    registro = b.por_nbs.get(codigo)
    notas = b.notas_nbs(codigo)
    if not registro and not notas:
        abort(404, f"NBS {codigo} não localizada.")

    itens = sorted(
        {r["item"] for r in b.anexo_viii for n in r["nbs"] if n["nbs"] == codigo}
    )
    return render_template(
        "nbs.html",
        codigo=codigo,
        registro=registro,
        notas=notas,
        itens_lc116=[{"item": i, "descricao": b.por_item.get(i, {}).get("descricao", "")}
                     for i in itens],
    )


@app.get("/cnae/<cnae>")
def detalhe_cnae(cnae: str):
    from .parser_cnpj import Atividade

    registro = base().por_cnae.get(cnae)
    if not registro:
        abort(404)
    atividade = Atividade(cnae=cnae, descricao=registro["descricao"], principal=True)
    resultados = correlacionar([atividade])
    cartao = {"nome_empresarial": f"Consulta avulsa - CNAE {atividade.formatado}"}
    token = guardar(cartao, resultados)
    return render_template(
        "resultado.html", cartao=cartao, resultados=resultados,
        resumo=resumo(resultados), total_linhas=len(linhas_detalhe(resultados)), token=token,
    )


@app.get("/fontes")
def fontes():
    return render_template("fontes.html", manifesto=base().manifesto)


@app.post("/cesta/adicionar")
def cesta_adicionar():
    """Adiciona o resultado de uma consulta ja realizada a cesta do visitante."""
    tipo = request.form.get("tipo", "")
    token = request.form.get("token", "")
    cesta = cesta_do_visitante(criar=True)

    if tipo == "cnae":
        analise = _recuperar("analise", token)
        if not analise:
            abort(404, "Análise expirada. Refaça o envio do cartão CNPJ.")
        mod_cesta.adicionar_cnae(cesta, analise["cartao"], analise["resultados"])
    elif tipo == "ncm":
        consulta = _recuperar("ncm", token)
        if not consulta:
            abort(404, "Consulta expirada. Refaça a busca do NCM.")
        mod_cesta.adicionar_ncm(cesta, consulta)
    elif tipo == "lote":
        lote = _recuperar("lote", token)
        if not lote:
            abort(404, "Lote expirado. Refaça a consulta em lote.")
        mod_cesta.adicionar_lote(cesta, lote)
    else:
        abort(400)

    return redirect(url_for("cesta_ver", incluido=1))


@app.get("/cesta")
def cesta_ver():
    cesta = cesta_do_visitante()
    return render_template(
        "cesta.html",
        cesta=cesta,
        resumo=mod_cesta.resumo(cesta) if cesta else None,
        incluido=request.args.get("incluido") == "1",
        colunas=mod_cesta.COLUNAS,
        previa=(mod_cesta.linhas(cesta)[:None if _para_imprimir() else 40]
                if cesta else []),
        imprimir=_para_imprimir(),
    )


@app.post("/cesta/remover/<item_id>")
def cesta_remover(item_id: str):
    cesta = cesta_do_visitante()
    if cesta:
        mod_cesta.remover(cesta, item_id)
    return redirect(url_for("cesta_ver"))


@app.post("/cesta/limpar")
def cesta_limpar():
    cesta = cesta_do_visitante()
    if cesta:
        mod_cesta.limpar(cesta)
    return redirect(url_for("cesta_ver"))


@app.get("/cesta/download/<formato>")
def cesta_download(formato: str):
    cesta = cesta_do_visitante()
    if not cesta or not cesta["itens"]:
        abort(404, "A cesta está vazia.")
    if formato == "xlsx":
        conteudo = gerar_xlsx_cesta(cesta)
        tipo = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    elif formato == "csv":
        conteudo, tipo = gerar_csv_cesta(cesta), "text/csv; charset=utf-8"
    elif formato == "json":
        conteudo, tipo = gerar_json_cesta(cesta), "application/json"
    else:
        abort(404)
    return Response(
        conteudo,
        mimetype=tipo,
        headers={
            "Content-Disposition": f'attachment; filename="correlacao_consolidada.{formato}"'
        },
    )


@app.get("/apresentacao")
def apresentacao():
    """Relatorio de apresentacao da ferramenta (uso comercial/cliente)."""
    return render_template("apresentacao.html", est=base().estatisticas())


def main() -> None:
    """Execucao local. Em servidor use o wsgi.py (gunicorn/waitress)."""
    base()  # carrega datasets antes de subir o servidor
    app.run(
        host=os.environ.get("RTC_HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT") or 5000),
        debug=False,
    )


if __name__ == "__main__":
    main()
