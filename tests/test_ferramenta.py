"""Testes da leitura do cartao CNPJ e do motor de correlacao.

Execucao:  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import io
import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# a cota dos testes vive num arquivo temporario, fora de var/uso.json
import os, pathlib, tempfile  # noqa: E402
_TEMP = Path(tempfile.mkdtemp())
os.environ.setdefault("RTC_ARQUIVO_USO", str(_TEMP / "uso_teste.json"))
os.environ.setdefault("RTC_ARQUIVO_USUARIOS", str(_TEMP / "usuarios_teste.json"))

from app import armazenamento, auth, catalogo, conciliacao, lote  # noqa: E402
from app import relatorio  # noqa: E402
from app import supabase_auth  # noqa: E402
from app import pgdas as mod_pgdas  # noqa: E402
from app.cesta import COLUNAS  # noqa: E402
from app import correlacao, dados  # noqa: E402
from app.correlacao import correlacionar, linhas_detalhe, resumo  # noqa: E402
from app.dados import base  # noqa: E402
from app.parser_cnpj import Atividade  # noqa: E402
from unittest import mock  # noqa: E402
from app import main  # noqa: E402
from app.main import COOKIE_CESTA, DIAS_CESTA, app  # noqa: E402
from app.main import mod_lote as main_lote  # noqa: E402
from app.ncm import consultar as consultar_ncm  # noqa: E402
from app.parser_cnpj import cnaes_de_texto_livre, ler_cartao  # noqa: E402

CARTAO_EXEMPLO = """
REPÚBLICA FEDERATIVA DO BRASIL
CADASTRO NACIONAL DA PESSOA JURÍDICA
NÚMERO DE INSCRIÇÃO
11.222.333/0001-81
MATRIZ
COMPROVANTE DE INSCRIÇÃO E DE SITUAÇÃO CADASTRAL
DATA DE ABERTURA
15/03/2010
NOME EMPRESARIAL
EMPRESA MODELO DE TECNOLOGIA LTDA
TÍTULO DO ESTABELECIMENTO (NOME DE FANTASIA)
MODELO TECH
PORTE
EPP
CÓDIGO E DESCRIÇÃO DA ATIVIDADE ECONÔMICA PRINCIPAL
62.01-5-01 - Desenvolvimento de programas de computador sob encomenda
CÓDIGO E DESCRIÇÃO DAS ATIVIDADES ECONÔMICAS SECUNDÁRIAS
62.09-1-00 - Suporte técnico, manutenção e outros serviços em tecnologia da
informação
47.51-2-01 - Comércio varejista especializado de equipamentos e suprimentos de
informática
CÓDIGO E DESCRIÇÃO DA NATUREZA JURÍDICA
206-2 - Sociedade Empresária Limitada
LOGRADOURO
AV EXEMPLO
MUNICÍPIO
GOIANIA
UF
GO
SITUAÇÃO CADASTRAL
ATIVA
"""


def cliente_logado(login: str = "admin", senha: str = "2026"):
    """Cliente de teste ja autenticado - o site exige login em todas as telas."""
    app.config["TESTING"] = True
    cliente = app.test_client()
    cliente.post("/entrar", data={"login": login, "senha": senha})
    return cliente


class TestLeituraCartao(unittest.TestCase):
    def setUp(self) -> None:
        self.cartao = ler_cartao(CARTAO_EXEMPLO)

    def test_identificacao(self):
        self.assertEqual(self.cartao.cnpj, "11.222.333/0001-81")
        self.assertEqual(self.cartao.nome_empresarial, "EMPRESA MODELO DE TECNOLOGIA LTDA")
        self.assertEqual(self.cartao.nome_fantasia, "MODELO TECH")
        self.assertEqual(self.cartao.matriz_filial, "MATRIZ")
        self.assertEqual(self.cartao.uf, "GO")

    def test_atividades(self):
        codigos = [a.cnae for a in self.cartao.atividades]
        self.assertEqual(codigos[0], "6201501")
        self.assertIn("6209100", codigos)
        self.assertIn("4751201", codigos)
        self.assertTrue(self.cartao.atividades[0].principal)
        self.assertFalse(self.cartao.atividades[1].principal)

    def test_cnpj_nao_vira_cnae(self):
        self.assertNotIn("1122233", [a.cnae for a in self.cartao.atividades])

    def test_entrada_manual(self):
        atividades = cnaes_de_texto_livre("62.01-5-01\n6202-3/00; 4711302")
        self.assertEqual([a.cnae for a in atividades], ["6201501", "6202300", "4711302"])


class TestCorrelacao(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cartao = ler_cartao(CARTAO_EXEMPLO)
        cls.resultados = correlacionar(cls.cartao.atividades)

    def test_servico_com_vinculo_oficial(self):
        ti = next(r for r in self.resultados if r["cnae"] == "6201501")
        self.assertEqual(ti["natureza"], "servico")
        itens = {i["item"] for i in ti["itens"]}
        self.assertIn("01.01", itens)
        item = next(i for i in ti["itens"] if i["item"] == "01.01")
        self.assertEqual(item["confianca"], "alta")
        variante = item["variantes"][0]
        self.assertTrue(variante["nbs"])
        self.assertTrue(variante["codigos_indop"])
        for codigo in variante["codigos_indop"]:
            self.assertRegex(codigo, r"^\d{6}$")
        self.assertTrue(all(i["tipo_operacao"] for i in variante["indops"]))
        self.assertRegex(variante["cclasstrib"], r"^\d{6}$")
        self.assertTrue(variante["cclasstrib_info"]["nome"])

    def test_item_com_multiplos_indop(self):
        """04.01 (medicina) admite atendimento presencial, nao presencial e a distancia."""
        variantes = base().anexo_por_item["04.01"]
        self.assertTrue(any(len(v["indops"]) > 1 for v in variantes))

    def test_comercio_vira_trilha_de_bens(self):
        comercio = next(r for r in self.resultados if r["cnae"] == "4751201")
        self.assertEqual(comercio["natureza"], "bens")
        self.assertTrue(comercio["bens"]["aplicavel"])
        self.assertIn("Não aplicável", comercio["bens"]["nbs"])
        self.assertEqual(comercio["bens"]["cclasstrib_padrao"]["cclasstrib"], "000001")
        self.assertTrue(comercio["bens"]["indops"])
        self.assertTrue(comercio["alertas"])

    def test_linhas_e_resumo(self):
        linhas = linhas_detalhe(self.resultados)
        self.assertTrue(linhas)
        obrigatorias = {"CNAE", "Item LC 116/03", "NBS", "indOP", "cClassTrib"}
        self.assertTrue(obrigatorias.issubset(linhas[0].keys()))
        r = resumo(self.resultados)
        self.assertEqual(r["cnaes"], 3)
        self.assertGreaterEqual(r["bens"], 1)

    def test_similaridade_gera_sugestao(self):
        from app.parser_cnpj import Atividade

        # CNAE de servico sem vinculo municipal conhecido
        alvo = next(
            (c["cnae"] for c in base().cnae
             if c["secao"] not in {"A", "B", "C", "G"}
             and c["cnae"] not in base().itens_por_cnae),
            None,
        )
        self.assertIsNotNone(alvo)
        registro = base().por_cnae[alvo]
        r = correlacionar([Atividade(alvo, registro["descricao"], True)])[0]
        self.assertIn(r["natureza"], {"servico_sugerido"})
        for item in r["itens"]:
            self.assertIn(item["confianca"], {"media", "baixa"})


class TestNotasNBS(unittest.TestCase):
    """Notas explicativas (NEBS) ligadas ao codigo NBS consultado."""

    def test_dataset_das_notas(self):
        self.assertGreater(len(base().nebs), 800)
        # todo item da NBS 2.0 alcanca alguma nota, por prefixo
        itens = [n["nbs"] for n in base().nbs if n["nivel"] == "item"]
        sem_nota = [c for c in itens if not base().notas_nbs(c)]
        self.assertEqual(sem_nota, [])

    def test_nota_do_item_e_do_nivel_superior(self):
        notas = base().notas_nbs("1.1502.10.00")
        self.assertTrue(notas)
        # a mais especifica vem primeiro
        self.assertEqual(notas[0]["nbs"], "1.1502.10")
        self.assertIn("Esta subposição inclui", notas[0]["texto"])
        self.assertIn("1.1502", [n["nbs"] for n in notas])

    def test_tela_da_nbs(self):
        cliente = cliente_logado()
        resposta = cliente.get("/nbs/1.1502.10.00")
        self.assertEqual(resposta.status_code, 200)
        corpo = resposta.get_data(as_text=True)
        self.assertIn("Esta subposição inclui", corpo)
        self.assertIn("Nota explicativa", corpo)
        self.assertIn("01.01", corpo)  # item da LC 116 correlacionado
        self.assertEqual(cliente.get("/nbs/9.9999.99.99").status_code, 404)

    def test_links_a_partir_do_cnae_e_da_busca(self):
        cliente = cliente_logado()
        resultado = cliente.post("/analisar", data={"cnaes": "6201-5/01"}).get_data(as_text=True)
        self.assertIn('class="link-nebs"', resultado)
        self.assertIn("/nbs/1.1502", resultado)

        busca = cliente.get("/consulta?tipo=nbs&q=1.1502").get_data(as_text=True)
        self.assertIn("/nbs/1.1502.10.00", busca)
        self.assertIn("com nota explicativa", busca)

    def test_nebs_alcancavel_por_quem_so_tem_o_cartao(self):
        try:
            auth.criar_usuario("so_cartao", "cartao2026", 50, rotinas=["cartao"])
            cliente = cliente_logado("so_cartao", "cartao2026")
            self.assertEqual(cliente.get("/nbs/1.1502.10.00").status_code, 200)
            # quem nao tem cartao nem tabelas continua bloqueado
            auth.criar_usuario("so_lote", "lote2026", 50, rotinas=["lote"])
            bloqueado = cliente_logado("so_lote", "lote2026").get("/nbs/1.1502.10.00")
            self.assertEqual(bloqueado.status_code, 403)
        finally:
            for login in ("so_cartao", "so_lote"):
                try:
                    auth.remover_usuario(login)
                except ValueError:
                    pass


class TestConsultaNCM(unittest.TestCase):
    def test_ncm_da_cesta_basica(self):
        """Arroz do Anexo I: aliquota zero via cClassTrib 200003."""
        r = consultar_ncm("1006.40.00")
        self.assertIsNotNone(r)
        self.assertEqual(r["ncm"], "10064000")
        self.assertTrue(r["vigente"])
        anexos = {x["anexo"] for x in r["regimes"]}
        self.assertIn("I", anexos)
        codigos = {c["cclasstrib"] for x in r["regimes"] for c in x["cclasstrib"]}
        self.assertIn("200003", codigos)
        self.assertEqual(r["padrao"]["cclasstrib"], "000001")
        self.assertTrue(r["indops"])

    def test_ncm_sem_regime_diferenciado(self):
        r = consultar_ncm("84713012")  # notebooks
        self.assertIsNotNone(r)
        self.assertEqual(r["regimes"], [])
        self.assertEqual(r["padrao"]["cst"], "000")

    def test_ncm_do_imposto_seletivo(self):
        r = consultar_ncm("87032310")  # automovel de passageiros
        self.assertTrue(r["regimes_seletivo"])
        self.assertTrue(any("Seletivo" in a for a in r["alertas"]))

    def test_excecao_expressa_do_anexo(self):
        """9018.11.00 entra pelo item 1.1 do Anexo XII e e excluido do item 1.3."""
        r = consultar_ncm("90181100")
        self.assertTrue(any(x["item"] == "1.1" for x in r["regimes"]))
        self.assertTrue(any(x["item"] == "1.3" for x in r["regimes_excluidos"]))

    def test_hierarquia_e_codigo_inexistente(self):
        r = consultar_ncm("1006")
        self.assertTrue(r["hierarquia"])
        self.assertTrue(any("8 dígitos" in a for a in r["alertas"]))
        self.assertIsNone(consultar_ncm("abc"))

    def test_linhas_para_exportacao(self):
        from app.ncm import linhas_detalhe as linhas_ncm

        linhas = linhas_ncm(consultar_ncm("04011010"))
        self.assertTrue(linhas)
        obrigatorias = {"NCM", "cClassTrib", "CST IBS/CBS", "indOP aplicáveis"}
        self.assertTrue(obrigatorias.issubset(linhas[0].keys()))
        self.assertTrue(any(l["cClassTrib"] == "200003" for l in linhas))


class TestApp(unittest.TestCase):
    def setUp(self) -> None:
        self.cliente = cliente_logado()

    def test_pagina_inicial(self):
        self.assertEqual(self.cliente.get("/").status_code, 200)

    def test_fluxo_manual_e_downloads(self):
        resposta = self.cliente.post("/analisar", data={"cnaes": "62.01-5-01\n4751-2/01"})
        self.assertEqual(resposta.status_code, 200)
        corpo = resposta.get_data(as_text=True)
        self.assertIn("6201-5/01", corpo)
        self.assertIn("cClassTrib", corpo)

        token = corpo.split("/download/")[1].split("/")[0]
        for formato, assinatura in (("xlsx", b"PK"), ("csv", b"CNAE"), ("json", b"{")):
            arq = self.cliente.get(f"/download/{token}/{formato}")
            self.assertEqual(arq.status_code, 200, formato)
            inicio = arq.data[:16].lstrip(b"\xef\xbb\xbf")
            self.assertTrue(inicio.startswith(assinatura), f"{formato}: {inicio!r}")

    def test_analise_sem_dados(self):
        self.assertEqual(self.cliente.post("/analisar", data={"cnaes": ""}).status_code, 400)

    def test_rotas_de_ncm(self):
        self.assertEqual(self.cliente.get("/ncm").status_code, 200)

        lista = self.cliente.get("/ncm?q=arroz")
        self.assertEqual(lista.status_code, 200)
        self.assertIn("10.06", lista.get_data(as_text=True))

        detalhe = self.cliente.get("/ncm?q=1006.40.00")
        corpo = detalhe.get_data(as_text=True)
        self.assertEqual(detalhe.status_code, 200)
        self.assertIn("200003", corpo)
        self.assertIn("010101", corpo)

        token = corpo.split("/download-ncm/")[1].split("/")[0]
        for formato, assinatura in (("xlsx", b"PK"), ("csv", b"NCM"), ("json", b"{")):
            arq = self.cliente.get(f"/download-ncm/{token}/{formato}")
            self.assertEqual(arq.status_code, 200, formato)
            inicio = arq.data[:16].lstrip(b"\xef\xbb\xbf")
            self.assertTrue(inicio.startswith(assinatura), f"{formato}: {inicio!r}")

        self.assertEqual(self.cliente.get("/ncm/99999999").status_code, 404)
        self.assertEqual(self.cliente.get("/consulta?tipo=ncm&q=arroz").status_code, 200)

    def test_consulta_e_fontes(self):
        self.assertEqual(self.cliente.get("/consulta?tipo=nbs&q=hospedagem").status_code, 200)
        self.assertEqual(self.cliente.get("/fontes").status_code, 200)
        self.assertEqual(self.cliente.get("/cnae/6201501").status_code, 200)

    def test_apresentacao_usa_numeros_dos_datasets(self):
        resposta = self.cliente.get("/apresentacao")
        self.assertEqual(resposta.status_code, 200)
        corpo = resposta.get_data(as_text=True)
        est = base().estatisticas()
        # os numeros da pagina vem dos datasets, nao do texto fixo
        self.assertIn(f"{est['ncm']:,}".replace(",", "."), corpo)
        self.assertIn(str(est["cclasstrib"]), corpo)
        self.assertIn(f"{est['fontes']} documentos", corpo)
        # a apresentacao fica acessivel pelo menu de todas as telas
        self.assertIn("/apresentacao", self.cliente.get("/").get_data(as_text=True))


class TestAcesso(unittest.TestCase):
    """Login, papeis e cota de consultas."""

    def setUp(self) -> None:
        app.config["TESTING"] = True
        self.cliente = app.test_client()
        auth.zerar()

    def tearDown(self) -> None:
        auth.zerar()

    def test_sem_login_redireciona_guardando_o_destino(self):
        resposta = self.cliente.get("/ncm")
        self.assertEqual(resposta.status_code, 302)
        self.assertIn("/entrar", resposta.headers["Location"])
        self.assertIn("proxima", resposta.headers["Location"])
        self.assertEqual(self.cliente.get("/entrar").status_code, 200)

    def test_credenciais(self):
        self.assertIsNone(auth.autenticar("admin", "senha errada"))
        self.assertIsNone(auth.autenticar("inexistente", "2026"))
        for login, senha, papel in (
            ("admin", "2026", "administrador"),
            ("Teste", "123", "teste"),
            ("Cliente", "Cliente", "cliente"),
        ):
            usuario = auth.autenticar(login, senha)
            self.assertIsNotNone(usuario, login)
            self.assertEqual(usuario["papel"], papel)
        # o login nao diferencia maiusculas, a senha sim
        self.assertIsNotNone(auth.autenticar("ADMIN", "2026"))
        self.assertIsNone(auth.autenticar("admin", "2026 "))

    def test_senha_invalida_na_tela(self):
        resposta = self.cliente.post("/entrar", data={"login": "admin", "senha": "x"})
        self.assertEqual(resposta.status_code, 401)
        self.assertIn("inválidos", resposta.get_data(as_text=True))

    def test_painel_de_usuarios_e_do_administrador(self):
        self.assertEqual(cliente_logado("admin", "2026").get("/usuarios").status_code, 200)
        self.assertEqual(cliente_logado("Cliente", "Cliente").get("/usuarios").status_code, 403)
        self.assertEqual(cliente_logado("Teste", "123").get("/usuarios").status_code, 403)

    def test_usuarios_sem_limite(self):
        for login, senha in (("admin", "2026"), ("Cliente", "Cliente")):
            cliente = cliente_logado(login, senha)
            for _ in range(12):
                self.assertEqual(cliente.get("/ncm/10064000").status_code, 200)
            self.assertIsNone(auth.restante(login))

    def test_usuario_teste_para_na_decima_consulta(self):
        cliente = cliente_logado("Teste", "123")
        for numero in range(1, 11):
            self.assertEqual(cliente.get("/ncm/10064000").status_code, 200, numero)
            self.assertEqual(auth.restante("Teste"), 10 - numero)

        bloqueada = cliente.get("/ncm/10064000")
        self.assertEqual(bloqueada.status_code, 403)
        self.assertIn("Limite de consultas", bloqueada.get_data(as_text=True))
        self.assertEqual(cliente.post("/analisar", data={"cnaes": "6201-5/01"}).status_code, 403)

        # navegar, buscar e ver a cesta continuam liberados
        for rota in ("/", "/consulta?tipo=nbs&q=hospedagem", "/cesta", "/fontes"):
            self.assertEqual(cliente.get(rota).status_code, 200, rota)

    def test_consulta_que_falha_nao_consome_cota(self):
        cliente = cliente_logado("Teste", "123")
        self.assertEqual(cliente.post("/ncm/lote", data={"ncms": "nada aqui"}).status_code, 400)
        self.assertEqual(auth.restante("Teste"), 10)

    def test_administrador_zera_a_contagem(self):
        cliente_logado("Teste", "123").get("/ncm/10064000")
        self.assertEqual(auth.consumo("Teste"), 1)
        admin = cliente_logado("admin", "2026")
        self.assertEqual(admin.post("/usuarios/zerar/Teste", follow_redirects=True).status_code, 200)
        self.assertEqual(auth.consumo("Teste"), 0)

    def test_sair_encerra_a_sessao(self):
        cliente = cliente_logado("Cliente", "Cliente")
        self.assertEqual(cliente.get("/").status_code, 200)
        cliente.get("/sair")
        self.assertEqual(cliente.get("/").status_code, 302)


class TestGestaoDeUsuarios(unittest.TestCase):
    """Criacao de usuarios pelo administrador, com cota multipla de 50."""

    def setUp(self) -> None:
        app.config["TESTING"] = True
        self.admin = cliente_logado("admin", "2026")
        self._criados: list[str] = []

    def tearDown(self) -> None:
        for login in self._criados:
            try:
                auth.remover_usuario(login)
            except ValueError:
                pass
        auth.zerar()

    def _criar(self, login, senha="segredo123", limite="100", rotinas=None, **extra):
        self._criados.append(login)
        dados = {"login": login, "senha": senha, "limite": limite, **extra}
        dados["rotinas"] = rotinas if rotinas is not None else list(auth.ROTINAS)
        return self.admin.post("/usuarios/criar", data=dados, follow_redirects=True)

    def test_cria_com_cota_multipla_de_50(self):
        resposta = self._criar("escritorio_alfa", limite="150", nome="Escritório Alfa")
        self.assertEqual(resposta.status_code, 200)
        self.assertIn("escritorio_alfa", resposta.get_data(as_text=True))
        usuario = auth.obter("escritorio_alfa")
        self.assertEqual(usuario["limite"], 150)
        self.assertEqual(usuario["papel"], "cliente")

    def test_cria_ilimitado(self):
        self._criar("parceiro_x", limite="ilimitado")
        self.assertIsNone(auth.obter("parceiro_x")["limite"])
        self.assertIsNone(auth.restante("parceiro_x"))

    def test_recusa_cota_fora_do_multiplo(self):
        resposta = self._criar("qualquer", limite="75")
        self.assertEqual(resposta.status_code, 400)
        self.assertIn("múltipla de 50", resposta.get_data(as_text=True))
        self.assertIsNone(auth.obter("qualquer"))

    def test_recusa_login_duplicado_espaco_e_senha_curta(self):
        self._criar("repetido")
        for dados, trecho in (
            ({"login": "repetido", "senha": "outra123", "limite": "50"}, "Já existe"),
            ({"login": "com espaco", "senha": "senha123", "limite": "50"}, "sem espaços"),
            ({"login": "curto", "senha": "a", "limite": "50"}, "ao menos"),
            ({"login": "admin", "senha": "senha123", "limite": "50"}, "Já existe"),
        ):
            resposta = self.admin.post("/usuarios/criar", data=dados)
            self.assertEqual(resposta.status_code, 400, dados["login"])
            self.assertIn(trecho, resposta.get_data(as_text=True))

    def test_usuario_criado_entra_e_respeita_a_cota(self):
        self._criar("cliente_novo", senha="novo2026", limite="50")
        cliente = cliente_logado("cliente_novo", "novo2026")
        self.assertEqual(cliente.get("/").status_code, 200)
        self.assertEqual(cliente.get("/usuarios").status_code, 403)  # nao e administrador

        self.assertEqual(cliente.get("/ncm/10064000").status_code, 200)
        self.assertEqual(auth.restante("cliente_novo"), 49)

        for _ in range(49):
            auth.registrar_consulta("cliente_novo")
        self.assertFalse(auth.pode_consultar("cliente_novo"))
        self.assertEqual(cliente.get("/ncm/10064000").status_code, 403)

    def test_persistencia_em_disco(self):
        self._criar("persistente", limite="200")
        # simula um reinicio: esquece o que esta em memoria e recarrega do arquivo
        auth.USUARIOS.pop("persistente")
        auth._USUARIOS_CARREGADOS = False
        self.assertEqual(auth.obter("persistente")["limite"], 200)

    def test_edicao_de_nome_cota_e_rotinas(self):
        self._criar("editavel", senha="edita2026", limite="100", rotinas=["ncm", "lote"])
        self.assertEqual(self.admin.get("/usuarios/editar/editavel").status_code, 200)

        resposta = self.admin.post(
            "/usuarios/editar/editavel",
            data={"nome": "Escritório Beta", "senha": "", "limite": "250",
                  "rotinas": ["ncm", "lote", "cesta"]},
            follow_redirects=True,
        )
        self.assertEqual(resposta.status_code, 200)
        usuario = auth.obter("editavel")
        self.assertEqual(usuario["nome"], "Escritório Beta")
        self.assertEqual(usuario["limite"], 250)
        self.assertEqual(usuario["rotinas"], ["ncm", "lote", "cesta"])
        # senha em branco mantem a atual
        self.assertIsNotNone(auth.autenticar("editavel", "edita2026"))

    def test_edicao_troca_a_senha(self):
        self._criar("troca_senha", senha="antiga123", limite="50", rotinas=["ncm"])
        self.admin.post(
            "/usuarios/editar/troca_senha",
            data={"nome": "", "senha": "nova12345", "limite": "50", "rotinas": ["ncm"]},
            follow_redirects=True,
        )
        self.assertIsNotNone(auth.autenticar("troca_senha", "nova12345"))
        self.assertIsNone(auth.autenticar("troca_senha", "antiga123"))

    def test_edicao_valida_cota_e_rotinas(self):
        self._criar("valida", senha="valida123", limite="50", rotinas=["ncm"])
        fora_do_multiplo = self.admin.post(
            "/usuarios/editar/valida", data={"limite": "75", "rotinas": ["ncm"]}
        )
        self.assertEqual(fora_do_multiplo.status_code, 400)
        self.assertIn("múltipla de 50", fora_do_multiplo.get_data(as_text=True))

        sem_rotina = self.admin.post("/usuarios/editar/valida", data={"limite": "50"})
        self.assertEqual(sem_rotina.status_code, 400)
        self.assertIn("ao menos uma rotina", sem_rotina.get_data(as_text=True))
        # nada mudou
        self.assertEqual(auth.obter("valida")["limite"], 50)

    def test_usuario_de_fabrica_nao_e_editavel(self):
        tela = self.admin.get("/usuarios/editar/Teste")
        self.assertEqual(tela.status_code, 200)
        self.assertIn("fixo do sistema", tela.get_data(as_text=True))

        salvar = self.admin.post(
            "/usuarios/editar/Teste", data={"limite": "50", "rotinas": ["ncm"]}
        )
        self.assertEqual(salvar.status_code, 400)
        self.assertEqual(auth.obter("Teste")["limite"], auth.LIMITE_TESTE)

    def test_edicao_persiste_em_disco(self):
        self._criar("persiste_edicao", senha="persiste1", limite="50", rotinas=["ncm"])
        self.admin.post(
            "/usuarios/editar/persiste_edicao",
            data={"nome": "Depois", "senha": "", "limite": "300", "rotinas": ["cesta"]},
            follow_redirects=True,
        )
        auth.USUARIOS.pop("persiste_edicao")
        auth._USUARIOS_CARREGADOS = False
        usuario = auth.obter("persiste_edicao")
        self.assertEqual(usuario["limite"], 300)
        self.assertEqual(usuario["rotinas"], ["cesta"])

    def test_somente_administrador_edita(self):
        self._criar("alvo_edicao", senha="alvo1234", limite="50", rotinas=["ncm"])
        for login, senha in (("Cliente", "Cliente"), ("Teste", "123")):
            cliente = cliente_logado(login, senha)
            self.assertEqual(cliente.get("/usuarios/editar/alvo_edicao").status_code, 403)
            self.assertEqual(
                cliente.post("/usuarios/editar/alvo_edicao",
                             data={"limite": "500", "rotinas": ["ncm"]}).status_code,
                403,
            )
        self.assertEqual(auth.obter("alvo_edicao")["limite"], 50)

    def test_remocao(self):
        self._criar("temporario")
        self.assertEqual(
            self.admin.post("/usuarios/remover/temporario", follow_redirects=True).status_code,
            200,
        )
        self.assertIsNone(auth.obter("temporario"))
        # os usuarios de fabrica nao podem ser removidos
        self.assertEqual(self.admin.post("/usuarios/remover/admin").status_code, 400)
        self.assertIsNotNone(auth.obter("admin"))

    def test_cria_com_rotinas_selecionadas(self):
        self._criar("parcial", senha="parcial2026", limite="100",
                    rotinas=["ncm", "lote"])
        self.assertEqual(auth.obter("parcial")["rotinas"], ["ncm", "lote"])
        # marcar todas equivale a acesso total (rotinas = None)
        self._criar("completo", senha="completo2026", limite="50",
                    rotinas=list(auth.ROTINAS))
        self.assertIsNone(auth.obter("completo")["rotinas"])

    def test_recusa_usuario_sem_nenhuma_rotina(self):
        resposta = self.admin.post(
            "/usuarios/criar",
            data={"login": "sem_rotina", "senha": "senha123", "limite": "50"},
        )
        self.assertEqual(resposta.status_code, 400)
        self.assertIn("ao menos uma rotina", resposta.get_data(as_text=True))
        self.assertIsNone(auth.obter("sem_rotina"))

    def test_rotina_nao_liberada_e_bloqueada(self):
        self._criar("so_ncm", senha="ncm2026", limite="100", rotinas=["ncm", "lote"])
        cliente = cliente_logado("so_ncm", "ncm2026")

        for rota in ("/ncm", "/ncm/lote", "/ncm/10064000"):
            self.assertEqual(cliente.get(rota).status_code, 200, rota)

        for rota in ("/cesta", "/consulta", "/fontes", "/apresentacao", "/cnae/6201501"):
            resposta = cliente.get(rota)
            self.assertEqual(resposta.status_code, 403, rota)
            self.assertIn("Rotina não liberada", resposta.get_data(as_text=True))

        # a tela inicial nao liberada leva para a primeira rotina disponivel
        inicial = cliente.get("/")
        self.assertEqual(inicial.status_code, 302)
        self.assertTrue(inicial.headers["Location"].endswith("/ncm"))

    def test_menu_mostra_apenas_o_que_esta_liberado(self):
        self._criar("menu_curto", senha="menu2026", limite="50", rotinas=["ncm"])
        pagina = cliente_logado("menu_curto", "menu2026").get("/ncm").get_data(as_text=True)
        self.assertIn(">Consulta por NCM<", pagina)
        self.assertNotIn("Análise do cartão CNPJ", pagina)
        self.assertNotIn("link-cesta", pagina)

    def test_login_leva_a_primeira_rotina_liberada(self):
        self._criar("entra_no_lote", senha="lote2026", limite="50", rotinas=["lote", "cesta"])
        cliente = app.test_client()
        resposta = cliente.post(
            "/entrar", data={"login": "entra_no_lote", "senha": "lote2026"}
        )
        self.assertTrue(resposta.headers["Location"].endswith("/ncm/lote"))

    def test_usuarios_de_fabrica_acessam_tudo(self):
        for login, senha in (("admin", "2026"), ("Cliente", "Cliente"), ("Teste", "123")):
            cliente = cliente_logado(login, senha)
            for rota in ("/", "/ncm", "/ncm/lote", "/cesta", "/consulta", "/fontes"):
                self.assertEqual(cliente.get(rota).status_code, 200, f"{login} {rota}")

    def test_apenas_administrador_gerencia(self):
        for login, senha in (("Cliente", "Cliente"), ("Teste", "123")):
            cliente = cliente_logado(login, senha)
            self.assertEqual(cliente.get("/usuarios").status_code, 403)
            self.assertEqual(
                cliente.post("/usuarios/criar",
                             data={"login": "invasor", "senha": "123456", "limite": "50"}
                             ).status_code,
                403,
            )
        self.assertIsNone(auth.obter("invasor"))


class TestIdentidadeSupabase(unittest.TestCase):
    """O uuid da conta na plataforma que cada usuario representa no catalogo."""

    UUID = "3f2b1c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"

    def setUp(self) -> None:
        app.config["TESTING"] = True
        self.admin = cliente_logado("admin", "2026")
        self._criados: list[str] = []
        self._ambiente = {v: os.environ.get(v)
                          for v in ("RTC_SUPABASE_UID_ADMIN", "RTC_SUPABASE_UID_TESTE")}

    def tearDown(self) -> None:
        for login in self._criados:
            try:
                auth.remover_usuario(login)
            except ValueError:
                pass
        for variavel, valor in self._ambiente.items():
            if valor is None:
                os.environ.pop(variavel, None)
            else:
                os.environ[variavel] = valor
        auth.zerar()

    def _criar(self, login, **extra):
        self._criados.append(login)
        dados = {"login": login, "senha": "segredo123", "limite": "100",
                 "rotinas": list(auth.ROTINAS), **extra}
        return self.admin.post("/usuarios/criar", data=dados, follow_redirects=True)

    def test_usuario_nasce_sem_identidade(self):
        self._criar("sem_catalogo")
        self.assertEqual(auth.obter("sem_catalogo")["supabase_user_id"], "")
        self.assertEqual(auth.identidade("sem_catalogo"), "")

    def test_grava_e_devolve_o_uuid_informado(self):
        resposta = self._criar("com_catalogo", supabase_user_id=self.UUID)
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(auth.obter("com_catalogo")["supabase_user_id"], self.UUID)
        self.assertEqual(auth.identidade("com_catalogo"), self.UUID)

    def test_recusa_uuid_malformado_e_nao_cria_o_usuario(self):
        resposta = self._criar("torto", supabase_user_id="nao-e-uuid")
        self.assertEqual(resposta.status_code, 400)
        self.assertIn("uuid", resposta.get_data(as_text=True))
        self.assertIsNone(auth.obter("torto"))

    def test_normaliza_maiusculas_e_espacos(self):
        self._criar("normaliza", supabase_user_id=f"  {self.UUID.upper()}  ")
        self.assertEqual(auth.obter("normaliza")["supabase_user_id"], self.UUID)

    def test_edicao_define_e_apaga_a_identidade(self):
        self._criar("editavel")
        self.admin.post("/usuarios/editar/editavel",
                        data={"nome": "Editável", "senha": "", "limite": "100",
                              "rotinas": list(auth.ROTINAS),
                              "supabase_user_id": self.UUID},
                        follow_redirects=True)
        self.assertEqual(auth.identidade("editavel"), self.UUID)

        self.admin.post("/usuarios/editar/editavel",
                        data={"nome": "Editável", "senha": "", "limite": "100",
                              "rotinas": list(auth.ROTINAS),
                              "supabase_user_id": ""},
                        follow_redirects=True)
        self.assertEqual(auth.identidade("editavel"), "")

    def test_edicao_recusa_uuid_malformado_e_mantem_o_anterior(self):
        self._criar("preserva", supabase_user_id=self.UUID)
        resposta = self.admin.post("/usuarios/editar/preserva",
                                   data={"nome": "Preserva", "senha": "", "limite": "100",
                                         "rotinas": list(auth.ROTINAS),
                                         "supabase_user_id": "12345"})
        self.assertEqual(resposta.status_code, 400)
        self.assertEqual(auth.identidade("preserva"), self.UUID)

    def test_variavel_de_ambiente_manda_no_usuario_de_fabrica(self):
        self.assertEqual(auth.identidade("admin"), "")
        os.environ["RTC_SUPABASE_UID_ADMIN"] = self.UUID
        self.assertEqual(auth.identidade("admin"), self.UUID)
        self.assertEqual(auth.obter("admin")["supabase_user_id"], self.UUID)

    def test_variavel_de_ambiente_invalida_nao_vira_identidade(self):
        os.environ["RTC_SUPABASE_UID_TESTE"] = "isto-nao-e-uuid"
        self.assertEqual(auth.identidade("Teste"), "")

    def test_o_uuid_nunca_sai_junto_com_o_hash_da_senha(self):
        self._criar("discreto", supabase_user_id=self.UUID)
        for registro in (auth.obter("discreto"),
                         auth.autenticar("discreto", "segredo123")):
            self.assertNotIn("hash", registro)
            self.assertNotIn("env", registro)
            self.assertNotIn("env_uid", registro)
            self.assertEqual(registro["supabase_user_id"], self.UUID)

    def test_painel_marca_quem_tem_identidade(self):
        self._criar("marcado", supabase_user_id=self.UUID)
        self._criar("nao_marcado")
        painel = {l["login"]: l["supabase_user_id"] for l in auth.painel()}
        self.assertEqual(painel["marcado"], self.UUID)
        self.assertEqual(painel["nao_marcado"], "")
        pagina = self.admin.get("/usuarios").get_data(as_text=True)
        self.assertIn(self.UUID, pagina)

    def test_identidade_sobrevive_ao_recarregar_do_armazenamento(self):
        self._criar("perene_catalogo", supabase_user_id=self.UUID)
        auth.recarregar()
        self.assertEqual(auth.identidade("perene_catalogo"), self.UUID)


class ArmazemFalso:
    """Destino de teste persistente: os documentos JSON ficam so na memoria.

    Imita um destino externo (banco) tambem no trabalho em andamento: grava e
    devolve passando por JSON, nunca o mesmo objeto. E isso que reproduz a
    hospedagem sem servidor - a requisicao seguinte recebe uma copia vinda do
    destino, e nao o dicionario que ficou na memoria da instancia anterior.
    O teto e o prazo de cada colecao sao do banco (ver `CursorFalso`).
    """

    persistente = True
    destino = "memória"
    detalhe = "teste"

    def __init__(self) -> None:
        self.dados: dict[str, dict] = {}
        self.trabalho: dict[tuple[str, str], str] = {}
        self.erro = ""

    def ler(self, chave):
        return self.dados.get(chave)

    def gravar(self, chave, dados):
        self.dados[chave] = dados
        return True

    def ler_trabalho(self, colecao, chave):
        bruto = self.trabalho.get((colecao, chave))
        return None if bruto is None else json.loads(bruto)

    def gravar_trabalho(self, colecao, chave, dados):
        assert colecao in armazenamento.TRABALHO, colecao  # teto e prazo definidos
        self.trabalho[(colecao, chave)] = json.dumps(dados, ensure_ascii=False)
        return True

    def remover_trabalho(self, colecao, chave):
        self.trabalho.pop((colecao, chave), None)


class TestPGDAS(unittest.TestCase):
    """Rotina de importacao da declaracao PGDAS-D.

    A leitura do PDF acontece no navegador; ao servidor cabem a permissao da
    rotina, o debito de uma consulta por declaracao e servir a ferramenta
    intacta, sem passar pelo Jinja.
    """

    def setUp(self) -> None:
        app.config["TESTING"] = True
        self.admin = cliente_logado("admin", "2026")
        self._criados: list[str] = []

    def tearDown(self) -> None:
        for login in self._criados:
            try:
                auth.remover_usuario(login)
            except ValueError:
                pass
        auth.zerar()

    def _cliente(self, login: str, rotinas, limite="50"):
        self._criados.append(login)
        auth.criar_usuario(login, "senha123", limite, rotinas=rotinas)
        return cliente_logado(login, "senha123")

    def test_tela_traz_o_quadro_e_o_aviso_de_privacidade(self):
        resposta = self.admin.get("/pgdas")
        self.assertEqual(resposta.status_code, 200)
        html = resposta.get_data(as_text=True)
        self.assertIn('id="quadro-pgdas"', html)
        self.assertIn("/pgdas/ferramenta", html)
        self.assertIn("lido no seu navegador", html)
        self.assertIn(">PGDAS-D</a>", html)  # entrada no menu

    def test_ferramenta_vem_inteira_e_com_a_integracao(self):
        resposta = self.admin.get("/pgdas/ferramenta")
        self.assertEqual(resposta.status_code, 200)
        html = resposta.get_data(as_text=True)

        # a ferramenta original, byte a byte ate o </body>
        original = mod_pgdas._original()
        self.assertIn(original[:2000], html)
        self.assertIn("pdfjsLib", html)
        self.assertIn("Anexo III", html)

        # e o script de integracao, antes do fechamento do body
        self.assertIn("/pgdas/registrar", html)
        self.assertIn("altura-pgdas", html)
        self.assertLess(html.rfind("altura-pgdas"), html.rfind("</body>"))

        # a regra `body { min-height: 100vh }` da ferramenta e neutralizada dentro
        # do quadro: sem isso, medir o corpo para redimensiona-lo vira um laco
        self.assertIn("min-height:0!important", html)
        self.assertIn("window.parent !== window", html)

    def test_cada_declaracao_debita_uma_consulta(self):
        cliente = self._cliente("cliente_pgdas", ["pgdas"])
        for restante in (49, 48, 47):
            resposta = cliente.post("/pgdas/registrar")
            self.assertEqual(resposta.status_code, 200)
            self.assertEqual(resposta.get_json()["restante"], restante)
        self.assertEqual(auth.consumo("cliente_pgdas"), 3)

    def test_sem_cota_a_leitura_nao_comeca(self):
        cliente = self._cliente("cota_curta", ["pgdas"])
        auth.registrar_consulta("cota_curta", 50)
        # 403 antes de qualquer leitura: a ferramenta so abre o PDF se passar aqui
        self.assertEqual(cliente.post("/pgdas/registrar").status_code, 403)

    def test_rotina_nao_liberada_bloqueia_todas_as_rotas(self):
        cliente = self._cliente("sem_pgdas", ["ncm"])
        self.assertEqual(cliente.get("/pgdas").status_code, 403)
        self.assertEqual(cliente.get("/pgdas/ferramenta").status_code, 403)
        self.assertEqual(cliente.post("/pgdas/registrar").status_code, 403)
        self.assertNotIn(">PGDAS-D</a>", cliente.get("/ncm").get_data(as_text=True))

    def test_exige_login(self):
        anonimo = app.test_client()
        self.assertEqual(anonimo.get("/pgdas").status_code, 302)
        self.assertEqual(anonimo.get("/pgdas/ferramenta").status_code, 302)


class CursorFalso:
    """Executa, em memoria, os comandos usados pelo ArmazemPostgres.

    Sao duas tabelas: `rtc_estado` (cadastro e cota, uma linha por chave) e
    `rtc_trabalho` (trabalho em andamento, uma linha por colecao + chave, com
    teto e prazo). A ordem de insercao do dicionario faz o papel de
    `atualizado_em`: o ultimo gravado e o mais novo.
    """

    def __init__(self, banco: dict):
        self.banco = banco
        banco.setdefault("trabalho", {})
        self._resposta = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, sql, parametros=()):
        self.banco["sql"].append(sql)
        if "rtc_trabalho" in sql:
            self._trabalho(sql, parametros)
        elif sql.startswith("SELECT"):
            valor = self.banco["linhas"].get(parametros[0])
            self._resposta = (valor,) if valor is not None else None
        elif sql.startswith("INSERT"):
            self.banco["linhas"][parametros[0]] = parametros[1]

    def _trabalho(self, sql, parametros):
        itens = self.banco["trabalho"]
        if sql.startswith("CREATE"):
            return
        if sql.startswith("SELECT"):
            valor = itens.get((parametros[0], parametros[1]))
            self._resposta = (valor,) if valor is not None else None
        elif sql.startswith("INSERT"):
            colecao, chave, valor = parametros
            itens.pop((colecao, chave), None)  # o upsert renova o atualizado_em
            itens[(colecao, chave)] = valor
        elif "chave = %s" in sql:
            itens.pop((parametros[0], parametros[1]), None)
        elif "atualizado_em <" in sql:
            pass  # nada vence durante o teste: ele nao viaja no tempo
        elif "chave NOT IN" in sql:
            colecao, _, limite = parametros
            da_colecao = [c for c in itens if c[0] == colecao]
            for chave in da_colecao[: max(len(da_colecao) - limite, 0)]:
                del itens[chave]
        else:  # pragma: no cover - comando novo sem imitacao aqui
            raise AssertionError(f"comando nao previsto no cursor falso: {sql}")

    def fetchone(self):
        return self._resposta


class ConexaoFalsa:
    """Imita o minimo do driver: cursor de contexto, commit e close."""

    def __init__(self, banco: dict, url: str):
        self.banco = banco
        banco["urls"].append(url)

    def cursor(self):
        return CursorFalso(self.banco)

    def commit(self):
        self.banco["commits"] += 1

    def close(self):
        self.banco["fechadas"] += 1


class TestSchemaDoEstado(unittest.TestCase):
    """O schema sai do nome da tabela, nao de um parametro de sessao."""

    def setUp(self) -> None:
        antes = os.environ.get("RTC_SCHEMA")
        if antes is None:
            self.addCleanup(os.environ.pop, "RTC_SCHEMA", None)
        else:
            self.addCleanup(os.environ.__setitem__, "RTC_SCHEMA", antes)
        os.environ.pop("RTC_SCHEMA", None)

    def _armazem(self, url):
        """ArmazemPostgres sem banco: so o que ele monta antes de falar com ele."""
        armazem = armazenamento.ArmazemPostgres.__new__(
            armazenamento.ArmazemPostgres)
        armazem.esquema = armazenamento._esquema(url)
        armazem._tabela = armazem._qualifica(armazenamento.TABELA)
        armazem._trabalho = armazem._qualifica(armazenamento.TABELA_TRABALHO)
        return armazem

    def test_schema_vem_do_options_que_a_url_ja_traz(self):
        """Quem ja configurou a URI nao precisa mexer em nada."""
        a = self._armazem(
            "postgresql://u:s@host:5432/postgres?options=-csearch_path%3Drtc")
        self.assertEqual(a.esquema, "rtc")
        self.assertEqual(a._tabela, "rtc.rtc_estado")
        self.assertEqual(a._trabalho, "rtc.rtc_trabalho")

    def test_sem_schema_nenhum_as_tabelas_ficam_como_sempre(self):
        """Postgres comum, sem schema proprio: vale o search_path da conexao."""
        a = self._armazem("postgresql://u:s@host:5432/base")
        self.assertEqual(a.esquema, "")
        self.assertEqual(a._tabela, armazenamento.TABELA)
        self.assertEqual(a._trabalho, armazenamento.TABELA_TRABALHO)

    def test_rtc_schema_tem_a_ultima_palavra(self):
        os.environ["RTC_SCHEMA"] = "outro"
        a = self._armazem("postgresql://u:s@h/d?options=-csearch_path%3Drtc")
        self.assertEqual(a._tabela, "outro.rtc_estado")

    def test_nome_de_schema_estranho_e_recusado(self):
        """O nome entra em SQL por interpolacao: barrar e o unico jeito."""
        os.environ["RTC_SCHEMA"] = "rtc; drop table rtc_estado; --"
        with self.assertRaises(RuntimeError) as erro:
            armazenamento._esquema("postgresql://u:s@h/d")
        self.assertIn("inválido", str(erro.exception))

    def test_o_indice_nao_leva_schema_no_proprio_nome(self):
        """`CREATE INDEX rtc.nome ON ...` nao e SQL valido."""
        fonte = pathlib.Path(armazenamento.__file__).read_text(encoding="utf-8")
        self.assertIn('CREATE INDEX IF NOT EXISTS {TABELA_TRABALHO}_idade', fonte)
        self.assertIn('f" ON {self._trabalho} (colecao, atualizado_em)"', fonte)

    def test_nenhuma_consulta_ficou_com_o_nome_cru(self):
        """Uma que escapasse iria para o schema errado, so em producao."""
        fonte = pathlib.Path(armazenamento.__file__).read_text(encoding="utf-8")
        crus = [l.strip() for l in fonte.splitlines()
                if "{TABELA" in l and "_idade" not in l]
        self.assertEqual(crus, [], f"consulta sem schema: {crus}")


class TestConexaoDoEstado(unittest.TestCase):
    """O estado atravessa o pooler, e o pooler tem regras."""

    def test_psycopg3_conecta_sem_prepared_statement(self):
        """Transaction mode nao aceita prepared statement.

        O psycopg 3 so comeca a prepara-los depois de algumas execucoes da
        mesma consulta, entao sem isto o erro nao apareceria no primeiro
        acesso: apareceria sob uso, intermitente e dificil de ligar a causa.
        """
        vistos = {}

        class PsycopgFalso:
            @staticmethod
            def connect(url, **opcoes):
                vistos["url"] = url
                vistos["opcoes"] = opcoes
                return "conexao"

        sys.modules["psycopg"] = PsycopgFalso
        self.addCleanup(sys.modules.pop, "psycopg", None)

        conectar = armazenamento._conectar()
        self.assertEqual(conectar("postgresql://host/base"), "conexao")
        self.assertIn("prepare_threshold", vistos["opcoes"])
        self.assertIsNone(vistos["opcoes"]["prepare_threshold"])

    def test_catalogo_e_estado_combinam_nesse_ponto(self):
        """Os dois falam com o mesmo pooler; divergir aqui seria pegadinha."""
        vistos = {}

        class PsycopgFalso:
            class rows:
                dict_row = staticmethod(lambda c: c)

            @staticmethod
            def connect(url, **opcoes):
                vistos["opcoes"] = opcoes
                return "conexao"

        sys.modules["psycopg"] = PsycopgFalso
        sys.modules["psycopg.rows"] = PsycopgFalso.rows
        self.addCleanup(sys.modules.pop, "psycopg", None)
        self.addCleanup(sys.modules.pop, "psycopg.rows", None)

        antes = os.environ.get("RTC_CATALOGO_URL")
        os.environ["RTC_CATALOGO_URL"] = "postgresql://host/base"
        if antes is None:
            self.addCleanup(os.environ.pop, "RTC_CATALOGO_URL", None)
        else:
            self.addCleanup(os.environ.__setitem__, "RTC_CATALOGO_URL", antes)

        self.assertEqual(catalogo._abrir(), "conexao")
        self.assertIsNone(vistos["opcoes"]["prepare_threshold"])


class TestArmazenamento(unittest.TestCase):
    """Cadastro e cota precisam sobreviver ao reinicio do processo (host efemero)."""

    def setUp(self) -> None:
        self._criados: list[str] = []

    def tearDown(self) -> None:
        for login in self._criados:
            try:
                auth.remover_usuario(login)
            except ValueError:
                pass
        auth.zerar()
        armazenamento.redefinir()  # volta ao destino definido pelo ambiente
        auth.recarregar()

    def test_destino_padrao_e_arquivo(self):
        situacao = armazenamento.situacao()
        self.assertEqual(situacao["destino"], "arquivos JSON")
        self.assertFalse(situacao["persistente"])
        self.assertFalse(situacao["erro"])

    def test_usuario_e_cota_sobrevivem_ao_reinicio(self):
        self._criados.append("perene")
        auth.criar_usuario("perene", "senha123", 100, nome="Cliente Perene",
                           rotinas=["ncm", "lote"])
        auth.registrar_consulta("perene", 30)

        auth.recarregar()  # equivale a subir o processo de novo

        usuario = auth.obter("perene")
        self.assertIsNotNone(usuario)
        self.assertEqual(usuario["nome"], "Cliente Perene")
        self.assertEqual(usuario["limite"], 100)
        self.assertEqual(usuario["rotinas"], ["ncm", "lote"])
        self.assertEqual(auth.consumo("perene"), 30)
        self.assertEqual(auth.restante("perene"), 70)
        self.assertIsNotNone(auth.autenticar("perene", "senha123"))

    def test_grava_no_destino_configurado(self):
        falso = ArmazemFalso()
        armazenamento.redefinir(falso)
        auth.recarregar()

        self._criados.append("no_banco")
        auth.criar_usuario("no_banco", "senha123", 50)
        auth.registrar_consulta("no_banco", 5)

        self.assertIn("no_banco", falso.dados["usuarios"]["usuarios"])
        self.assertEqual(falso.dados["uso"]["consultas"]["no_banco"], 5)
        # a senha vai como hash, nunca em texto puro
        self.assertNotIn("senha123", json.dumps(falso.dados, ensure_ascii=False))

        auth.recarregar()
        self.assertEqual(auth.obter("no_banco")["limite"], 50)

    def test_migracao_do_arquivo_para_o_banco(self):
        arquivos = armazenamento._arquivos()
        origem = armazenamento.ArmazemArquivo(arquivos)
        origem.gravar("usuarios", {"usuarios": {"antigo": {"nome": "Antigo"}}})

        banco = ArmazemFalso()
        armazenamento._migrar(arquivos, banco)
        self.assertIn("antigo", banco.dados["usuarios"]["usuarios"])

        # com o banco ja preenchido, o arquivo nao sobrescreve nada
        origem.gravar("usuarios", {"usuarios": {"outro": {"nome": "Outro"}}})
        armazenamento._migrar(arquivos, banco)
        self.assertNotIn("outro", banco.dados["usuarios"]["usuarios"])

        origem.gravar("usuarios", {"usuarios": {}})
        auth.recarregar()

    def test_url_do_banco_normalizada(self):
        anterior = os.environ.get("DATABASE_URL")
        os.environ["DATABASE_URL"] = "postgres://u:s@host:5432/base"
        try:
            self.assertEqual(armazenamento._url(), "postgresql://u:s@host:5432/base")
        finally:
            if anterior is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = anterior

    def test_banco_indisponivel_nao_derruba_o_site(self):
        anterior = os.environ.get("DATABASE_URL")
        espera = armazenamento.ESPERA_CONEXAO
        os.environ["DATABASE_URL"] = "postgresql://u:s@127.0.0.1:1/inexistente"
        armazenamento.ESPERA_CONEXAO = 2  # o teste nao espera os 10s de produção
        armazenamento.redefinir()
        try:
            situacao = armazenamento.situacao()
            self.assertFalse(situacao["persistente"])   # cai para arquivo
            self.assertIn("não respondeu", situacao["erro"])
        finally:
            armazenamento.ESPERA_CONEXAO = espera
            if anterior is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = anterior

    def test_ciclo_completo_no_banco(self):
        banco = {"linhas": {}, "sql": [], "urls": [], "commits": 0, "fechadas": 0}
        original = armazenamento._conectar
        armazenamento._conectar = lambda: (lambda url: ConexaoFalsa(banco, url))
        try:
            destino = armazenamento.ArmazemPostgres("postgresql://u:s@host/base")
            armazenamento.redefinir(destino)
            auth.recarregar()

            self._criados.append("cadastro_no_banco")
            auth.criar_usuario("cadastro_no_banco", "senha123", 150)
            auth.registrar_consulta("cadastro_no_banco", 7)
            auth.recarregar()

            usuario = auth.obter("cadastro_no_banco")
            self.assertEqual(usuario["limite"], 150)
            self.assertEqual(auth.consumo("cadastro_no_banco"), 7)
        finally:
            armazenamento._conectar = original

        self.assertTrue(any("CREATE TABLE IF NOT EXISTS rtc_estado" in s for s in banco["sql"]))
        self.assertTrue(any("ON CONFLICT (chave) DO UPDATE" in s for s in banco["sql"]))
        self.assertEqual(set(banco["linhas"]), {"usuarios", "uso"})
        # toda conexao aberta foi encerrada, e as gravacoes foram confirmadas
        self.assertEqual(banco["fechadas"], len(banco["urls"]))
        self.assertTrue(banco["commits"] >= 2)
        self.assertTrue(all("connect_timeout=" in u for u in banco["urls"]))

    def test_detalhe_do_banco_esconde_a_senha(self):
        banco = object.__new__(armazenamento.ArmazemPostgres)
        banco.url = "postgresql://user:segredo@dpg-abc.oregon-postgres.render.com/base?sslmode=require"
        self.assertEqual(banco.detalhe, "dpg-abc.oregon-postgres.render.com/base")
        self.assertNotIn("segredo", banco.detalhe)


class TestTrabalhoEmAndamento(unittest.TestCase):
    """Analise, consulta de NCM, lote e cesta de uma requisicao para a seguinte.

    Num processo so esse material cabia na memoria. Em hospedagem sem servidor
    a requisicao do download pode cair em outra instancia, que nunca viu a
    consulta - e o relatorio ja calculado volta 404. Por isso, havendo banco, o
    trabalho em andamento vai para la (ver `armazenamento.trabalho`).
    """

    def setUp(self) -> None:
        app.config["TESTING"] = True
        self._variavel = os.environ.get("RTC_ESTADO_EM_MEMORIA")
        armazenamento.redefinir()

    def tearDown(self) -> None:
        if self._variavel is None:
            os.environ.pop("RTC_ESTADO_EM_MEMORIA", None)
        else:
            os.environ["RTC_ESTADO_EM_MEMORIA"] = self._variavel
        armazenamento.redefinir()  # volta ao destino definido pelo ambiente
        auth.recarregar()

    def _com_banco(self) -> ArmazemFalso:
        falso = ArmazemFalso()
        armazenamento.redefinir(falso)
        auth.recarregar()
        return falso

    def _token_ncm(self, cliente, codigo: str) -> str:
        corpo = cliente.get(f"/ncm/{codigo}").get_data(as_text=True)
        return corpo.split("/download-ncm/")[1].split("/")[0]

    # ------------------------------------------------------------- destino

    def test_sem_banco_o_trabalho_fica_na_memoria(self):
        self.assertIsInstance(armazenamento.trabalho(), armazenamento.TrabalhoMemoria)
        situacao = armazenamento.situacao()
        self.assertEqual(situacao["trabalho_destino"], "memória do processo")
        self.assertFalse(situacao["trabalho_compartilhado"])

    def test_havendo_banco_o_trabalho_vai_para_o_banco(self):
        falso = self._com_banco()
        self.assertIs(armazenamento.trabalho(), falso)
        self.assertTrue(armazenamento.situacao()["trabalho_compartilhado"])

    def test_variavel_devolve_o_trabalho_a_memoria(self):
        self._com_banco()
        os.environ["RTC_ESTADO_EM_MEMORIA"] = "1"
        # quem roda num processo so pode dispensar a ida ao banco
        self.assertIsInstance(armazenamento.trabalho(), armazenamento.TrabalhoMemoria)

    # --------------------------------------------- travessia entre instancias

    def test_download_acha_o_relatorio_vindo_de_outra_instancia(self):
        falso = self._com_banco()
        cliente = cliente_logado()
        pagina = cliente.post("/analisar", data={"cnaes": "8630-5/01"}).get_data(as_text=True)
        token = pagina.split("/download/")[1].split("/")[0]

        # a analise esta no destino compartilhado, e nada ficou na memoria
        self.assertIn(("analise", token), falso.trabalho)
        self.assertIsNone(armazenamento._MEMORIA)

        # outro cliente, sem nenhum rastro da requisicao anterior, baixa igual
        outro = cliente_logado()
        resposta = outro.get(f"/download/{token}/json")
        self.assertEqual(resposta.status_code, 200)
        payload = json.loads(resposta.data)
        self.assertEqual(
            [c["cnae_formatado"] for c in payload["correlacoes"]], ["8630-5/01"]
        )

    def test_cesta_sobrevive_a_troca_de_instancia(self):
        falso = self._com_banco()
        cliente = cliente_logado()
        cliente.post(
            "/cesta/adicionar",
            data={"tipo": "ncm", "token": self._token_ncm(cliente, "10064000")},
            follow_redirects=True,
        )
        ident = cliente.get_cookie(COOKIE_CESTA).value
        self.assertIn(("cesta", ident), falso.trabalho)

        outro = cliente_logado()
        outro.set_cookie(COOKIE_CESTA, ident)
        payload = json.loads(outro.get("/cesta/download/json").data)
        self.assertEqual(payload["resumo"]["consultas"], 1)

        # e a remocao tambem precisa ser gravada: nao basta mexer no dicionario
        pagina = outro.get("/cesta").get_data(as_text=True)
        item = re.search(r"/cesta/remover/([\w-]+)", pagina).group(1)
        outro.post(f"/cesta/remover/{item}", follow_redirects=True)
        self.assertEqual(cliente.get("/cesta/download/json").status_code, 404)

    def test_o_cookie_dura_o_mesmo_que_a_cesta_guardada(self):
        self.assertEqual(DIAS_CESTA, armazenamento.TRABALHO["cesta"][1])
        cliente = cliente_logado()
        resposta = cliente.post(
            "/cesta/adicionar",
            data={"tipo": "ncm", "token": self._token_ncm(cliente, "10064000")},
        )
        cookie = next(
            c for c in resposta.headers.getlist("Set-Cookie") if c.startswith(COOKIE_CESTA)
        )
        self.assertIn(f"Max-Age={60 * 60 * 24 * DIAS_CESTA}", cookie)

    # ------------------------------------------------------- teto e prazo

    def test_a_memoria_respeita_o_teto_de_cada_colecao(self):
        memoria = armazenamento.TrabalhoMemoria()
        teto = armazenamento.TRABALHO["lote"][0]
        for i in range(teto + 5):
            memoria.gravar_trabalho("lote", f"t{i}", {"i": i})

        self.assertEqual(len(memoria._itens["lote"]), teto)
        self.assertIsNone(memoria.ler_trabalho("lote", "t0"))  # o mais antigo saiu
        self.assertEqual(memoria.ler_trabalho("lote", f"t{teto + 4}")["i"], teto + 4)

        # uma colecao nao desaloja a outra
        memoria.gravar_trabalho("cesta", "c1", {"itens": []})
        self.assertEqual(memoria.ler_trabalho("cesta", "c1"), {"itens": []})

    def test_o_banco_guarda_le_apaga_e_limita_o_trabalho(self):
        banco = {"linhas": {}, "sql": [], "urls": [], "commits": 0, "fechadas": 0}
        original = armazenamento._conectar
        teto = armazenamento.TRABALHO["lote"]
        armazenamento._conectar = lambda: (lambda url: ConexaoFalsa(banco, url))
        armazenamento.TRABALHO["lote"] = (2, 1)  # teto baixo para caber no teste
        try:
            destino = armazenamento.ArmazemPostgres("postgresql://u:s@host/base")
            for chave in ("t1", "t2", "t3"):
                destino.gravar_trabalho("lote", chave, {"ncms": [chave]})

            self.assertIsNone(destino.ler_trabalho("lote", "t1"))  # saiu pelo teto
            self.assertEqual(destino.ler_trabalho("lote", "t3")["ncms"], ["t3"])

            # gravar o item e limpar a colecao sao uma ida ao banco so
            idas = len(banco["urls"])
            destino.gravar_trabalho("lote", "t4", {"ncms": ["t4"]})
            self.assertEqual(len(banco["urls"]) - idas, 1)

            destino.remover_trabalho("lote", "t4")
            self.assertIsNone(destino.ler_trabalho("lote", "t4"))
            self.assertEqual(destino.erro, "")
        finally:
            armazenamento._conectar = original
            armazenamento.TRABALHO["lote"] = teto

        sql = "\n".join(banco["sql"])
        self.assertIn("CREATE TABLE IF NOT EXISTS rtc_trabalho", sql)
        self.assertIn("PRIMARY KEY (colecao, chave)", sql)
        self.assertIn("ON CONFLICT (colecao, chave) DO UPDATE", sql)
        self.assertIn("make_interval(days => %s)", sql)  # prazo de validade
        self.assertIn("ORDER BY atualizado_em DESC LIMIT", sql)  # teto por colecao
        self.assertEqual(banco["fechadas"], len(banco["urls"]))  # nada fica aberto

    def test_toda_colecao_usada_tem_teto_e_prazo(self):
        from app import cesta as mod_cesta

        usadas = {mod_cesta.COLECAO, "analise", "ncm", "lote", "lote_fila",
                  "lote_parte", "conciliacao"}
        self.assertEqual(set(armazenamento.TRABALHO), usadas)
        for colecao, (limite, dias) in armazenamento.TRABALHO.items():
            self.assertGreater(limite, 0, colecao)
            self.assertGreater(dias, 0, colecao)


def _planilha_de_ncms(linhas: list[list[str]]) -> io.BytesIO:
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    for linha in linhas:
        ws.append(linha)
    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return buffer


class TestLoteGrande(unittest.TestCase):
    """Lote acima de 500: fila, confirmacao da cota, partes e paginacao."""

    @staticmethod
    def _itens(quantos, inicio=0):
        codigos = [n["codigo"] for n in dados.base().ncm[inicio:inicio + quantos]]
        return [{"ncm": c, "referencia": f"ref {i}", "codigo": f"P-{i:05d}",
                 "descricao": "Produto"} for i, c in enumerate(codigos)]

    def _planilha(self, quantos):
        linhas = [["Código", "Descrição", "NCM"]]
        linhas += [[i["codigo"], i["descricao"], i["ncm"]] for i in self._itens(quantos)]
        return _planilha_de_ncms(linhas)

    # ----------------------------------------------------- a fila nao consulta

    def test_a_fila_deduplica_e_nao_consulta_nada(self):
        itens = self._itens(3) * 2            # cada NCM duas vezes
        antes = lote.consultar.cache_info().misses
        fila = lote.preparar(itens)
        self.assertEqual(fila["total"], 3)
        self.assertEqual(lote.consultar.cache_info().misses, antes,
                         "preparar consultou algum codigo")
        self.assertTrue(any("repetido" in a for a in fila["avisos"]))

    def test_a_fila_aplica_o_teto_de_5000(self):
        self.assertEqual(lote.LIMITE_ITENS, 5000)
        fila = lote.preparar(self._itens(5200))
        self.assertEqual(fila["total"], 5000)
        self.assertTrue(any("5000" in a for a in fila["avisos"]))

    def test_a_fila_corta_no_saldo_da_cota(self):
        fila = lote.preparar(self._itens(10), cota=4)
        self.assertEqual(fila["total"], 4)
        self.assertEqual(fila["fora_da_cota"], 6)

    # ------------------------------------------------- partes == de uma vez so

    def test_processar_em_partes_da_o_mesmo_lote(self):
        itens = self._itens(1200)
        inteiro = lote.processar(itens)
        fila = lote.preparar(itens)
        resultados = []
        for inicio in range(0, fila["total"], lote.TAMANHO_PARTE):
            resultados += lote.consultar_fila(
                fila["fila"][inicio:inicio + lote.TAMANHO_PARTE])
        self.assertEqual(lote.montar(fila, resultados), inteiro)

    # ---------------------------------------------- exportacao sem a consulta

    def test_o_lote_guardado_nao_carrega_a_consulta_inteira(self):
        resultado = lote.processar(self._itens(1))["resultados"][0]
        self.assertNotIn("consulta", resultado)

    def test_o_detalhe_remonta_a_consulta_que_nao_foi_guardada(self):
        atual = lote.processar(self._itens(2))
        self.assertGreaterEqual(len(lote.linhas_detalhe(atual)), 2)

    def test_o_detalhe_ainda_le_o_lote_antigo_com_consulta_guardada(self):
        # os lotes gravados antes da mudanca valem por mais dois dias
        antigo = lote.processar(self._itens(2))
        for r in antigo["resultados"]:
            r["consulta"] = lote.consultar(r["ncm"])
        self.assertEqual(len(lote.linhas_detalhe(antigo)),
                         len(lote.linhas_detalhe(lote.processar(self._itens(2)))))

    def test_consultar_em_cache_nao_devolve_objeto_estragado(self):
        primeira = lote.consultar("10064000")
        alertas = list(primeira["alertas"])
        lote.processar([{"ncm": "10064000", "referencia": "r", "codigo": "P-1",
                         "descricao": "X"}])
        segunda = lote.consultar("10064000")
        self.assertIs(primeira, segunda, "o cache devia devolver o mesmo objeto")
        self.assertEqual(segunda["alertas"], alertas,
                         "processar o lote alterou o objeto em cache")


class TestTelaDoLoteGrande(unittest.TestCase):
    """As rotas novas: confirmar, conferir por partes e paginar."""

    LOGIN = "lote_grande"
    SENHA = "lote2026"

    def setUp(self) -> None:
        self.cliente = cliente_logado()

    def tearDown(self) -> None:
        for login in (self.LOGIN, "sem_lote"):
            try:
                auth.remover_usuario(login)
            except (ValueError, KeyError):
                pass

    @staticmethod
    def _codigos(quantos, inicio=0):
        # base().ncm traz tambem capitulo e posicao, e o codigo vem mascarado
        # ("0101.21.00"): contar digito, nao caractere. So o de 8 digitos e NCM
        # de produto, e so ele o leitor reconhece.
        todos = [n["codigo"] for n in dados.base().ncm
                 if len(re.sub(r"\D", "", n["codigo"])) == 8]
        return todos[inicio:inicio + quantos]

    def _planilha(self, quantos, inicio=0):
        codigos = self._codigos(quantos, inicio)
        linhas = [["Código", "Descrição", "NCM"]]
        linhas += [[f"P-{i:05d}", "Produto", c] for i, c in enumerate(codigos)]
        return _planilha_de_ncms(linhas)

    def _enviar(self, quantos, cliente=None):
        resposta = (cliente or self.cliente).post(
            "/ncm/lote",
            data={"planilha": (self._planilha(quantos), "grande.xlsx")},
            content_type="multipart/form-data",
        )
        return resposta, resposta.get_data(as_text=True)

    def _token(self, corpo):
        return corpo.split('name="token" value="')[1].split('"')[0]

    # ------------------------------------------------------------ confirmacao

    def test_ate_500_processa_direto_como_sempre(self):
        _, corpo = self._enviar(400)
        self.assertIn("Enquadramento por NCM", corpo)
        self.assertNotIn("Confirmar o lote", corpo)

    def test_acima_de_500_pede_confirmacao_sem_gastar_cota(self):
        auth.criar_usuario(self.LOGIN, self.SENHA, 5000, rotinas=["lote"])
        cliente = cliente_logado(self.LOGIN, self.SENHA)
        antes = auth.consumo(self.LOGIN)
        _, corpo = self._enviar(700, cliente)
        self.assertIn("Confirmar o lote", corpo)
        self.assertNotIn("Enquadramento por NCM", corpo)
        self.assertEqual(auth.consumo(self.LOGIN), antes,
                         "a tela de confirmacao debitou cota")

    def test_a_confirmacao_abre_a_barra_de_progresso(self):
        _, corpo = self._enviar(700)
        resposta = self.cliente.post("/ncm/lote/confirmar",
                                     data={"token": self._token(corpo)})
        self.assertEqual(resposta.status_code, 200)
        self.assertIn("<progress", resposta.get_data(as_text=True))

    # ------------------------------------------------------- partes e a cota

    def test_cada_parte_debita_a_cota_e_o_lote_termina(self):
        auth.criar_usuario(self.LOGIN, self.SENHA, 5000, rotinas=["lote"])
        cliente = cliente_logado(self.LOGIN, self.SENHA)
        _, corpo = self._enviar(700, cliente)
        token = self._token(corpo)
        cliente.post("/ncm/lote/confirmar", data={"token": token})

        consumos = []
        for _ in range(5):
            dados_parte = cliente.post(
                f"/ncm/lote/parte/{token}",
                headers={"X-Requested-With": "fetch"}).get_json()
            consumos.append(auth.consumo(self.LOGIN))
            if dados_parte["pronto"]:
                break
        self.assertTrue(dados_parte["pronto"])
        # a cota cresce a cada parte, e nao de uma vez no fim
        self.assertEqual(consumos[0], lote.TAMANHO_PARTE)
        self.assertEqual(consumos[-1], dados_parte["total"])

    def test_a_cota_que_acaba_no_meio_fecha_o_lote_com_o_que_deu(self):
        auth.criar_usuario(self.LOGIN, self.SENHA, 600, rotinas=["lote"])
        cliente = cliente_logado(self.LOGIN, self.SENHA)
        _, corpo = self._enviar(700, cliente)
        token = self._token(corpo)
        cliente.post("/ncm/lote/confirmar", data={"token": token})
        for _ in range(4):
            parte = cliente.post(f"/ncm/lote/parte/{token}",
                                 headers={"X-Requested-With": "fetch"}).get_json()
            if parte["pronto"]:
                break
        self.assertTrue(parte["pronto"])
        self.assertLessEqual(auth.consumo(self.LOGIN), 600)
        self.assertEqual(cliente.get(f"/ncm/lote/{token}").status_code, 200)

    def test_a_fatia_encurtada_no_meio_nao_perde_resultado(self):
        """Cota gasta em outra aba enquanto o lote corre.

        A fatia seguinte sai menor que 500, e a parte passa a ser gravada num
        deslocamento que nao e multiplo do tamanho da parte. A montagem le as
        chaves que a fila guardou; recalcular o deslocamento perderia essa
        parte em silencio.
        """
        auth.criar_usuario(self.LOGIN, self.SENHA, 5000, rotinas=["lote"])
        cliente = cliente_logado(self.LOGIN, self.SENHA)
        _, corpo = self._enviar(1400, cliente)
        token = self._token(corpo)
        cliente.post("/ncm/lote/confirmar", data={"token": token})

        primeira = cliente.post(f"/ncm/lote/parte/{token}",
                                headers={"X-Requested-With": "fetch"}).get_json()
        total = primeira["total"]
        # outra aba do mesmo usuario come a cota: sobram 300
        auth.registrar_consulta(self.LOGIN, 5000 - primeira["feitos"] - 300)

        for _ in range(5):
            parte = cliente.post(f"/ncm/lote/parte/{token}",
                                 headers={"X-Requested-With": "fetch"}).get_json()
            if parte["pronto"]:
                break
        self.assertTrue(parte["pronto"])
        pagina = cliente.get(f"/ncm/lote/{token}").get_data(as_text=True)
        # a 2a parte (300, no deslocamento 500) tem de estar no resultado
        self.assertIn(f"Mostrando 1–500 de {primeira['feitos'] + 300}", pagina)
        self.assertNotIn("expiraram antes da montagem", pagina)
        self.assertLess(primeira["feitos"] + 300, total)

    def test_sem_script_a_mesma_rota_devolve_a_tela(self):
        _, corpo = self._enviar(700)
        token = self._token(corpo)
        self.cliente.post("/ncm/lote/confirmar", data={"token": token})
        sem_fetch = self.cliente.post(f"/ncm/lote/parte/{token}")
        self.assertEqual(sem_fetch.status_code, 200)
        self.assertIn("<progress", sem_fetch.get_data(as_text=True))

    # -------------------------------------------------------------- paginacao

    def test_o_resultado_vem_paginado_e_a_exportacao_vem_inteira(self):
        _, corpo = self._enviar(700)
        token = self._token(corpo)
        self.cliente.post("/ncm/lote/confirmar", data={"token": token})
        for _ in range(4):
            if self.cliente.post(f"/ncm/lote/parte/{token}",
                                 headers={"X-Requested-With": "fetch"}
                                 ).get_json()["pronto"]:
                break

        primeira = self.cliente.get(f"/ncm/lote/{token}").get_data(as_text=True)
        self.assertIn("Mostrando 1–500", primeira)
        segunda = self.cliente.get(f"/ncm/lote/{token}?pagina=2").get_data(as_text=True)
        self.assertIn("Mostrando 501", segunda)
        # pagina fora da faixa nao quebra: cai na ultima
        self.assertEqual(
            self.cliente.get(f"/ncm/lote/{token}?pagina=99").status_code, 200)
        self.assertEqual(
            self.cliente.get(f"/ncm/lote/{token}?pagina=nao").status_code, 200)

        planilha = self.cliente.get(f"/download-lote/{token}/xlsx")
        self.assertEqual(planilha.status_code, 200)
        self.assertGreater(len(planilha.data), 50_000)

    # ------------------------------------------- estado degradado nao mente

    def _banco_caido(self):
        """Poe a aplicacao no estado de DATABASE_URL definida e banco mudo.

        `_montar` devolve nesse caso o armazem de reserva com `erro`
        preenchido, e dai `trabalho()` cai para a memoria - que num servidor
        sem estado nao chega a requisicao seguinte. O falso embrulha o armazem
        real em vez de troca-lo: usuario e cota continuam sendo lidos de onde
        sempre estiveram, senao o teste mediria a falta deles, nao a
        degradacao.
        """
        real = armazenamento.armazem()

        class Degradado:
            persistente = False
            destino = real.destino
            detalhe = "some no reinício e não é visto por outra instância"
            erro = ("DATABASE_URL definida, mas o banco não respondeu "
                    "(senha incorreta).")
            ler = staticmethod(real.ler)
            gravar = staticmethod(real.gravar)

        self.addCleanup(armazenamento.redefinir, real)
        armazenamento.redefinir(Degradado())

    def test_lote_grande_com_banco_caido_diz_o_motivo_em_vez_de_confirmar(self):
        self._banco_caido()
        resposta, corpo = self._enviar(700)
        self.assertEqual(resposta.status_code, 503)
        self.assertIn("banco de dados da ferramenta não está respondendo", corpo)
        self.assertIn("tela de Usuários", corpo)
        # o caminho que ainda funciona e oferecido, com o numero certo
        self.assertIn(f"Até {lote.LIMITE_DIRETO} códigos por vez", corpo)
        # e nao leva a pessoa para a confirmacao que morreria no clique
        self.assertNotIn('name="token"', corpo)

    def test_lote_pequeno_continua_funcionando_com_banco_caido(self):
        """Ate 500 tudo acontece numa requisicao so: nao depende do banco."""
        self._banco_caido()
        resposta, corpo = self._enviar(50)
        self.assertEqual(resposta.status_code, 200)
        self.assertIn("Resultado do lote", corpo)

    def test_token_sumido_com_banco_caido_nao_manda_repetir_o_envio(self):
        _, corpo = self._enviar(700)
        token = self._token(corpo)
        self._banco_caido()
        resposta = self.cliente.post("/ncm/lote/confirmar", data={"token": token})
        pagina = resposta.get_data(as_text=True)
        self.assertEqual(resposta.status_code, 503)
        self.assertIn("banco de dados da ferramenta não está respondendo", pagina)
        self.assertNotIn("Envie a planilha de novo", pagina)

    def test_a_barra_recebe_o_motivo_em_json_e_nao_um_404_cru(self):
        _, corpo = self._enviar(700)
        token = self._token(corpo)
        self.cliente.post("/ncm/lote/confirmar", data={"token": token})
        self._banco_caido()
        resposta = self.cliente.post(f"/ncm/lote/parte/{token}",
                                     headers={"X-Requested-With": "fetch"})
        self.assertEqual(resposta.mimetype, "application/json")
        self.assertIn("banco de dados da ferramenta não está respondendo",
                      resposta.get_json()["erro"])

    def test_gravacao_da_fila_recusada_diz_isso_em_vez_de_confirmar(self):
        """Banco de pe, mas a gravacao recusada: o diagnostico anterior nao
        acusa nada, e o token voltaria apontando para o nada."""
        trabalho = armazenamento.trabalho()
        original = trabalho.gravar_trabalho

        def recusa_a_fila(colecao, chave, dados):
            if colecao == "lote_fila":
                trabalho.erro = "falha ao gravar lote_fila no banco: disco cheio"
                return False
            return original(colecao, chave, dados)

        trabalho.gravar_trabalho = recusa_a_fila
        self.addCleanup(setattr, trabalho, "gravar_trabalho", original)
        self.addCleanup(setattr, trabalho, "erro", "")

        resposta, corpo = self._enviar(700)
        self.assertEqual(resposta.status_code, 503)
        self.assertIn("não pôde ser guardada", corpo)
        self.assertIn("disco cheio", corpo)
        self.assertNotIn('name="token"', corpo)

    def test_token_sumido_com_banco_de_pe_continua_dizendo_que_expirou(self):
        """Sem degradacao a causa e mesmo expiracao: a mensagem antiga serve."""
        resposta = self.cliente.post("/ncm/lote/confirmar",
                                     data={"token": "naoexiste"})
        self.assertEqual(resposta.status_code, 404)
        self.assertIn("Lote expirado", resposta.get_data(as_text=True))

    # ----------------------------------------------- corrida e falha de banco

    def test_duas_abas_nao_cobram_a_mesma_fatia_duas_vezes(self):
        """A segunda aba chega enquanto a primeira ainda consulta.

        Sem reserva atomica as duas leriam o mesmo `feitos`, consultariam a
        mesma fatia e debitariam a cota duas vezes pela mesma coisa.
        """
        auth.criar_usuario(self.LOGIN, self.SENHA, 5000, rotinas=["lote"])
        primeira = cliente_logado(self.LOGIN, self.SENHA)
        segunda = cliente_logado(self.LOGIN, self.SENHA)
        _, corpo = self._enviar(700, primeira)
        token = self._token(corpo)
        primeira.post("/ncm/lote/confirmar", data={"token": token})

        original = main_lote.consultar_fila
        intrusas = []

        def reentrante(pedaco):
            if not intrusas:
                intrusas.append(segunda.post(
                    f"/ncm/lote/parte/{token}",
                    headers={"X-Requested-With": "fetch"}).get_json())
            return original(pedaco)

        main_lote.consultar_fila = reentrante
        try:
            parte = primeira.post(f"/ncm/lote/parte/{token}",
                                  headers={"X-Requested-With": "fetch"}).get_json()
        finally:
            main_lote.consultar_fila = original

        total = parte["total"]
        # A intrusa nao refaz a fatia da primeira: pega a seguinte, porque a
        # reserva ja tinha avancado o `feitos`. Sem reserva ela consultaria a
        # mesma fatia e a cota pagaria 500 a mais pelos mesmos codigos.
        self.assertEqual(intrusas[0]["feitos"], total)
        self.assertEqual(auth.consumo(self.LOGIN), total,
                         "a mesma fatia foi cobrada duas vezes")

    def test_gravacao_final_recusada_nao_destroi_o_lote_cobrado(self):
        _, corpo = self._enviar(700)
        token = self._token(corpo)
        self.cliente.post("/ncm/lote/confirmar", data={"token": token})
        trabalho = armazenamento.trabalho()
        original = trabalho.gravar_trabalho

        def recusa_o_lote(colecao, chave, dados):
            if colecao == "lote":
                return False          # e o que o banco faz: devolve False
            return original(colecao, chave, dados)

        trabalho.gravar_trabalho = recusa_o_lote
        try:
            for _ in range(4):
                parte = self.cliente.post(
                    f"/ncm/lote/parte/{token}",
                    headers={"X-Requested-With": "fetch"}).get_json()
                if parte["pronto"] or parte.get("erro"):
                    break
        finally:
            trabalho.gravar_trabalho = original

        self.assertFalse(parte["pronto"], "disse pronto sem ter gravado")
        self.assertIn("não pôde ser gravado", parte["erro"])
        # nada foi apagado: a tentativa seguinte remonta das mesmas partes
        fila = trabalho.ler_trabalho("lote_fila", token)
        self.assertIsNotNone(fila, "a fila do lote cobrado foi destruida")
        self.assertTrue(all(trabalho.ler_trabalho("lote_parte", c)
                            for c in fila["partes"]), "partes destruidas")

        refeita = self.cliente.post(f"/ncm/lote/parte/{token}",
                                    headers={"X-Requested-With": "fetch"}).get_json()
        self.assertTrue(refeita["pronto"])
        self.assertEqual(self.cliente.get(f"/ncm/lote/{token}").status_code, 200)

    def test_cota_esgotada_no_meio_declara_o_lote_incompleto(self):
        auth.criar_usuario(self.LOGIN, self.SENHA, 5000, rotinas=["lote"])
        cliente = cliente_logado(self.LOGIN, self.SENHA)
        _, corpo = self._enviar(1400, cliente)
        token = self._token(corpo)
        cliente.post("/ncm/lote/confirmar", data={"token": token})
        primeira = cliente.post(f"/ncm/lote/parte/{token}",
                                headers={"X-Requested-With": "fetch"}).get_json()
        # outra aba zera a cota que restava
        auth.registrar_consulta(self.LOGIN, 5000 - primeira["feitos"])

        parte = cliente.post(f"/ncm/lote/parte/{token}",
                             headers={"X-Requested-With": "fetch"}).get_json()
        self.assertTrue(parte["pronto"])
        pagina = cliente.get(f"/ncm/lote/{token}").get_data(as_text=True)
        self.assertIn("A cota acabou durante a conferência", pagina)
        self.assertIn(f"{primeira['feitos']} de {parte['total']}", pagina)

    def test_lote_inexistente_nao_abre(self):
        self.assertEqual(self.cliente.get("/ncm/lote/naoexiste").status_code, 404)
        self.assertEqual(
            self.cliente.post("/ncm/lote/parte/naoexiste").status_code, 404)

    # ------------------------------------------------------------- permissao

    def test_quem_nao_tem_a_rotina_do_lote_nao_alcanca_as_rotas_novas(self):
        _, corpo = self._enviar(700)
        token = self._token(corpo)
        auth.criar_usuario("sem_lote", "outra2026", 50, rotinas=["ncm"])
        estranho = cliente_logado("sem_lote", "outra2026")
        for resposta in (estranho.get(f"/ncm/lote/{token}"),
                         estranho.post(f"/ncm/lote/parte/{token}"),
                         estranho.post("/ncm/lote/confirmar", data={"token": token})):
            self.assertEqual(resposta.status_code, 403)


class TestLoteNCM(unittest.TestCase):
    """Consulta em lote: lista digitada ou planilha importada."""

    def test_leitura_de_texto(self):
        itens = lote.de_texto(
            "1006.40.00 ARROZ TIPO 1\n04011010; LEITE\n8703.23.10 - SEDAN\nlinha sem codigo"
        )
        self.assertEqual([i["ncm"] for i in itens], ["10064000", "04011010", "87032310"])
        self.assertEqual(itens[0]["referencia"], "ARROZ TIPO 1")

    def test_leitura_de_planilha_com_cabecalho(self):
        arquivo = _planilha_de_ncms([
            ["Código interno", "Descrição do produto", "NCM"],
            ["P-001", "Arroz tipo 1 5kg", "1006.40.00"],
            ["P-002", "Leite integral", "04011010"],
        ])
        itens, avisos, leitura = lote.de_planilha("produtos.xlsx", arquivo.read())
        self.assertEqual([i["ncm"] for i in itens], ["10064000", "04011010"])
        # as colunas de texto viram a referencia do item
        self.assertEqual(itens[0]["referencia"], "P-001 · Arroz tipo 1 5kg")
        # a coluna do codigo do produto e reconhecida pelo cabecalho
        self.assertEqual([i["codigo"] for i in itens], ["P-001", "P-002"])
        self.assertEqual(leitura["titulo_codigo"], "Código interno")
        self.assertEqual(avisos, [])

    def test_planilha_sem_coluna_ncm_avisa_e_varre(self):
        arquivo = _planilha_de_ncms([
            ["produto", "codigo"],
            ["Arroz", "1006.40.00"],
        ])
        itens, avisos, leitura = lote.de_planilha("sem_cabecalho.xlsx", arquivo.read())
        self.assertEqual([i["ncm"] for i in itens], ["10064000"])
        self.assertTrue(any("célula a célula" in a for a in avisos))
        self.assertTrue(any("catálogo" in a for a in avisos))
        self.assertIsNone(leitura["coluna_codigo"])

    def test_formato_nao_suportado(self):
        with self.assertRaises(ValueError):
            lote.de_planilha("antigo.xls", b"qualquer")

    def test_processamento_e_resumo(self):
        resultado = lote.processar(lote.de_texto(
            "1006.40.00 ARROZ\n8703.23.10 SEDAN\n99999999 INEXISTENTE\n1006.40.00 REPETIDO"
        ))
        r = resultado["resumo"]
        self.assertEqual(r["total"], 3)  # o repetido e consultado uma vez so
        self.assertTrue(any("repetido" in a for a in resultado["avisos"]))
        self.assertEqual(r["nao_localizados"], 1)
        self.assertEqual(r["aliquota_zero"], 1)
        self.assertEqual(r["imposto_seletivo"], 1)

        arroz = next(x for x in resultado["resultados"] if x["ncm"] == "10064000")
        self.assertEqual(arroz["enquadramento"], "Regime diferenciado")
        self.assertIn("Anexo I item 1", arroz["anexos"])
        self.assertEqual(arroz["cclasstrib"][0]["cclasstrib"], "200003")

        # sem anexo, o candidato e a tributacao integral
        sedan = next(x for x in resultado["resultados"] if x["ncm"] == "87032310")
        self.assertEqual(sedan["enquadramento"], "Tributação integral")
        self.assertEqual(sedan["cclasstrib"][0]["cclasstrib"], "000001")
        self.assertTrue(sedan["imposto_seletivo"])

    def test_fluxo_web_e_downloads(self):
        cliente = cliente_logado()
        self.assertEqual(cliente.get("/ncm/lote").status_code, 200)

        arquivo = _planilha_de_ncms([["NCM", "Produto"], ["1006.40.00", "Arroz"]])
        resposta = cliente.post(
            "/ncm/lote",
            data={"planilha": (arquivo, "produtos.xlsx"), "ncms": "8703.23.10 SEDAN"},
            content_type="multipart/form-data",
        )
        self.assertEqual(resposta.status_code, 200)
        corpo = resposta.get_data(as_text=True)
        self.assertIn("200003", corpo)
        self.assertIn("SEDAN", corpo)

        token = corpo.split("/download-lote/")[1].split("/")[0]
        for formato, assinatura in (("xlsx", b"PK"), ("csv", b"NCM"), ("json", b"{")):
            arq = cliente.get(f"/download-lote/{token}/{formato}")
            self.assertEqual(arq.status_code, 200, formato)
            self.assertTrue(arq.data[:16].lstrip(b"\xef\xbb\xbf").startswith(assinatura))

        # o lote inteiro entra na cesta como um item
        cliente.post("/cesta/adicionar", data={"tipo": "lote", "token": token},
                     follow_redirects=True)
        payload = json.loads(cliente.get("/cesta/download/json").data)
        self.assertEqual(payload["cesta"]["consultas"][0]["tipo"], "lote")
        self.assertTrue(payload["resumo"]["linhas"])

    def test_lote_debita_uma_consulta_por_ncm(self):
        auth.zerar("Teste")
        cliente = cliente_logado("Teste", "123")
        resposta = cliente.post(
            "/ncm/lote", data={"ncms": "1006.40.00\n04011010\n84713012"}
        )
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(auth.consumo("Teste"), 3)
        self.assertEqual(auth.restante("Teste"), 7)
        auth.zerar("Teste")

    def test_lote_e_cortado_no_saldo_e_a_exportacao_acompanha(self):
        auth.zerar("Teste")
        for _ in range(8):  # sobram 2 das 10 consultas
            auth.registrar_consulta("Teste")
        cliente = cliente_logado("Teste", "123")

        codigos = ["1006.40.00", "04011010", "84713012", "87032310", "34011190"]
        resposta = cliente.post("/ncm/lote", data={"ncms": "\n".join(codigos)})
        self.assertEqual(resposta.status_code, 200)

        token = resposta.get_data(as_text=True).split("/download-lote/")[1].split("/")[0]
        payload = json.loads(cliente.get(f"/download-lote/{token}/json").data)
        # so os dois primeiros entraram - e a planilha exportada traz apenas eles
        self.assertEqual(payload["resumo"]["total"], 2)
        self.assertEqual(len(payload["ncms"]), 2)
        self.assertTrue(any("ficaram de fora" in a for a in payload["avisos"]))
        self.assertEqual(auth.restante("Teste"), 0)

        # esgotada a cota, um novo lote nem chega a ser processado
        self.assertEqual(
            cliente.post("/ncm/lote", data={"ncms": "1006.40.00"}).status_code, 403
        )
        auth.zerar("Teste")

    def test_lote_sem_limite_nao_e_cortado(self):
        cliente = cliente_logado("Cliente", "Cliente")
        codigos = ["1006.40.00", "04011010", "84713012", "87032310"]
        resposta = cliente.post("/ncm/lote", data={"ncms": "\n".join(codigos)})
        token = resposta.get_data(as_text=True).split("/download-lote/")[1].split("/")[0]
        payload = json.loads(cliente.get(f"/download-lote/{token}/json").data)
        self.assertEqual(payload["resumo"]["total"], 4)
        self.assertIsNone(auth.restante("Cliente"))

    def test_lote_vazio(self):
        cliente = cliente_logado()
        self.assertEqual(
            cliente.post("/ncm/lote", data={"ncms": "sem codigo aqui"}).status_code, 400
        )


class TestCesta(unittest.TestCase):
    """Rotina que acumula consultas e gera o relatorio consolidado."""

    def setUp(self) -> None:
        self.cliente = cliente_logado()

    def _token_cnae(self, cnaes: str) -> str:
        corpo = self.cliente.post("/analisar", data={"cnaes": cnaes}).get_data(as_text=True)
        return corpo.split("/download/")[1].split("/")[0]

    def _token_ncm(self, codigo: str) -> str:
        corpo = self.cliente.get(f"/ncm/{codigo}").get_data(as_text=True)
        return corpo.split("/download-ncm/")[1].split("/")[0]

    def _adicionar(self, tipo: str, token: str):
        return self.cliente.post(
            "/cesta/adicionar", data={"tipo": tipo, "token": token}, follow_redirects=True
        )

    def test_cesta_vazia(self):
        resposta = self.cliente.get("/cesta")
        self.assertEqual(resposta.status_code, 200)
        self.assertIn("Ainda não há consultas", resposta.get_data(as_text=True))
        self.assertEqual(self.cliente.get("/cesta/download/xlsx").status_code, 404)

    def test_acumula_cnae_e_ncm_no_mesmo_relatorio(self):
        self.assertEqual(self._adicionar("cnae", self._token_cnae("8630-5/01")).status_code, 200)
        self.assertEqual(self._adicionar("ncm", self._token_ncm("10064000")).status_code, 200)

        payload = json.loads(self.cliente.get("/cesta/download/json").data)
        self.assertEqual(payload["resumo"]["consultas"], 2)
        self.assertEqual(payload["resumo"]["consultas_cnae"], 1)
        self.assertEqual(payload["resumo"]["consultas_ncm"], 1)
        self.assertGreater(payload["resumo"]["linhas"], 1)

        tipos = {linha["Tipo"] for linha in payload["linhas"]}
        self.assertIn("Serviço (CNAE)", tipos)
        self.assertIn("Bem (NCM)", tipos)
        # as duas origens compartilham o mesmo conjunto de colunas
        for linha in payload["linhas"]:
            self.assertEqual(list(linha.keys()), COLUNAS)

        # o arroz do Anexo I entra como aliquota zero no consolidado
        arroz = [l for l in payload["linhas"] if l["Código"] == "1006.40.00"]
        self.assertTrue(any(l["cClassTrib"] == "200003" for l in arroz))
        self.assertTrue(any(l["Redução IBS (%)"] == "100" for l in arroz))
        self.assertTrue(all(l["NBS"] == "Não aplicável" for l in arroz))

    def test_contador_no_menu_e_formatos(self):
        self._adicionar("ncm", self._token_ncm("10064000"))
        self.assertIn('class="contador"', self.cliente.get("/").get_data(as_text=True))
        for formato, assinatura in (("xlsx", b"PK"), ("csv", b"Consulta"), ("json", b"{")):
            resposta = self.cliente.get(f"/cesta/download/{formato}")
            self.assertEqual(resposta.status_code, 200, formato)
            inicio = resposta.data[:16].lstrip(b"\xef\xbb\xbf")
            self.assertTrue(inicio.startswith(assinatura), f"{formato}: {inicio!r}")

    def test_remover_e_limpar(self):
        self._adicionar("ncm", self._token_ncm("10064000"))
        self._adicionar("ncm", self._token_ncm("30049099"))
        pagina = self.cliente.get("/cesta").get_data(as_text=True)
        item = re.search(r"/cesta/remover/([\w-]+)", pagina).group(1)

        self.cliente.post(f"/cesta/remover/{item}", follow_redirects=True)
        payload = json.loads(self.cliente.get("/cesta/download/json").data)
        self.assertEqual(payload["resumo"]["consultas"], 1)

        self.cliente.post("/cesta/limpar", follow_redirects=True)
        self.assertEqual(self.cliente.get("/cesta/download/json").status_code, 404)

    def test_token_expirado_nao_entra_na_cesta(self):
        self.assertEqual(
            self.cliente.post("/cesta/adicionar", data={"tipo": "ncm", "token": "xxx"}).status_code,
            404,
        )


class ErroPostgresFalso(RuntimeError):
    """Erro de banco com `diag`, que e por onde o catalogo le o sqlstate."""

    def __init__(self, sqlstate: str, restricao: str = ""):
        super().__init__(f"erro de banco {sqlstate}")
        self.diag = type("Diag", (), {"sqlstate": sqlstate,
                                      "constraint_name": restricao})()


class CursorCatalogoFalso:
    """Imita o pedaco do Postgres que o catalogo usa, guardando o que recebeu.

    Serve para provar o que nao da para ver num banco de verdade sem rede: que
    o preambulo de impersonacao sai antes de qualquer outra instrucao, em toda
    transacao, com o uuid certo.
    """

    def __init__(self, banco):
        self.banco = banco

    def __enter__(self):
        return self

    def __exit__(self, *erro):
        return False

    @property
    def rowcount(self):
        return self.banco.ultimo_rowcount

    def execute(self, sql, parametros=()):
        self.banco.executados.append((" ".join(sql.split()), parametros))
        return self.banco.responder(sql, parametros)

    def fetchall(self):
        return list(self.banco.resposta)

    def fetchone(self):
        return self.banco.resposta[0] if self.banco.resposta else None


class ConexaoCatalogoFalsa:
    def __init__(self, banco):
        self.banco = banco

    def transaction(self):
        banco = self.banco

        class Transacao:
            def __enter__(self):
                return self

            def __exit__(self, tipo, *resto):
                if tipo is not None:
                    banco.desfeita = True
                else:
                    banco.commits += 1
                return False

        return Transacao()

    def cursor(self):
        return CursorCatalogoFalso(self.banco)

    def close(self):
        self.banco.fechadas += 1


class BancoCatalogoFalso:
    """Catalogo de mentira: um dicionario (cliente, codigo) -> linha."""

    def __init__(self):
        self.produtos: dict[tuple, dict] = {}
        self.revisoes: list[dict] = []
        self.escritorios: list[dict] = [{"id": "esc-1", "nome": "Escritório Um"}]
        self.clientes_cadastrados: list[dict] = [
            {"id": "cli-1", "cnpj": "00000000000191",
             "razao_social": "Cliente Um", "regime": "lucro_presumido"},
        ]
        self.executados: list[tuple] = []
        self.resposta: list[dict] = []
        self.claims: list[str] = []
        self.papeis: list[str] = []
        self.commits = 0
        self.fechadas = 0
        self.desfeita = False
        self.ultimo_rowcount = 0
        self.erro_em = ""

    # ---- o que o cursor chama

    def responder(self, sql, parametros):
        limpo = " ".join(sql.split())
        self.resposta = []
        if self.erro_em and self.erro_em in limpo:
            raise RuntimeError("explodiu de proposito")
        if "set_config" in limpo:
            self.claims.append(parametros[0])
            return
        if limpo.startswith("set local role"):
            self.papeis.append(limpo.split()[-1])
            return
        if limpo.startswith("delete from public.produtos"):
            return self._apagar(parametros)
        if "count(*)" in limpo and "produtos_revisoes" in limpo:
            self.resposta = [{"quantos": sum(
                1 for r in self.revisoes if r["cliente_id"] == parametros[0])}]
            return
        if limpo.startswith("insert into public.produtos_revisoes"):
            return self._revisao(parametros)
        if limpo.startswith("insert into public.produtos"):
            return self._upsert(limpo, parametros)
        if limpo.startswith("update public.produtos set status = 'validado'"):
            return self._validar(parametros)
        if limpo.startswith("update public.produtos set"):
            return self._ajustar(limpo, parametros)
        if limpo.startswith("insert into public.clientes"):
            return self._criar_cliente(parametros)
        if "from public.escritorios" in limpo:
            self.resposta = [dict(e) for e in self.escritorios]
            return
        if "from public.clientes" in limpo:
            self.resposta = [dict(c) for c in self.clientes_cadastrados]
            return
        if limpo.startswith("select codigo, status"):
            return self._preservados(parametros)
        if limpo.startswith("select * from public.produtos_revisoes"):
            self.resposta = [dict(r, criado_em=None) for r in self.revisoes
                             if r["cliente_id"] == parametros[0]
                             and (len(parametros) < 3 or r["codigo"] == parametros[1])]
            return
        if limpo.startswith("select * from public.produtos") and "order by" in limpo:
            return self._listar(limpo, parametros)
        if limpo.startswith("select * from public.produtos"):
            linha = self.produtos.get((parametros[0], parametros[1]))
            self.resposta = [dict(linha)] if linha else []
            return
        if limpo.startswith("select status, count(*)"):
            contagem: dict[str, int] = {}
            for (cliente, _), linha in self.produtos.items():
                if cliente == parametros[0]:
                    contagem[linha["status"]] = contagem.get(linha["status"], 0) + 1
            self.resposta = [{"status": s, "quantos": q} for s, q in contagem.items()]
            return
        if "count(*)" in limpo and "versao_tabela" in limpo:
            self.resposta = [{"quantos": sum(
                1 for (cliente, _), linha in self.produtos.items()
                if cliente == parametros[0] and linha["versao_tabela"] != parametros[1]
            )}]
            return
        if "count(*)" in limpo:
            self.resposta = [{"quantos": len(self.produtos)}]
            return
        raise AssertionError(f"SQL nao previsto no banco falso: {limpo[:120]}")

    # ---- imitacoes

    def _upsert(self, sql, parametros):
        colunas = catalogo.COLUNAS_LOTE
        devolvidas = []
        for inicio in range(0, len(parametros), len(colunas)):
            valores = parametros[inicio:inicio + len(colunas)]
            linha = dict(zip(colunas, valores))
            chave = (linha["cliente_id"], linha["codigo"])
            atual = self.produtos.get(chave)
            if atual is None:
                linha["id"] = f"id-{len(self.produtos) + 1}"
                self.produtos[chave] = linha
                devolvidas.append({"codigo": linha["codigo"], "inserido": True})
            elif atual["status"] in catalogo.PROTEGIDOS:
                continue  # a clausula WHERE do upsert nao devolve linha
            else:
                guardado = atual["status"]
                atual.update({c: linha[c] for c in colunas
                              if c not in ("cliente_id", "codigo", "status", "motivo")})
                atual["status"] = guardado
                devolvidas.append({"codigo": linha["codigo"], "inserido": False})
        self.resposta = devolvidas

    def _listar(self, sql, parametros):
        cliente = parametros[0]
        achados = [dict(linha, id=linha.get("id", ""), updated_at=None,
                        classificado_em=None, validado_em=None)
                   for (c, _), linha in self.produtos.items() if c == cliente]
        if " and status = %s" in sql:
            achados = [l for l in achados if l["status"] == parametros[1]]
        if "ilike" in sql:
            alvo = [p for p in parametros if isinstance(p, str) and p.startswith("%")]
            if alvo:
                busca = alvo[0].strip("%").lower()
                achados = [l for l in achados
                           if busca in l["codigo"].lower()
                           or busca in (l.get("descricao") or "").lower()]
        if "order by codigo" in sql:
            achados.sort(key=lambda l: l["codigo"])
        # limit/offset de verdade: sem isso a paginacao de listar_tudo passaria
        # no teste mesmo estando quebrada.
        if "offset %s" in sql:
            inicio = int(parametros[-1])
            achados = achados[inicio:inicio + int(parametros[-2])]
        elif "limit %s" in sql:
            achados = achados[:int(parametros[-1])]
        self.resposta = achados

    def _preservados(self, parametros):
        cliente, codigos = parametros
        self.resposta = [
            {"codigo": c, "status": self.produtos[(cliente, c)]["status"],
             "cclasstrib": self.produtos[(cliente, c)]["cclasstrib"],
             "cst": self.produtos[(cliente, c)]["cst"],
             "ncm": self.produtos[(cliente, c)]["ncm"],
             "versao_tabela": self.produtos[(cliente, c)]["versao_tabela"]}
            for c in codigos if (cliente, c) in self.produtos
        ]

    def _ajustar(self, sql, parametros):
        cliente, codigo = parametros[-2], parametros[-1]
        motivo = parametros[-3]
        campos = [p.split(" = ")[0].strip()
                  for p in sql.split(" set ")[1].split(" where ")[0].split(",")]
        campos = [c for c in campos if c in catalogo.AJUSTAVEIS]
        linha = self.produtos[(cliente, codigo)]
        for nome, valor in zip(campos, parametros[:len(campos)]):
            linha[nome] = valor
        linha["status"] = "ajustado"
        linha["motivo"] = motivo
        self.resposta = [dict(linha)]

    def _criar_cliente(self, parametros):
        escritorio, cnpj, razao, regime = parametros
        if any(c["cnpj"] == cnpj for c in self.clientes_cadastrados):
            # UNIQUE (escritorio_id, cnpj) - a chave que o 23505 denuncia aqui
            raise ErroPostgresFalso("23505", "clientes_escritorio_id_cnpj_key")
        novo = {"id": f"cli-{len(self.clientes_cadastrados) + 1}", "cnpj": cnpj,
                "razao_social": razao, "regime": regime,
                "escritorio_id": escritorio}
        self.clientes_cadastrados.append(novo)
        self.resposta = [dict(novo)]

    def _apagar(self, parametros):
        cliente = parametros[0]
        chaves = [k for k in self.produtos if k[0] == cliente]
        for chave in chaves:
            del self.produtos[chave]
        # ON DELETE SET NULL: a revisao sobrevive, so perde o vinculo
        for revisao in self.revisoes:
            if revisao["cliente_id"] == cliente:
                revisao["produto_id"] = None
        self.ultimo_rowcount = len(chaves)

    def _validar(self, parametros):
        cliente, codigos = parametros
        mudados = 0
        for codigo in codigos:
            linha = self.produtos.get((cliente, codigo))
            if linha and linha["status"] != "validado":
                linha["status"] = "validado"
                mudados += 1
        self.ultimo_rowcount = mudados

    def _revisao(self, parametros):
        self.revisoes.append({
            "produto_id": parametros[0], "cliente_id": parametros[1],
            "codigo": parametros[2], "de": json.loads(parametros[3]),
            "para": json.loads(parametros[4]), "motivo": parametros[5],
        })


class TestColunaDoCodigo(unittest.TestCase):
    """O codigo do produto na planilha - a chave do catalogo."""

    def _arquivo(self, linhas):
        return _planilha_de_ncms(linhas).read()

    def _basica(self, titulo_codigo="Código interno"):
        return [
            [titulo_codigo, "Descrição", "NCM"],
            ["P-001", "Arroz tipo 1", "1006.40.00"],
            ["P-002", "Leite", "04011010"],
        ]

    def test_reconhece_codigo_sku_e_referencia_pelo_cabecalho(self):
        for titulo in ("Código interno", "SKU", "Cod. interno", "Referência",
                       "CODIGO DO PRODUTO"):
            itens, _, leitura = lote.de_planilha("p.xlsx", self._arquivo(self._basica(titulo)))
            self.assertEqual([i["codigo"] for i in itens], ["P-001", "P-002"], titulo)
            self.assertEqual(leitura["titulo_codigo"], titulo)

    def test_coluna_chamada_codigo_ncm_nao_vira_codigo_do_produto(self):
        linhas = [
            ["Código NCM", "Descrição"],
            ["1006.40.00", "Arroz"],
        ]
        itens, avisos, leitura = lote.de_planilha("p.xlsx", self._arquivo(linhas))
        self.assertEqual([i["ncm"] for i in itens], ["10064000"])
        self.assertIsNone(leitura["coluna_codigo"])
        self.assertEqual(itens[0]["codigo"], "")
        self.assertTrue(any("catálogo" in a for a in avisos))

    def test_palavra_generica_nao_e_tomada_por_codigo(self):
        linhas = [
            ["Item", "Produto", "NCM"],
            ["1", "Arroz tipo 1", "1006.40.00"],
        ]
        _, _, leitura = lote.de_planilha("p.xlsx", self._arquivo(linhas))
        self.assertIsNone(leitura["coluna_codigo"])

    def test_usuario_indica_a_coluna_por_titulo_letra_ou_numero(self):
        linhas = [
            ["Interno", "Descrição", "NCM"],
            ["X-9", "Arroz", "1006.40.00"],
        ]
        arquivo = self._arquivo(linhas)
        for pedido in ("Interno", "interno", "A", "1"):
            itens, _, leitura = lote.de_planilha("p.xlsx", arquivo, pedido)
            self.assertEqual(itens[0]["codigo"], "X-9", pedido)
            self.assertEqual(leitura["coluna_codigo"], 0, pedido)

    def test_coluna_pedida_que_nao_existe_avisa_e_cai_no_palpite(self):
        arquivo = self._arquivo(self._basica())
        itens, avisos, leitura = lote.de_planilha("p.xlsx", arquivo, "Coluna Inventada")
        self.assertTrue(any("não encontrei" in a.lower() for a in avisos))
        self.assertEqual(itens[0]["codigo"], "P-001")  # usou o palpite

    def test_pedir_a_coluna_do_ncm_como_codigo_e_recusado(self):
        arquivo = self._arquivo(self._basica())
        itens, avisos, leitura = lote.de_planilha("p.xlsx", arquivo, "NCM")
        self.assertIsNone(leitura["coluna_codigo"])
        self.assertEqual(itens[0]["codigo"], "")
        self.assertTrue(any("mesma do NCM" in a for a in avisos))

    def test_linha_sem_codigo_e_contada_e_avisada(self):
        linhas = [
            ["Código interno", "Descrição", "NCM"],
            ["P-001", "Arroz", "1006.40.00"],
            ["", "Leite", "04011010"],
        ]
        itens, avisos, leitura = lote.de_planilha("p.xlsx", self._arquivo(linhas))
        self.assertEqual(leitura["com_codigo"], 1)
        self.assertEqual(leitura["sem_codigo"], 1)
        self.assertTrue(any("não entram no catálogo" in a for a in avisos))

    def test_texto_digitado_nunca_tem_codigo(self):
        itens = lote.de_texto("1006.40.00 ARROZ TIPO 1")
        self.assertEqual(itens[0]["codigo"], "")
        self.assertEqual(itens[0]["referencia"], "ARROZ TIPO 1")

    # ------------------------------------------------- do lote ao catalogo

    def test_dois_produtos_com_o_mesmo_ncm_viram_duas_linhas(self):
        linhas = [
            ["Código interno", "Descrição", "NCM"],
            ["P-001", "Arroz tipo 1 5kg", "1006.40.00"],
            ["P-002", "Arroz tipo 1 1kg", "1006.40.00"],
        ]
        itens, _, _ = lote.de_planilha("p.xlsx", self._arquivo(linhas))
        processado = lote.processar(itens)

        # a consulta e por NCM: um resultado so, uma consulta so
        self.assertEqual(processado["consultas"], 1)
        # o catalogo e por produto: duas linhas
        para_catalogo = lote.itens_para_catalogo(processado)
        self.assertEqual([i["codigo"] for i in para_catalogo], ["P-001", "P-002"])
        self.assertEqual(para_catalogo[0]["resultado"]["ncm"],
                         para_catalogo[1]["resultado"]["ncm"])

    def test_produto_cortado_pela_cota_nao_vai_para_o_catalogo(self):
        linhas = [
            ["Código interno", "Descrição", "NCM"],
            ["P-001", "Arroz", "1006.40.00"],
            ["P-002", "Leite", "04011010"],
            ["P-003", "Sedan", "8703.23.10"],
        ]
        itens, _, _ = lote.de_planilha("p.xlsx", self._arquivo(linhas))
        processado = lote.processar(itens, cota=2)

        self.assertEqual(processado["consultas"], 2)
        codigos = [i["codigo"] for i in lote.itens_para_catalogo(processado)]
        self.assertEqual(codigos, ["P-001", "P-002"])

    def test_lote_de_texto_nao_produz_nada_para_o_catalogo(self):
        processado = lote.processar(lote.de_texto("1006.40.00 ARROZ\n04011010 LEITE"))
        self.assertEqual(processado["produtos"], [])
        self.assertEqual(lote.itens_para_catalogo(processado), [])

    # ------------------------------------------------- na tela

    def test_a_tela_do_lote_diz_de_que_coluna_veio_o_codigo(self):
        cliente = cliente_logado()
        arquivo = _planilha_de_ncms(self._basica())
        resposta = cliente.post(
            "/ncm/lote",
            data={"planilha": (arquivo, "produtos.xlsx")},
            content_type="multipart/form-data",
        )
        corpo = resposta.get_data(as_text=True)
        self.assertEqual(resposta.status_code, 200)
        self.assertIn("Código do produto lido da coluna", corpo)
        self.assertIn("Código interno", corpo)
        self.assertIn("2 produto(s) prontos para o catálogo", corpo)

    def test_a_tela_avisa_quando_nao_ha_coluna_de_codigo(self):
        cliente = cliente_logado()
        arquivo = _planilha_de_ncms([["NCM", "Descrição"], ["1006.40.00", "Arroz"]])
        resposta = cliente.post(
            "/ncm/lote",
            data={"planilha": (arquivo, "produtos.xlsx")},
            content_type="multipart/form-data",
        )
        corpo = resposta.get_data(as_text=True)
        self.assertNotIn("Código do produto lido da coluna", corpo)
        self.assertIn("não pode ser salvo no catálogo", corpo)

    def test_a_coluna_indicada_na_tela_chega_ao_leitor(self):
        cliente = cliente_logado()
        arquivo = _planilha_de_ncms([
            ["Interno", "Descrição", "NCM"],
            ["X-9", "Arroz", "1006.40.00"],
        ])
        resposta = cliente.post(
            "/ncm/lote",
            data={"planilha": (arquivo, "produtos.xlsx"), "coluna_codigo": "Interno"},
            content_type="multipart/form-data",
        )
        corpo = resposta.get_data(as_text=True)
        self.assertIn("Código do produto lido da coluna", corpo)
        self.assertIn("Interno", corpo)

    def test_o_que_sai_do_lote_e_o_que_o_catalogo_espera(self):
        linhas = [
            ["SKU", "Descrição", "NCM"],
            ["P-001", "Arroz tipo 1", "1006.40.00"],
        ]
        itens, _, _ = lote.de_planilha("p.xlsx", self._arquivo(linhas))
        para_catalogo = lote.itens_para_catalogo(lote.processar(itens))

        # a conversao do catalogo aceita o formato sem adaptacao nenhuma
        linha = catalogo.linha_do_resultado(
            para_catalogo[0]["resultado"], para_catalogo[0]["codigo"], "cli-1"
        )
        self.assertEqual(linha["codigo"], "P-001")
        self.assertEqual(linha["ncm"], "10064000")
        self.assertEqual(linha["status"], "sugerido")


class TestNomeDoProdutoDaPlanilha(unittest.TestCase):
    """A descricao que o cliente usa, em vez da descricao oficial do NCM.

    `produtos.descricao` guardava a descricao do NCM, que e generica demais
    para reconhecer o produto ("Outros", "Partes e acessorios"). Quando a
    planilha traz o nome do cliente, e ele que vale.
    """

    def _arquivo(self, linhas):
        return _planilha_de_ncms(linhas).read()

    def _com_descricao(self, titulo="Descrição do produto"):
        return [
            ["SKU", titulo, "NCM"],
            ["P-001", "Parafuso sextavado 3/8", "1006.40.00"],
            ["P-002", "Arruela lisa", "04011010"],
        ]

    # ------------------------------------------------- achar a coluna

    def test_reconhece_a_coluna_pelo_cabecalho(self):
        for titulo in ("Descrição do produto", "Descrição", "Nome do produto",
                       "DISCRIMINAÇÃO", "Mercadoria", "Produto"):
            itens, _, leitura = lote.de_planilha(
                "p.xlsx", self._arquivo(self._com_descricao(titulo))
            )
            self.assertEqual(leitura["titulo_descricao"], titulo, titulo)
            self.assertEqual([i["descricao"] for i in itens],
                             ["Parafuso sextavado 3/8", "Arruela lisa"], titulo)

    def test_coluna_chamada_descricao_ncm_nao_vira_nome_do_produto(self):
        """“Descrição NCM” é a descrição oficial, que é justamente o que se quer trocar."""
        linhas = [
            ["SKU", "Descrição NCM", "NCM"],
            ["P-001", "Outros", "1006.40.00"],
        ]
        _, _, leitura = lote.de_planilha("p.xlsx", self._arquivo(linhas))
        self.assertIsNone(leitura["coluna_descricao"])

    def test_a_coluna_do_codigo_nao_vira_a_da_descricao(self):
        """Com um cabeçalho só, o código ganha e a descrição fica sem coluna."""
        linhas = [
            ["Código do produto", "NCM"],
            ["P-001", "1006.40.00"],
        ]
        _, _, leitura = lote.de_planilha("p.xlsx", self._arquivo(linhas))
        self.assertEqual(leitura["coluna_codigo"], 0)
        self.assertIsNone(leitura["coluna_descricao"])

    def test_usuario_indica_a_coluna_pelo_titulo_ou_pela_letra(self):
        arquivo = self._arquivo([
            ["SKU", "Sem pista nenhuma", "NCM"],
            ["P-001", "Parafuso sextavado 3/8", "1006.40.00"],
        ])
        for pedido in ("Sem pista nenhuma", "B", "2"):
            itens, _, leitura = lote.de_planilha("p.xlsx", arquivo, "", pedido)
            self.assertEqual(leitura["coluna_descricao"], 1, pedido)
            self.assertEqual(itens[0]["descricao"], "Parafuso sextavado 3/8", pedido)

    def test_coluna_inventada_avisa_e_cai_no_palpite(self):
        itens, avisos, leitura = lote.de_planilha(
            "p.xlsx", self._arquivo(self._com_descricao()), "", "Coluna Inventada"
        )
        self.assertTrue(any("Coluna Inventada" in a for a in avisos))
        self.assertEqual(leitura["coluna_descricao"], 1)  # achou pelo cabecalho
        self.assertEqual(itens[0]["descricao"], "Parafuso sextavado 3/8")

    def test_apontar_a_coluna_do_ncm_e_recusado_com_aviso(self):
        itens, avisos, leitura = lote.de_planilha(
            "p.xlsx", self._arquivo(self._com_descricao()), "", "NCM"
        )
        self.assertTrue(any("mesma do NCM" in a for a in avisos))
        self.assertIsNone(leitura["coluna_descricao"])
        self.assertEqual(itens[0]["descricao"], "")

    def test_conta_quantas_descricoes_vieram(self):
        linhas = self._com_descricao()
        linhas.append(["P-003", "", "30049099"])  # sem nome
        _, _, leitura = lote.de_planilha("p.xlsx", self._arquivo(linhas))
        self.assertEqual(leitura["com_descricao"], 2)

    def test_a_coluna_indicada_volta_preenchida_na_tela(self):
        """Esvaziar o campo faria o envio seguinte parar de ler os nomes.

        E em silêncio: a gravação seguinte ainda passaria por cima dos nomes
        já guardados com a descrição genérica do NCM.
        """
        arquivo = self._arquivo([
            ["SKU", "Detalhe comercial", "NCM"],      # cabeçalho não adivinhável
            ["P-001", "Parafuso sextavado 3/8", "1006.40.00"],
        ])
        cliente = cliente_logado()
        corpo = cliente.post("/ncm/lote", data={
            "planilha": (io.BytesIO(arquivo), "p.xlsx"),
            "coluna_codigo": "SKU", "coluna_descricao": "Detalhe comercial",
        }, content_type="multipart/form-data").get_data(as_text=True)

        self.assertIn('name="coluna_descricao" value="Detalhe comercial"', corpo)
        self.assertIn('name="coluna_codigo" value="SKU"', corpo)

    # ------------------------------------------- chegar ate o catalogo

    def _linha_do_catalogo(self, linhas):
        itens, _, _ = lote.de_planilha("p.xlsx", self._arquivo(linhas))
        item = lote.itens_para_catalogo(lote.processar(itens))[0]
        return catalogo.linha_do_resultado(
            item["resultado"], item["codigo"], "cli-1",
            descricao=item.get("descricao", ""),
        )

    def test_a_descricao_da_planilha_ganha_da_descricao_do_ncm(self):
        linha = self._linha_do_catalogo(self._com_descricao())
        self.assertEqual(linha["descricao"], "Parafuso sextavado 3/8")

    def test_sem_coluna_na_planilha_vale_a_descricao_do_ncm(self):
        """O caminho antigo não regride: sem nome do cliente, fica o do NCM."""
        linha = self._linha_do_catalogo([
            ["SKU", "NCM"],
            ["P-001", "1006.40.00"],
        ])
        self.assertTrue(linha["descricao"])
        self.assertNotEqual(linha["descricao"], "P-001")

    def test_celula_vazia_cai_na_descricao_do_ncm(self):
        linha = self._linha_do_catalogo([
            ["SKU", "Descrição do produto", "NCM"],
            ["P-001", "   ", "1006.40.00"],
        ])
        self.assertTrue(linha["descricao"].strip())

    def test_descricao_enorme_e_cortada(self):
        linha = catalogo.linha_do_resultado(
            {"ncm": "10064000", "cclasstrib": []}, "P-001", "cli-1",
            descricao="x" * 2500,
        )
        self.assertEqual(len(linha["descricao"]), 2000)


def _build_dataset():
    """O script de build, carregado pelo caminho (scripts/ nao e pacote)."""
    import importlib.util

    caminho = Path(__file__).resolve().parents[1] / "scripts" / "build_dataset.py"
    spec = importlib.util.spec_from_file_location("build_dataset", caminho)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


class TestCodigosNacionalEMunicipal(unittest.TestCase):
    """cTribNac do Anexo B e a camada municipal de servico por cima dele."""

    IBGE = "1506807"

    @classmethod
    def setUpClass(cls) -> None:
        cls.b = base()

    # ------------------------------------------------------------ dataset

    def test_o_zero_a_esquerda_sobrevive_ao_build(self):
        """A célula vem como número: 010101 chegaria como 10101."""
        codigos = {c["ctribnac"] for c in self.b.ctribnac}
        self.assertIn("010101", codigos)
        self.assertNotIn("10101", codigos)
        self.assertTrue(all(len(c) == 6 and c.isdigit() for c in codigos))

    def test_a_lista_nacional_esta_inteira(self):
        self.assertEqual(len(self.b.ctribnac), 338)

    def test_todo_codigo_municipal_aponta_para_um_nacional_conhecido(self):
        nacionais = {c["ctribnac"] for c in self.b.ctribnac}
        municipais = {s["ctribnac"] for s in self.b.municipios[self.IBGE]["servicos"]}
        self.assertEqual(municipais - nacionais, set())

    def test_o_codigo_sem_item_na_lc116_entra_marcado_e_fora_do_indice(self):
        """990101 é 'sem incidência de ISSQN e ICMS': não tem item, por definição."""
        fora = [c for c in self.b.ctribnac if not c["na_lc116"]]
        self.assertEqual([c["ctribnac"] for c in fora], ["990101"])
        self.assertNotIn("99.01", self.b.ctribnac_por_item)

    def test_o_build_recusa_codigo_municipal_fora_do_anexo_b(self):
        """Divergência entre a tabela do município e a nacional é para alguém olhar."""
        bd = _build_dataset()
        with self.assertRaises(SystemExit) as erro:
            bd.build_municipios_servicos({"010101"})  # só um código seria válido
        self.assertIn("fora do Anexo B", str(erro.exception))

    def test_a_relacao_e_muitos_para_muitos_nos_dois_sentidos(self):
        por_nacional, por_municipal = {}, {}
        for s in self.b.municipios[self.IBGE]["servicos"]:
            por_nacional.setdefault(s["ctribnac"], set()).add(s["codigo_municipal"])
            por_municipal.setdefault(s["codigo_municipal"], set()).add(s["ctribnac"])
        self.assertTrue(any(len(v) > 1 for v in por_nacional.values()))
        self.assertTrue(any(len(v) > 1 for v in por_municipal.values()))

    # --------------------------------------------------------- correlacao

    def test_o_item_carrega_o_nacional_e_o_municipal(self):
        codigos = correlacao._codigos_do_item("01.03")
        self.assertEqual([c["ctribnac"] for c in codigos], ["010301", "010302"])
        municipais = {m["codigo"] for c in codigos for m in c["municipais"]}
        self.assertEqual(municipais, {"003", "010", "011", "012"})

    def test_nacional_que_o_municipio_nao_administra_vem_sem_par(self):
        por_codigo = {c["ctribnac"]: c["municipais"]
                      for c in correlacao._codigos_do_item("20.01")}
        self.assertEqual(por_codigo["200102"], [])

    def test_a_aliquota_sai_por_codigo_e_nao_por_item(self):
        """O item 08.01 tem 2% e 3% conforme o código: uma só mentiria num deles."""
        aliquotas = {m["aliquota"]
                     for c in correlacao._codigos_do_item("08.01")
                     for m in c["municipais"]}
        self.assertEqual(aliquotas, {"2", "3"})

    def test_a_correlacao_de_um_cnae_traz_os_codigos(self):
        resultados = correlacionar(
            [Atividade(cnae="6201501", descricao="Desenvolvimento de programas",
                       principal=True)]
        )
        codigos = resultados[0]["itens"][0]["codigos"]
        self.assertEqual(codigos[0]["ctribnac"], "010101")
        self.assertEqual([m["codigo"] for m in codigos[0]["municipais"]], ["001"])

    def test_a_trilha_de_bens_nao_ganha_ctribnac(self):
        """Mercadoria não tem código de serviço: a planilha é de ISS."""
        resultados = correlacionar(
            [Atividade(cnae="4711302", descricao="Comércio varejista", principal=True)]
        )
        self.assertTrue(resultados[0]["bens"]["aplicavel"])
        self.assertEqual(resultados[0]["itens"], [])

    # --------------------------------------------------------- exportacao

    def test_o_detalhe_exportado_ganha_as_colunas(self):
        resultados = correlacionar(
            [Atividade(cnae="6201501", descricao="Desenvolvimento", principal=True)]
        )
        linha = linhas_detalhe(resultados)[0]
        self.assertEqual(linha["cTribNac"], "010101")
        self.assertEqual(linha["Município"], "Santarém/PA")
        self.assertEqual(linha["Código municipal"], "010101\u2192001")
        self.assertEqual(linha["Alíquota ISS (%)"], "3")

    def test_as_colunas_chegam_ao_arquivo_e_nao_so_ao_dicionario(self):
        """O CSV tem cabeçalho fixo e ignora chave extra em silêncio."""
        from app import relatorio

        resultados = correlacionar(
            [Atividade(cnae="6201501", descricao="Desenvolvimento", principal=True)]
        )
        csv_bruto = relatorio.gerar_csv(resultados).decode("utf-8-sig")
        cabecalho, primeira = csv_bruto.splitlines()[0], csv_bruto.splitlines()[1]
        for coluna in ("cTribNac", "Município", "Código municipal", "Alíquota ISS (%)"):
            self.assertIn(coluna, cabecalho, coluna)
        self.assertIn("010101", primeira)
        self.assertGreater(len(relatorio.gerar_xlsx({}, resultados)), 0)

    def test_a_cesta_carrega_os_codigos_e_nao_quebra_com_ncm(self):
        """A cesta remapeia os campos e o DictWriter dela exige todas as chaves."""
        from app import cesta as mod_cesta
        from app.ncm import consultar as consultar_ncm_

        resultados = correlacionar(
            [Atividade(cnae="6201501", descricao="Desenvolvimento", principal=True)]
        )
        linhas = mod_cesta.linhas_cnae(resultados)
        self.assertEqual(linhas[0]["cTribNac"], "010101")
        for coluna in ("cTribNac", "Município", "Código municipal", "Alíquota ISS (%)"):
            self.assertIn(coluna, mod_cesta.COLUNAS, coluna)

    def test_a_linha_de_bens_tem_as_colunas_vazias_e_nao_ausentes(self):
        """Coluna que some numa linha e aparece noutra quebra a planilha."""
        resultados = correlacionar(
            [Atividade(cnae="4711302", descricao="Comércio varejista", principal=True)]
        )
        linha = linhas_detalhe(resultados)[0]
        for coluna in ("cTribNac", "Município", "Código municipal", "Alíquota ISS (%)"):
            self.assertEqual(linha[coluna], "", coluna)

    # -------------------------------------------------------------- telas

    def test_a_consulta_acha_pelos_dois_codigos_e_pela_descricao(self):
        cliente = cliente_logado()
        for termo, esperado in (("010301", "010301"), ("003", "010301"),
                                ("hospedagem", "010302")):
            corpo = cliente.get(
                f"/consulta?tipo=ctribnac&q={termo}").get_data(as_text=True)
            self.assertIn(esperado, corpo, termo)

    def test_a_consulta_diz_quando_o_municipio_nao_administra(self):
        corpo = cliente_logado().get(
            "/consulta?tipo=ctribnac&q=990101").get_data(as_text=True)
        self.assertIn("não administrado por Santarém", corpo)

    def test_o_resultado_mostra_os_codigos_com_o_municipio_nomeado(self):
        """Alíquota de ISS sem o município ao lado engana."""
        corpo = cliente_logado().post(
            "/analisar", data={"cnaes": "6201501"}).get_data(as_text=True)
        self.assertIn("010101", corpo)
        self.assertIn("Santarém/PA", corpo)

    # ------------------------------------------------------- configuracao

    def test_municipio_inexistente_deixa_o_nacional_de_pe(self):
        anterior = os.environ.get("RTC_MUNICIPIO")
        os.environ["RTC_MUNICIPIO"] = "9999999"
        try:
            self.assertIsNone(dados.municipio_ativo())
            codigos = correlacao._codigos_do_item("01.03")
            self.assertEqual([c["ctribnac"] for c in codigos], ["010301", "010302"])
            self.assertEqual([m for c in codigos for m in c["municipais"]], [])
            corpo = cliente_logado().post(
                "/analisar", data={"cnaes": "6201501"}).get_data(as_text=True)
            self.assertIn("Nenhuma tabela municipal carregada", corpo)
        finally:
            if anterior is None:
                os.environ.pop("RTC_MUNICIPIO", None)
            else:
                os.environ["RTC_MUNICIPIO"] = anterior


class TestProdutosNaExportacao(unittest.TestCase):
    """A aba por produto: cada linha da planilha, nao cada NCM.

    As abas por NCM deduplicam de proposito - NCM repetido custa uma consulta
    so. O efeito colateral e que dois produtos diferentes no mesmo NCM viravam
    uma linha, com a descricao do primeiro, e o segundo sumia do relatorio.
    Numa planilha de 19.474 linhas que tem 733 NCM, quase tudo sumia.
    """

    def _lote(self, linhas):
        itens, _, _ = lote.de_planilha(
            "p.xlsx", _planilha_de_ncms(linhas).getvalue())
        return lote.processar(itens)

    def _aba(self, dados, nome="Produtos da planilha"):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(dados))
        if nome not in wb.sheetnames:
            return None
        return [l for l in wb[nome].iter_rows(values_only=True)]

    def test_produto_que_divide_ncm_nao_some(self):
        l = self._lote([
            ["Codigo", "NCM", "Descricao do produto"],
            ["P-1", "0101.21.00", "Cavalo reprodutor Mangalarga"],
            ["P-2", "0101.21.00", "Egua reprodutora Quarto de Milha"],
        ])
        self.assertEqual(len(l["resultados"]), 1, "um NCM so, como antes")
        produtos = lote.linhas_produtos(l)
        self.assertEqual([p["Produto"] for p in produtos],
                         ["Cavalo reprodutor Mangalarga",
                          "Egua reprodutora Quarto de Milha"])

    def test_descricao_sem_codigo_de_produto_tambem_vale(self):
        """Planilha so com nome do produto: o filtro exigia codigo e a
        descricao se perdia inteira."""
        l = self._lote([
            ["NCM", "Descricao do produto"],
            ["0101.21.00", "Cavalo reprodutor"],
        ])
        self.assertEqual([p["Produto"] for p in lote.linhas_produtos(l)],
                         ["Cavalo reprodutor"])

    def test_cada_produto_leva_a_classificacao_do_seu_ncm(self):
        l = self._lote([
            ["Codigo", "NCM", "Descricao do produto"],
            ["P-1", "0101.21.00", "Cavalo reprodutor"],
            ["P-3", "0201.10.00", "Carcaca bovina"],
        ])
        por_produto = {p["Produto"]: p for p in lote.linhas_produtos(l)}
        resumo = {r["NCM"]: r for r in lote.linhas_resumo(l)}
        for nome, linha in por_produto.items():
            igual = resumo[linha["NCM"]]
            self.assertEqual(linha["Enquadramento"], igual["Enquadramento"], nome)
            self.assertEqual(linha["cClassTrib"], igual["cClassTrib"], nome)
            self.assertEqual(linha["Descrição do NCM"], igual["Descrição"], nome)

    def test_a_aba_entra_no_excel(self):
        l = self._lote([
            ["Codigo", "NCM", "Descricao do produto"],
            ["P-1", "0101.21.00", "Cavalo reprodutor"],
        ])
        linhas = self._aba(relatorio.gerar_xlsx_lote(l))
        self.assertIsNotNone(linhas, "a aba de produtos tem de existir")
        self.assertEqual(linhas[0][:4],
                         ("Código", "Produto", "NCM", "Descrição do NCM"))
        self.assertEqual(linhas[1][:3], ("P-1", "Cavalo reprodutor", "0101.21.00"))

    def test_sem_produto_nao_inventa_aba(self):
        """Lista digitada nao tem produto: a aba nao deve aparecer vazia."""
        l = lote.processar(lote.de_texto("0101.21.00"))
        self.assertIsNone(self._aba(relatorio.gerar_xlsx_lote(l)))

    def test_as_abas_por_ncm_seguem_como_estavam(self):
        """O pedido foi acrescentar, nao mexer no que ja existe."""
        l = self._lote([
            ["Codigo", "NCM", "Descricao do produto"],
            ["P-1", "0101.21.00", "Cavalo reprodutor"],
            ["P-2", "0101.21.00", "Egua reprodutora"],
        ])
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(relatorio.gerar_xlsx_lote(l)))
        self.assertEqual(wb.sheetnames,
                         ["Resumo por NCM", "Detalhado", "Produtos da planilha",
                          "Indicadores", "Fontes"])
        # uma linha de cabecalho e uma de NCM: a deduplicacao continua
        self.assertEqual(wb["Resumo por NCM"].max_row, 2)

    def test_a_tela_nao_promete_salvar_o_que_o_catalogo_recusa(self):
        """`produtos` passou a aceitar produto so com nome, para a exportacao.

        O botao do catalogo e a contagem liam essa mesma lista, entao a tela
        passava a oferecer "salvar 1 produto" num lote que gravaria zero - e
        `app/main.py` ja documentava o contrario: sem codigo na planilha, o
        botao nem aparece.
        """
        l = self._lote([
            ["NCM", "Descricao do produto"],
            ["0101.21.00", "Cavalo reprodutor"],
        ])
        self.assertEqual(len(l["produtos"]), 1, "existe para a exportacao")
        self.assertEqual(lote.produtos_com_codigo(l), [],
                         "mas nao existe para o catalogo")

    def test_planilha_mista_nao_infla_a_contagem(self):
        """Com codigo em parte das linhas, a tela contava as duas."""
        l = self._lote([
            ["Codigo", "NCM", "Descricao do produto"],
            ["P-1", "0101.21.00", "Cavalo"],
            ["", "0201.10.00", "Carcaca sem codigo"],
        ])
        self.assertEqual(len(l["produtos"]), 2, "os dois saem na exportacao")
        self.assertEqual([p["codigo"] for p in lote.produtos_com_codigo(l)], ["P-1"])
        self.assertEqual(len(lote.itens_para_catalogo(l)), 1,
                         "a contagem da tela tem de bater com o que grava")

    def test_o_catalogo_continua_exigindo_codigo(self):
        """`produtos` passou a aceitar so-descricao, para a exportacao. O
        catalogo e indexado por codigo e recusa quem nao tem, entao o produto
        sem codigo tem de parar antes de chegar la."""
        l = self._lote([
            ["NCM", "Descricao do produto"],
            ["0101.21.00", "Cavalo reprodutor"],
        ])
        self.assertEqual(lote.linhas_produtos(l)[0]["Produto"], "Cavalo reprodutor")
        self.assertEqual(lote.itens_para_catalogo(l), [])


class TestCatalogoDeProdutos(unittest.TestCase):
    """Gravacao do catalogo com impersonacao por transacao."""

    UUID = "3f2b1c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
    CLIENTE = "cli-1"

    def setUp(self) -> None:
        self.banco = BancoCatalogoFalso()
        self._abrir = catalogo._abrir
        catalogo._abrir = lambda: ConexaoCatalogoFalsa(self.banco)
        self._url = os.environ.get("RTC_CATALOGO_URL")
        os.environ["RTC_CATALOGO_URL"] = "postgresql://classificador@exemplo/postgres"

    def tearDown(self) -> None:
        catalogo._abrir = self._abrir
        if self._url is None:
            os.environ.pop("RTC_CATALOGO_URL", None)
        else:
            os.environ["RTC_CATALOGO_URL"] = self._url

    def _item(self, codigo, ncm="10063021", classes=None, encontrado=True, vigente=True):
        return {
            "codigo": codigo,
            "resultado": {
                "ncm": ncm,
                "descricao": f"Produto {codigo}",
                "encontrado": encontrado,
                "vigente": vigente,
                "enquadramento": "Regime diferenciado",
                "anexos": ["Anexo I item 1"],
                "alertas": ["confira o anexo"],
                "cclasstrib": classes if classes is not None else [
                    {"cclasstrib": "200001", "cst": "200", "p_red_ibs": "60",
                     "p_red_cbs": "60", "anexo": "I", "item": "1.1"}
                ],
            },
        }

    # ------------------------------------------------- impersonacao

    def test_toda_transacao_impersona_antes_de_qualquer_consulta(self):
        catalogo.clientes(self.UUID)
        self.assertEqual(self.banco.claims, [json.dumps({"sub": self.UUID,
                                                         "role": "authenticated"})])
        self.assertEqual(self.banco.papeis, ["authenticated"])
        primeiras = [sql for sql, _ in self.banco.executados[:2]]
        self.assertIn("set_config", primeiras[0])
        self.assertEqual(primeiras[1], "set local role authenticated")

    def test_sem_identidade_nem_chega_a_abrir_conexao(self):
        for ruim in ("", None, "nao-e-uuid", "123"):
            with self.assertRaises(catalogo.ErroCatalogo) as caso:
                catalogo.clientes(ruim)
            self.assertIn("identificador no Supabase", str(caso.exception))
        self.assertEqual(self.banco.executados, [])
        self.assertEqual(self.banco.fechadas, 0)

    def test_erro_no_meio_desfaz_a_transacao(self):
        self.banco.erro_em = "insert into public.produtos"
        with self.assertRaises(catalogo.ErroCatalogo):
            catalogo.gravar_lote(self.UUID, self.CLIENTE, [self._item("A1")])
        self.assertTrue(self.banco.desfeita)
        self.assertEqual(self.banco.commits, 0)
        self.assertEqual(self.banco.fechadas, 1)

    def test_a_conexao_fecha_mesmo_dando_erro(self):
        self.banco.erro_em = "from public.clientes"
        with self.assertRaises(catalogo.ErroCatalogo):
            catalogo.clientes(self.UUID)
        self.assertEqual(self.banco.fechadas, 1)

    # ------------------------------------------------- gravacao do lote

    def test_grava_insere_e_depois_atualiza(self):
        resultado = catalogo.gravar_lote(self.UUID, self.CLIENTE,
                                         [self._item("A1"), self._item("A2")])
        self.assertEqual((resultado["gravados"], resultado["atualizados"]), (2, 0))
        self.assertEqual(len(self.banco.produtos), 2)

        de_novo = catalogo.gravar_lote(self.UUID, self.CLIENTE, [self._item("A1")])
        self.assertEqual((de_novo["gravados"], de_novo["atualizados"]), (0, 1))
        self.assertEqual(len(self.banco.produtos), 2)

    def test_decisao_humana_nao_e_derrubada_por_reprocessamento(self):
        catalogo.gravar_lote(self.UUID, self.CLIENTE, [self._item("A1")])
        self.banco.produtos[(self.CLIENTE, "A1")]["status"] = "validado"
        self.banco.produtos[(self.CLIENTE, "A1")]["cclasstrib"] = "000001"

        outro = [{"cclasstrib": "999999", "cst": "900", "p_red_ibs": "",
                  "p_red_cbs": "", "anexo": "X", "item": "9"}]
        resultado = catalogo.gravar_lote(self.UUID, self.CLIENTE,
                                         [self._item("A1", classes=outro)])

        self.assertEqual((resultado["gravados"], resultado["atualizados"]), (0, 0))
        self.assertEqual(self.banco.produtos[(self.CLIENTE, "A1")]["cclasstrib"], "000001")
        preservado = resultado["preservados"][0]
        self.assertEqual(preservado["status"], "validado")
        self.assertTrue(preservado["diverge"])
        self.assertEqual(preservado["no_catalogo"]["cclasstrib"], "000001")
        self.assertEqual(preservado["sugerido_agora"]["cclasstrib"], "999999")

    def test_ajustado_tambem_e_protegido(self):
        catalogo.gravar_lote(self.UUID, self.CLIENTE, [self._item("A1")])
        self.banco.produtos[(self.CLIENTE, "A1")]["status"] = "ajustado"
        resultado = catalogo.gravar_lote(self.UUID, self.CLIENTE, [self._item("A1")])
        self.assertEqual(resultado["atualizados"], 0)
        self.assertEqual(resultado["preservados"][0]["status"], "ajustado")

    def test_recusa_item_sem_codigo_ou_com_ncm_curto_sem_perder_o_resto(self):
        resultado = catalogo.gravar_lote(self.UUID, self.CLIENTE, [
            self._item("A1"),
            self._item("", ncm="10063021"),
            self._item("A3", ncm="1006"),
        ])
        self.assertEqual(resultado["gravados"], 1)
        motivos = " ".join(r["motivo"] for r in resultado["recusados"])
        self.assertIn("sem código", motivos)
        self.assertIn("8 dígitos", motivos)
        self.assertEqual(len(self.banco.produtos), 1)

    def test_codigo_repetido_na_planilha_para_antes_de_gravar(self):
        with self.assertRaises(catalogo.ErroCatalogo) as caso:
            catalogo.gravar_lote(self.UUID, self.CLIENTE,
                                 [self._item("A1"), self._item("A1")])
        self.assertIn("mesmo código", str(caso.exception))
        self.assertEqual(self.banco.executados, [])

    def test_lote_grande_vai_em_partes_numa_transacao_so(self):
        itens = [self._item(f"P{n:04d}") for n in range(catalogo.LOTE_POR_VEZ + 25)]
        resultado = catalogo.gravar_lote(self.UUID, self.CLIENTE, itens)
        self.assertEqual(resultado["gravados"], len(itens))
        inserts = [sql for sql, _ in self.banco.executados
                   if sql.startswith("insert into public.produtos (")]
        self.assertEqual(len(inserts), 2)
        self.assertEqual(self.banco.commits, 1)
        self.assertEqual(self.banco.claims.count(
            json.dumps({"sub": self.UUID, "role": "authenticated"})), 1)

    # ------------------------------------------------- conversao

    def test_primeiro_cclasstrib_vale_e_os_outros_viram_candidatos(self):
        classes = [
            {"cclasstrib": "200001", "cst": "200", "p_red_ibs": "60",
             "p_red_cbs": "60", "anexo": "I", "item": "1.1"},
            {"cclasstrib": "000001", "cst": "000", "p_red_ibs": "",
             "p_red_cbs": "", "anexo": "", "item": ""},
        ]
        linha = catalogo.linha_do_resultado(
            self._item("A1", classes=classes)["resultado"], "A1", self.CLIENTE)
        self.assertEqual(linha["cclasstrib"], "200001")
        self.assertEqual(linha["p_red_ibs"], 60.0)
        self.assertEqual(json.loads(linha["candidatos"])[0]["cclasstrib"], "000001")
        self.assertEqual(linha["confianca"], "media")
        self.assertEqual(linha["status"], "sugerido")

    def test_reducao_vazia_vira_nulo_e_nao_zero(self):
        self.assertIsNone(catalogo._numero(""))
        self.assertIsNone(catalogo._numero(None))
        self.assertEqual(catalogo._numero("0"), 0.0)
        self.assertEqual(catalogo._numero("60,5"), 60.5)

    def test_confianca_baixa_quando_o_ncm_nao_esta_vigente(self):
        self.assertEqual(catalogo._confianca({"encontrado": True, "vigente": False,
                                              "cclasstrib": [{}]}), "baixa")
        self.assertEqual(catalogo._confianca({"encontrado": False, "vigente": False,
                                              "cclasstrib": []}), "baixa")
        self.assertEqual(catalogo._confianca({"encontrado": True, "vigente": True,
                                              "cclasstrib": [{}]}), "alta")

    def test_todo_produto_sai_datado_com_a_versao_das_tabelas(self):
        linha = catalogo.linha_do_resultado(self._item("A1")["resultado"], "A1",
                                            self.CLIENTE)
        self.assertEqual(linha["versao_tabela"], catalogo.versao_das_tabelas())
        self.assertRegex(linha["versao_tabela"], r"^\d{4}-\d{2}-\d{2}$")

    # ------------------------------------------------- ajuste e validacao

    def test_ajuste_exige_motivo_e_registra_a_revisao(self):
        catalogo.gravar_lote(self.UUID, self.CLIENTE, [self._item("A1")])

        with self.assertRaises(catalogo.ErroCatalogo):
            catalogo.ajustar(self.UUID, self.CLIENTE, "A1",
                             {"cclasstrib": "000001"}, motivo="   ")
        self.assertEqual(self.banco.revisoes, [])

        catalogo.ajustar(self.UUID, self.CLIENTE, "A1",
                         {"cclasstrib": "000001", "cst": "000"},
                         motivo="produto não se enquadra no anexo I")

        linha = self.banco.produtos[(self.CLIENTE, "A1")]
        self.assertEqual(linha["status"], "ajustado")
        self.assertEqual(linha["cclasstrib"], "000001")

        revisao = self.banco.revisoes[0]
        self.assertEqual(revisao["de"]["cclasstrib"], "200001")
        self.assertEqual(revisao["para"]["cclasstrib"], "000001")
        self.assertIn("anexo I", revisao["motivo"])

    def test_ajuste_ignora_campo_que_nao_e_da_classificacao(self):
        catalogo.gravar_lote(self.UUID, self.CLIENTE, [self._item("A1")])
        with self.assertRaises(catalogo.ErroCatalogo) as caso:
            catalogo.ajustar(self.UUID, self.CLIENTE, "A1",
                             {"status": "validado", "cliente_id": "outro"},
                             motivo="tentativa")
        self.assertIn("Nada a ajustar", str(caso.exception))

    def test_ajuste_recusa_ncm_que_nao_tem_8_digitos(self):
        catalogo.gravar_lote(self.UUID, self.CLIENTE, [self._item("A1")])
        with self.assertRaises(catalogo.ErroCatalogo):
            catalogo.ajustar(self.UUID, self.CLIENTE, "A1", {"ncm": "1006"},
                             motivo="corrigindo")

    def test_validacao_conta_so_o_que_mudou(self):
        catalogo.gravar_lote(self.UUID, self.CLIENTE,
                             [self._item("A1"), self._item("A2")])
        self.assertEqual(catalogo.validar(self.UUID, self.CLIENTE, ["A1", "A2"]), 2)
        self.assertEqual(catalogo.validar(self.UUID, self.CLIENTE, ["A1"]), 0)
        self.assertEqual(catalogo.validar(self.UUID, self.CLIENTE, []), 0)

    # ------------------------------------------------- configuracao

    def test_sem_url_configurada_o_catalogo_se_declara_desligado(self):
        catalogo._abrir = self._abrir
        os.environ.pop("RTC_CATALOGO_URL", None)
        self.assertFalse(catalogo.disponivel())
        self.assertFalse(catalogo.situacao()["ligado"])
        with self.assertRaises(catalogo.ErroCatalogo) as caso:
            catalogo.clientes(self.UUID)
        self.assertIn("RTC_CATALOGO_URL", str(caso.exception))

    def test_a_senha_do_banco_nunca_vai_para_a_tela(self):
        os.environ["RTC_CATALOGO_URL"] = (
            "postgresql://classificador:SENHA_SECRETA@pooler.exemplo.com:5432/postgres"
        )
        detalhe = catalogo.situacao()["detalhe"]
        self.assertNotIn("SENHA_SECRETA", detalhe)
        self.assertIn("pooler.exemplo.com", detalhe)


class TestCompararCatalogo(unittest.TestCase):
    """A comparacao pura: sem Flask, sem banco, so duas listas."""

    def _catalogo(self):
        return [
            {"codigo": "P-001", "ncm": "10064000", "descricao": "Outros",
             "status": "sugerido"},
            {"codigo": "P-002", "ncm": "04011010", "descricao": "Leite integral",
             "status": "validado"},
        ]

    def test_ncm_diferente_vira_divergencia(self):
        r = conciliacao.comparar(self._catalogo(), [
            {"codigo": "P-001", "ncm": "0401.10.10", "descricao": "Outros"},
        ])
        self.assertEqual(len(r["divergentes"]), 1)
        d = r["divergentes"][0]
        self.assertEqual(d["campos"], ["ncm"])
        self.assertEqual(d["de"]["ncm"], "10064000")
        self.assertEqual(d["para"]["ncm"], "04011010")   # pontuacao normalizada

    def test_descricao_diferente_vira_divergencia(self):
        r = conciliacao.comparar(self._catalogo(), [
            {"codigo": "P-001", "ncm": "10064000", "descricao": "Arroz tipo 1"},
        ])
        self.assertEqual(r["divergentes"][0]["campos"], ["descricao"])

    def test_os_dois_campos_saem_numa_entrada_so(self):
        """Aplicar metade da correção deixaria o produto errado de outro jeito."""
        r = conciliacao.comparar(self._catalogo(), [
            {"codigo": "P-001", "ncm": "30049099", "descricao": "Arroz tipo 1"},
        ])
        self.assertEqual(len(r["divergentes"]), 1)
        self.assertEqual(r["divergentes"][0]["campos"], ["ncm", "descricao"])

    def test_quem_confere_e_contado_e_nao_listado(self):
        r = conciliacao.comparar(self._catalogo(), [
            {"codigo": "P-001", "ncm": "1006.40.00", "descricao": "Outros"},
        ])
        self.assertEqual(r["iguais"], 1)
        self.assertEqual(r["divergentes"], [])

    def test_separa_o_que_so_esta_de_um_lado(self):
        r = conciliacao.comparar(self._catalogo(), [
            {"codigo": "P-001", "ncm": "10064000", "descricao": "Outros"},
            {"codigo": "P-099", "ncm": "30049099", "descricao": "Produto novo"},
        ])
        self.assertEqual([d["codigo"] for d in r["so_na_planilha"]], ["P-099"])
        self.assertEqual([d["codigo"] for d in r["so_no_catalogo"]], ["P-002"])

    def test_codigo_casa_ignorando_caixa_e_espaco(self):
        r = conciliacao.comparar(self._catalogo(), [
            {"codigo": "  p-001 ", "ncm": "10064000", "descricao": "Outros"},
        ])
        self.assertEqual(r["iguais"], 1)
        self.assertEqual(r["so_na_planilha"], [])

    def test_planilha_sem_descricao_so_compara_ncm_e_avisa(self):
        """Sem a coluna, comparar nome marcaria o catálogo inteiro como divergente."""
        r = conciliacao.comparar(self._catalogo(), [
            {"codigo": "P-001", "ncm": "10064000", "descricao": ""},
            {"codigo": "P-002", "ncm": "04011010", "descricao": ""},
        ])
        self.assertEqual(r["divergentes"], [])
        self.assertTrue(any("não trouxe descrição" in a for a in r["avisos"]))

    def test_codigo_repetido_na_planilha_avisa_e_vale_o_primeiro(self):
        r = conciliacao.comparar(self._catalogo(), [
            {"codigo": "P-001", "ncm": "30049099", "descricao": "Primeira"},
            {"codigo": "P-001", "ncm": "04011010", "descricao": "Segunda"},
        ])
        self.assertTrue(any("mais de uma vez" in a for a in r["avisos"]))
        self.assertEqual(r["divergentes"][0]["para"]["ncm"], "30049099")

    def test_linha_sem_codigo_e_ignorada(self):
        r = conciliacao.comparar(self._catalogo(), [
            {"codigo": "", "ncm": "30049099", "descricao": "Sem código"},
        ])
        self.assertEqual(r["so_na_planilha"], [])
        self.assertEqual(r["total_planilha"], 0)

    def test_aplicaveis_so_alcanca_o_que_estava_na_comparacao(self):
        """Código forjado no formulário não pode alcançar produto de fora."""
        r = conciliacao.comparar(self._catalogo(), [
            {"codigo": "P-001", "ncm": "30049099", "descricao": "Outros"},
        ])
        self.assertEqual(
            [d["codigo"] for d in conciliacao.aplicaveis(r, ["P-001", "P-002", "X-999"])],
            ["P-001"],
        )

    def test_a_exportacao_achata_os_tres_grupos(self):
        r = conciliacao.comparar(self._catalogo(), [
            {"codigo": "P-001", "ncm": "30049099", "descricao": "Outros"},
            {"codigo": "P-099", "ncm": "30049099", "descricao": "Novo"},
        ])
        situacoes = [l["Situação"] for l in conciliacao.linhas_para_planilha(r)]
        self.assertEqual(situacoes, ["Divergente", "Só na planilha", "Só no catálogo"])
        self.assertGreater(len(relatorio.gerar_xlsx_conciliacao(r, {"razao_social": "X"})), 0)


class TestConciliacaoNaoPerdeProduto(unittest.TestCase):
    """Os quatro buracos da revisao do PR: cada um falhava em silencio."""

    def _produto(self, codigo, descricao, ncm="10064000"):
        return {"codigo": codigo, "descricao": descricao, "ncm": ncm,
                "status": "sugerido"}

    # -------------------------------------------------- caixa do codigo

    def test_codigo_que_so_difere_na_caixa_nao_some_do_catalogo(self):
        # unique (cliente_id, codigo) e sobre o texto exato: sao dois produtos.
        catalogo_ = [self._produto("ABC", "Um"), self._produto("abc", "Dois")]
        r = conciliacao.comparar(catalogo_, [])
        self.assertEqual(r["total_catalogo"], 2)
        self.assertEqual([d["codigo"] for d in r["so_no_catalogo"]], ["ABC", "abc"])

    def test_casa_pelo_codigo_exato_e_nao_pelo_parecido(self):
        # NCM diferentes: so assim da para ver se a correcao foi no produto
        # certo. A planilha traz ABC, e o de-para tem de sair de ABC.
        catalogo_ = [self._produto("ABC", "Um", ncm="10064000"),
                     self._produto("abc", "Dois", ncm="04011010")]
        r = conciliacao.comparar(catalogo_, [{"codigo": "ABC", "ncm": "30049099",
                                              "descricao": "Um"}])
        self.assertEqual([d["codigo"] for d in r["divergentes"]], ["ABC"])
        self.assertEqual(r["divergentes"][0]["de"]["ncm"], "10064000")
        self.assertEqual([d["codigo"] for d in r["so_no_catalogo"]], ["abc"])

    def test_ambiguo_na_caixa_fica_de_fora_em_vez_de_corrigir_o_errado(self):
        catalogo_ = [self._produto("ABC", "Um"), self._produto("abc", "Dois")]
        r = conciliacao.comparar(catalogo_, [{"codigo": "AbC", "ncm": "30049099",
                                              "descricao": "Outro"}])
        self.assertEqual(r["divergentes"], [])
        self.assertEqual([d["codigo"] for d in r["so_na_planilha"]], ["AbC"])
        self.assertTrue(any("mais de um produto" in a for a in r["avisos"]))

    def test_recuo_pela_caixa_quando_nao_ha_duvida_e_avisado(self):
        r = conciliacao.comparar([self._produto("P-1", "Um")],
                                 [{"codigo": "p-1", "ncm": "30049099",
                                   "descricao": "Um"}])
        self.assertEqual([d["codigo"] for d in r["divergentes"]], ["P-1"])
        self.assertTrue(any("maiúsculas" in a for a in r["avisos"]))

    def test_o_par_exato_tem_preferencia_sobre_o_recuo(self):
        # 'p-1' nao pode tomar o produto 'P-1' que e par exato de outra linha
        catalogo_ = [self._produto("P-1", "Um")]
        r = conciliacao.comparar(catalogo_, [
            {"codigo": "P-1", "ncm": "30049099", "descricao": "Um"},
            {"codigo": "p-1", "ncm": "04011010", "descricao": "Um"},
        ])
        self.assertEqual([d["codigo"] for d in r["divergentes"]], ["P-1"])
        self.assertEqual(r["divergentes"][0]["para"]["ncm"], "30049099")
        self.assertEqual([d["codigo"] for d in r["so_na_planilha"]], ["p-1"])

    # -------------------------------------------------- linha sem NCM

    def _planilha(self, linhas):
        return _planilha_de_ncms(linhas).read()

    def test_linha_sem_ncm_some_na_consulta_em_lote(self):
        dados = self._planilha([["Código", "Descrição", "NCM"],
                                ["P-1", "Arroz", "1006.40.00"],
                                ["P-2", "Sem ncm", ""]])
        itens, _, _ = lote.de_planilha("x.xlsx", dados, "Código", "Descrição")
        self.assertEqual([i["codigo"] for i in itens], ["P-1"])

    def test_linha_sem_ncm_continua_na_conciliacao(self):
        dados = self._planilha([["Código", "Descrição", "NCM"],
                                ["P-1", "Arroz", "1006.40.00"],
                                ["P-2", "Nome novo", "sem ncm aqui"]])
        itens, avisos, leitura = lote.de_planilha(
            "x.xlsx", dados, "Código", "Descrição", manter_sem_ncm=True)
        self.assertEqual([i["codigo"] for i in itens], ["P-1", "P-2"])
        self.assertEqual(itens[1]["ncm"], "")
        self.assertEqual(leitura["sem_ncm"], 1)
        self.assertTrue(any("nenhum NCM" in a for a in avisos))

    def test_o_cabecalho_nao_vira_produto(self):
        dados = self._planilha([["Código", "Descrição", "NCM"],
                                ["P-1", "Arroz", "1006.40.00"]])
        itens, _, _ = lote.de_planilha("x.xlsx", dados, "Código", "Descrição",
                                       manter_sem_ncm=True)
        self.assertEqual([i["codigo"] for i in itens], ["P-1"])

    def test_produto_sem_ncm_nao_vira_so_no_catalogo(self):
        r = conciliacao.comparar(
            [self._produto("P-1", "Nome velho")],
            [{"codigo": "P-1", "ncm": "", "descricao": "Nome novo"}])
        self.assertEqual(r["so_no_catalogo"], [])
        self.assertEqual(r["divergentes"][0]["campos"], ["descricao"])


class TestTelaDaConciliacao(unittest.TestCase):
    """As rotas do conciliador, com o banco da plataforma simulado."""

    UUID = "3f2b1c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
    CLIENTE = "cli-1"

    def setUp(self) -> None:
        self.banco = BancoCatalogoFalso()
        self._abrir = catalogo._abrir
        catalogo._abrir = lambda: ConexaoCatalogoFalsa(self.banco)
        self._ambiente = {v: os.environ.get(v) for v in
                          ("RTC_CATALOGO_URL", "RTC_SUPABASE_UID_ADMIN")}
        os.environ["RTC_CATALOGO_URL"] = "postgresql://classificador@exemplo/postgres"
        os.environ["RTC_SUPABASE_UID_ADMIN"] = self.UUID
        self.cliente = cliente_logado()
        self.banco.produtos[(self.CLIENTE, "P-001")] = {
            "id": "id-1", "cliente_id": self.CLIENTE, "codigo": "P-001",
            "descricao": "Outros", "ncm": "10064000", "cclasstrib": "000001",
            "cst": "000", "status": "sugerido", "motivo": "", "versao_tabela": "1.0",
        }
        # Este nao aparece na planilha: e o que forma o grupo "so no catalogo".
        self.banco.produtos[(self.CLIENTE, "P-002")] = {
            "id": "id-2", "cliente_id": self.CLIENTE, "codigo": "P-002",
            "descricao": "Saiu de linha", "ncm": "30049099", "cclasstrib": None,
            "cst": None, "status": "sugerido", "motivo": "", "versao_tabela": "1.0",
        }

    def tearDown(self) -> None:
        catalogo._abrir = self._abrir
        for variavel, valor in self._ambiente.items():
            if valor is None:
                os.environ.pop(variavel, None)
            else:
                os.environ[variavel] = valor

    def _planilha(self, linhas=None):
        return _planilha_de_ncms(linhas or [
            ["Código interno", "Descrição do produto", "NCM"],
            ["P-001", "Arroz tipo 1", "0401.10.10"],
            ["P-500", "Produto novo", "3004.90.99"],
        ])

    def _comparar(self, linhas=None):
        resposta = self.cliente.post(
            "/catalogo/conciliar",
            data={"cliente": self.CLIENTE, "planilha": (self._planilha(linhas), "nova.xlsx")},
            content_type="multipart/form-data",
        )
        return resposta, resposta.get_data(as_text=True)

    def _token(self, corpo):
        return corpo.split('name="token" value="')[1].split('"')[0]

    # ---------------------------------------------------------- comparar

    def test_a_tela_abre_pedindo_cliente_e_planilha(self):
        corpo = self.cliente.get("/catalogo/conciliar").get_data(as_text=True)
        self.assertIn('name="planilha"', corpo)
        self.assertIn('name="cliente"', corpo)

    def test_sem_cliente_nao_compara(self):
        corpo = self.cliente.post("/catalogo/conciliar", data={}).get_data(as_text=True)
        self.assertIn("Escolha o cliente", corpo)

    def test_sem_planilha_nao_compara(self):
        corpo = self.cliente.post(
            "/catalogo/conciliar", data={"cliente": self.CLIENTE}
        ).get_data(as_text=True)
        self.assertIn("Envie a planilha", corpo)

    def test_planilha_sem_coluna_de_codigo_e_recusada(self):
        """Sem a chave não há o que casar: diferente da consulta em lote."""
        resposta, corpo = self._comparar([["NCM"], ["1006.40.00"]])
        self.assertEqual(resposta.status_code, 400)
        self.assertIn("código de produto", corpo)

    def test_a_comparacao_mostra_os_tres_grupos(self):
        _, corpo = self._comparar()
        self.assertIn("Divergentes", corpo)
        self.assertIn("Só na planilha", corpo)
        self.assertIn("Só no catálogo", corpo)
        self.assertIn("P-500", corpo)     # entrou na planilha
        self.assertIn("04011010", corpo)  # NCM novo do P-001

    # ----------------------------------------------------------- aplicar

    def test_aplicar_grava_e_registra_a_revisao(self):
        _, corpo = self._comparar()
        token = self._token(corpo)
        resposta = self.cliente.post("/catalogo/conciliar/aplicar", data={
            "token": token, "codigos": ["P-001"], "motivo": "cliente confirmou por nota",
        })
        depois = resposta.get_data(as_text=True)

        linha = self.banco.produtos[(self.CLIENTE, "P-001")]
        self.assertEqual(linha["ncm"], "04011010")
        self.assertEqual(linha["descricao"], "Arroz tipo 1")
        self.assertEqual(linha["status"], "ajustado")
        self.assertEqual(len(self.banco.revisoes), 1)
        self.assertEqual(self.banco.revisoes[0]["motivo"], "cliente confirmou por nota")
        self.assertIn("1 produto(s) corrigidos", depois)

    def test_aplicar_sem_marcar_nada_nao_grava(self):
        _, corpo = self._comparar()
        resposta = self.cliente.post("/catalogo/conciliar/aplicar", data={
            "token": self._token(corpo), "motivo": "qualquer",
        })
        self.assertIn("Marque ao menos uma", resposta.get_data(as_text=True))
        self.assertEqual(self.banco.revisoes, [])

    def test_aplicar_sem_motivo_nao_grava(self):
        _, corpo = self._comparar()
        resposta = self.cliente.post("/catalogo/conciliar/aplicar", data={
            "token": self._token(corpo), "codigos": ["P-001"], "motivo": "  ",
        })
        self.assertIn("Explique o motivo", resposta.get_data(as_text=True))
        self.assertEqual(self.banco.produtos[(self.CLIENTE, "P-001")]["ncm"], "10064000")

    def test_codigo_forjado_nao_alcanca_produto_fora_da_comparacao(self):
        self.banco.produtos[(self.CLIENTE, "P-900")] = {
            "id": "id-9", "cliente_id": self.CLIENTE, "codigo": "P-900",
            "descricao": "Intocado", "ncm": "30049099", "cclasstrib": None,
            "cst": None, "status": "validado", "motivo": "", "versao_tabela": "1.0",
        }
        _, corpo = self._comparar()
        self.cliente.post("/catalogo/conciliar/aplicar", data={
            "token": self._token(corpo), "codigos": ["P-900"], "motivo": "tentativa",
        })
        self.assertEqual(self.banco.produtos[(self.CLIENTE, "P-900")]["status"],
                         "validado")

    def test_token_expirado_responde_404(self):
        resposta = self.cliente.post("/catalogo/conciliar/aplicar", data={
            "token": "inexistente", "codigos": ["P-001"], "motivo": "x",
        })
        self.assertEqual(resposta.status_code, 404)

    # ---------------------------------------------------------- exportar

    def test_exporta_a_conciliacao_em_planilha_e_csv(self):
        _, corpo = self._comparar()
        token = self._token(corpo)
        for formato, pedaco in (("xlsx", b"PK"), ("csv", "Divergente".encode("utf-8"))):
            resposta = self.cliente.get(f"/catalogo/conciliar/download/{token}/{formato}")
            self.assertEqual(resposta.status_code, 200, formato)
            self.assertIn(pedaco, resposta.data, formato)

    def test_formato_desconhecido_responde_404(self):
        _, corpo = self._comparar()
        resposta = self.cliente.get(
            f"/catalogo/conciliar/download/{self._token(corpo)}/pdf")
        self.assertEqual(resposta.status_code, 404)


    # ------------------------------------------- catalogo inteiro e descarte

    def test_le_o_catalogo_inteiro_e_nao_so_a_primeira_pagina(self):
        for n in range(3, 10):
            codigo = f"P-{n:03d}"
            self.banco.produtos[(self.CLIENTE, codigo)] = {
                "id": f"id-{n}", "cliente_id": self.CLIENTE, "codigo": codigo,
                "descricao": "Produto", "ncm": "10064000", "cclasstrib": None,
                "cst": None, "status": "sugerido", "motivo": "",
                "versao_tabela": "1.0",
            }
        todos = catalogo.listar_tudo(self.UUID, self.CLIENTE, pagina=2)
        self.assertEqual(len(todos), 9)
        self.assertEqual(len({p["codigo"] for p in todos}), 9)
        paginas = [s for s, _ in self.banco.executados if "offset" in s]
        self.assertGreater(len(paginas), 1, "nao paginou")

    def test_a_comparacao_some_depois_de_aplicar(self):
        _, corpo = self._comparar()
        token = self._token(corpo)
        dados = {"token": token, "codigos": ["P-001"], "motivo": "planilha nova"}
        primeira = self.cliente.post("/catalogo/conciliar/aplicar", data=dados)
        self.assertEqual(primeira.status_code, 200)
        # reenviar o mesmo POST pelo historico nao pode regravar o de-para velho
        repetida = self.cliente.post("/catalogo/conciliar/aplicar", data=dados)
        self.assertEqual(repetida.status_code, 404)

    def test_a_comparacao_fica_de_pe_se_nada_foi_gravado(self):
        _, corpo = self._comparar()
        token = self._token(corpo)
        dados = {"token": token, "codigos": ["P-001"], "motivo": ""}
        sem_motivo = self.cliente.post("/catalogo/conciliar/aplicar", data=dados)
        self.assertEqual(sem_motivo.status_code, 200)
        self.assertIn("motivo", sem_motivo.get_data(as_text=True).lower())
        dados["motivo"] = "agora com motivo"
        refeita = self.cliente.post("/catalogo/conciliar/aplicar", data=dados)
        self.assertEqual(refeita.status_code, 200)
        self.assertNotIn("expirada", refeita.get_data(as_text=True).lower())

class TestCadastrarCliente(unittest.TestCase):
    """Rotina nova: criar o cliente na plataforma, com o minimo necessario."""

    UUID = "3f2b1c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
    # Ficticio, com verificador valido - nao e de cliente nenhum
    CNPJ = "11222333000181"

    def setUp(self) -> None:
        self.banco = BancoCatalogoFalso()
        self._abrir = catalogo._abrir
        catalogo._abrir = lambda: ConexaoCatalogoFalsa(self.banco)
        self._ambiente = {v: os.environ.get(v) for v in
                          ("RTC_CATALOGO_URL", "RTC_SUPABASE_UID_ADMIN")}
        os.environ["RTC_CATALOGO_URL"] = "postgresql://classificador@exemplo/postgres"
        os.environ["RTC_SUPABASE_UID_ADMIN"] = self.UUID
        self.cliente = cliente_logado()

    def tearDown(self) -> None:
        catalogo._abrir = self._abrir
        for variavel, valor in self._ambiente.items():
            if valor is None:
                os.environ.pop(variavel, None)
            else:
                os.environ[variavel] = valor

    def _cadastrar(self, **campos):
        dados = {"cnpj": self.CNPJ, "razao_social": "Padaria Teste Ltda",
                 "regime": "simples"}
        dados.update(campos)
        return self.cliente.post("/clientes/novo", data=dados)

    # ------------------------------------------------ digito verificador

    def test_cnpj_valido_reconhece_verificador_certo_e_errado(self):
        self.assertTrue(catalogo.cnpj_valido("00.000.000/0001-91"))
        self.assertTrue(catalogo.cnpj_valido("11222333000181"))
        self.assertFalse(catalogo.cnpj_valido("00000000000192"))  # ultimo digito trocado
        self.assertFalse(catalogo.cnpj_valido("1234567890123"))   # 13 digitos
        self.assertFalse(catalogo.cnpj_valido("11111111111111"))  # todos iguais
        self.assertFalse(catalogo.cnpj_valido(""))

    # -------------------------------------------------------- o modulo

    def test_cadastra_com_o_minimo_e_devolve_o_cliente(self):
        novo = catalogo.criar_cliente(self.UUID, "esc-1", "11.222.333/0001-81",
                                      "  Padaria   Teste Ltda ", "simples")
        self.assertEqual(novo["cnpj"], self.CNPJ)          # pontuacao removida
        self.assertEqual(novo["razao_social"], "Padaria Teste Ltda")  # espaco normalizado
        self.assertEqual(novo["regime"], "simples")

    def test_recusa_cnpj_invalido_antes_de_ir_ao_banco(self):
        with self.assertRaises(catalogo.ErroCatalogo) as caso:
            catalogo.criar_cliente(self.UUID, "esc-1", "00000000000192", "X Ltda", "simples")
        self.assertIn("verificador", str(caso.exception))
        self.assertEqual(self.banco.executados, [])

    def test_recusa_regime_fora_da_lista(self):
        with self.assertRaises(catalogo.ErroCatalogo) as caso:
            catalogo.criar_cliente(self.UUID, "esc-1", self.CNPJ, "X Ltda",
                                   "lucro_presumido")
        self.assertIn("regime", str(caso.exception).lower())

    def test_recusa_razao_social_vazia(self):
        with self.assertRaises(catalogo.ErroCatalogo):
            catalogo.criar_cliente(self.UUID, "esc-1", self.CNPJ, "   ", "simples")

    def test_recusa_sem_escritorio(self):
        with self.assertRaises(catalogo.ErroCatalogo) as caso:
            catalogo.criar_cliente(self.UUID, "", self.CNPJ, "X Ltda", "simples")
        self.assertIn("escritório", str(caso.exception))

    def test_cnpj_repetido_nao_fala_em_produto(self):
        """23505 cai na mesma função para duas chaves únicas diferentes."""
        with self.assertRaises(catalogo.ErroCatalogo) as caso:
            catalogo.criar_cliente(self.UUID, "esc-1", "00.000.000/0001-91",
                                   "Cliente Um", "normal")
        recado = str(caso.exception)
        self.assertIn("CNPJ já está cadastrado", recado)
        self.assertNotIn("produto", recado)

    def test_escritorios_vem_do_rls_sem_filtro_no_sql(self):
        self.assertEqual([e["nome"] for e in catalogo.escritorios(self.UUID)],
                         ["Escritório Um"])
        sql = [s for s, _ in self.banco.executados if "escritorios" in s][0]
        self.assertNotIn("where", sql)

    # ----------------------------------------------------------- a rota

    def test_a_tela_abre_com_os_campos_do_minimo(self):
        corpo = self.cliente.get("/clientes/novo").get_data(as_text=True)
        for campo in ('name="cnpj"', 'name="razao_social"', 'name="regime"'):
            self.assertIn(campo, corpo)
        self.assertIn("Simples Nacional", corpo)

    def test_escritorio_unico_nao_e_perguntado(self):
        corpo = self.cliente.get("/clientes/novo").get_data(as_text=True)
        self.assertIn('name="escritorio" value="esc-1"', corpo)  # vem escondido
        self.assertIn("único escritório", corpo)

    def test_cadastro_pela_rota_leva_ao_catalogo_do_cliente_novo(self):
        resposta = self._cadastrar()
        self.assertEqual(resposta.status_code, 302)
        self.assertIn("/catalogo?cliente=", resposta.headers["Location"])
        self.assertEqual(self.banco.clientes_cadastrados[-1]["razao_social"],
                         "Padaria Teste Ltda")

    def test_erro_devolve_400_e_mantem_o_que_foi_digitado(self):
        resposta = self._cadastrar(cnpj="00000000000192")
        corpo = resposta.get_data(as_text=True)
        self.assertEqual(resposta.status_code, 400)
        self.assertIn("verificador", corpo)
        self.assertIn("Padaria Teste Ltda", corpo)  # nao perde o preenchimento

    def test_sem_nenhum_escritorio_a_tela_explica(self):
        self.banco.escritorios = []
        corpo = self.cliente.get("/clientes/novo").get_data(as_text=True)
        self.assertIn("não é membro de nenhum escritório", corpo)
        self.assertNotIn('name="cnpj"', corpo)

    def test_a_aba_de_clientes_aparece_para_quem_tem_a_rotina(self):
        corpo = self.cliente.get("/clientes/novo").get_data(as_text=True)
        self.assertIn('href="/clientes/novo"', corpo)

    def test_quem_nao_tem_catalogo_ve_a_confirmacao_e_nao_um_403(self):
        """Cadastrar e ver o catálogo são rotinas separadas de propósito.

        Mandar para o catálogo quem não tem essa rotina trocaria a confirmação
        por uma tela de acesso negado, como se o cadastro tivesse falhado.
        """
        try:
            auth.criar_usuario("so_clientes", "clientes2026", 50,
                               rotinas=["clientes"], supabase_user_id=self.UUID)
            restrito = cliente_logado("so_clientes", "clientes2026")
            antes = len(self.banco.clientes_cadastrados)
            resposta = restrito.post("/clientes/novo", data={
                "escritorio": "esc-1", "cnpj": "11.222.333/0001-81",
                "razao_social": "Cliente Novo Ltda", "regime": "normal",
            })
            corpo = resposta.get_data(as_text=True)

            self.assertEqual(resposta.status_code, 200)
            self.assertIn("Cliente Novo Ltda", corpo)
            self.assertIn("cadastrado na plataforma", corpo)
            self.assertEqual(len(self.banco.clientes_cadastrados), antes + 1)
        finally:
            try:
                auth.remover_usuario("so_clientes")
            except ValueError:
                pass


class TestApagarOCatalogo(unittest.TestCase):
    """Exclusao total do catalogo de um cliente, com a trilha sobrevivendo."""

    UUID = "3f2b1c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
    CLIENTE = "cli-1"
    RAZAO = "Cliente Um"   # o que o banco falso devolve em public.clientes

    def setUp(self) -> None:
        self.banco = BancoCatalogoFalso()
        self._abrir = catalogo._abrir
        catalogo._abrir = lambda: ConexaoCatalogoFalsa(self.banco)
        self._ambiente = {v: os.environ.get(v) for v in
                          ("RTC_CATALOGO_URL", "RTC_SUPABASE_UID_ADMIN")}
        os.environ["RTC_CATALOGO_URL"] = "postgresql://classificador@exemplo/postgres"
        os.environ["RTC_SUPABASE_UID_ADMIN"] = self.UUID
        self.cliente = cliente_logado()

    def tearDown(self) -> None:
        catalogo._abrir = self._abrir
        for variavel, valor in self._ambiente.items():
            if valor is None:
                os.environ.pop(variavel, None)
            else:
                os.environ[variavel] = valor

    def _semear(self, quantos=3, status="sugerido"):
        for n in range(1, quantos + 1):
            codigo = f"P-00{n}"
            self.banco.produtos[(self.CLIENTE, codigo)] = {
                "id": f"id-{n}", "cliente_id": self.CLIENTE, "codigo": codigo,
                "descricao": f"Produto {n}", "ncm": "10064000", "cclasstrib": "000001",
                "cst": "000", "status": status, "motivo": "", "versao_tabela": "1.0",
            }

    def _revisao(self, codigo="P-001"):
        self.banco.revisoes.append({
            "produto_id": "id-1", "cliente_id": self.CLIENTE, "codigo": codigo,
            "de": {"ncm": "10064000"}, "para": {"ncm": "04011010"},
            "motivo": "cliente confirmou o NCM por nota fiscal",
        })

    def _apagar(self, razao):
        return self.cliente.post("/catalogo/apagar",
                                 data={"cliente": self.CLIENTE, "razao_social": razao})

    # --------------------------------------------------------- o modulo

    def test_apaga_os_produtos_e_devolve_quantos_sairam(self):
        self._semear(3)
        resultado = catalogo.apagar_catalogo(self.UUID, self.CLIENTE)
        self.assertEqual(resultado["apagados"], 3)
        self.assertEqual(self.banco.produtos, {})

    def test_a_trilha_de_revisoes_sobrevive_ao_apagamento(self):
        """O ponto da decisão: o catálogo some, a prova do que foi conferido fica."""
        self._semear(1)
        self._revisao()
        resultado = catalogo.apagar_catalogo(self.UUID, self.CLIENTE)

        self.assertEqual(resultado["revisoes"], 1)
        sobrou = self.banco.revisoes[0]
        self.assertIsNone(sobrou["produto_id"])          # ON DELETE SET NULL
        self.assertEqual(sobrou["codigo"], "P-001")      # mas o resto continua
        self.assertIn("nota fiscal", sobrou["motivo"])

    def test_validado_e_ajustado_tambem_saem(self):
        """Quem apaga o catálogo inteiro quer o catálogo inteiro fora."""
        self._semear(2, status="validado")
        self.banco.produtos[(self.CLIENTE, "P-003")] = {
            "id": "id-3", "cliente_id": self.CLIENTE, "codigo": "P-003",
            "descricao": "x", "ncm": "10064000", "cclasstrib": None, "cst": None,
            "status": "ajustado", "motivo": "motivo qualquer", "versao_tabela": "1.0",
        }
        self.assertEqual(catalogo.apagar_catalogo(self.UUID, self.CLIENTE)["apagados"], 3)

    def test_apagar_catalogo_vazio_nao_quebra(self):
        self.assertEqual(catalogo.apagar_catalogo(self.UUID, self.CLIENTE)["apagados"], 0)

    def test_a_exclusao_passa_pela_impersonacao(self):
        self._semear(1)
        catalogo.apagar_catalogo(self.UUID, self.CLIENTE)
        self.assertIn(self.UUID, self.banco.claims[0])
        self.assertEqual(self.banco.papeis[0], "authenticated")

    # ----------------------------------------------------------- a rota

    def test_razao_social_errada_nao_apaga_nada(self):
        self._semear(3)
        corpo = self._apagar("Cliente Dois").get_data(as_text=True)
        self.assertEqual(len(self.banco.produtos), 3)
        self.assertIn("Nada foi apagado", corpo)
        self.assertIn(self.RAZAO, corpo)  # diz qual é o nome certo

    def test_razao_social_em_branco_nao_apaga_nada(self):
        self._semear(2)
        self._apagar("")
        self.assertEqual(len(self.banco.produtos), 2)

    def test_razao_social_certa_apaga_e_relata(self):
        self._semear(2)
        self._revisao()
        corpo = self._apagar(self.RAZAO).get_data(as_text=True)
        self.assertEqual(self.banco.produtos, {})
        self.assertIn("Catálogo apagado", corpo)
        self.assertIn("2 produto(s) saíram", corpo)
        self.assertIn("trilha de revisões continua", corpo)

    def test_caixa_e_espaco_repetido_nao_impedem_a_confirmacao(self):
        self._semear(1)
        self._apagar("  cliente   um  ")
        self.assertEqual(self.banco.produtos, {})

    def test_cliente_de_outra_conta_responde_404(self):
        resposta = self.cliente.post("/catalogo/apagar",
                                    data={"cliente": "cli-de-outro", "razao_social": "x"})
        self.assertEqual(resposta.status_code, 404)

    def test_sem_cliente_escolhido_pede_o_cliente(self):
        corpo = self.cliente.post("/catalogo/apagar",
                                 data={"razao_social": self.RAZAO}).get_data(as_text=True)
        self.assertIn("Escolha o cliente", corpo)

    # ------------------------------------------------------------ tela

    def test_o_bloco_de_apagar_so_aparece_com_catalogo_cheio(self):
        vazio = self.cliente.get(f"/catalogo?cliente={self.CLIENTE}").get_data(as_text=True)
        self.assertNotIn("Apagar o catálogo deste cliente", vazio)

        self._semear(2)
        cheio = self.cliente.get(f"/catalogo?cliente={self.CLIENTE}").get_data(as_text=True)
        self.assertIn("Apagar o catálogo deste cliente", cheio)
        self.assertIn("A trilha de revisões permanece", cheio)


class TestTelasDoCatalogo(unittest.TestCase):
    """Rotas e telas do catalogo, com o banco da plataforma simulado."""

    UUID = "3f2b1c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
    CLIENTE = "cli-1"

    def setUp(self) -> None:
        self.banco = BancoCatalogoFalso()
        self._abrir = catalogo._abrir
        catalogo._abrir = lambda: ConexaoCatalogoFalsa(self.banco)
        self._ambiente = {v: os.environ.get(v) for v in
                          ("RTC_CATALOGO_URL", "RTC_SUPABASE_UID_ADMIN")}
        os.environ["RTC_CATALOGO_URL"] = "postgresql://classificador@exemplo/postgres"
        os.environ["RTC_SUPABASE_UID_ADMIN"] = self.UUID
        self.cliente = cliente_logado()

    def tearDown(self) -> None:
        catalogo._abrir = self._abrir
        for variavel, valor in self._ambiente.items():
            if valor is None:
                os.environ.pop(variavel, None)
            else:
                os.environ[variavel] = valor

    def _planilha(self):
        return _planilha_de_ncms([
            ["Código interno", "Descrição", "NCM"],
            ["P-001", "Arroz tipo 1", "1006.40.00"],
            ["P-002", "Leite integral", "04011010"],
        ])

    def _lote_com_codigo(self):
        resposta = self.cliente.post(
            "/ncm/lote",
            data={"planilha": (self._planilha(), "produtos.xlsx")},
            content_type="multipart/form-data",
        )
        corpo = resposta.get_data(as_text=True)
        return corpo, corpo.split('name="token" value="')[1].split('"')[0]

    # ------------------------------------------------- aba e permissao

    def test_a_aba_do_catalogo_aparece_para_quem_tem_a_rotina(self):
        corpo = self.cliente.get("/catalogo").get_data(as_text=True)
        self.assertIn("Catálogo de produtos", corpo)
        self.assertIn('href="/catalogo"', corpo)

    def test_usuario_sem_a_rotina_nao_entra(self):
        try:
            auth.criar_usuario("so_ncm_cat", "senha123", 50, rotinas=["ncm"])
            outro = cliente_logado("so_ncm_cat", "senha123")
            self.assertEqual(outro.get("/catalogo").status_code, 403)
        finally:
            auth.remover_usuario("so_ncm_cat")

    # ------------------------------------------------- estados sem configuracao

    def test_sem_url_a_tela_explica_em_vez_de_quebrar(self):
        os.environ.pop("RTC_CATALOGO_URL", None)
        resposta = self.cliente.get("/catalogo")
        self.assertEqual(resposta.status_code, 200)
        corpo = resposta.get_data(as_text=True)
        self.assertIn("Catálogo não configurado", corpo)
        self.assertEqual(self.banco.executados, [])

    def test_usuario_sem_identidade_recebe_explicacao(self):
        os.environ.pop("RTC_SUPABASE_UID_ADMIN", None)
        corpo = self.cliente.get("/catalogo").get_data(as_text=True)
        self.assertIn("não tem identificador na plataforma", corpo)
        self.assertEqual(self.banco.executados, [])

    def test_banco_fora_do_ar_vira_recado_e_nao_erro_500(self):
        self.banco.erro_em = "from public.clientes"
        resposta = self.cliente.get("/catalogo")
        self.assertEqual(resposta.status_code, 200)
        self.assertIn("falha no catálogo", resposta.get_data(as_text=True))

    # ------------------------------------------------- salvar o lote

    def test_botao_salvar_aparece_so_quando_ha_codigo(self):
        corpo, _ = self._lote_com_codigo()
        self.assertIn("Salvar no catálogo", corpo)
        self.assertIn("Cliente Um", corpo)

        sem_codigo = self.cliente.post(
            "/ncm/lote", data={"ncms": "1006.40.00 ARROZ"}
        ).get_data(as_text=True)
        self.assertNotIn("Salvar no catálogo", sem_codigo)

    def test_salva_o_lote_e_relata_o_que_entrou(self):
        _, token = self._lote_com_codigo()
        resposta = self.cliente.post("/catalogo/salvar",
                                     data={"token": token, "cliente": self.CLIENTE})
        corpo = resposta.get_data(as_text=True)
        self.assertEqual(resposta.status_code, 200)
        self.assertIn("Lote salvo no catálogo", corpo)
        self.assertIn("2 produto(s) novo(s)", corpo)
        self.assertEqual(len(self.banco.produtos), 2)

    def test_salvar_sem_escolher_cliente_avisa(self):
        _, token = self._lote_com_codigo()
        corpo = self.cliente.post("/catalogo/salvar",
                                  data={"token": token, "cliente": ""}).get_data(as_text=True)
        self.assertIn("Escolha o cliente", corpo)
        self.assertEqual(self.banco.produtos, {})

    def test_lote_expirado_nao_salva(self):
        self.assertEqual(
            self.cliente.post("/catalogo/salvar",
                              data={"token": "xxx", "cliente": self.CLIENTE}).status_code,
            404,
        )

    def test_lote_sem_codigo_recusa_com_explicacao(self):
        corpo = self.cliente.post("/ncm/lote", data={"ncms": "1006.40.00 ARROZ"}
                                  ).get_data(as_text=True)
        token = corpo.split("/download-lote/")[1].split("/")[0]
        resposta = self.cliente.post("/catalogo/salvar",
                                     data={"token": token, "cliente": self.CLIENTE})
        self.assertIn("não pode virar catálogo", resposta.get_data(as_text=True))

    # ------------------------------------------------- listar, ajustar, validar

    def _com_produtos(self):
        _, token = self._lote_com_codigo()
        self.cliente.post("/catalogo/salvar",
                          data={"token": token, "cliente": self.CLIENTE})

    def test_lista_os_produtos_do_cliente_escolhido(self):
        self._com_produtos()
        corpo = self.cliente.get(f"/catalogo?cliente={self.CLIENTE}").get_data(as_text=True)
        self.assertIn("P-001", corpo)
        self.assertIn("P-002", corpo)
        self.assertIn("Cliente Um", corpo)

    def test_ajuste_pela_tela_muda_o_produto_e_grava_a_revisao(self):
        self._com_produtos()
        resposta = self.cliente.post(
            f"/catalogo/ajustar/{self.CLIENTE}/P-001",
            data={"ncm": "10064000", "cclasstrib": "000001", "cst": "000",
                  "descricao": "Arroz tipo 1", "p_red_ibs": "", "p_red_cbs": "",
                  "anexo": "", "item_anexo": "",
                  "motivo": "produto não se enquadra no anexo I"},
        )
        self.assertEqual(resposta.status_code, 302)
        linha = self.banco.produtos[(self.CLIENTE, "P-001")]
        self.assertEqual(linha["status"], "ajustado")
        self.assertEqual(linha["cclasstrib"], "000001")
        self.assertEqual(len(self.banco.revisoes), 1)

    def test_ajuste_sem_motivo_volta_400_e_nao_muda_nada(self):
        self._com_produtos()
        antes = dict(self.banco.produtos[(self.CLIENTE, "P-001")])
        resposta = self.cliente.post(
            f"/catalogo/ajustar/{self.CLIENTE}/P-001",
            data={"ncm": "10064000", "cclasstrib": "000001", "motivo": "  "},
        )
        self.assertEqual(resposta.status_code, 400)
        self.assertIn("motivo", resposta.get_data(as_text=True).lower())
        self.assertEqual(self.banco.produtos[(self.CLIENTE, "P-001")], antes)
        self.assertEqual(self.banco.revisoes, [])

    def test_validar_pela_tela_marca_os_escolhidos(self):
        self._com_produtos()
        resposta = self.cliente.post("/catalogo/validar",
                                     data={"cliente": self.CLIENTE, "codigos": ["P-001"]})
        self.assertIn("1 produto(s) marcados como validados",
                      resposta.get_data(as_text=True))
        self.assertEqual(self.banco.produtos[(self.CLIENTE, "P-001")]["status"], "validado")
        self.assertEqual(self.banco.produtos[(self.CLIENTE, "P-002")]["status"], "sugerido")

    def test_validar_sem_marcar_nada_avisa(self):
        self._com_produtos()
        corpo = self.cliente.post("/catalogo/validar",
                                  data={"cliente": self.CLIENTE}).get_data(as_text=True)
        self.assertIn("Marque ao menos um produto", corpo)

    def test_reenvio_preserva_o_validado_e_mostra_a_divergencia(self):
        self._com_produtos()
        self.cliente.post("/catalogo/validar",
                          data={"cliente": self.CLIENTE, "codigos": ["P-001"]})
        self.banco.produtos[(self.CLIENTE, "P-001")]["cclasstrib"] = "000001"

        _, token = self._lote_com_codigo()
        corpo = self.cliente.post("/catalogo/salvar",
                                  data={"token": token, "cliente": self.CLIENTE}
                                  ).get_data(as_text=True)
        self.assertIn("Preservados", corpo)
        self.assertIn("1 atualizado(s)", corpo)
        self.assertEqual(self.banco.produtos[(self.CLIENTE, "P-001")]["cclasstrib"], "000001")

    # ------------------------------------------------- exportacao

    def test_exporta_nos_tres_formatos(self):
        self._com_produtos()
        for formato, assinatura in (("xlsx", b"PK"), ("csv", "Código".encode("utf-8-sig")),
                                    ("json", b"{")):
            resposta = self.cliente.get(
                f"/catalogo/download/{self.CLIENTE}/{formato}")
            self.assertEqual(resposta.status_code, 200, formato)
            self.assertTrue(resposta.data.startswith(assinatura), formato)
            self.assertIn("catalogo.", resposta.headers["Content-Disposition"])

    def test_exportar_sem_identidade_e_recusado(self):
        os.environ.pop("RTC_SUPABASE_UID_ADMIN", None)
        self.assertEqual(
            self.cliente.get(f"/catalogo/download/{self.CLIENTE}/csv").status_code, 403
        )


class RespostaFalsa:
    """Resposta de mentira no formato que o urlopen devolve."""

    def __init__(self, corpo: dict):
        self._corpo = json.dumps(corpo).encode("utf-8")

    def read(self):
        return self._corpo

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def _erro_http(codigo: int, corpo: dict):
    """HTTPError com corpo legivel, como o GoTrue devolve."""
    import urllib.error

    return urllib.error.HTTPError(
        "https://exemplo.supabase.co/auth/v1/token", codigo, "erro", {},
        io.BytesIO(json.dumps(corpo).encode("utf-8")),
    )


class TestClienteDoSupabaseAuth(unittest.TestCase):
    """O cliente do GoTrue: o que e recusa de senha e o que e defeito.

    Os formatos abaixo foram conferidos contra o projeto real: recusa vem em
    400 com "error_code"; apikey errada vem em 401 com "message" e "hint".
    """

    UUID = "7c9e1b2a-4d3f-4a85-9b61-0e2d5c8f4a17"

    def setUp(self) -> None:
        self._abrir = supabase_auth._abrir
        self._ambiente = {v: os.environ.get(v) for v in
                          ("RTC_SUPABASE_URL", "RTC_SUPABASE_ANON_KEY")}
        os.environ["RTC_SUPABASE_URL"] = "https://exemplo.supabase.co"
        os.environ["RTC_SUPABASE_ANON_KEY"] = "sb_publishable_qualquer"

    def tearDown(self) -> None:
        supabase_auth._abrir = self._abrir
        for variavel, valor in self._ambiente.items():
            if valor is None:
                os.environ.pop(variavel, None)
            else:
                os.environ[variavel] = valor

    def test_sem_as_duas_variaveis_nao_esta_configurado(self):
        os.environ.pop("RTC_SUPABASE_ANON_KEY", None)
        self.assertFalse(supabase_auth.configurado())

    def test_credencial_boa_devolve_uuid_e_email(self):
        supabase_auth._abrir = lambda _: RespostaFalsa(
            {"access_token": "jwt", "user": {"id": self.UUID, "email": "Fulano@Exemplo.com"}}
        )
        conta = supabase_auth.entrar("fulano@exemplo.com", "senha")
        self.assertEqual(conta, {"uuid": self.UUID, "email": "fulano@exemplo.com"})

    def test_senha_errada_devolve_none(self):
        def recusa(_):
            raise _erro_http(400, {"code": 400, "error_code": "invalid_credentials",
                                   "msg": "Invalid login credentials"})

        supabase_auth._abrir = recusa
        self.assertIsNone(supabase_auth.entrar("fulano@exemplo.com", "errada"))

    def test_apikey_invalida_nao_vira_senha_errada(self):
        def chave_ruim(_):
            raise _erro_http(401, {"message": "Invalid API key",
                                   "hint": "Double check your API key."})

        supabase_auth._abrir = chave_ruim
        with self.assertRaises(supabase_auth.ServicoIndisponivel):
            supabase_auth.entrar("fulano@exemplo.com", "senha")

    def test_rede_fora_do_ar_levanta_indisponivel(self):
        def cai(_):
            raise OSError("sem rota para o host")

        supabase_auth._abrir = cai
        with self.assertRaises(supabase_auth.ServicoIndisponivel):
            supabase_auth.entrar("fulano@exemplo.com", "senha")

    def test_resposta_sem_conta_nao_deixa_entrar(self):
        supabase_auth._abrir = lambda _: RespostaFalsa({"access_token": "jwt"})
        with self.assertRaises(supabase_auth.ServicoIndisponivel):
            supabase_auth.entrar("fulano@exemplo.com", "senha")


class TestLoginPeloSupabase(unittest.TestCase):
    """auth.autenticar com o Supabase no comando, e o caminho local preservado."""

    UUID = "7c9e1b2a-4d3f-4a85-9b61-0e2d5c8f4a17"
    EMAIL = "fulano@exemplo.com"

    def setUp(self) -> None:
        self._entrar = supabase_auth.entrar
        self._ambiente = {v: os.environ.get(v) for v in
                          ("RTC_SUPABASE_URL", "RTC_SUPABASE_ANON_KEY",
                           "RTC_ADMIN_SUPABASE")}
        os.environ["RTC_SUPABASE_URL"] = "https://exemplo.supabase.co"
        os.environ["RTC_SUPABASE_ANON_KEY"] = "sb_publishable_qualquer"
        os.environ.pop("RTC_ADMIN_SUPABASE", None)

    def tearDown(self) -> None:
        supabase_auth.entrar = self._entrar
        for variavel, valor in self._ambiente.items():
            if valor is None:
                os.environ.pop(variavel, None)
            else:
                os.environ[variavel] = valor
        for login in list(auth.USUARIOS):
            if login not in auth.EMBUTIDOS:
                auth.USUARIOS.pop(login, None)
        auth._grava_usuarios()
        auth.zerar()

    def _aceita(self, email=None, uuid=None):
        supabase_auth.entrar = lambda e, s: {"uuid": uuid or self.UUID,
                                             "email": email or self.EMAIL}

    # ------------------------------------------------- caminho local intacto

    def test_sem_configuracao_o_login_continua_local(self):
        os.environ.pop("RTC_SUPABASE_URL", None)

        def nao_deveria(*_):
            raise AssertionError("o Supabase nao devia ser consultado")

        supabase_auth.entrar = nao_deveria
        self.assertIsNotNone(auth.autenticar("admin", "2026"))

    # ------------------------------------------------- entrada pelo Supabase

    def test_entrada_cria_o_usuario_ja_com_o_uuid(self):
        self._aceita()
        usuario = auth.autenticar(self.EMAIL, "qualquer")
        self.assertEqual(usuario["login"], self.EMAIL)
        self.assertEqual(usuario["supabase_user_id"], self.UUID)
        self.assertEqual(usuario["origem"], "supabase")

    def test_quem_nao_e_administrador_entra_sem_rotina_nenhuma(self):
        self._aceita()
        usuario = auth.autenticar(self.EMAIL, "qualquer")
        self.assertEqual(usuario["papel"], "plataforma")
        self.assertEqual(auth.rotinas_do_usuario(usuario), [])
        self.assertFalse(auth.pode_acessar(usuario, "catalogo"))

    def test_email_listado_entra_como_administrador(self):
        os.environ["RTC_ADMIN_SUPABASE"] = f"outro@exemplo.com, {self.EMAIL.upper()}"
        self._aceita()
        usuario = auth.autenticar(self.EMAIL, "qualquer")
        self.assertEqual(usuario["papel"], "administrador")
        self.assertTrue(auth.pode_acessar(usuario, "catalogo"))

    def test_segunda_entrada_nao_duplica_e_atualiza_o_uuid(self):
        self._aceita()
        auth.autenticar(self.EMAIL, "qualquer")
        outro = "11111111-2222-3333-4444-555555555555"
        self._aceita(uuid=outro)
        usuario = auth.autenticar(self.EMAIL.upper(), "qualquer")
        self.assertEqual(usuario["supabase_user_id"], outro)
        self.assertEqual(
            len([u for u in auth.USUARIOS if u not in auth.EMBUTIDOS]), 1
        )

    # ------------------------------------------------- falha fechada

    def test_senha_recusada_nao_cai_para_o_hash_local(self):
        supabase_auth.entrar = lambda e, s: None
        self.assertIsNone(auth.autenticar("admin", "2026"))

    def test_servico_fora_do_ar_nao_deixa_entrar(self):
        def cai(*_):
            raise supabase_auth.ServicoIndisponivel("fora do ar")

        supabase_auth.entrar = cai
        with self.assertRaises(supabase_auth.ServicoIndisponivel):
            auth.autenticar("admin", "2026")

    def test_conta_do_supabase_nao_entra_pela_senha_local(self):
        self._aceita()
        auth.autenticar(self.EMAIL, "qualquer")
        os.environ.pop("RTC_SUPABASE_URL", None)  # volta ao modo local
        self.assertIsNone(auth.autenticar(self.EMAIL, "qualquer"))

    def test_a_origem_sobrevive_ao_reinicio(self):
        self._aceita()
        auth.autenticar(self.EMAIL, "qualquer")
        auth.recarregar()  # equivale a subir o processo de novo
        # pela API publica, que e quem dispara a leitura preguicosa
        relido = auth.obter(self.EMAIL)
        self.assertEqual(relido["origem"], "supabase")
        self.assertEqual(relido["supabase_user_id"], self.UUID)

    # ------------------------------------------------- achados da revisao

    def test_sessao_local_nao_sobrevive_a_ligar_o_supabase(self):
        """Cookie antigo nao pode virar passe livre.

        A RTC_SECRET_KEY e fixa de proposito, entao o cookie sobrevive ao
        deploy. Sem carimbar o modo na sessao, um admin de fabrica ja logado
        continuaria dentro depois de o Supabase assumir - exatamente o que
        ligar o Supabase deveria impedir.
        """
        url = os.environ.pop("RTC_SUPABASE_URL")
        cliente = app.test_client()
        cliente.post("/entrar", data={"login": "admin", "senha": "2026"})
        self.assertEqual(cliente.get("/usuarios").status_code, 200)

        os.environ["RTC_SUPABASE_URL"] = url  # o Supabase assume
        resposta = cliente.get("/usuarios")
        self.assertEqual(resposta.status_code, 302)
        self.assertIn("/entrar", resposta.headers["Location"])

    def test_sair_da_lista_rebaixa_no_login_seguinte(self):
        """So promover deixaria o papel de administrador grudado para sempre."""
        os.environ["RTC_ADMIN_SUPABASE"] = self.EMAIL
        self._aceita()
        self.assertEqual(auth.autenticar(self.EMAIL, "x")["papel"], "administrador")

        os.environ.pop("RTC_ADMIN_SUPABASE")
        usuario = auth.autenticar(self.EMAIL, "x")
        self.assertEqual(usuario["papel"], "plataforma")
        self.assertEqual(auth.rotinas_do_usuario(usuario), [])
        self.assertFalse(auth.pode_acessar(usuario, "catalogo"))

    # ------------------------------------------------- o ganho da mudanca

    def test_entrar_pelo_supabase_dispensa_o_RTC_SUPABASE_UID(self):
        """O motivo de existir desta mudanca, de ponta a ponta.

        Sem nenhuma variavel de identidade configurada, quem entra pelo
        Supabase chega ao catalogo ja identificado - era exatamente isso que
        antes exigia casar o uuid a mao e produzia a tela de "sem identificador".
        """
        for variavel in ("RTC_SUPABASE_UID_ADMIN", "RTC_SUPABASE_UID_CLIENTE",
                         "RTC_SUPABASE_UID_TESTE"):
            self.assertIsNone(os.environ.get(variavel))

        banco = BancoCatalogoFalso()
        antigo = catalogo._abrir
        catalogo._abrir = lambda: ConexaoCatalogoFalsa(banco)
        url_antiga = os.environ.get("RTC_CATALOGO_URL")
        os.environ["RTC_CATALOGO_URL"] = "postgresql://classificador@exemplo/postgres"
        os.environ["RTC_ADMIN_SUPABASE"] = self.EMAIL
        self._aceita()
        try:
            cliente = app.test_client()
            cliente.post("/entrar", data={"login": self.EMAIL, "senha": "qualquer"})
            corpo = cliente.get("/catalogo").get_data(as_text=True)
            self.assertNotIn("não tem identificador", corpo)
            self.assertIn("Catálogo de produtos", corpo)
            # e o uuid que foi ao banco e o que veio do login
            self.assertEqual(auth.identidade(self.EMAIL), self.UUID)
        finally:
            catalogo._abrir = antigo
            if url_antiga is None:
                os.environ.pop("RTC_CATALOGO_URL", None)
            else:
                os.environ["RTC_CATALOGO_URL"] = url_antiga

    # ------------------------------------------------- tela de login

    def test_a_tela_pede_email_quando_o_supabase_manda(self):
        corpo = app.test_client().get("/entrar").get_data(as_text=True)
        self.assertIn("E-mail", corpo)

    def test_servico_fora_do_ar_responde_503_e_nao_fala_em_senha(self):
        def cai(*_):
            raise supabase_auth.ServicoIndisponivel("fora do ar")

        supabase_auth.entrar = cai
        resposta = app.test_client().post(
            "/entrar", data={"login": self.EMAIL, "senha": "qualquer"}
        )
        self.assertEqual(resposta.status_code, 503)
        corpo = resposta.get_data(as_text=True)
        self.assertIn("não respondeu", corpo)
        self.assertNotIn("inválidos", corpo)


class TestImpressaoEPdf(unittest.TestCase):
    """O PDF sai pela impressao do navegador, e a folha @media print e quem o
    desenha. Nao ha como rodar o dialogo de impressao aqui, mas da para guardar
    os tres defeitos que a verificacao no navegador revelou."""

    FOLHA = pathlib.Path(__file__).resolve().parents[1] / "app" / "static" / "estilo.css"
    TELAS = ["resultado.html", "ncm.html", "ncm_lote.html", "cesta.html",
             "catalogo.html", "catalogo_conciliar.html"]

    def _bloco_de_impressao(self) -> str:
        """O bloco @media print sem comentarios: a palavra `form` aparece num
        comentario explicando justamente por que ela nao pode ser um seletor."""
        css = self.FOLHA.read_text(encoding="utf-8")
        bloco = css[css.index("@media print"):]
        return re.sub(r"/\*.*?\*/", "", bloco, flags=re.S)

    def test_o_botao_esta_nas_seis_consultas(self):
        pasta = pathlib.Path(__file__).resolve().parents[1] / "app" / "templates"
        for tela in self.TELAS:
            with self.subTest(tela=tela):
                self.assertIn("window.print()",
                              (pasta / tela).read_text(encoding="utf-8"))

    def test_o_papel_nao_esconde_formulario_inteiro(self):
        """Em catalogo.html e catalogo_conciliar.html o <form> envolve a
        propria tabela de produtos. Esconder `form` no papel deixava o PDF do
        catalogo VAZIO - e nada na tela denunciava isso."""
        self.assertNotRegex(self._bloco_de_impressao(), r"(^|[,\s]) ?form[,\s{]")

    def test_o_papel_volta_ao_tema_claro(self):
        """Quem esta no tema escuro geraria um PDF de fundo preto para mandar
        ao cliente. A folha tem de redefinir os tokens, e com !important: a
        regra do tema escuro e mais especifica que um :root simples."""
        bloco = self._bloco_de_impressao()
        self.assertIn("--surface: #FFFFFF !important", bloco)
        self.assertIn("--fg: #04141C !important", bloco)

    def test_o_cabecalho_da_tabela_se_repete(self):
        self.assertIn("table-header-group", self._bloco_de_impressao())

    def test_a_tabela_perde_a_largura_minima_no_papel(self):
        """.rolagem table tem min-width: 900px para rolar na tela; no papel
        isso cortaria a tabela na margem."""
        self.assertRegex(self._bloco_de_impressao(), r"min-width:\s*0\s*!important")


class TestOPdfTrazTudo(unittest.TestCase):
    """Tres telas cortam o que mostram: o lote pagina em 500, a cesta mostra
    uma previa de 40 e o catalogo busca 500. Um PDF com os totais do lote
    inteiro e so a pagina 1 e pior que nenhum: parece completo e nao e."""

    def _lote_de(self, quantos: int) -> str:
        from app import dados
        itens = [{"ncm": n["ncm"], "referencia": "", "codigo": "", "descricao": ""}
                 for n in dados.base().ncm[:quantos]]
        return main._guardar("lote", lote.processar(itens))

    def _linhas(self, corpo: str) -> int:
        return len(re.findall(r"<tr", corpo)) - 1    # menos o cabecalho

    def test_o_pdf_do_lote_traz_todas_as_paginas(self):
        cliente = cliente_logado()
        token = self._lote_de(6)
        with mock.patch.object(main, "PAGINA_LOTE", 2):
            tela = cliente.get(f"/ncm/lote/{token}").get_data(as_text=True)
            papel = cliente.get(f"/ncm/lote/{token}?imprimir=1").get_data(as_text=True)
        self.assertLess(self._linhas(tela), self._linhas(papel),
                        "a tela pagina; o PDF tem de trazer tudo")
        self.assertIn("addEventListener", papel, "o PDF se imprime sozinho")
        self.assertNotIn("addEventListener", tela, "a tela normal nao")

    def test_a_tela_do_lote_continua_paginada(self):
        """A paginacao existe para o navegador nao ficar lento. Trazer tudo
        sempre resolveria o PDF e estragaria a tela."""
        cliente = cliente_logado()
        token = self._lote_de(6)
        with mock.patch.object(main, "PAGINA_LOTE", 2):
            corpo = cliente.get(f"/ncm/lote/{token}").get_data(as_text=True)
        self.assertLessEqual(self._linhas(corpo), 3)

    def test_o_pdf_da_cesta_traz_tudo(self):
        cliente = cliente_logado()
        token = self._lote_de(60)
        cliente.post("/cesta/adicionar", data={"tipo": "lote", "token": token},
                     follow_redirects=True)
        tela = cliente.get("/cesta").get_data(as_text=True)
        papel = cliente.get("/cesta?imprimir=1").get_data(as_text=True)
        self.assertLess(self._linhas(tela), self._linhas(papel),
                        "a cesta mostra previa de 40; o PDF tem de trazer tudo")

    def test_o_botao_do_pdf_leva_a_versao_completa(self):
        """Nas telas que cortam, o botao nao pode ser window.print() direto:
        imprimiria a pagina atual."""
        pasta = pathlib.Path(__file__).resolve().parents[1] / "app" / "templates"
        for tela in ("ncm_lote.html", "cesta.html", "catalogo.html"):
            with self.subTest(tela=tela):
                corpo = (pasta / tela).read_text(encoding="utf-8")
                self.assertIn("imprimir=1", corpo)
                self.assertNotIn('onclick="window.print()"', corpo)


class TestDescricaoDoCodigoMunicipal(unittest.TestCase):
    """A descricao ja vinha no dado e a tela a descartava."""

    def test_o_codigo_municipal_leva_a_descricao(self):
        cliente = cliente_logado()
        resposta = cliente.post("/analisar", data={"cnaes": "0161001"})
        corpo = resposta.get_data(as_text=True)
        self.assertEqual(resposta.status_code, 200)
        self.assertIn('<details class="dica">', corpo)
        # a descricao do codigo municipal de Santarem para dedetizacao
        self.assertIn("DEDETIZA", corpo.upper())

    def test_a_descricao_fica_escondida_ate_abrir(self):
        """`small` e block globalmente neste projeto, e um display declarado no
        filho de um <details> fechado anula o mecanismo dele: a descricao
        ficava sempre visivel e o clique nao fazia nada. Os dois estados
        precisam ser explicitos."""
        css = TestImpressaoEPdf.FOLHA.read_text(encoding="utf-8")
        self.assertIn(".dica:not([open]) > small { display: none; }", css)
        self.assertIn(".dica[open] > small { display: block; }", css)

    def test_o_pdf_abre_os_details_sozinho(self):
        """Num PDF ninguem tem onde clicar, e abrir pelo CSS nao funciona."""
        js = (pathlib.Path(__file__).resolve().parents[1]
              / "app" / "static" / "ntw.js").read_text(encoding="utf-8")
        self.assertIn("beforeprint", js)
        self.assertIn("afterprint", js)


class TestInstanciaDesatualizada(unittest.TestCase):
    """Um processo que subiu antes do usuario existir tem de aprender depois.

    Producao mostrou o sintoma: GET /usuarios/editar/<email> respondeu 200 e,
    22 s depois, o POST do mesmo endereco respondeu 404. Sao instancias
    diferentes do mesmo deploy - e a que recebeu o POST tinha lido o cadastro
    antes de a conta existir. Com o Supabase, a conta nasce no login, entao
    isso deixou de ser raro.
    """

    def setUp(self) -> None:
        self.real = armazenamento.armazem()
        pasta = pathlib.Path(tempfile.mkdtemp())
        armazenamento.redefinir(armazenamento.ArmazemArquivo(
            {"usuarios": pasta / "usuarios.json", "uso": pasta / "uso.json"}))
        self.addCleanup(armazenamento.redefinir, self.real)
        self._carregado = auth._USUARIOS_CARREGADOS
        self._usuarios = {k: dict(v) for k, v in auth.USUARIOS.items()}
        self.addCleanup(self._devolve)

    def _devolve(self):
        auth.USUARIOS.clear()
        auth.USUARIOS.update(self._usuarios)
        auth._USUARIOS_CARREGADOS = self._carregado

    def _outra_instancia_cria(self, login):
        """Grava no banco como se fosse outro processo."""
        guardados = {k: dict(v) for k, v in auth.USUARIOS.items()}
        auth.USUARIOS[login] = {
            "nome": "Fulana", "papel": "plataforma", "limite": None,
            "rotinas": [], "hash": "", "env": "", "supabase_user_id": "",
            "env_uid": "", "origem": "supabase", "criado_em": "hoje"}
        auth._grava_usuarios()
        auth.USUARIOS.clear()
        auth.USUARIOS.update(guardados)  # esta instancia nao viu nada

    def test_usuario_criado_noutra_instancia_e_encontrado(self):
        # O cadastro precisa existir antes, senao a leitura inicial falha, a
        # flag fica em False e o teste passaria sem exercitar a releitura.
        auth._grava_usuarios()
        auth._USUARIOS_CARREGADOS = False
        auth._busca_login("admin")  # esta instancia le o cadastro agora
        self.assertTrue(auth._USUARIOS_CARREGADOS, "a leitura inicial tem de valer")
        self._outra_instancia_cria("fulana@exemplo.com")
        self.assertIsNotNone(
            auth.obter("fulana@exemplo.com"),
            "quem existe no banco nao pode virar 404 por causa da instancia")

    def test_leitura_que_falha_nao_envenena_o_processo(self):
        """Antes a flag era marcada ANTES de ler: uma falha passageira deixava
        o processo sem usuario nenhum ate ser reciclado."""

        class Mudo:
            persistente, destino, erro = True, "banco", ""

            def ler(self, _):
                return None

            def gravar(self, *_):
                return True

        armazenamento.redefinir(Mudo())
        auth._USUARIOS_CARREGADOS = False
        auth._busca_login("ninguem")
        self.assertFalse(auth._USUARIOS_CARREGADOS)


class _ComSupabase(unittest.TestCase):
    """Base: Supabase ligado, rede de mentira, ambiente devolvido no fim."""

    EMAIL = "fulano@exemplo.com"
    UUID = "7c9e1b2a-4d3f-4a85-9b61-0e2d5c8f4a17"
    VARIAVEIS = ("RTC_SUPABASE_URL", "RTC_SUPABASE_ANON_KEY",
                 "RTC_ADMIN_SUPABASE", "RTC_SENHA_EMERGENCIA")

    def setUp(self) -> None:
        self._entrar = supabase_auth.entrar
        self._abrir = supabase_auth._abrir
        self._ambiente = {v: os.environ.get(v) for v in self.VARIAVEIS}
        os.environ["RTC_SUPABASE_URL"] = "https://exemplo.supabase.co"
        os.environ["RTC_SUPABASE_ANON_KEY"] = "sb_publishable_qualquer"
        for variavel in ("RTC_ADMIN_SUPABASE", "RTC_SENHA_EMERGENCIA"):
            os.environ.pop(variavel, None)

    def tearDown(self) -> None:
        supabase_auth.entrar = self._entrar
        supabase_auth._abrir = self._abrir
        for variavel, valor in self._ambiente.items():
            if valor is None:
                os.environ.pop(variavel, None)
            else:
                os.environ[variavel] = valor
        for login in list(auth.USUARIOS):
            if login not in auth.EMBUTIDOS:
                auth.USUARIOS.pop(login, None)
        auth._grava_usuarios()
        auth.zerar()


class TestQuebraVidro(_ComSupabase):
    """O administrador de emergencia: so quando a plataforma nao responde.

    A autoridade unica existe para que derrubar a rede nao rebaixe a
    autenticacao ao hash local. O quebra-vidro reabre isso de proposito, e estes
    testes fixam o quanto: so falha de servico, so o `admin`, so com a variavel.
    """

    def _fora_do_ar(self):
        def cai(*_):
            raise supabase_auth.ServicoIndisponivel("fora do ar")

        supabase_auth.entrar = cai

    def _recusa(self):
        supabase_auth.entrar = lambda *_: None

    def test_senha_recusada_pela_plataforma_nao_abre_o_quebra_vidro(self):
        """O caso que importa: a porta so abre quando NAO houve resposta.

        Se bastasse errar a senha para cair no hash local, o quebra-vidro seria
        um segundo jeito de entrar, sempre disponivel.
        """
        os.environ["RTC_SENHA_EMERGENCIA"] = "chave-de-emergencia"
        self._recusa()
        self.assertIsNone(auth.autenticar("admin", "chave-de-emergencia"))

    def test_com_a_plataforma_fora_do_ar_o_admin_entra(self):
        os.environ["RTC_SENHA_EMERGENCIA"] = "chave-de-emergencia"
        self._fora_do_ar()
        usuario = auth.autenticar("admin", "chave-de-emergencia")
        self.assertIsNotNone(usuario)
        self.assertEqual(usuario["login"], "admin")
        self.assertEqual(usuario["papel"], "administrador")

    def test_sem_a_variavel_nao_ha_caminho_nenhum(self):
        """Falha fechada: o padrao e a porta fechada, nao aberta."""
        self._fora_do_ar()
        with self.assertRaises(supabase_auth.ServicoIndisponivel):
            auth.autenticar("admin", "chave-de-emergencia")

    def test_sem_a_variavel_senha_vazia_tambem_nao_entra(self):
        """A guarda do `if not combinada` e o que impede isto.

        Sem ela, compare_digest("", "") e verdadeiro: com a variavel ausente,
        `admin` com senha vazia entraria como administrador assim que a
        plataforma ficasse fora do ar. O formulario exige senha, mas um POST
        direto nao.
        """
        self._fora_do_ar()
        for senha in ("", None):
            with self.subTest(senha=senha):
                with self.assertRaises(supabase_auth.ServicoIndisponivel):
                    auth.autenticar("admin", senha)

    def test_senha_de_emergencia_errada_continua_sendo_servico_fora_do_ar(self):
        """Nao vira "senha invalida": o servico esta fora do ar de verdade."""
        os.environ["RTC_SENHA_EMERGENCIA"] = "chave-de-emergencia"
        self._fora_do_ar()
        with self.assertRaises(supabase_auth.ServicoIndisponivel):
            auth.autenticar("admin", "outra-coisa")

    def test_o_quebra_vidro_nao_serve_a_outro_login(self):
        os.environ["RTC_SENHA_EMERGENCIA"] = "chave-de-emergencia"
        self._fora_do_ar()
        for login in ("Cliente", "Teste"):
            with self.subTest(login=login):
                with self.assertRaises(supabase_auth.ServicoIndisponivel):
                    auth.autenticar(login, "chave-de-emergencia")

    def test_a_tela_de_login_mostra_entrada_e_nao_erro(self):
        os.environ["RTC_SENHA_EMERGENCIA"] = "chave-de-emergencia"
        self._fora_do_ar()
        resposta = app.test_client().post(
            "/entrar", data={"login": "admin", "senha": "chave-de-emergencia"})
        self.assertEqual(resposta.status_code, 302)

    def test_a_senha_de_emergencia_aceita_acento(self):
        """compare_digest so aceita str ASCII: com acento ele levanta TypeError.

        O `==` que havia antes comparava qualquer coisa, entao trocar por
        compare_digest sem passar para bytes quebraria o login de quem tem
        acento na senha - um 500, nao um "senha invalida".
        """
        os.environ["RTC_SENHA_EMERGENCIA"] = "senhá-com-acento"
        self._fora_do_ar()
        usuario = auth.autenticar("admin", "senhá-com-acento")
        self.assertIsNotNone(usuario)
        self.assertEqual(usuario["papel"], "administrador")

    def test_a_tela_de_login_nao_recusa_o_admin_antes_de_enviar(self):
        """Com type="email" o navegador barraria `admin` no proprio formulario.

        O quebra-vidro so serve na emergencia, e e justamente ai que ele
        precisa passar pela tela de verdade. Um teste que faz POST direto nao
        enxerga essa validacao - este olha o campo.
        """
        corpo = app.test_client().get("/entrar").get_data(as_text=True)
        campo = [l for l in corpo.splitlines() if 'name="login"' in l][0]
        self.assertNotIn('type="email"', campo)

    def test_armada_so_quando_ha_variavel(self):
        self.assertFalse(auth.emergencia_armada())
        os.environ["RTC_SENHA_EMERGENCIA"] = "chave-de-emergencia"
        self.assertTrue(auth.emergencia_armada())


class TestRecuperacaoDeSenha(_ComSupabase):
    """Pedir o e-mail de recuperacao, sem entregar quem tem conta."""

    def test_a_resposta_e_a_mesma_exista_ou_nao_a_conta(self):
        """Dizer "esse e-mail nao existe" entregaria a lista de quem tem conta."""
        supabase_auth._abrir = lambda _: RespostaFalsa({})
        cliente = app.test_client()
        existe = cliente.post("/senha/recuperar", data={"email": self.EMAIL})
        # o GoTrue responde 200 nos dois casos; o que nao pode e a tela diferir
        naoexiste = cliente.post("/senha/recuperar",
                                 data={"email": "ninguem@exemplo.com"})
        self.assertEqual(existe.status_code, naoexiste.status_code)
        self.assertEqual(existe.get_data(as_text=True),
                         naoexiste.get_data(as_text=True))

    def test_limite_de_pedidos_vira_recado_e_nao_erro_cru(self):
        def demais(_):
            raise _erro_http(429, {"msg": "too many requests"})

        supabase_auth._abrir = demais
        resposta = app.test_client().post("/senha/recuperar",
                                          data={"email": self.EMAIL})
        self.assertEqual(resposta.status_code, 429)
        self.assertIn("Espere um minuto", resposta.get_data(as_text=True))

    def test_servico_fora_do_ar_nao_vira_pedido_enviado(self):
        def cai(_):
            raise OSError("sem rota para o host")

        supabase_auth._abrir = cai
        resposta = app.test_client().post("/senha/recuperar",
                                          data={"email": self.EMAIL})
        self.assertEqual(resposta.status_code, 503)
        self.assertNotIn("acabou de ser enviado", resposta.get_data(as_text=True))

    def test_o_pedido_leva_o_endereco_de_volta(self):
        """Sem redirect_to o link do e-mail nao sabe para onde trazer a pessoa."""
        vistos = []
        supabase_auth._abrir = lambda r: vistos.append(r.full_url) or RespostaFalsa({})
        app.test_client().post("/senha/recuperar", data={"email": self.EMAIL})
        self.assertIn("/auth/v1/recover", vistos[0])
        self.assertIn("redirect_to=", vistos[0])
        self.assertIn("senha", vistos[0])

    def test_no_modo_local_as_telas_de_senha_nao_existem(self):
        os.environ.pop("RTC_SUPABASE_URL", None)
        cliente = app.test_client()
        self.assertEqual(cliente.get("/senha/recuperar").status_code, 404)
        self.assertEqual(cliente.get("/senha/nova").status_code, 404)
        corpo = cliente.get("/entrar").get_data(as_text=True)
        self.assertNotIn("/senha/recuperar", corpo)

    def test_a_tela_da_nova_senha_nao_leva_senha_de_banco(self):
        corpo = app.test_client().get("/senha/nova").get_data(as_text=True)
        self.assertIn("exemplo.supabase.co", corpo)      # precisa do endereco
        self.assertIn("sb_publishable_qualquer", corpo)  # e da chave publicavel
        self.assertNotIn("postgresql://", corpo)


class TestPainelNoModoSupabase(_ComSupabase):
    """O painel nao pode oferecer o que nao funciona."""

    def _admin(self):
        os.environ["RTC_ADMIN_SUPABASE"] = self.EMAIL
        supabase_auth.entrar = lambda e, s: {"uuid": self.UUID, "email": self.EMAIL}
        cliente = app.test_client()
        cliente.post("/entrar", data={"login": self.EMAIL, "senha": "qualquer"})
        return cliente

    def test_nao_oferece_criar_usuario_local(self):
        """Criado aqui, ele nunca conseguiria entrar: autenticar nem ve o hash."""
        corpo = self._admin().get("/usuarios").get_data(as_text=True)
        self.assertNotIn("Criar usuário</button>", corpo)
        self.assertIn("não há usuário para", corpo)

    def test_no_modo_local_o_formulario_continua_la(self):
        os.environ.pop("RTC_SUPABASE_URL", None)
        corpo = cliente_logado("admin", "2026").get("/usuarios").get_data(as_text=True)
        self.assertIn("Criar usuário</button>", corpo)

    def test_mostra_o_estado_do_quebra_vidro(self):
        corpo = self._admin().get("/usuarios").get_data(as_text=True)
        self.assertIn("fechado", corpo)
        os.environ["RTC_SENHA_EMERGENCIA"] = "chave-de-emergencia"
        corpo = self._admin().get("/usuarios").get_data(as_text=True)
        self.assertIn("armado", corpo)


if __name__ == "__main__":
    unittest.main()
