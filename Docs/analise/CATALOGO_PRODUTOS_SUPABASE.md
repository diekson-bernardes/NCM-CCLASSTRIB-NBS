# Catálogo de produtos classificados no Supabase

Desenho para revisão — nada implementado. Projeto de destino: **DataLakeNFSe**
(`avwgkfwahlzvepeazpxc`, us-east-2). Produto pertence a **cliente**.

## 1. O que muda de natureza

Hoje o Classificador não guarda produto. A consulta em lote produz, por item, a
*referência* (o que veio junto do NCM na planilha), o NCM e **uma linha por
cClassTrib candidato**. Isso é resultado de consulta: vive 2 dias em
`rtc_trabalho` e serve ao download.

Catálogo é outra coisa: é o de‑para de produtos do cliente, permanente, que vai
alimentar emissão e apuração em 2027. Exige dono, identidade estável, uma
decisão escolhida (não N candidatas), procedência e validade.

## 2. Onde fica

O DataLakeNFSe já tem a cadeia `escritorios → clientes → itens/lotes`, com RLS
por `pode_acessar_cliente()`. O catálogo entra nessa cadeia, em `public`,
seguindo o vocabulário de `itens` (`status`, `motivo`, `alertas`,
`fundamentos`, `versao_tabela`, `override`, `candidatos_*`) — para os dois apps
parecerem o mesmo sistema.

As tabelas internas do Classificador (`rtc_estado`, `rtc_trabalho`) **não** vão
para `public`: schema próprio `rtc`, criado pela aplicação como hoje. São de
outro app e não interessam a ninguém mais.

## 3. Tabelas

### 3.1 `produtos` — o catálogo

```sql
create table public.produtos (
  id              uuid primary key default gen_random_uuid(),
  cliente_id      uuid not null references public.clientes(id) on delete cascade,

  -- identidade do produto no cliente
  codigo          text not null,            -- codigo interno (equivale a itens.c_prod)
  descricao       text not null default '',
  ncm             text not null,            -- 8 digitos, sem mascara

  -- a classificacao que vale
  cclasstrib      text,
  cst             text,
  p_red_ibs       numeric,
  p_red_cbs       numeric,
  anexo           text,                     -- anexo da LC 214/2025
  item_anexo      text,
  regime          text,                     -- integral, aliquota zero, reducao, IS, nao localizado

  -- procedencia da decisao
  status          text not null default 'sugerido',   -- sugerido | validado | ajustado
  confianca       text,                     -- alta | media | baixa, quando veio da ferramenta
  motivo          text not null default '', -- obrigatorio quando status = 'ajustado'
  fundamentos     jsonb not null default '[]'::jsonb,  -- base legal, texto do anexo
  alertas         jsonb not null default '[]'::jsonb,
  candidatos      jsonb not null default '[]'::jsonb,  -- os outros cClassTrib sugeridos
  origem          text not null default 'lote',        -- lote | manual | importacao

  -- validade
  versao_tabela   text not null,            -- casa com public.versao_tabelas
  classificado_em timestamptz not null default now(),
  validado_por    uuid,                     -- profiles.id
  validado_em     timestamptz,

  created_by      uuid default auth.uid(),
  created_at      timestamptz not null default now(),
  updated_at      timestamptz not null default now(),

  unique (cliente_id, codigo)
);

create index produtos_cliente_ncm      on public.produtos (cliente_id, ncm);
create index produtos_cliente_versao   on public.produtos (cliente_id, versao_tabela);
create index produtos_cliente_status   on public.produtos (cliente_id, status);
```

### 3.2 `produtos_revisoes` — o que mudou, quem mudou e por quê

```sql
create table public.produtos_revisoes (
  id           uuid primary key default gen_random_uuid(),
  produto_id   uuid not null references public.produtos(id) on delete cascade,
  cliente_id   uuid not null references public.clientes(id) on delete cascade,
  de           jsonb not null,   -- classificacao anterior
  para         jsonb not null,   -- classificacao nova
  motivo       text not null default '',
  autor        uuid,
  criado_em    timestamptz not null default now()
);

create index produtos_revisoes_produto on public.produtos_revisoes (produto_id, criado_em desc);
```

Sem esta tabela, trocar o cClassTrib de um produto apaga a decisão anterior sem
deixar rastro — inaceitável para material que fundamenta tributo. Verificar
antes se as tabelas `revisoes` e `auditoria`, que já existem no projeto, não
cumprem esse papel; não as inspecionei.

### 3.3 RLS

Mesmo padrão das vizinhas, sem inventar nada:

```sql
alter table public.produtos enable row level security;
alter table public.produtos_revisoes enable row level security;

create policy produtos_all on public.produtos
  for all to authenticated
  using (pode_acessar_cliente(cliente_id))
  with check (pode_acessar_cliente(cliente_id));

create policy painel_bloqueio on public.produtos
  for all to authenticated
  using (not (select painel_conta_externa()))
  with check (not (select painel_conta_externa()));
```

(idem para `produtos_revisoes`)

## 4. Chave do produto — o ponto que muda a importação

A tabela exige `codigo`. Hoje a consulta em lote **só precisa da coluna de
NCM**: o resto da linha vira uma "referência" em texto livre, que pode ser um
código, uma descrição, ou os dois concatenados. Isso não serve como chave.

Então a importação ganha um passo: ao subir a planilha para o catálogo, o
usuário indica **qual coluna é o código do produto** (com palpite automático
por cabeçalho, como já é feito com o NCM). Sem código não há atualização
idempotente — o segundo upload duplicaria tudo.

A consulta em lote avulsa, sem salvar em catálogo, continua como está.

## 5. Fluxo de gravação

1. Usuário faz a consulta em lote como hoje; o resultado fica em `rtc_trabalho`.
2. Na tela do lote aparece **Salvar no catálogo**, que pede o cliente
   (`clientes` do escritório) e a coluna do código.
3. Para cada item, um `insert … on conflict (cliente_id, codigo) do update`:
   - produto novo → entra com `status = 'sugerido'` e o cClassTrib de maior
     confiança; os demais vão para `candidatos`;
   - produto que já existe com `status = 'validado'` → **não é sobrescrito**;
     a divergência é registrada e listada para conferência. Classificação
     validada por humano não é derrubada por reprocessamento.
4. Tela do catálogo: listar por cliente, filtrar por status, editar um produto
   (status vira `ajustado`, exige `motivo`, grava `produtos_revisoes`),
   validar em massa, exportar XLSX/CSV no mesmo layout da cesta.

## 6. Reclassificação quando a base muda

`versao_tabela` sai de `data/manifesto.json` (campo `gerado_em` + versão das
fontes) e é registrada em `public.versao_tabelas`. Com ela:

```sql
select count(*) from public.produtos
where cliente_id = $1 and versao_tabela <> $2;
```

responde "quantos produtos deste cliente foram classificados com tabela
antiga". Sem isso o catálogo envelhece em silêncio — que é o pior defeito
possível num de‑para fiscal.

## 7. Acesso: impersonação por transação

**Decidido em 2026-12-12: caminho B.** O login do Classificador continua onde
está (hash pbkdf2 em `rtc_estado`), e a garantia de isolamento continua no
banco, onde já está para os outros apps da plataforma.

As três opções consideradas:

| Caminho | Como | Custo | Risco |
|---|---|---|---|
| A. Flask dono do banco | conecta com papel próprio, filtra `cliente_id` no SQL | baixo | RLS não protege a escrita do Flask: um bug vaza produto de um cliente para outro |
| **B. Impersonação** (escolhido) | Flask mapeia seu usuário para um `auth.users` e envia `request.jwt.claims` por transação | médio | exige o mapa usuário↔cliente correto; RLS passa a valer |
| C. Supabase Auth no Classificador | login sai do `rtc_estado` e vai para o Supabase | alto | é reforma de autenticação, não de armazenamento |

### 7.1 O papel de login

Criado em 2026-12-12 (migration `papel_login_classificador`):

```sql
create role classificador with login noinherit;
grant authenticated to classificador;
grant classificador to postgres;  -- para o dono poder depurar com set role
```

`NOINHERIT` é a peça de segurança: a filiação em `authenticated` só vale depois
de um `set role` explícito. Código que esqueça a impersonação **falha por falta
de privilégio** em vez de rodar com acesso amplo.

O papel nasceu **sem senha**, portanto não conecta. A senha é definida pelo dono
do projeto com `alter role classificador with password '…'` e entra na
`DATABASE_URL` do Classificador.

### 7.2 O preâmbulo de cada transação

```sql
set local role authenticated;
select set_config('request.jwt.claims', '{"sub": "<uuid do auth.users>"}', true);
```

`auth.uid()` lê exatamente esse parâmetro (conferido em `pg_get_functiondef`),
e `pode_acessar_cliente()` resolve o resto via `membros` + `usuario_cliente`.

`SET LOCAL` (não `SET`) é obrigatório: é o que torna isso compatível com o
pooler em *transaction mode* na Vercel, onde nada de estado de sessão sobrevive
entre transações.

**Ordem importa.** O uuid tem de vir do cadastro do Flask, nunca de uma consulta
feita já sob impersonação — sob RLS a consulta devolve vazio e o claim sai nulo,
com o efeito silencioso de não enxergar nada. (Aconteceu no ensaio.)

### 7.3 Provado contra o banco, em transação desfeita

| Situação | Resultado |
|---|---|
| `classificador` sem impersonar | **42501** em `produtos` e em `clientes` |
| `authenticated` + claim de membro real | 4 clientes; grava em `produtos` e `produtos_revisoes` |
| `authenticated` + uuid sem vínculo | 0 clientes; **42501** nas duas gravações |

### 7.4 O mapa usuário do Flask → `auth.users`

**Feito em 2026-12-12.** Cada usuário do Classificador carrega um
`supabase_user_id` (uuid de `auth.users`), em `app/auth.py`:

- nos usuários criados no painel, o uuid fica no próprio cadastro, com campo na
  tela de criação e na de edição; a lista marca quem tem identidade;
- nos usuários de fábrica, vem de `RTC_SUPABASE_UID_ADMIN`, `_CLIENTE` e
  `_TESTE`, para que o uuid não entre no repositório;
- `auth.identidade(login)` devolve o uuid resolvido — é o que a camada do
  catálogo passa no claim. Vazio significa "não grava no catálogo";
- a validação é só de formato. Conferir a existência da conta e do vínculo
  exigiria conexão a cada cadastro e daria falsa garantia: o vínculo pode ser
  desfeito depois. Quem decide é o RLS, na hora de gravar.

Hoje a plataforma tem 1 escritório, 4 clientes, **1 membro** e 4 vínculos
usuário↔cliente, para 32 contas em `auth.users` — então, na prática, há uma
única identidade com acesso aos 4 clientes para apontar.

## 8. Conexão

- **Não** usar a URL direta (`db.<ref>.supabase.co:5432`): é IPv6, e Vercel e
  Render são redes IPv4. Usar o pooler:
  - Vercel (sem servidor) → *transaction mode*, porta **6543**;
  - Render / Docker (processo fixo) → *session mode*, porta **5432**.
- *Transaction mode* não aceita *prepared statements*, que o psycopg 3 passa a
  usar sozinho depois de algumas execuções. Sem `prepare_threshold=None` em
  `ArmazemPostgres._abrir()`, o erro aparece de forma intermitente, só sob uso.
- Projeto free pausa por inatividade.

## 9. O que muda no Classificador

| Arquivo | Mudança | Situação |
|---|---|---|
| `app/auth.py` | `supabase_user_id` por usuário; `identidade(login)` | **feito** (2026-12-12) |
| `app/catalogo.py` (novo) | conexão impersonada, gravação, ajuste, validação, leitura | **feito** (2026-12-12) |
| `app/main.py` | campo do uuid nas rotas de usuário | **feito**; faltam as rotas do catálogo |
| `app/templates/` | campo do uuid nas telas de usuário | **feito**; faltam as telas do catálogo |
| `app/lote.py` | coluna do código do produto; `produtos` e `itens_para_catalogo` | **feito** (2026-12-12) |
| `app/main.py` | rotas: salvar, listar, ajustar, validar, exportar | **feito** (2026-12-12) |
| `app/templates/` | `catalogo.html`, `catalogo_ajustar.html`, botão na tela do lote | **feito** (2026-12-12) |
| `app/auth.py` + `base.html` | rotina `catalogo` e aba no menu | **feito** (2026-12-12) |
| `app/relatorio.py` | exportação XLSX/CSV/JSON do catálogo | **feito** (2026-12-12) |

Duas decisões tomadas na implementação, diferentes do que estava escrito aqui:

1. **`ajustado` também é protegido no reprocessamento**, não só `validado`. A
   seção 5 falava apenas de `validado`, mas `ajustado` é, por definição, uma
   alteração feita à mão — derrubá-la no próximo upload tem exatamente o mesmo
   defeito.
2. **O catálogo usa `RTC_CATALOGO_URL`, não a `DATABASE_URL`.** Reaproveitar a
   mesma variável misturaria os dois. Desde 2026-12-13 os dois moram no mesmo
   projeto Supabase (DataLakeNFSe), mas continuam separados onde importa: o
   estado fica no schema `rtc`, pelo papel `classificador_estado`, e o catálogo
   no `public`, pelo `classificador`.

A gravação de um lote é **uma transação só**: ou o lote inteiro entra, ou nada
entra. Meio catálogo gravado é pior que nenhum, porque ninguém sabe o que falta.

Mais duas decisões, da leitura da planilha:

3. **Consulta é por NCM, catálogo é por produto.** `processar` continua
   consultando cada NCM uma vez (a cota não muda), mas o resultado passa a
   carregar `produtos` — a lista de (código, NCM) da planilha. Dois produtos
   diferentes com o mesmo NCM viram duas linhas no catálogo, com um resultado
   só. `itens_para_catalogo(lote)` faz esse casamento.
4. **Texto digitado nunca produz código.** O que vem depois do NCM na linha é
   descrição, não chave; inventar um código a partir dela falsificaria o
   de‑para. Lote digitado serve como consulta e não pode virar catálogo — a
   tela diz isso.

## 10. Fora de escopo

Serviço (CNAE × LC 116 × NBS) não entra neste desenho — é outra chave e outra
tabela. Se o catálogo tiver de cobrir serviço também, o modelo muda.

## 11. Alerta registrado

No mesmo projeto, `nfse_PF`, `nfse_PJ` e `nfse_PJ_Retencao` estão com **RLS
desligado** e expostas às chaves `anon`/`authenticated`. Hoje estão vazias.
Ligar RLS sem política bloqueia todo acesso, então precisa de decisão, não de
comando automático.
