-- Catalogo de produtos classificados (Classificador da Reforma Tributaria)
-- Projeto: DataLakeNFSe (avwgkfwahlzvepeazpxc)
--
-- Desenho em Docs/analise/CATALOGO_PRODUTOS_SUPABASE.md.
-- Segue o padrao das tabelas vizinhas (itens, lotes): FK em clientes com
-- CASCADE, RLS por pode_acessar_cliente(), bloqueio de conta externa, status
-- com CHECK, campos jsonb para o que varia, versao_tabela como texto solto.
--
-- Duas escolhas deliberadas, para ficarem visiveis na revisao:
--   1. versao_tabela NAO tem FK para versao_tabelas, embora versao seja a PK
--      de la: itens tambem nao tem. Com FK, gravar produto classificado com
--      uma versao ainda nao registrada falharia no meio da importacao.
--   2. updated_at NAO tem trigger: nenhuma tabela deste projeto tem. Quem
--      grava precisa pedir updated_at = now() no UPDATE.
--
-- Reexecutavel: tabelas com IF NOT EXISTS, politicas recriadas.

begin;

-- ---------------------------------------------------------------- produtos

create table if not exists public.produtos (
  id              uuid primary key default gen_random_uuid(),
  cliente_id      uuid not null references public.clientes(id) on delete cascade,

  -- identidade do produto dentro do cliente
  codigo          text not null,
  descricao       text not null default '',
  ncm             text not null,

  -- a classificacao que vale
  cclasstrib      text,
  cst             text,
  p_red_ibs       numeric,
  p_red_cbs       numeric,
  anexo           text,
  item_anexo      text,
  regime          text,

  -- procedencia da decisao
  status          text not null default 'sugerido',
  confianca       text,
  motivo          text not null default '',
  fundamentos     jsonb not null default '[]'::jsonb,
  alertas         jsonb not null default '[]'::jsonb,
  candidatos      jsonb not null default '[]'::jsonb,
  origem          text not null default 'lote',

  -- validade da classificacao
  versao_tabela   text not null,
  classificado_em timestamptz not null default now(),
  validado_por    uuid,
  validado_em     timestamptz,

  created_by      uuid default auth.uid(),
  created_at      timestamptz not null default now(),
  updated_at      timestamptz not null default now(),

  constraint produtos_cliente_codigo_key unique (cliente_id, codigo),
  constraint produtos_ncm_check       check (ncm ~ '^[0-9]{8}$'),
  constraint produtos_status_check    check (status = any (array['sugerido','validado','ajustado'])),
  constraint produtos_confianca_check check (confianca is null
                                        or confianca = any (array['alta','media','baixa'])),
  constraint produtos_origem_check    check (origem = any (array['lote','manual','importacao'])),
  -- ajuste manual sem motivo vira decisao sem justificativa seis meses depois
  constraint produtos_motivo_check    check (status <> 'ajustado' or length(btrim(motivo)) > 0),
  -- validado exige quem e quando
  constraint produtos_validacao_check check (status <> 'validado'
                                        or (validado_por is not null and validado_em is not null))
);

comment on table public.produtos is
  'De-para de produtos do cliente para IBS/CBS: NCM, cClassTrib, CST e reducoes, '
  'com a versao das tabelas usada na classificacao e a procedencia da decisao. '
  'Alimentado pela consulta em lote do Classificador da Reforma Tributaria.';

comment on column public.produtos.codigo is 'Codigo interno do produto no cliente; chave da atualizacao idempotente.';
comment on column public.produtos.status is 'sugerido (ferramenta) | validado (conferido por humano) | ajustado (alterado a mao).';
comment on column public.produtos.candidatos is 'Outros cClassTrib que a ferramenta trouxe para o mesmo NCM.';
comment on column public.produtos.versao_tabela is 'Versao das tabelas da reforma usada; casa com public.versao_tabelas.versao.';

create index if not exists produtos_cliente_ncm    on public.produtos (cliente_id, ncm);
create index if not exists produtos_cliente_versao on public.produtos (cliente_id, versao_tabela);
create index if not exists produtos_cliente_status on public.produtos (cliente_id, status);

-- ------------------------------------------------------- produtos_revisoes

-- Trilha de alteracao: sobrevive a exclusao do produto (produto_id vira nulo,
-- codigo e cliente_id permanecem). Some junto com o cliente, nao com o item.
create table if not exists public.produtos_revisoes (
  id          uuid primary key default gen_random_uuid(),
  produto_id  uuid references public.produtos(id) on delete set null,
  cliente_id  uuid not null references public.clientes(id) on delete cascade,
  codigo      text not null default '',
  de          jsonb not null default '{}'::jsonb,
  para        jsonb not null default '{}'::jsonb,
  motivo      text not null default '',
  autor       uuid default auth.uid(),
  criado_em   timestamptz not null default now()
);

comment on table public.produtos_revisoes is
  'Historico de alteracao da classificacao de um produto: de, para, motivo e autor. '
  'Preservado quando o produto e excluido.';

create index if not exists produtos_revisoes_produto on public.produtos_revisoes (produto_id, criado_em desc);
create index if not exists produtos_revisoes_cliente on public.produtos_revisoes (cliente_id, criado_em desc);

-- ------------------------------------------------------------------- RLS

alter table public.produtos          enable row level security;
alter table public.produtos_revisoes enable row level security;

-- ATENCAO ao "as restrictive" das politicas painel_bloqueio: e assim em todas
-- as tabelas deste projeto. Criada permissiva (o default), ela seria somada com
-- OU as demais e, como painel_conta_externa() e falsa para conta normal,
-- liberaria a linha sozinha - anulando o pode_acessar_cliente(). Corrigido em
-- 2026-12-12 pela migration catalogo_produtos_painel_bloqueio_restritiva.
drop policy if exists produtos_all      on public.produtos;
drop policy if exists painel_bloqueio   on public.produtos;
drop policy if exists produtos_revisoes_all    on public.produtos_revisoes;
drop policy if exists produtos_revisoes_select on public.produtos_revisoes;
drop policy if exists produtos_revisoes_insert on public.produtos_revisoes;
drop policy if exists painel_bloqueio   on public.produtos_revisoes;

create policy produtos_all on public.produtos
  for all to authenticated
  using (pode_acessar_cliente(cliente_id))
  with check (pode_acessar_cliente(cliente_id));

create policy painel_bloqueio on public.produtos
  as restrictive for all to authenticated
  using (not (select painel_conta_externa()))
  with check (not (select painel_conta_externa()));

-- Duas politicas em vez de "for all": a trilha so le e insere, e quem auditar
-- as politicas ve isso sem precisar conferir os privilegios de tabela.
create policy produtos_revisoes_select on public.produtos_revisoes
  for select to authenticated
  using (pode_acessar_cliente(cliente_id));

create policy produtos_revisoes_insert on public.produtos_revisoes
  for insert to authenticated
  with check (pode_acessar_cliente(cliente_id));

create policy painel_bloqueio on public.produtos_revisoes
  as restrictive for all to authenticated
  using (not (select painel_conta_externa()))
  with check (not (select painel_conta_externa()));

grant select, insert, update, delete on public.produtos          to authenticated;
grant select, insert                 on public.produtos_revisoes to authenticated;

-- ATENCAO: estes grants nao excluem o anon. O Supabase tem ALTER DEFAULT
-- PRIVILEGES que concede tudo a anon, authenticated e service_role em toda
-- tabela nova de public - e isso vale para todas as tabelas deste projeto,
-- nao so para estas. Quem barra o anon aqui e o RLS: as politicas acima sao
-- "to authenticated", e tabela com RLS ligado e nenhuma politica aplicavel
-- nao devolve nenhuma linha nem aceita escrita.
--
-- Para nao depender so disso (se um dia alguem criar uma politica "to public",
-- o anon herda), o privilegio e revogado explicitamente. Aplicado em
-- 2026-12-12 como a migration catalogo_produtos_revoga_anon.
revoke all on table public.produtos          from anon;
revoke all on table public.produtos_revisoes from anon;

-- TRUNCATE nao passa por RLS: com o privilegio, um usuario autenticado poderia
-- esvaziar a tabela inteira, de todos os clientes. TRIGGER e REFERENCES nao
-- servem a quem usa a API. Aplicado em 2026-12-12 como a migration
-- catalogo_produtos_privilegios_minimos.
revoke truncate, trigger, references on table public.produtos          from authenticated;
revoke truncate, trigger, references on table public.produtos_revisoes from authenticated;

-- Trilha de auditoria so cresce: quem mexe na classificacao nao pode reescrever
-- nem apagar o registro de que mexeu. Correcao se faz com uma revisao nova.
-- Aplicado em 2026-12-12 como a migration produtos_revisoes_trilha_imutavel.
revoke update, delete on table public.produtos_revisoes from authenticated;

commit;
