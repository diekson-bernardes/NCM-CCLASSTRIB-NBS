"""Controle de acesso: usuarios, papeis e cota de consultas.

Usuarios previstos:

    admin     administrador, sem limitacao
    Cliente   uso normal, sem limitacao
    Teste     demonstracao, limitada a 10 consultas

As senhas ficam gravadas como hash (pbkdf2-sha256); o texto puro nao entra no
repositorio. Em servidor, cada senha pode ser trocada por variavel de ambiente
(RTC_SENHA_ADMIN, RTC_SENHA_TESTE, RTC_SENHA_CLIENTE) - util para publicar sem
usar as senhas de desenvolvimento.

Cada usuario pode carregar um `supabase_user_id`: o uuid da conta em
auth.users da plataforma (DataLakeNFSe) que o Classificador impersona ao gravar
no catalogo de produtos. Sem ele nao ha identidade para impersonar, e o RLS do
Supabase nao devolve nem aceita nada. Nos usuarios de fabrica o uuid vem de
variavel de ambiente (RTC_SUPABASE_UID_ADMIN, _CLIENTE, _TESTE); nos criados no
painel, do proprio cadastro. Com o Supabase Auth ligado
(RTC_SUPABASE_URL + RTC_SUPABASE_ANON_KEY) o uuid deixa de ser configuracao: ele
vem junto com o login, e as variaveis RTC_SUPABASE_UID_* passam a valer so para
os usuarios de fabrica, no modo local.

Os usuarios criados no painel e a contagem de consultas vao para o destino
escolhido em `armazenamento` (banco PostgreSQL quando ha DATABASE_URL, arquivos
JSON em var/ caso contrario), de modo que sobrevivam a um novo deploy.

Contam como consulta as acoes que produzem enquadramento: analise do cartao CNPJ,
consulta de um NCM, consulta em lote e o detalhe de um CNAE. Navegar pelas telas,
buscar nas tabelas e baixar um relatorio ja gerado nao consomem cota.
"""

from __future__ import annotations

import hmac
import os
import threading
import uuid as _uuid
from datetime import datetime

from werkzeug.security import check_password_hash, generate_password_hash

from . import armazenamento
from . import supabase_auth

LIMITE_TESTE = 10
MULTIPLO_CONSULTAS = 50  # cotas criadas pelo administrador vao de 50 em 50
MINIMO_SENHA = 3

# Rotinas do sistema. O administrador escolhe quais ficam liberadas para cada
# usuario criado; "rotinas": None significa acesso a todas.
ROTINAS: dict[str, dict] = {
    "cartao": {
        "nome": "Análise do cartão CNPJ",
        "descricao": "Enquadramento das atividades a partir do PDF ou de CNAEs digitados",
        "rota": "inicio",
    },
    "ncm": {
        "nome": "Consulta por NCM",
        "descricao": "CST, cClassTrib, redução e indOP de um produto",
        "rota": "ncm_busca",
    },
    "lote": {
        "nome": "Consulta de NCM em lote",
        "descricao": "Lista ou planilha de produtos processada de uma vez",
        "rota": "ncm_lote",
    },
    "pgdas": {
        "nome": "Declaração PGDAS-D",
        "descricao": "Carga efetiva por tributo, estabelecimento e atividade do Simples Nacional",
        "rota": "pgdas",
    },
    "clientes": {
        "nome": "Cadastro de clientes",
        "descricao": "Cria o cliente na plataforma do escritório, com o mínimo necessário",
        "rota": "clientes_novo",
    },
    "catalogo": {
        "nome": "Catálogo de produtos",
        "descricao": "De-para de produtos do cliente, salvo na plataforma do escritório",
        "rota": "catalogo",
    },
    "cesta": {
        "nome": "Cesta e relatório consolidado",
        "descricao": "Acúmulo das consultas e exportação consolidada",
        "rota": "cesta_ver",
    },
    "tabelas": {
        "nome": "Consulta de tabelas",
        "descricao": "Busca em CNAE, LC 116, NBS, NCM, cClassTrib e indOP",
        "rota": "consulta",
    },
    "fontes": {
        "nome": "Fontes (KB)",
        "descricao": "Documentos oficiais usados, com versão e hash",
        "rota": "fontes",
    },
    "apresentacao": {
        "nome": "Apresentação",
        "descricao": "Relatório de apresentação da ferramenta",
        "rota": "apresentacao",
    },
}

USUARIOS: dict[str, dict] = {
    "admin": {
        "nome": "Administrador",
        "papel": "administrador",
        "limite": None,
        "rotinas": None,
        "hash": "pbkdf2:sha256:600000$oflE0nGciW1cxFfK$"
                "6a8c6527eb05ad02fa725dceb6a6f4ad422eab3a812cdf8bf35ab0c7aa2188ef",
        "env": "RTC_SENHA_ADMIN",
        "supabase_user_id": "",
        "env_uid": "RTC_SUPABASE_UID_ADMIN",
    },
    "Cliente": {
        "nome": "Cliente",
        "papel": "cliente",
        "limite": None,
        "rotinas": None,
        "hash": "pbkdf2:sha256:600000$0tbachYHAUYg0EG6$"
                "5386a6bffb5cef49c1684bef3f341916a2ef6499e822daf2abfc534de7c4f052",
        "env": "RTC_SENHA_CLIENTE",
        "supabase_user_id": "",
        "env_uid": "RTC_SUPABASE_UID_CLIENTE",
    },
    "Teste": {
        "nome": "Usuário de teste",
        "papel": "teste",
        "limite": LIMITE_TESTE,
        "rotinas": None,
        "hash": "pbkdf2:sha256:600000$NTiLb52dEhLUG7QS$"
                "1b65ede152b6970325fd93605908204ce13f0eaa093c1ede95ff71d2d7d10fdc",
        "env": "RTC_SENHA_TESTE",
        "supabase_user_id": "",
        "env_uid": "RTC_SUPABASE_UID_TESTE",
    },
}

EMBUTIDOS = set(USUARIOS)  # usuarios de fabrica, que nao podem ser removidos

_TRAVA = threading.Lock()
_USO: dict[str, int] = {}
_CARREGADO = False
_USUARIOS_CARREGADOS = False


# ------------------------------------------------------------------ usuarios


def _carrega_usuarios(forcar: bool = False) -> None:
    """Traz para a memoria os usuarios criados pelo administrador.

    `forcar` rele mesmo que este processo ja tenha lido. Num host sem servidor
    cada instancia e um processo com a sua copia, e quem entra pelo Supabase
    nasce no login - noutra instancia. Sem reler, uma instancia que subiu antes
    do usuario existir nunca saberia dele, e a rota de editar responderia 404
    para um usuario que esta gravado.
    """
    global _USUARIOS_CARREGADOS
    if _USUARIOS_CARREGADOS and not forcar:
        return
    dados = armazenamento.armazem().ler("usuarios")
    if dados is None:
        # Leitura falhou. Nao marque como carregado: antes isto era marcado
        # ANTES de ler, e uma falha passageira deixava o processo sem usuario
        # nenhum ate ser reciclado.
        return
    _USUARIOS_CARREGADOS = True
    for login, registro in (dados.get("usuarios") or {}).items():
        if login in EMBUTIDOS:
            continue
        USUARIOS[login] = {
            "nome": registro.get("nome") or login,
            "papel": registro.get("papel", "cliente"),
            "limite": registro.get("limite"),
            "rotinas": registro.get("rotinas"),
            "hash": registro.get("hash", ""),
            "env": "",
            "supabase_user_id": registro.get("supabase_user_id", ""),
            "env_uid": "",
            # sem isto a origem se perderia no reinicio, e com ela a guarda que
            # impede uma conta do Supabase de ser conferida pela senha local
            "origem": registro.get("origem", ""),
            "criado_em": registro.get("criado_em", ""),
            "alterado_em": registro.get("alterado_em", ""),
        }


def _grava_usuarios() -> None:
    criados = {
        login: {k: v for k, v in dados.items() if k not in {"env", "env_uid"}}
        for login, dados in USUARIOS.items()
        if login not in EMBUTIDOS
    }
    armazenamento.armazem().gravar(
        "usuarios",
        {
            "atualizado_em": datetime.now().isoformat(timespec="seconds"),
            "usuarios": criados,
        },
    )


def _procura(alvo: str) -> str | None:
    for nome in USUARIOS:
        if nome.casefold() == alvo:
            return nome
    return None


def _busca_login(login: str) -> str | None:
    """Aceita o login sem diferenciar maiusculas (admin, Admin, ADMIN)."""
    _carrega_usuarios()
    alvo = (login or "").strip().casefold()
    achado = _procura(alvo)
    if achado:
        return achado
    # Nao achou: pode ser que outra instancia o tenha criado depois que esta
    # leu. Custa uma leitura por procura falha - e o preco de nao responder
    # 404 para quem existe.
    _carrega_usuarios(forcar=True)
    return _procura(alvo)


def validar_limite(valor: str | int | None) -> int | None:
    """Converte o limite informado; None = ilimitado.

    Cotas criadas pelo administrador sao sempre multiplos de 50.
    """
    if valor in (None, "", "ilimitado", "Ilimitado"):
        return None
    try:
        numero = int(str(valor).strip())
    except (TypeError, ValueError):
        raise ValueError("Informe a quantidade de consultas em números.")
    if numero <= 0:
        raise ValueError("A quantidade de consultas deve ser maior que zero.")
    if numero % MULTIPLO_CONSULTAS:
        raise ValueError(
            f"A quantidade de consultas deve ser múltipla de {MULTIPLO_CONSULTAS} "
            f"(ex.: 50, 100, 150) ou ilimitada."
        )
    return numero


def validar_identidade(valor: str | None) -> str:
    """Normaliza o uuid da conta no Supabase. Vazio = usuario sem identidade.

    So confere o formato: a existencia da conta em auth.users e do vinculo em
    membros/usuario_cliente quem decide e o banco, pelo RLS, na hora de gravar.
    Validar aqui contra o banco exigiria conexao a cada cadastro e daria uma
    falsa sensacao de garantia - o vinculo pode ser desfeito depois.
    """
    texto = (valor or "").strip()
    if not texto:
        return ""
    try:
        return str(_uuid.UUID(texto))
    except (ValueError, AttributeError, TypeError):
        raise ValueError(
            "O identificador do Supabase deve ser um uuid, no formato "
            "00000000-0000-0000-0000-000000000000."
        )


def validar_rotinas(rotinas) -> list[str] | None:
    """Normaliza a lista de rotinas liberadas. None = todas."""
    if rotinas is None:
        return None
    escolhidas = [r for r in rotinas if r in ROTINAS]
    if not escolhidas:
        raise ValueError("Selecione ao menos uma rotina para o usuário.")
    if len(escolhidas) == len(ROTINAS):
        return None  # todas liberadas
    return [r for r in ROTINAS if r in escolhidas]  # mantem a ordem do menu


def pode_acessar(usuario: dict | None, rotina: str) -> bool:
    """O administrador acessa tudo; os demais, apenas as rotinas liberadas."""
    if not usuario:
        return False
    if usuario.get("papel") == "administrador":
        return True
    liberadas = usuario.get("rotinas")
    return liberadas is None or rotina in liberadas


def rotinas_do_usuario(usuario: dict | None) -> list[str]:
    if not usuario:
        return []
    if usuario.get("papel") == "administrador" or usuario.get("rotinas") is None:
        return list(ROTINAS)
    return [r for r in ROTINAS if r in usuario["rotinas"]]


def criar_usuario(login: str, senha: str, limite: str | int | None,
                  nome: str = "", rotinas=None, supabase_user_id: str = "") -> dict:
    """Cadastra um usuario novo. Levanta ValueError com a mensagem do problema."""
    _carrega_usuarios()
    login = (login or "").strip()
    if not login:
        raise ValueError("Informe o login do usuário.")
    if len(login) > 40 or any(c.isspace() for c in login):
        raise ValueError("O login deve ser uma palavra de até 40 caracteres, sem espaços.")
    if _busca_login(login):
        raise ValueError(f"Já existe um usuário com o login “{login}”.")
    if len(senha or "") < MINIMO_SENHA:
        raise ValueError(f"A senha deve ter ao menos {MINIMO_SENHA} caracteres.")

    quantidade = validar_limite(limite)
    liberadas = validar_rotinas(rotinas)
    identidade_supabase = validar_identidade(supabase_user_id)

    with _TRAVA:
        USUARIOS[login] = {
            "nome": (nome or "").strip() or login,
            "papel": "cliente",
            "limite": quantidade,
            "rotinas": liberadas,
            "hash": generate_password_hash(senha, method="pbkdf2:sha256:600000"),
            "env": "",
            "supabase_user_id": identidade_supabase,
            "env_uid": "",
            "criado_em": datetime.now().strftime("%d/%m/%Y %H:%M"),
        }
        _grava_usuarios()
    return obter(login)


MANTER = object()  # sentinela: campo nao enviado no formulario de edicao


def editar_usuario(login: str, nome=MANTER, senha=MANTER, limite=MANTER,
                   rotinas=MANTER, supabase_user_id=MANTER) -> dict:
    """Altera um usuario criado no painel. Campos omitidos ficam como estao.

    Senha em branco mantem a atual. Os usuarios de fabrica nao sao editaveis por
    aqui: eles vivem no codigo e mudam por variavel de ambiente.
    """
    nome_login = _busca_login(login)
    if not nome_login:
        raise ValueError("Usuário não encontrado.")
    if nome_login in EMBUTIDOS:
        raise ValueError(
            f"O usuário “{nome_login}” é fixo do sistema: a senha muda por variável de "
            f"ambiente e a cota e as rotinas são as de acesso total."
        )

    usuario = USUARIOS[nome_login]
    novos: dict = {}

    if nome is not MANTER:
        novos["nome"] = (nome or "").strip() or nome_login
    if limite is not MANTER:
        novos["limite"] = validar_limite(limite)
    if rotinas is not MANTER:
        novos["rotinas"] = validar_rotinas(rotinas)
    if supabase_user_id is not MANTER:
        novos["supabase_user_id"] = validar_identidade(supabase_user_id)
    if senha is not MANTER and senha:
        if len(senha) < MINIMO_SENHA:
            raise ValueError(f"A senha deve ter ao menos {MINIMO_SENHA} caracteres.")
        novos["hash"] = generate_password_hash(senha, method="pbkdf2:sha256:600000")

    with _TRAVA:
        usuario.update(novos)
        usuario["alterado_em"] = datetime.now().strftime("%d/%m/%Y %H:%M")
        _grava_usuarios()
    return obter(nome_login)


def remover_usuario(login: str) -> None:
    """Remove um usuario criado pelo administrador (os de fabrica ficam)."""
    nome = _busca_login(login)
    if not nome:
        raise ValueError("Usuário não encontrado.")
    if nome in EMBUTIDOS:
        raise ValueError(f"O usuário “{nome}” é fixo do sistema e não pode ser removido.")
    with _TRAVA:
        USUARIOS.pop(nome, None)
        _grava_usuarios()
    zerar(nome)


def _administradores_do_supabase() -> set[str]:
    """E-mails que entram como administrador, de RTC_ADMIN_SUPABASE."""
    bruto = os.environ.get("RTC_ADMIN_SUPABASE", "")
    return {parte.strip().casefold() for parte in bruto.split(",") if parte.strip()}


def registrar_do_supabase(email: str, identificador: str) -> dict | None:
    """Acha ou cria o registro local da conta que acabou de entrar.

    Nao passa por criar_usuario de proposito: aquela exige senha e limita o
    login a 40 caracteres, e aqui nao ha senha para guardar - ela mora no
    Supabase.
    """
    email = (email or "").strip()
    if not email:
        return None
    existente = _busca_login(email)
    administrador = email.casefold() in _administradores_do_supabase()

    with _TRAVA:
        if existente:
            usuario = USUARIOS[existente]
            mudou = False
            if usuario.get("supabase_user_id") != identificador:
                usuario["supabase_user_id"] = identificador
                mudou = True
            # A lista manda nos dois sentidos. So promover deixaria quem
            # saiu dela administrador para sempre, porque o papel fica
            # gravado no cadastro.
            if administrador and usuario.get("papel") != "administrador":
                usuario["papel"] = "administrador"
                usuario["rotinas"] = None
                mudou = True
            elif not administrador and usuario.get("papel") == "administrador":
                usuario["papel"] = "plataforma"
                usuario["rotinas"] = []  # volta ao estado de primeiro acesso
                mudou = True
            if usuario.get("origem") != "supabase":
                usuario["origem"] = "supabase"
                mudou = True
            if mudou:
                _grava_usuarios()
            nome = existente
        else:
            nome = email
            USUARIOS[email] = {
                "nome": email.split("@")[0],
                "papel": "administrador" if administrador else "plataforma",
                "limite": None,
                # Sem rotina liberada de proposito: ter conta na plataforma nao
                # entrega a ferramenta inteira. O administrador abre o que for o
                # caso em /usuarios.
                "rotinas": None if administrador else [],
                "hash": "",
                "env": "",
                "supabase_user_id": identificador,
                "env_uid": "",
                "origem": "supabase",
                "criado_em": datetime.now().strftime("%d/%m/%Y %H:%M"),
            }
            _grava_usuarios()
    return obter(nome)


LOGIN_EMERGENCIA = "admin"
VARIAVEL_EMERGENCIA = "RTC_SENHA_EMERGENCIA"


def _confere_segredo(enviado: str, esperado: str) -> bool:
    """Compara em tempo constante, aceitando acento.

    compare_digest so aceita str ASCII: com "senhá" ele levanta TypeError em vez
    de comparar, e o login quebraria para quem tem acento na senha. Em bytes
    UTF-8 ele compara qualquer coisa.
    """
    return hmac.compare_digest((enviado or "").encode("utf-8"),
                               (esperado or "").encode("utf-8"))


def emergencia_armada() -> bool:
    """Ha senha de emergencia configurada (a tela de Usuarios mostra isto)."""
    return bool(os.environ.get(VARIAVEL_EMERGENCIA, ""))


def _emergencia_confere(login: str, senha: str) -> bool:
    """Quebra-vidro para o administrador entrar com o Supabase fora do ar.

    So e consultado quando o Supabase NAO conseguiu responder. Quando ele
    responde que a senha nao confere, a resposta e nao - senao este caminho
    seria um segundo jeito de entrar, sempre disponivel, e a autoridade unica
    deixaria de existir.

    Sem RTC_SENHA_EMERGENCIA definida nao ha caminho nenhum: o padrao e a porta
    fechada, nao aberta.
    """
    combinada = os.environ.get(VARIAVEL_EMERGENCIA, "")
    if not combinada:
        return False
    if _busca_login(login) != LOGIN_EMERGENCIA:
        return False  # so o administrador de fabrica, nunca outro login
    return _confere_segredo(senha, combinada)


def autenticar(login: str, senha: str) -> dict | None:
    """Confere a credencial. None quando nao confere.

    Com o Supabase Auth configurado ele e a unica autoridade: nao ha queda para
    o hash local, senao bastaria derrubar a rede para rebaixar a autenticacao.
    Servico fora do ar levanta supabase_auth.ServicoIndisponivel, que a rota de
    login traduz numa mensagem diferente de "senha invalida" - a menos que o
    quebra-vidro de `_emergencia_confere` esteja armado e case.
    """
    if supabase_auth.configurado():
        try:
            conta = supabase_auth.entrar(login, senha)
        except supabase_auth.ServicoIndisponivel:
            if not _emergencia_confere(login, senha):
                raise  # segue sendo "a plataforma nao respondeu", para todos
            return obter(LOGIN_EMERGENCIA)
        if not conta:
            return None
        return registrar_do_supabase(conta["email"], conta["uuid"])

    nome = _busca_login(login)
    if not nome:
        return None
    usuario = USUARIOS[nome]
    if usuario.get("origem") == "supabase":
        # conta do Supabase nunca confere pela senha local, mesmo que alguem
        # grave um hash nela: a senha dela mora la
        return None

    senha_ambiente = os.environ.get(usuario["env"], "")
    if senha_ambiente:
        # tempo constante no lugar de ==, que para no primeiro byte diferente
        # e vaza o tamanho do prefixo certo
        confere = _confere_segredo(senha, senha_ambiente)
    else:
        confere = check_password_hash(usuario["hash"], senha or "")
    if not confere:
        return None
    return {"login": nome,
            **{k: v for k, v in usuario.items() if k not in {"hash", "env", "env_uid"}},
            "supabase_user_id": identidade(nome)}


def obter(login: str) -> dict | None:
    nome = _busca_login(login)
    if not nome:
        return None
    return {"login": nome,
            **{k: v for k, v in USUARIOS[nome].items()
               if k not in {"hash", "env", "env_uid"}},
            "supabase_user_id": identidade(nome)}


def identidade(login: str) -> str:
    """Uuid da conta no Supabase que este login impersona ("" se nao houver).

    Nos usuarios de fabrica a variavel de ambiente tem a ultima palavra, como ja
    acontece com a senha: assim o servidor aponta para a conta certa sem que o
    uuid entre no repositorio.
    """
    nome = _busca_login(login)
    if not nome:
        return ""
    usuario = USUARIOS[nome]
    do_ambiente = os.environ.get(usuario.get("env_uid") or "", "").strip()
    if do_ambiente:
        try:
            return str(_uuid.UUID(do_ambiente))
        except (ValueError, AttributeError, TypeError):
            return ""
    return usuario.get("supabase_user_id", "")


def definir_senha(login: str, senha: str) -> None:
    """Troca a senha em memoria (usado em teste e em scripts de manutencao)."""
    nome = _busca_login(login)
    if nome:
        USUARIOS[nome]["hash"] = generate_password_hash(senha, method="pbkdf2:sha256:600000")


# ----------------------------------------------------------------- cota de uso


def _carrega() -> None:
    global _CARREGADO
    if _CARREGADO:
        return
    _CARREGADO = True
    dados = armazenamento.armazem().ler("uso") or {}
    for login, quantidade in (dados.get("consultas") or {}).items():
        try:
            _USO[login] = int(quantidade)
        except (TypeError, ValueError):
            continue


def _grava() -> None:
    armazenamento.armazem().gravar(
        "uso",
        {
            "atualizado_em": datetime.now().isoformat(timespec="seconds"),
            "consultas": _USO,
        },
    )


def consumo(login: str) -> int:
    _carrega()
    return _USO.get(login, 0)


def restante(login: str) -> int | None:
    """None quando o usuario nao tem limite."""
    usuario = obter(login)
    if not usuario or usuario["limite"] is None:
        return None
    return max(0, usuario["limite"] - consumo(login))


def pode_consultar(login: str) -> bool:
    disponivel = restante(login)
    return disponivel is None or disponivel > 0


def registrar_consulta(login: str, quantidade: int = 1) -> int:
    """Soma consultas ao usuario e devolve o total ja usado.

    A consulta em lote debita uma consulta por NCM processado.
    """
    if quantidade <= 0:
        return consumo(login)
    with _TRAVA:
        _carrega()
        _USO[login] = _USO.get(login, 0) + quantidade
        _grava()
        return _USO[login]


def zerar(login: str | None = None) -> None:
    """Zera a contagem de um usuario (ou de todos)."""
    with _TRAVA:
        _carrega()
        if login is None:
            _USO.clear()
        else:
            _USO.pop(login, None)
        _grava()


def recarregar() -> None:
    """Descarta o que esta em memoria e le tudo de novo do armazenamento."""
    global _CARREGADO, _USUARIOS_CARREGADOS
    with _TRAVA:
        for login in [nome for nome in USUARIOS if nome not in EMBUTIDOS]:
            USUARIOS.pop(login, None)
        _USO.clear()
        _CARREGADO = False
        _USUARIOS_CARREGADOS = False


def painel() -> list[dict]:
    """Situacao de uso de cada usuario - exibida ao administrador."""
    _carrega()
    _carrega_usuarios()
    linhas = []
    for login, usuario in USUARIOS.items():
        usadas = _USO.get(login, 0)
        linhas.append(
            {
                "login": login,
                "nome": usuario["nome"],
                "papel": usuario["papel"],
                "limite": usuario["limite"],
                "consultas": usadas,
                "restante": None if usuario["limite"] is None
                            else max(0, usuario["limite"] - usadas),
                "embutido": login in EMBUTIDOS,
                "origem": usuario.get("origem", ""),
                "supabase_user_id": identidade(login),
                "criado_em": usuario.get("criado_em", ""),
                "alterado_em": usuario.get("alterado_em", ""),
                "rotinas": rotinas_do_usuario({"papel": usuario["papel"],
                                               "rotinas": usuario.get("rotinas")}),
                "todas_rotinas": usuario["papel"] == "administrador"
                                 or usuario.get("rotinas") is None,
            }
        )
    return linhas


def opcoes_de_limite(maximo: int = 500) -> list[int]:
    """Cotas oferecidas na tela: 50, 100, 150 ... ate o maximo."""
    return list(range(MULTIPLO_CONSULTAS, maximo + 1, MULTIPLO_CONSULTAS))
