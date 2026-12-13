"""Onde ficam gravados o cadastro de usuarios e a contagem de consultas.

O disco do Render gratuito e efemero: a cada deploy, reinicio ou saida da
hibernacao a maquina volta ao conteudo do repositorio, e tudo que a aplicacao
gravou em `var/` desaparece - inclusive os usuarios criados pelo administrador.
Por isso o estado tem dois destinos possiveis, escolhidos por variavel de
ambiente:

    DATABASE_URL definida   banco PostgreSQL (Render, Neon, Supabase...).
                            Sobrevive a deploy, reinicio e troca de maquina.
    sem DATABASE_URL        arquivos JSON em var/ - padrao no uso local.

Os dois destinos guardam exatamente o mesmo conteudo (um documento JSON por
chave), entao a troca nao exige conversao: na primeira subida com banco, o que
existir nos arquivos e copiado para la (ver `_migrar`).

Chaves gravadas:

    usuarios   {"atualizado_em": ..., "usuarios": {login: {...}}}
    uso        {"atualizado_em": ..., "consultas": {login: quantidade}}

Ha ainda um segundo tipo de dado, com regra propria: o *trabalho em andamento*
- a analise recem-feita, a consulta de NCM, o lote e a cesta. Ele existe para
que o relatorio continue disponivel entre uma requisicao e a seguinte. Num
processo so isso cabia na memoria; em hospedagem sem servidor (Vercel) a
requisicao seguinte pode cair em outra instancia, que nao viu nada - e o
download falha. Por isso, havendo banco, o trabalho vai para `rtc_trabalho`,
com prazo de validade e teto por colecao (ver TRABALHO). Veja `trabalho()`.
"""

from __future__ import annotations

import functools
import json
import os
import re
import threading
from collections import OrderedDict
from pathlib import Path
from urllib.parse import unquote

RAIZ = Path(__file__).resolve().parents[1]

CHAVES = ("usuarios", "uso")
TABELA = "rtc_estado"
TABELA_TRABALHO = "rtc_trabalho"
ESPERA_CONEXAO = 10  # segundos; sem isso um banco fora do ar pendura a requisicao

# Trabalho em andamento, por colecao: (quantos itens guardar, por quantos dias).
# O teto e generoso porque o banco e compartilhado por todos os usuarios - um
# teto baixo faria a consulta de um apagar o relatorio ainda nao baixado do
# outro. O prazo e o que impede o acumulo: dado de contribuinte nao fica la
# para sempre. A cesta acompanha os 30 dias do cookie que a identifica.
TRABALHO = {
    "analise": (300, 2),
    "ncm": (300, 2),
    "lote": (100, 2),
    # Lote grande nao e gravado inteiro a cada pedaco: isso reescreveria uma
    # linha cada vez maior a cada chamada. A fila fica numa chave e cada parte
    # na sua, e a montagem acontece no fim - escrita linear. Prazo de 1 dia
    # porque fila e parte sao andaime: o que sobrevive e o lote montado.
    "lote_fila": (200, 1),
    "lote_parte": (2000, 1),
    "conciliacao": (100, 2),
    "cesta": (500, 30),
}


def _arquivos() -> dict[str, Path]:
    """Caminhos dos arquivos JSON (as variaveis servem aos testes)."""
    return {
        "uso": Path(os.environ.get("RTC_ARQUIVO_USO", RAIZ / "var" / "uso.json")),
        "usuarios": Path(
            os.environ.get("RTC_ARQUIVO_USUARIOS", RAIZ / "var" / "usuarios.json")
        ),
    }


def _url() -> str:
    """URL do banco, se houver. RTC_DATABASE_URL tem prioridade sobre DATABASE_URL."""
    url = (os.environ.get("RTC_DATABASE_URL") or os.environ.get("DATABASE_URL") or "").strip()
    if url.startswith("postgres://"):  # forma antiga, recusada pelo psycopg 3
        url = "postgresql://" + url[len("postgres://"):]
    return url


def _acrescenta(url: str, **parametros: str) -> str:
    """Completa a URL com parametros que ela ainda nao traga."""
    for chave, valor in parametros.items():
        if f"{chave}=" not in url:
            url += ("&" if "?" in url else "?") + f"{chave}={valor}"
    return url


_NOME_SIMPLES = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _esquema(url: str) -> str:
    """O schema onde as tabelas da ferramenta vivem, ou vazio.

    Vem do `options=-csearch_path=...` que a propria URL ja traz, ou de
    RTC_SCHEMA. Lido aqui e aplicado ao nome da tabela, o schema deixa de
    depender de o pooler repassar um parametro de inicio de sessao - coisa que
    o transaction mode nao garante. Com o parametro engolido as tabelas iam
    para o `public`, onde o papel do estado nem pode criar, e o erro saia como
    "permission denied for schema public": longe o bastante da causa para
    custar uma investigacao inteira.

    Vazio quando nada diz qual e. Ai vale o search_path da conexao, que e o
    comportamento de sempre para quem nao usa schema proprio.
    """
    escolhido = os.environ.get("RTC_SCHEMA", "").strip()
    if not escolhido:
        achado = re.search(r"search_path\s*=\s*([^\s&,]+)",
                           unquote(url or ""), re.IGNORECASE)
        escolhido = achado.group(1).strip() if achado else ""
    if not escolhido:
        return ""
    if not _NOME_SIMPLES.match(escolhido):
        # O nome entra em SQL por interpolacao, nao por parametro.
        raise RuntimeError(
            f"Nome de schema inválido para o estado da ferramenta: {escolhido!r}. "
            "Use apenas letras, números e _."
        )
    return escolhido


def _conectar():
    """Devolve a funcao connect do driver instalado (psycopg 3 ou psycopg2).

    No psycopg 3 os prepared statements ficam desligados. O host direto do
    Supabase so responde em IPv6 e a Vercel e IPv4, entao daqui o caminho e o
    pooler em transaction mode - que nao aceita prepared statement. O psycopg 3
    passa a prepara-los sozinho depois de algumas execucoes da mesma consulta,
    entao o erro nao apareceria no primeiro acesso: apareceria sob uso, de
    forma intermitente. O catalogo ja faz isso desde que passou a usar o
    pooler; aqui faltava.
    """
    try:
        import psycopg  # noqa: PLC0415
        return functools.partial(psycopg.connect, prepare_threshold=None)
    except ImportError:
        pass
    try:
        import psycopg2  # noqa: PLC0415
        return psycopg2.connect
    except ImportError as exc:  # pragma: no cover - depende do ambiente
        raise RuntimeError(
            "DATABASE_URL definida, mas nenhum driver PostgreSQL instalado. "
            "Acrescente psycopg[binary] ao requirements.txt."
        ) from exc


# ------------------------------------------------------------------ arquivos


class ArmazemArquivo:
    """Um arquivo JSON por chave. Some junto com o disco do host."""

    persistente = False
    destino = "arquivos JSON"

    def __init__(self, caminhos: dict[str, Path]):
        self.caminhos = caminhos
        self.erro = ""

    @property
    def detalhe(self) -> str:
        return str(self.caminhos["usuarios"].parent)

    def ler(self, chave: str) -> dict | None:
        try:
            return json.loads(self.caminhos[chave].read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def gravar(self, chave: str, dados: dict) -> bool:
        alvo = self.caminhos[chave]
        try:
            alvo.parent.mkdir(parents=True, exist_ok=True)
            alvo.write_text(
                json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8"
            )
        except OSError as exc:
            # host somente-leitura: a contagem segue apenas em memoria
            self.erro = f"não foi possível gravar {alvo.name}: {exc}"
            return False
        return True


# ------------------------------------------------------------------ postgres


class ArmazemPostgres:
    """Uma linha por chave numa tabela unica; o valor e o mesmo JSON do arquivo."""

    persistente = True
    destino = "banco PostgreSQL"

    def __init__(self, url: str):
        self.url = url
        self.erro = ""
        self.esquema = _esquema(url)
        self._tabela = self._qualifica(TABELA)
        self._trabalho = self._qualifica(TABELA_TRABALHO)
        self._connect = _conectar()
        self._executar_varios([
            (f"CREATE TABLE IF NOT EXISTS {self._tabela} ("
             " chave TEXT PRIMARY KEY,"
             " valor TEXT NOT NULL,"
             " atualizado_em TIMESTAMPTZ NOT NULL DEFAULT now())", ()),
            (f"CREATE TABLE IF NOT EXISTS {self._trabalho} ("
             " colecao TEXT NOT NULL,"
             " chave TEXT NOT NULL,"
             " valor TEXT NOT NULL,"
             " atualizado_em TIMESTAMPTZ NOT NULL DEFAULT now(),"
             " PRIMARY KEY (colecao, chave))", ()),
            # o nome do indice nunca leva schema; a tabela, sim
            (f"CREATE INDEX IF NOT EXISTS {TABELA_TRABALHO}_idade"
             f" ON {self._trabalho} (colecao, atualizado_em)", ()),
        ])

    def _qualifica(self, tabela: str) -> str:
        """Nome da tabela com o schema na frente, quando ha schema."""
        return f"{self.esquema}.{tabela}" if self.esquema else tabela

    @property
    def detalhe(self) -> str:
        """Identifica o banco sem revelar a senha da URL."""
        resto = self.url.split("://", 1)[-1]
        if "@" in resto:
            resto = resto.split("@", 1)[1]
        return resto.split("?", 1)[0]

    def _abrir(self):
        # o limite de espera evita que o site fique pendurado se o banco sumir
        url = _acrescenta(self.url, connect_timeout=str(ESPERA_CONEXAO))
        try:
            return self._connect(url)
        except Exception:
            # bancos externos (Neon, Supabase, URL externa do Render) exigem TLS
            if "sslmode=" in url:
                raise
            return self._connect(_acrescenta(url, sslmode="require"))

    def _executar(self, sql: str, parametros: tuple = (), busca: bool = False):
        conexao = self._abrir()
        try:
            with conexao.cursor() as cursor:
                cursor.execute(sql, parametros)
                linha = cursor.fetchone() if busca else None
            conexao.commit()
            return linha
        finally:
            conexao.close()

    def _executar_varios(self, comandos: list[tuple[str, tuple]]) -> None:
        """Varios comandos numa conexao so.

        Abrir conexao com banco externo custa mais que a propria consulta
        (ha TLS no caminho): gravar e limpar juntos e uma ida em vez de tres.
        """
        conexao = self._abrir()
        try:
            with conexao.cursor() as cursor:
                for sql, parametros in comandos:
                    cursor.execute(sql, parametros)
            conexao.commit()
        finally:
            conexao.close()

    def ler(self, chave: str) -> dict | None:
        try:
            linha = self._executar(
                f"SELECT valor FROM {self._tabela} WHERE chave = %s", (chave,), busca=True
            )
        except Exception as exc:
            self.erro = f"falha ao ler “{chave}” no banco: {exc}"
            return None
        if not linha:
            return None
        try:
            return json.loads(linha[0])
        except ValueError:
            return None

    def gravar(self, chave: str, dados: dict) -> bool:
        try:
            self._executar(
                f"INSERT INTO {self._tabela} (chave, valor, atualizado_em)"
                " VALUES (%s, %s, now())"
                " ON CONFLICT (chave) DO UPDATE SET"
                " valor = EXCLUDED.valor, atualizado_em = now()",
                (chave, json.dumps(dados, ensure_ascii=False)),
            )
        except Exception as exc:
            self.erro = f"falha ao gravar “{chave}” no banco: {exc}"
            return False
        self.erro = ""
        return True

    # ------------------------------------------------ trabalho em andamento

    def ler_trabalho(self, colecao: str, chave: str) -> dict | None:
        try:
            linha = self._executar(
                f"SELECT valor FROM {self._trabalho}"
                " WHERE colecao = %s AND chave = %s",
                (colecao, chave), busca=True,
            )
        except Exception as exc:
            self.erro = f"falha ao ler {colecao} no banco: {exc}"
            return None
        if not linha:
            return None
        try:
            return json.loads(linha[0])
        except ValueError:
            return None

    def gravar_trabalho(self, colecao: str, chave: str, dados: dict) -> bool:
        limite, dias = TRABALHO[colecao]
        try:
            self._executar_varios([
                (f"INSERT INTO {self._trabalho} (colecao, chave, valor, atualizado_em)"
                 " VALUES (%s, %s, %s, now())"
                 " ON CONFLICT (colecao, chave) DO UPDATE SET"
                 " valor = EXCLUDED.valor, atualizado_em = now()",
                 (colecao, chave, json.dumps(dados, ensure_ascii=False))),
                # o trabalho e transitorio: nada de contribuinte fica alem do prazo
                (f"DELETE FROM {self._trabalho} WHERE colecao = %s"
                 " AND atualizado_em < now() - make_interval(days => %s)",
                 (colecao, dias)),
                (f"DELETE FROM {self._trabalho} WHERE colecao = %s AND chave NOT IN"
                 f" (SELECT chave FROM {self._trabalho} WHERE colecao = %s"
                 "  ORDER BY atualizado_em DESC LIMIT %s)",
                 (colecao, colecao, limite)),
            ])
        except Exception as exc:
            self.erro = f"falha ao gravar {colecao} no banco: {exc}"
            return False
        self.erro = ""
        return True

    def remover_trabalho(self, colecao: str, chave: str) -> None:
        try:
            self._executar(
                f"DELETE FROM {self._trabalho} WHERE colecao = %s AND chave = %s",
                (colecao, chave),
            )
        except Exception as exc:
            self.erro = f"falha ao remover {colecao} no banco: {exc}"

    def reservar_fatia(self, colecao: str, chave: str, de: int, para: int,
                       parte: str) -> bool:
        """Avanca `feitos` de `de` para `para` e registra a parte, de uma vez.

        Devolve False quando outra requisicao ja levou essa fatia. E uma
        instrucao SQL so porque e isso que torna a reserva atomica: duas abas
        no mesmo lote leriam o mesmo `feitos`, consultariam a mesma fatia e
        cobrariam duas vezes pela mesma coisa. Quem perde a corrida nao
        consulta nada.
        """
        try:
            linha = self._executar(
                f"UPDATE {self._trabalho} SET valor = jsonb_set("
                "   jsonb_set(valor::jsonb, '{feitos}', to_jsonb(%s::int)),"
                "   '{partes}',"
                "   coalesce(valor::jsonb->'partes', '[]'::jsonb) || to_jsonb(%s::text)"
                " )::text, atualizado_em = now()"
                " WHERE colecao = %s AND chave = %s"
                "   AND (valor::jsonb->>'feitos')::int = %s"
                " RETURNING chave",
                (para, parte, colecao, chave, de), busca=True,
            )
        except Exception as exc:
            self.erro = f"falha ao reservar {colecao} no banco: {exc}"
            return False
        self.erro = ""
        return bool(linha)


# ------------------------------------------------------- trabalho em memoria


class TrabalhoMemoria:
    """Trabalho em andamento dentro do proprio processo.

    Rapido e sem dependencia, mas some no reinicio e nenhuma outra instancia o
    enxerga. E o destino certo para quem roda num processo so - uso local,
    Docker Compose e Render com um worker.
    """

    persistente = False
    destino = "memória do processo"

    def __init__(self):
        self.erro = ""
        self._itens: dict[str, "OrderedDict[str, dict]"] = {
            colecao: OrderedDict() for colecao in TRABALHO
        }

    @property
    def detalhe(self) -> str:
        return "some no reinício e não é visto por outra instância"

    def ler_trabalho(self, colecao: str, chave: str) -> dict | None:
        return self._itens[colecao].get(chave)

    def gravar_trabalho(self, colecao: str, chave: str, dados: dict) -> bool:
        itens = self._itens[colecao]
        itens[chave] = dados
        itens.move_to_end(chave)
        while len(itens) > TRABALHO[colecao][0]:
            itens.popitem(last=False)
        return True

    def remover_trabalho(self, colecao: str, chave: str) -> None:
        self._itens[colecao].pop(chave, None)

    def reservar_fatia(self, colecao: str, chave: str, de: int, para: int,
                       parte: str) -> bool:
        """Mesma reserva do banco, para o processo unico. Ver a versao la."""
        with _TRAVA_FATIA:
            dados = self._itens[colecao].get(chave)
            if not dados or dados.get("feitos") != de:
                return False
            dados["feitos"] = para
            dados.setdefault("partes", []).append(parte)
            return True


# -------------------------------------------------------------- escolha do destino

_TRAVA = threading.Lock()
# Trava so da reserva de fatia no modo em memoria; no banco quem serializa e o
# proprio UPDATE condicional.
_TRAVA_FATIA = threading.Lock()
_ARMAZEM = None
_MEMORIA = None


def _migrar(arquivos: dict[str, Path], banco: ArmazemPostgres) -> None:
    """Leva para o banco o que ja existia em arquivo, sem sobrescrever o banco."""
    origem = ArmazemArquivo(arquivos)
    for chave in CHAVES:
        if banco.ler(chave) is not None:
            continue
        dados = origem.ler(chave)
        if dados:
            banco.gravar(chave, dados)


def _montar():
    arquivos = _arquivos()
    url = _url()
    if not url:
        return ArmazemArquivo(arquivos)
    try:
        banco = ArmazemPostgres(url)
    except Exception as exc:
        # sem o banco a aplicacao continua de pe, mas avisa no painel do admin
        reserva = ArmazemArquivo(arquivos)
        reserva.erro = (
            f"DATABASE_URL definida, mas o banco não respondeu ({exc}). "
            "Os dados seguem em arquivo e serão perdidos no próximo deploy."
        )
        return reserva
    _migrar(arquivos, banco)
    return banco


def armazem():
    global _ARMAZEM
    if _ARMAZEM is None:
        with _TRAVA:
            if _ARMAZEM is None:
                _ARMAZEM = _montar()
    return _ARMAZEM


def trabalho():
    """Onde fica o trabalho em andamento (analise, consulta de NCM, lote, cesta).

    Havendo banco, vai para la: e a unica forma de o download continuar
    funcionando quando a requisicao seguinte cai em outra instancia, como
    acontece em hospedagem sem servidor. Isso custa uma ida ao banco por
    requisicao; quem roda num processo so pode dispensar essa garantia com
    RTC_ESTADO_EM_MEMORIA=1 e ficar com o comportamento antigo.
    """
    global _MEMORIA
    if os.environ.get("RTC_ESTADO_EM_MEMORIA", "0") == "0":
        atual = armazem()
        if atual.persistente:
            return atual
    if _MEMORIA is None:
        with _TRAVA:
            if _MEMORIA is None:
                _MEMORIA = TrabalhoMemoria()
    return _MEMORIA


def redefinir(novo=None) -> None:
    """Troca o destino (testes) ou forca uma nova escolha na proxima leitura."""
    global _ARMAZEM, _MEMORIA
    with _TRAVA:
        _ARMAZEM = novo
        _MEMORIA = None


def situacao() -> dict:
    """Resumo mostrado ao administrador: onde os dados estao e se sobrevivem."""
    atual = armazem()
    emprego = trabalho()
    return {
        "destino": atual.destino,
        "detalhe": atual.detalhe,
        "persistente": atual.persistente,
        "erro": atual.erro,
        "trabalho_destino": emprego.destino,
        "trabalho_detalhe": emprego.detalhe,
        "trabalho_compartilhado": emprego.persistente,
    }
