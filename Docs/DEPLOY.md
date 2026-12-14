# Publicação da ferramenta (Render e Vercel)

> Para publicar em máquina própria (VPS, servidor do escritório) em vez de um host
> gerenciado, veja [`DOCKER.md`](DOCKER.md) — site e PostgreSQL em `docker compose`.

O GitHub Pages não serve esta aplicação: ele publica só arquivos estáticos e aqui há
Python no servidor (leitura do PDF do cartão CNPJ, geração das planilhas, montagem da
cesta). A publicação é feita em um host que executa Python — abaixo, o Render e a Vercel,
os dois com deploy automático a cada `git push`.

## O que já está no repositório

| Arquivo | Papel |
|---|---|
| [`wsgi.py`](../wsgi.py) | ponto de entrada WSGI; carrega os datasets no start |
| [`render.yaml`](../render.yaml) | descreve o serviço e o banco (plano, build, start, versão do Python) |
| [`Procfile`](../Procfile) | mesmo comando de start, para hosts que leem Procfile (Railway, Heroku) |
| [`requirements.txt`](../requirements.txt) | Flask, openpyxl, pdfplumber, gunicorn e psycopg |

Os datasets (`data/*.json`) estão versionados, então o build **não** precisa reprocessar
a pasta `KB` — sobe direto.

## Passo a passo (uma vez)

1. Crie a conta em <https://render.com> e escolha **Get started with GitHub**.
2. No painel: **New → Blueprint**.
3. Autorize o Render a ver o repositório `diekson-bernardes/NCM-CCLASSTRIB-NBS`
   (é privado — na tela de permissões do GitHub marque **Only select repositories** e
   selecione esse).
4. O Render lê o `render.yaml` e propõe o serviço web `correlacao-rtc`. Confirme com
   **Apply**.
5. O primeiro build leva alguns minutos. Ao final, a URL aparece no topo do serviço, no
   formato `https://correlacao-rtc.onrender.com`.

O banco **não** vem no blueprint. Cole a URI do Supabase em **Environment →
`DATABASE_URL`**, no serviço web — veja [Banco no Supabase](#banco-no-supabase), adiante. As
tabelas usadas (`rtc_estado`, para o cadastro, e `rtc_trabalho`, para o trabalho em
andamento) são criadas sozinhas na primeira subida.

A partir daí, todo `git push` no branch `master` dispara um novo deploy.

## O que esperar do plano gratuito

- **Hibernação:** sem acesso por ~15 minutos o serviço dorme; a visita seguinte demora
  cerca de 1 minuto para responder. Depois disso fica normal.
- **Memória:** 512 MB. Os datasets carregados ocupam algo em torno de 150 MB — cabe, mas
  é o principal limite a observar.
- **Trabalho em andamento:** análises, consultas de NCM, lotes e a **cesta** vão para a
  tabela `rtc_trabalho`, com prazo de validade — sobrevivem a deploy e hibernação (veja a
  seção abaixo).
- **Um worker só:** o `startCommand` usa `--workers 1 --threads 4` por causa da memória
  (cada worker carrega os datasets outra vez). Para mais acessos simultâneos, aumente as
  threads, não os workers.

## Acesso

O site exige login em todas as telas. Os usuários são `admin` (administrador),
`Cliente` (uso normal) e `Teste` (demonstração, 10 consultas) — detalhes no README.

No painel do Render → **Environment**, defina:

```
RTC_SECRET_KEY   = <string aleatória longa>
RTC_SENHA_ADMIN  = <senha forte>
RTC_SENHA_CLIENTE = <senha forte>
RTC_SENHA_TESTE  = <senha da demonstração>
```

`RTC_SECRET_KEY` faz as sessões sobreviverem a um reinício — sem ela, cada deploy
desconecta quem estava logado. As três senhas substituem as de desenvolvimento sem
alterar o repositório; as senhas nunca ficam no código em texto puro, só como hash.

## Onde ficam os usuários criados no painel

O disco do Render é efêmero: a cada deploy, reinício ou saída da hibernação a máquina volta
ao conteúdo do repositório e tudo que a aplicação gravou em `var/` some. Por isso o cadastro
de usuários e a contagem de consultas **não** ficam em arquivo quando há banco:

| Ambiente | Destino | Sobrevive a deploy? |
|---|---|---|
| Local (sem `DATABASE_URL`) | `var/usuarios.json` e `var/uso.json` | — |
| Render (com `DATABASE_URL`) | tabela `rtc_estado` no PostgreSQL | sim |

A escolha é automática: existindo `DATABASE_URL`, a aplicação usa o banco; senão, os
arquivos. O conteúdo gravado é o mesmo JSON nos dois casos, e **na primeira subida com banco
o que estiver nos arquivos é copiado para lá** — nada se perde na migração. Se a
`DATABASE_URL` estiver definida mas o banco não responder, o site continua no ar usando
arquivo e o aviso aparece em vermelho no painel do administrador.

O painel **Usuários e uso** mostra o destino em vigor: a etiqueta *permanente* (banco) ou
*temporário* (arquivo). É a forma rápida de confirmar, depois de publicar, que o cadastro
está protegido.

As senhas dos três usuários de fábrica não dependem disso — eles vivem no código e mudam
por variável de ambiente.

> **Por que o banco não é do Render:** o plano free do PostgreSQL de lá expira depois de 30
> dias e o banco é removido, levando o cadastro junto. Por isso a `DATABASE_URL` aponta para
> o Supabase, que não tem esse prazo — veja [Banco no Supabase](#banco-no-supabase).

## Trabalho em andamento (análise, NCM, lote e cesta)

O resultado de cada consulta precisa continuar disponível na requisição seguinte, que é a do
download. Esse material tem destino próprio:

| Ambiente | Destino | Outra instância enxerga? |
|---|---|---|
| Sem `DATABASE_URL`, ou com `RTC_ESTADO_EM_MEMORIA=1` | memória do processo | não |
| Com `DATABASE_URL` | tabela `rtc_trabalho` | sim |

Num processo só, a memória basta e é mais rápida. Em hospedagem sem servidor (Vercel) a
requisição do download pode cair em outra instância, que nunca viu a consulta — o botão
devolveria 404 de vez em quando. Por isso, havendo banco, o trabalho vai para lá.

Nada fica guardado indefinidamente: cada coleção tem teto de itens e prazo em dias
(`app/armazenamento.py`, `TRABALHO`) — **dois dias** para análise, consulta de NCM e lote,
**trinta** para a cesta, o mesmo prazo do cookie que a identifica. A limpeza acontece na
própria gravação, sem rotina agendada.

Isso custa uma ida ao banco por requisição. Quem roda num processo só (Docker Compose, VPS,
Render com um worker) pode dispensá-la com `RTC_ESTADO_EM_MEMORIA=1` — aceitando que a cesta
se perca no deploy ou na hibernação. O painel **Usuários e uso** mostra o destino em vigor,
com a etiqueta *compartilhado* ou *só nesta instância*.

## Banco no Supabase

Render e Vercel apontam para o **mesmo** Postgres no Supabase. É ele que faz o cadastro de
usuários e o trabalho em andamento sobreviverem a deploy, hibernação e troca de instância.

Não confundir com o catálogo de produtos: aquele é outro banco, outra variável
(`RTC_CATALOGO_URL`) e outro papel — veja
[`analise/CATALOGO_PRODUTOS_SUPABASE.md`](analise/CATALOGO_PRODUTOS_SUPABASE.md). Misturar
os dois numa variável só apagaria essa separação.

O projeto é o **DataLakeNFSe** — o mesmo do catálogo, mas em schema e papel próprios:

|  | Estado da ferramenta | Catálogo de produtos |
| --- | --- | --- |
| Variável | `DATABASE_URL` | `RTC_CATALOGO_URL` |
| Schema | `rtc` | `public` |
| Papel | `classificador_estado` | `classificador` |
| Tabelas | `rtc_estado`, `rtc_trabalho` | `produtos`, `produtos_revisoes` |

### As duas URLs têm de passar pelo pooler

**O host direto do Supabase (`db.<ref>.supabase.co:5432`) não funciona na Vercel.** Ele só
tem registro IPv6, e a Vercel é IPv4 — a própria documentação do Supabase lista a Vercel
entre as plataformas que só aceitam IPv4. A conexão não é recusada: ela estoura o tempo de
espera, e a aplicação cai para o modo de reserva sem que nada pareça errado à primeira
vista.

Confirmar é rápido:

```
nslookup -type=A db.<ref>.supabase.co     # sem resposta = só IPv6
nslookup -type=AAAA db.<ref>.supabase.co  # o endereço aparece aqui
```

Use o **Shared Pooler (Supavisor)**, que é IPv4 em qualquer plano, em **session mode
(porta 5432)** — a URI completa está em [Trazer o cadastro que já
existe](#trazer-o-cadastro-que-ja-existe), adiante, e ela **precisa** do
`options=-csearch_path%3Drtc`.

Não troque essa porta por 6543 sem ler o parágrafo seguinte.

> **Senha com caractere especial tem de ser codificada.** `@`, `#`, `/`, `:` e `?` têm
> significado dentro da URL. Uma senha terminada em `@` quebra a URL inteira: o que vem
> depois vira host. Codifique (`@` → `%40`) ou escolha uma senha sem esses caracteres.

**O `options=-csearch_path%3Drtc` continua obrigatório na URI**, mas não mais porque o
servidor precisa dele: é de lá que `app/armazenamento.py` lê o nome do schema. As tabelas
entram no SQL já qualificadas (`rtc.rtc_estado`), então um pooler que engula o parâmetro de
início de sessão não consegue mais mandar as tabelas para o schema errado. `RTC_SCHEMA`
tem a última palavra, se você preferir dizer explicitamente.

Essa era a armadilha antiga, e vale reconhecê-la para o caso de ela voltar por outro
caminho: sem o `search_path`, as tabelas iam para o `public` — onde o papel do estado não
tem CREATE — e o erro saía assim:

```
permission denied for schema public
LINE 1: CREATE TABLE IF NOT EXISTS rtc_estado (...
```

**Sobre a porta.** Session mode (5432) é o que está documentado abaixo e funciona. Com o
schema resolvido no código e os prepared statements desligados (`prepare_threshold=None`,
nos dois módulos), o transaction mode (6543) também passou a servir — e é o recomendado
para hospedagem sem servidor, por aguentar muito mais conexões curtas. Nada no estado da
ferramenta depende de sessão: sem `LISTEN`, sem advisory lock, sem tabela temporária.

Para conferir se ficou de pé, a tela de **Usuários** mostra onde o estado está sendo
guardado. Tem de dizer que é compartilhado — "memória do processo" significa que o banco
não respondeu.

Os papéis são separados de propósito: o do catálogo impersona `authenticated` para respeitar
a RLS da plataforma, enquanto o estado da ferramenta é interno e não encosta nas contas de
lá. Vazar um não vaza o outro.

O schema `rtc` e o papel `classificador_estado` **já existem**, com o papel como dono do
schema — por isso as duas tabelas nascem sozinhas na primeira subida. `anon`,
`authenticated`, `service_role` e o papel do catálogo não têm acesso nenhum a esse schema, e
ele não é exposto na API do Supabase.

**Falta a senha.** O papel nasceu sem senha e por isso ainda não conecta. No SQL Editor:

```sql
alter role classificador_estado with password 'ESCOLHA_UMA_SENHA_FORTE';
```

Depois monte a URI. Em **Connect → Session pooler** (porta 5432), copie o host e troque o
usuário pelo do estado:

```
postgresql://classificador_estado.avwgkfwahlzvepeazpxc:SENHA@HOST_DO_POOLER:5432/postgres?options=-csearch_path%3Drtc
```

Quatro detalhes fazem essa URI funcionar:

- O **usuário no pooler leva o ref do projeto depois de um ponto**
  (`classificador_estado.avwgkfwahlzvepeazpxc`); sem isso o pooler não sabe para qual
  projeto encaminhar.
- A porta **5432** (*Session pooler*) é a desta linha e funciona. O *Transaction pooler*
  (6543) também serve hoje — veja [As duas URLs têm de passar pelo
  pooler](#as-duas-urls-tem-de-passar-pelo-pooler). Os dois motivos que antes prendiam em
  5432 (prepared statements e schema) estão resolvidos no código.
- **Não** use a conexão direta (`db.<ref>.supabase.co`): no plano free ela atende só por
  IPv6, e nem Render nem Vercel garantem saída IPv6.
- O `options=-csearch_path%3Drtc` é de onde a aplicação lê o schema `rtc` — ela qualifica as
  tabelas sozinha a partir dele. Sem o parâmetro elas vão para o `public`, se misturam com as
  da plataforma e, como o papel não tem CREATE lá, nem chegam a ser criadas.

URLs externas exigem TLS. A aplicação acrescenta `sslmode=require` sozinha se a URL não
trouxer, respeitando os parâmetros que já estiverem lá.

### Trazer o cadastro que já existe

> **Antes de trocar a URL.** Se já houver usuários criados no painel, **eles não vão
> sozinhos.** Trocar a `DATABASE_URL` e dar Redeploy, sem mais nada, deixa o cadastro vazio:
> ninguém entra com a senha que tinha e a contagem de consultas volta a zero.

Por que não vai sozinho: o `_migrar` leva arquivo → banco e nunca banco → banco
(`app/armazenamento.py`); e com `DATABASE_URL` definida o `_grava_usuarios` escreve só no
banco, sem deixar cópia em JSON (`app/auth.py`). Não existe, portanto, backup local no host
de onde a migração se faria sozinha.

A cópia é pequena: a `rtc_estado` é uma tabela chave/valor e só duas linhas importam —
`usuarios` (quem foi criado no painel) e `uso` (a contagem de consultas). O trabalho em
andamento (`rtc_trabalho`) **não** precisa vir: tem prazo de validade e se refaz na consulta
seguinte.

**1. No banco antigo**, leia as duas linhas:

```sql
select chave, valor from rtc_estado where chave in ('usuarios', 'uso');
```

**2. No Supabase**, crie a tabela à mão — igual à que a aplicação criaria na primeira subida:

```sql
create table if not exists rtc.rtc_estado (
  chave         text primary key,
  valor         text not null,
  atualizado_em timestamptz not null default now()
);
alter table rtc.rtc_estado owner to classificador_estado;
```

**3. Insira os dois valores.** O `valor` é JSON guardado como texto e vem cheio de aspas;
use *dollar quoting* para não precisar escapar nada:

```sql
insert into rtc.rtc_estado (chave, valor) values
  ('usuarios', $json$COLE_AQUI_O_VALOR$json$),
  ('uso',      $json$COLE_AQUI_O_VALOR$json$)
on conflict (chave) do update
  set valor = excluded.valor, atualizado_em = now();
```

**4. Confira** antes de retirar o banco antigo:

```sql
select chave, length(valor) as bytes, atualizado_em from rtc.rtc_estado order by chave;
```

Só então troque a `DATABASE_URL` nos dois hosts e dê Redeploy. Em `/usuarios`, a lista de
usuários criados no painel tem de ser a mesma de antes — é isso que diz que a cópia pegou.

Fazendo nessa ordem não há janela com o cadastro vazio: a tabela já está preenchida quando a
aplicação sobe apontada para o Supabase, e o `CREATE TABLE IF NOT EXISTS` dela encontra a
tabela pronta.

## Vercel

A Vercel executa a aplicação pelo preset Flask, sem arquivo de configuração no repositório,
e faz deploy a cada push na `master`. O modelo é sem servidor: **nada sobrevive na máquina**
(o disco é somente leitura, fora de `/tmp`) e cada requisição pode cair numa instância nova.
Por isso o banco não é opcional lá.

### Tempo máximo de função

A consulta em lote confere os NCM em partes de 500 (~0,9 s cada), então ela cabe em
qualquer limite. Duas operações, porém, são de um fôlego só e crescem com o tamanho do
lote: **exportar** um lote de 5.000 NCM numa instância fria (~7 s para remontar as
consultas + ~2 s de XLSX) e **salvar 5.000 produtos no catálogo**, que é uma transação
única de propósito.

Desde a aba **“Produtos da planilha”** na exportação do lote, esse fôlego único ficou maior:
uma planilha de 19.474 produtos leva o XLSX de ~0,6 s para ~5,5 s (medido em máquina local;
numa instância fria é mais). Por isso o `vercel.json` **já está no repositório**, com 60 s:

```json
{
  "$schema": "https://openapi.vercel.sh/vercel.json",
  "functions": { "wsgi.py": { "maxDuration": 60 } }
}
```

A chave é o **arquivo de entrada que a Vercel resolveu**, e um padrão que não casa com
nenhuma função **faz o build falhar**. O log de build não diz esse nome, então mudanças
nessa chave vão por branch primeiro: se o padrão estiver errado, quem quebra é o Preview, e
a produção fica de pé. `60` é o teto do plano gratuito; no Pro cabe mais.

No painel do projeto → **Settings → Environment Variables**, defina para *Production*:

```
DATABASE_URL      = <URI do Supabase — Session pooler, porta 5432>
RTC_SECRET_KEY    = <string aleatória longa>
RTC_SENHA_ADMIN   = <senha forte>
RTC_SENHA_CLIENTE = <senha forte>
RTC_SENHA_TESTE   = <senha da demonstração>
```

Para que o login seja por e-mail, conferido no Supabase Auth, acrescente:

```
RTC_SUPABASE_URL      = https://<ref>.supabase.co
RTC_SUPABASE_ANON_KEY = <chave publicável do projeto>
RTC_ADMIN_SUPABASE    = <e-mail de quem administra>
```

> **Cuidado ao ligar isto.** Com as duas primeiras definidas, os usuários de fábrica deixam
> de entrar e só valem as contas do Supabase. Se o `RTC_ADMIN_SUPABASE` estiver errado,
> ninguém administra — quem entra chega sem rotina liberada, e quem **saiu** da lista é
> rebaixado no login seguinte. Confira o e-mail antes do redeploy; para voltar atrás,
> remova `RTC_SUPABASE_URL` e publique de novo.
>
> Trocar o modo **derruba as sessões abertas**: a sessão só vale no modo em que nasceu, de
> propósito, senão um usuário de fábrica já logado continuaria dentro.

### Quebra-vidro, se a plataforma cair

Com o Supabase ligado ele é a única autoridade, e uma queda dele fecha a ferramenta para
todo mundo — inclusive para quem administra. Para ter como entrar nessa hora:

```
RTC_SENHA_EMERGENCIA = <senha forte, só para a emergência>
```

O login `admin` passa a entrar com essa senha **somente quando o Supabase não conseguiu
responder** (rede fora, 5xx, apikey errada). Quando ele responde que a senha não confere, a
resposta é não, e este caminho nem é consultado — senão seria um segundo jeito de entrar,
sempre disponível, e a autoridade única deixaria de existir.

Sem a variável não há caminho nenhum, que é o estado padrão: a porta nasce fechada. A tela
de Usuários mostra se está armado, para não ficar ligado e esquecido. **Retire a variável
quando a emergência passar** — enquanto estiver lá, é uma senha que entra como
administrador.

### Recuperação de senha

Com o Supabase ligado, a tela de entrada ganha "Esqueci minha senha", que pede a ele o
e-mail de recuperação (`/auth/v1/recover`). Nenhuma senha passa pelo Classificador. Duas
coisas precisam estar certas no painel do Supabase, em **Authentication**:

- o endereço de `/senha/nova` da ferramenta na lista de **Redirect URLs**, senão o link do
  e-mail é recusado;
- **SMTP próprio** em Emails. O serviço embutido do Supabase é limitado e não é para
  produção: com dezenas de contas, a recuperação funciona em teste e bate no teto em uso
  real.

A tela que grava a senha nova precisa de JavaScript, e isso é do fluxo, não escolha: o
token vem no fragmento da URL (`#access_token=…`), que o navegador não envia ao servidor.
Sem script a tela diz isso e manda trocar pelo painel da plataforma.

Pontos de atenção:

- A URL do banco tem de ser alcançável de fora. A URL interna de um banco hospedado no
  próprio Render (`@dpg-…-a`, sem domínio) só resolve dentro da rede dele e falha aqui.
- Não defina `RTC_ESTADO_EM_MEMORIA`: na Vercel o trabalho em andamento precisa do banco.
- Sem `RTC_SECRET_KEY` cada instância gera uma chave própria e o login fica instável — a
  sessão aberta numa instância não é reconhecida pela seguinte.
- As variáveis valem a partir do deploy seguinte: depois de salvá-las, use **Redeploy**.
- `RTC_MUNICIPIO` (código IBGE) escolhe a tabela municipal de serviços mostrada na correlação.
  Sem ela vale Santarém/PA (`1506807`), a única carregada hoje. Código de município sem tabela
  no dataset não derruba nada: a classificação nacional continua e a tela diz que não há
  camada municipal.
- Apontar os dois hosts para o mesmo banco é seguro: a migração de arquivo para banco nunca
  sobrescreve chave que já exista lá (`_migrar`), então o cadastro atual permanece.

Depois do redeploy, confirme em `/usuarios` que a etiqueta do cadastro lê *permanente* e a do
trabalho em andamento, *compartilhado*.

## Atualizações

- **Código:** `git push` no `master` → deploy automático.
- **Fontes oficiais:** rode localmente `python scripts/atualizar_kb.py --checar`; se algo
  mudou, baixe (sem `--checar`), rode `python scripts/build_dataset.py`, confira os testes
  e faça commit dos arquivos de `KB/` e `data/` alterados. O deploy leva as tabelas novas.

## Se o plano gratuito não servir

- **Render Starter** (pago, mensal): sem hibernação e com mais memória — mesma configuração,
  basta trocar `plan: free` por `plan: starter` no `render.yaml`.
- **Railway / Fly.io:** usam o `Procfile` como está.
- **VPS próprio:** `pip install -r requirements.txt` e
  `gunicorn wsgi:app --workers 1 --threads 4 --bind 0.0.0.0:8000` atrás de um Nginx.
- **Uso interno apenas:** uma rede privada (Tailscale) entre os dispositivos da equipe
  dispensa hospedagem e mantém a ferramenta fora da internet.
