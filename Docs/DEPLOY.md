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
4. O Render lê o `render.yaml` e propõe **dois** recursos: o serviço web `correlacao-rtc` e
   o banco `correlacao-rtc-db`. Confirme com **Apply**.
5. O primeiro build leva alguns minutos. Ao final, a URL aparece no topo do serviço, no
   formato `https://correlacao-rtc.onrender.com`.

O banco é criado junto e a variável `DATABASE_URL` já entra no serviço apontando para ele —
não há nada a digitar. As tabelas usadas (`rtc_estado`, para o cadastro, e `rtc_trabalho`,
para o trabalho em andamento) são criadas sozinhas na primeira subida.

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

> **Banco gratuito do Render:** o plano free do PostgreSQL expira depois de 30 dias, e o
> banco é removido. Para uso contínuo, ou passe o banco para o plano pago no painel do
> Render, ou aponte `DATABASE_URL` para um Postgres gratuito sem prazo (Neon, Supabase) —
> nesse caso basta colar a URL em **Environment**, no serviço web, e remover o bloco
> `databases:` do `render.yaml`. URLs externas exigem TLS; a aplicação acrescenta
> `sslmode=require` sozinha se a URL não trouxer.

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

## Vercel

A Vercel executa a aplicação pelo preset Flask, sem arquivo de configuração no repositório,
e faz deploy a cada push na `master`. O modelo é sem servidor: **nada sobrevive na máquina**
(o disco é somente leitura, fora de `/tmp`) e cada requisição pode cair numa instância nova.
Por isso o banco não é opcional lá.

No painel do projeto → **Settings → Environment Variables**, defina para *Production*:

```
DATABASE_URL      = <External Database URL do Postgres>
RTC_SECRET_KEY    = <string aleatória longa>
RTC_SENHA_ADMIN   = <senha forte>
RTC_SENHA_CLIENTE = <senha forte>
RTC_SENHA_TESTE   = <senha da demonstração>
```

Pontos de atenção:

- A URL do banco tem de ser a **externa**. A que o `render.yaml` injeta no serviço do Render
  é interna e só resolve dentro da rede do Render.
- Não defina `RTC_ESTADO_EM_MEMORIA`: na Vercel o trabalho em andamento precisa do banco.
- Sem `RTC_SECRET_KEY` cada instância gera uma chave própria e o login fica instável — a
  sessão aberta numa instância não é reconhecida pela seguinte.
- As variáveis valem a partir do deploy seguinte: depois de salvá-las, use **Redeploy**.
- Apontar a Vercel para o mesmo banco do Render é seguro: a migração de arquivo para banco
  nunca sobrescreve chave que já exista lá (`_migrar`), então o cadastro atual permanece.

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
