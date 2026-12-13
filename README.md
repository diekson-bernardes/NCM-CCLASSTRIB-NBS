# Classificador da Reforma Tributária

**CNAE, LC 116/03, NBS, CST e cClassTrib, Nota Explicativa NEBS, NCM**

Ferramenta web local que lê o **cartão CNPJ em PDF** (Comprovante de Inscrição e de
Situação Cadastral da RFB) e devolve, para o CNAE principal e cada CNAE secundário,
a correlação fiscal da Reforma Tributária do Consumo (IBS/CBS — LC 214/2025):

| Saída | O que é | Fonte |
|---|---|---|
| **Item da LC 116/03** | subitem da lista de serviços | de-para CNAE × lista de serviços (tabelas municipais) |
| **NBS** | Nomenclatura Brasileira de Serviços | Anexo VIII da NFS-e nacional + NBS 2.0 (MDIC) |
| **indOP** | indicador da operação — define o local do fornecimento (art. 11 da LC 214/2025) | Anexo VII da NFS-e nacional |
| **cClassTrib** | código de classificação tributária do IBS/CBS, com o CST correspondente | Tabela de Classificação Tributária do Portal da NF-e (23/06/2026) |

Para CNAEs de comércio, indústria e agropecuária a NBS **não se aplica** (ela
classifica serviços e intangíveis): a ferramenta entrega a classificação por
**cClassTrib + indOP** e alerta que o enquadramento fino depende do NCM do produto.

## Consulta por NCM

Segunda via de pesquisa, independente do cartão CNPJ: informe o código NCM (ou
parte da descrição do produto) e a ferramenta devolve **CST**, **cClassTrib**,
percentuais de redução e **indOP** aplicáveis, indicando o anexo da LC 214/2025 que
fundamenta o regime — com o texto do item para conferência.

| Situação | Resultado |
|---|---|
| NCM citado em anexo de regime diferenciado | cClassTrib do anexo (ex.: `1006.40.00` arroz → Anexo I → `200003`, CST 200, redução de 100%) |
| NCM sem anexo | tributação integral: `000001`, CST 000 |
| NCM citado em cláusula de exceção | bloco "Exceções expressas", nunca descartado em silêncio |
| NCM do Anexo XVII | alerta de Imposto Seletivo (informado em grupo próprio do DF-e) |

Todas as fontes ficam versionadas em [`KB/`](KB/SOURCES.md).

## Instalação

```bash
pip install -r requirements.txt
```

## Uso

```bash
python scripts/build_dataset.py
```

```bash
python -m app.main
```

Abra <http://127.0.0.1:5000>, envie o cartão CNPJ em PDF (ou digite CNAEs no campo
manual) e exporte o resultado em **XLSX**, **CSV** ou **JSON**.

Telas:

- **Análise do cartão CNPJ** — upload do PDF e correlação completa. Cada item da LC 116 vem
  com os códigos que vão na nota: o **cTribNac** (código de tributação nacional, do Anexo B
  da NFS-e) e, quando o município administra aquele código, o **código de serviço municipal**
  com a **alíquota de ISS**. Hoje a tabela municipal carregada é a de Santarém/PA; `RTC_MUNICIPIO`
  troca de município quando houver outra.
- **Consulta por NCM** — CST, cClassTrib, redução e indOP do produto (com export).
- **Consulta de NCM em lote** (`/ncm/lote`) — lista colada ou planilha `.xlsx`/`.csv` com os
  códigos: devolve o enquadramento de cada NCM (anexo, cClassTrib, CST, reduções), destaca os
  não localizados, os do Imposto Seletivo e os citados em exceção, e exporta em XLSX (abas
  *Resumo por NCM*, *Detalhado*, *Indicadores* e *Fontes*), CSV e JSON. A coluna de NCM é
  achada pelo cabeçalho; as demais colunas de texto viram a referência do item. Há ainda um
  campo opcional para indicar a **coluna do código do produto** (por título, letra do Excel ou
  número) — ela não entra na consulta, serve de chave para salvar o lote no catálogo de
  produtos do cliente; em branco, é procurada pelo cabeçalho (código, SKU, referência).
- **Catálogo de produtos** (`/catalogo`) — o de-para de cada produto do cliente (NCM,
  cClassTrib, CST, reduções) guardado na plataforma do escritório, com a versão das tabelas
  usada na classificação. Alimentado pela consulta em lote: produto que já existe é
  atualizado pelo código, exceto os validados ou ajustados à mão, que são preservados e
  listados para conferência. Ajuste exige motivo e entra numa trilha de revisão que só
  cresce. Exporta em XLSX, CSV e JSON. Exige `RTC_CATALOGO_URL` e o identificador do usuário
  na plataforma; sem eles a tela explica o que falta e o resto da ferramenta segue normal.
- **Declaração PGDAS-D** (`/pgdas`) — importa o PDF da declaração do Simples Nacional e
  mostra a carga tributária efetiva por tributo, por estabelecimento (matriz e filiais) e por
  atividade, com o enquadramento nos Anexos I (comércio) e III (serviços), a segregação de
  serviços com e sem retenção de ISS e uma versão para impressão no formato da declaração.
  **O PDF é lido no navegador** (pdf.js) e não sobe para o servidor; ao servidor cabem apenas
  a permissão da rotina e o débito de uma consulta por declaração importada. A ferramenta é
  servida inteira a partir de [`app/recursos/pgdas_ferramenta.html`](app/recursos/pgdas_ferramenta.html)
  — atualizá-la é trocar esse arquivo. Ela usa pdf.js e Chart.js via CDN, então precisa de
  acesso à internet.
- **Consulta de tabelas** — busca por CNAE, item da LC 116, NBS, NCM, cClassTrib e indOP.
  Um código NBS abre a tela `/nbs/<código>` com as **notas explicativas (NEBS)** do próprio
  código e dos níveis superiores, mais os itens da LC 116 correlacionados. Nos resultados do
  cartão CNPJ, cada NBS listada traz o link **NEBS** para essa mesma tela.
- **Cesta** (`/cesta`) — acumula os resultados das consultas (cartão CNPJ e NCM) e gera **um
  relatório consolidado**: as duas origens são convertidas para o mesmo conjunto de colunas,
  com resumo por CST e cClassTrib, contagem de linhas por faixa de redução e destaque das
  linhas que exigem conferência. Exporta XLSX (abas *Consolidado*, *Resumo*, *Consultas* e
  *Fontes*), CSV e JSON. A cesta é ligada a um cookie e fica onde o armazenamento decidir
  (memória do processo ou banco), com prazo de validade — veja *Trabalho em andamento*.
- **Fontes (KB)** — documentos usados, versão, data e SHA-256.
- **Apresentação** (`/apresentacao`) — relatório para envio ao cliente: escopo, cobertura,
  exemplos reais, critérios de confiança e fontes. Os números vêm dos datasets
  (`Base.estatisticas()`), então a página nunca fica defasada; o botão *Imprimir / salvar PDF*
  usa uma folha de estilo de impressão própria. Versão avulsa em
  [`Docs/apresentacao.html`](Docs/apresentacao.html).

## Estrutura

```
app/                aplicação Flask
  templates/        telas (base.html traz a casca do layout padrão NTW)
  static/           estilo.css (tokens e componentes do padrão) + ntw.js + logo
  dados.py          carga dos datasets + índice TF-IDF para similaridade
  parser_cnpj.py    leitura do cartão CNPJ em PDF
  correlacao.py     motor de correlação por CNAE
  ncm.py            motor de consulta por NCM (anexos da LC 214/2025)
  lote.py           leitura da lista/planilha de NCM e consulta em lote
  cesta.py          acúmulo das consultas e consolidação em colunas únicas
  pgdas.py          serve a ferramenta do PGDAS-D e injeta a integração
  recursos/         ferramenta do PGDAS-D (HTML autônomo, lido no navegador)
  relatorio.py      exportação XLSX / CSV / JSON
  armazenamento.py  destino do cadastro e da cota (banco ou arquivos JSON)
  main.py           rotas web
scripts/
  atualizar_kb.py   rebaixa as fontes catalogadas em KB/fontes.json
  build_dataset.py  normaliza KB/ → data/*.json
data/               datasets gerados (não editar à mão)
KB/                 fontes oficiais + SOURCES.md + fontes.json
tests/              testes (python -m unittest discover -s tests)
Docs/               metodologia e decisões
```

## Interface

As telas seguem o **layout padrão NTW** (skill `layout-padrao-ntw`): faixa superior com as
ondas e a logo do escritório, abas de navegação fixas, cartões brancos sobre azul gelo e
rodapé petróleo com a autoria. A paleta vive em tokens no topo de
[`app/static/estilo.css`](app/static/estilo.css) — azul petróleo `#02455C`, celeste
`#5CC0F5`, fundo `#E8F4FF` — com tema claro e escuro (o botão da faixa grava a escolha no
navegador). As linhas finas de fundo e a troca de tema estão em
[`app/static/ntw.js`](app/static/ntw.js). Telas novas reaproveitam os componentes já
existentes: `.cartao`, `.tag` (pílula de estado), `.botao` / `.botao.secundario`, `.campo`,
`.indicadores` e `.alerta`. Não usar cor fora dos tokens.

A ferramenta do PGDAS-D é a exceção: ela tem tema próprio (escuro) e, por isso, continua
isolada no `iframe` de `.quadro-pgdas`.

A versão avulsa do relatório ([`Docs/apresentacao.html`](Docs/apresentacao.html)) segue o
mesmo padrão, mas é **autocontida** — estilo e logo embutidos no próprio arquivo, para ser
enviada sozinha ao cliente. Ela não compartilha o `estilo.css`: mudança de identidade
precisa ser repetida nos dois lugares.

## Confiança das correlações

| Marca | Significado |
|---|---|
| `alta` | vínculo CNAE → item da LC 116 vindo de tabela municipal oficial |
| `média` / `baixa` | sugestão por similaridade textual entre a descrição do CNAE e a do item — **exige validação** |
| operação com bens | CNAE das seções A, B, C ou G sem vínculo de serviço |

Não existe tabela nacional oficial de CNAE × item da LC 116/03; o de-para usa
somente a Relação CNAE × Subitem da Prefeitura de Santarém/PA, lida da base em
Markdown `KB/cnae-lc116/Santarem_Relacao_CNAE_x_Subitem.md` (722 vínculos, 552 CNAEs). Veja [`Docs/METODOLOGIA.md`](Docs/METODOLOGIA.md).

## Acesso

Todas as telas exigem login ([`app/auth.py`](app/auth.py)). Há **dois modos**, e quem decide
é a configuração do servidor:

| | Quando vale | Quem entra | Onde está a senha |
|---|---|---|---|
| **Local** | sem `RTC_SUPABASE_URL` | os três usuários de fábrica | hash no código, ou variável de ambiente |
| **Plataforma** | com `RTC_SUPABASE_URL` e `RTC_SUPABASE_ANON_KEY` | contas do Supabase Auth, por e-mail | no Supabase |

No modo plataforma o Supabase é a **única** autoridade: os usuários de fábrica deixam de
entrar, e o serviço fora do ar recusa o login em vez de cair para a senha local — senão
bastaria derrubar a rede para rebaixar a autenticação. A saída de emergência é remover a
variável e publicar de novo.

A vantagem do modo plataforma é que o uuid da conta **vem junto com o login**. Deixa de
existir o mapeamento manual (`RTC_SUPABASE_UID_*`) que o catálogo de produtos exige, e com
ele a tela “Seu usuário não tem identificador na plataforma”.

Quem entra pela primeira vez por esse caminho chega **sem rotina nenhuma liberada** — ter
conta na plataforma não entrega a ferramenta inteira. O administrador abre o que for o caso
em `/usuarios`. Para que exista um administrador logo de início, liste o e-mail dele em
`RTC_ADMIN_SUPABASE` (vários separados por vírgula). Essa lista manda **nos dois sentidos**:
tirar um e-mail dela rebaixa a conta no login seguinte, de volta a sem rotina liberada. Por
isso, esvaziar a variável sem querer custa o acesso de administração — confira antes de
publicar.

No modo local valem os três usuários de fábrica:

| Usuário | Perfil | Limite |
|---|---|---|
| `admin` | administrador — vê o painel de usuários em `/usuarios` | sem limitação |
| `Cliente` | uso normal | sem limitação |
| `Teste` | demonstração | 10 consultas |

Consomem cota as ações que produzem enquadramento — análise de cartão CNPJ, consulta de
NCM, consulta em lote (**uma consulta por NCM processado**) e detalhe de CNAE. Um lote maior
que o saldo é processado até onde a cota alcança, e a planilha exportada traz exatamente os
códigos processados, com aviso de quantos ficaram de fora. Navegar, buscar nas tabelas e baixar um relatório
já gerado não consomem; uma consulta que falha também não. Esgotada a cota, o usuário
`Teste` continua navegando, mas não faz novas consultas até o administrador zerar a
contagem em `/usuarios`.

O administrador cria novos usuários em `/usuarios`, informando login, senha, a cota —
**múltiplos de 50** consultas ou **ilimitado** — e **quais rotinas** ficam liberadas:
análise do cartão CNPJ, consulta por NCM, NCM em lote, cesta, consulta de tabelas, fontes
e apresentação. O menu se ajusta ao que o usuário pode acessar, uma rotina bloqueada
responde com a tela “Rotina não liberada”, e o login leva à primeira rotina disponível.
Só o administrador libera rotinas — e ele mesmo acessa todas. Os usuários criados têm perfil
de cliente e são gravados com a senha em hash. No painel o administrador
também **edita** (nome, senha, cota e rotinas — senha em branco mantém a atual) e
**remove** esses usuários; os três de fábrica não são editáveis nem removíveis, pois vivem
no código e mudam por variável de ambiente.

As senhas ficam no repositório apenas como hash (pbkdf2-sha256) e podem ser trocadas por
variável de ambiente.

### Onde o cadastro fica gravado

Os usuários criados no painel e a contagem de consultas têm dois destinos possíveis, e a
escolha é automática:

| Situação | Destino |
|---|---|
| `DATABASE_URL` definida | tabela `rtc_estado` num PostgreSQL — sobrevive a deploy, reinício e hibernação |
| sem `DATABASE_URL` | `var/usuarios.json` e `var/uso.json`, fora do versionamento (padrão local) |

Hospedagem gratuita costuma ter disco efêmero, que volta ao conteúdo do repositório a cada
deploy — daí o banco. O conteúdo gravado é o mesmo JSON nos dois casos e, na primeira subida
com banco, o que estiver nos arquivos é copiado para lá. O painel **Usuários e uso** mostra
o destino em vigor, com a etiqueta *permanente* ou *temporário*. Detalhes em
[`Docs/DEPLOY.md`](Docs/DEPLOY.md).

### Trabalho em andamento

Há um segundo tipo de dado, com regra própria: a análise recém-feita, a consulta de NCM, o
lote e a cesta. Eles existem para que o relatório continue disponível entre a requisição que
o calculou e a do download, que vem depois.

| Situação | Destino |
|---|---|
| `DATABASE_URL` definida | tabela `rtc_trabalho`, com teto e prazo por coleção |
| sem `DATABASE_URL`, ou `RTC_ESTADO_EM_MEMORIA=1` | memória do processo |

Num processo só a memória basta. Em hospedagem sem servidor (Vercel) a requisição do
download pode cair em outra instância, que nunca viu a consulta — e o botão devolve 404 de
forma intermitente; por isso, havendo banco, esse material vai para lá. Quem roda num
processo só e prefere evitar a ida ao banco por requisição pode definir
`RTC_ESTADO_EM_MEMORIA=1`.

Nada disso fica guardado para sempre: cada coleção tem um teto de itens e um prazo em dias
(`armazenamento.TRABALHO`) — dois dias para análise, NCM e lote, trinta para a cesta, o mesmo
prazo do cookie que a identifica. O painel **Usuários e uso** mostra o destino em vigor, com
a etiqueta *compartilhado* ou *só nesta instância*.

## Publicação

A ferramenta precisa de um host que execute Python — GitHub Pages não serve (só arquivos
estáticos). Há dois caminhos prontos:

**Docker Compose** — site + PostgreSQL em qualquer máquina (VPS, servidor do escritório ou
a própria estação), com o cadastro num volume que sobrevive à troca da imagem:

```bash
cp .env.example .env          # preencha POSTGRES_PASSWORD e RTC_SECRET_KEY
docker compose up -d --build  # http://localhost:8000
```

Passo a passo, backup do banco e publicação atrás de proxy com TLS em
[`Docs/DOCKER.md`](Docs/DOCKER.md).

**Render** — deploy automático a cada push, a partir do `render.yaml`. O banco fica no
Supabase e a `DATABASE_URL` é colada no painel: [`Docs/DEPLOY.md`](Docs/DEPLOY.md).

**Vercel** — deploy automático a cada push na `master`, pelo preset Flask (sem arquivo de
configuração no repositório). Exige `DATABASE_URL`: lá cada requisição pode cair numa
instância que não viu as anteriores, e sem banco tanto o cadastro quanto os downloads
falham. As variáveis são definidas no painel do projeto — veja
[`Docs/DEPLOY.md`](Docs/DEPLOY.md).

Em servidor com um processo só, o comando é:

```bash
gunicorn wsgi:app --workers 1 --threads 4 --bind 0.0.0.0:$PORT
```

Mais de um worker (ou mais de uma instância) exige `DATABASE_URL`, porque é o banco que
guarda o trabalho em andamento; sem ele os downloads falhariam de forma intermitente.

Defina `RTC_SECRET_KEY` no host para que as sessões de login sobrevivam a um reinício, e
`RTC_SENHA_ADMIN` / `RTC_SENHA_CLIENTE` / `RTC_SENHA_TESTE` para publicar com senhas
diferentes das de desenvolvimento. Para que um usuário de fábrica grave no catálogo de
produtos, defina também o `RTC_SUPABASE_UID_*` correspondente — o uuid da conta dele na
plataforma; sem ele o usuário continua usando a ferramenta, mas não grava no catálogo.
Aponte a `DATABASE_URL` para o Postgres no Supabase, para que os usuários cadastrados no
painel não se percam no deploy seguinte.

## Manutenção

As tabelas da reforma mudam com frequência:

```bash
python scripts/atualizar_kb.py --checar
```

Se algo mudou, rode sem `--checar` e regenere os datasets com
`python scripts/build_dataset.py`.

## Aviso

Ferramenta de apoio. O Anexo VIII da NFS-e é declaradamente uma versão em evolução
e as correlações municipais são indicativas — o enquadramento fiscal definitivo é
responsabilidade do contribuinte.
