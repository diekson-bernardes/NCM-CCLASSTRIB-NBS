"""Login pelo Supabase Auth (GoTrue) - so a conferencia da credencial.

O Classificador continua dono das rotinas, da cota e dos limites. O que vem de
la e apenas: esta senha confere, e esta conta tem este uuid. Com isso o uuid da
plataforma deixa de ser configuracao (RTC_SUPABASE_UID_*) e passa a ser
consequencia do login.

    RTC_SUPABASE_URL        https://<ref>.supabase.co
    RTC_SUPABASE_ANON_KEY   chave publicavel (sb_publishable_... ou anon legada)

Faltando qualquer uma das duas, `configurado()` e falso e `auth.autenticar`
segue pelo caminho local, com os usuarios de fabrica.

Respostas do GoTrue, conferidas contra o projeto real:

    400 + "error_code"            credencial recusada            -> None
    401 + "message"/"hint"        problema com a apikey          -> erro
    rede fora, 5xx, 200 estranho  nao deu para perguntar         -> erro

A separacao importa: chave mal configurada responde 401, e tratar isso como
senha errada faria todo mundo achar que a senha quebrou.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from urllib.parse import quote

TEMPO_LIMITE = 10  # segundos; o login e sincrono e nao pode pendurar a requisicao


class LimiteExcedido(RuntimeError):
    """Pedidos de recuperacao demais. O GoTrue limita por usuario e por projeto.

    Separado de ServicoIndisponivel porque a saida e outra: aqui nao ha nada
    quebrado, e o recado certo e "espere um minuto e peca de novo".
    """


class ServicoIndisponivel(RuntimeError):
    """Nao deu para perguntar ao Supabase se a credencial confere.

    Com o Supabase configurado, isto recusa o login em vez de cair para o hash
    local: senao bastaria derrubar a rede para rebaixar a autenticacao.
    """


def _url() -> str:
    return (os.environ.get("RTC_SUPABASE_URL") or "").strip().rstrip("/")


def _chave() -> str:
    return (os.environ.get("RTC_SUPABASE_ANON_KEY") or "").strip()


def configurado() -> bool:
    """Ha endereco e chave para conversar com o Supabase Auth."""
    return bool(_url() and _chave())


def endereco() -> str:
    """Endereco do projeto, para a tela que grava a nova senha no navegador."""
    return _url()


def chave_publica() -> str:
    """A chave publicavel (anon).

    Vai para o HTML de proposito: e o que o Supabase publica no navegador por
    desenho, e sozinha nao abre nada - quem manda e o RLS. Nao confundir com a
    senha do banco, que nunca sai daqui.
    """
    return _chave()


def _abrir(requisicao):
    """Isolado para que o teste troque a ida a rede por uma resposta de mentira."""
    return urllib.request.urlopen(requisicao, timeout=TEMPO_LIMITE)


def entrar(email: str, senha: str) -> dict | None:
    """Confere a credencial. Devolve {"uuid", "email"} ou None se nao confere.

    Levanta ServicoIndisponivel quando a pergunta nao chegou a ser respondida.
    """
    if not configurado():
        raise ServicoIndisponivel("Supabase Auth não está configurado.")

    corpo = json.dumps({
        "email": (email or "").strip(),
        "password": senha or "",
    }).encode("utf-8")
    requisicao = urllib.request.Request(
        f"{_url()}/auth/v1/token?grant_type=password",
        data=corpo,
        method="POST",
        headers={"apikey": _chave(), "Content-Type": "application/json"},
    )

    try:
        with _abrir(requisicao) as resposta:
            dados = json.loads(resposta.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            recusada = exc.code == 400 and _tem_codigo_de_erro(exc)
        finally:
            exc.close()  # HTTPError segura a conexao ate ser fechado
        if recusada:
            return None  # credencial recusada: e a unica recusa que aceitamos
        raise ServicoIndisponivel(
            f"Supabase Auth respondeu {exc.code}."
        ) from exc
    except ServicoIndisponivel:
        raise
    except Exception as exc:  # rede, DNS, timeout, JSON quebrado
        raise ServicoIndisponivel(f"Supabase Auth não respondeu ({exc}).") from exc

    conta = dados.get("user") or {}
    identificador = str(conta.get("id") or "").strip()
    if not identificador:
        # 200 sem conta: nao tratamos como senha errada, porque nao e.
        raise ServicoIndisponivel("Supabase Auth respondeu sem identificar a conta.")
    achado = str(conta.get("email") or email or "").strip()
    return {"uuid": identificador, "email": achado.casefold()}


def recuperar(email: str, destino: str = "") -> None:
    """Pede ao Supabase o e-mail de recuperacao de senha.

    O Classificador so dispara: o e-mail, o link e o token sao do Supabase, e
    nenhuma senha passa por aqui.

    Nao devolve se a conta existe. O GoTrue responde igual nos dois casos de
    proposito, e repassar a diferenca entregaria a lista de quem tem conta.
    """
    if not configurado():
        raise ServicoIndisponivel("Supabase Auth não está configurado.")

    alvo = f"{_url()}/auth/v1/recover"
    if destino:
        alvo = f"{alvo}?redirect_to={quote(destino, safe='')}"
    requisicao = urllib.request.Request(
        alvo,
        data=json.dumps({"email": (email or "").strip()}).encode("utf-8"),
        method="POST",
        headers={"apikey": _chave(), "Content-Type": "application/json"},
    )

    try:
        with _abrir(requisicao) as resposta:
            resposta.read()
    except urllib.error.HTTPError as exc:
        codigo = exc.code
        exc.close()  # HTTPError segura a conexao ate ser fechado
        if codigo == 429:
            raise LimiteExcedido(
                "Supabase Auth recusou por limite de pedidos."
            ) from exc
        raise ServicoIndisponivel(f"Supabase Auth respondeu {codigo}.") from exc
    except (LimiteExcedido, ServicoIndisponivel):
        raise
    except Exception as exc:  # rede, DNS, timeout
        raise ServicoIndisponivel(f"Supabase Auth não respondeu ({exc}).") from exc


def _tem_codigo_de_erro(exc) -> bool:
    """Distingue recusa de credencial de erro de configuracao.

    Recusa traz "error_code" no corpo; problema de apikey traz "message" e
    "hint", sem "error_code".
    """
    try:
        return bool(json.loads(exc.read().decode("utf-8")).get("error_code"))
    except Exception:
        return False
