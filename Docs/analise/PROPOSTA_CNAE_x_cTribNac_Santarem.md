# Proposta CNAE × código de tributação nacional (cTribNac): Santarém/PA, para revisão

> **Status: proposta para análise humana.** Nada desta pasta é lido pelo app. Só
> depois da revisão as correlações aprovadas viram fonte própria do de-para.

## Escopo

A análise usa **exclusivamente** a Relação CNAE × Subitem da Prefeitura de
Santarém/PA (emitida em 10/09/2026), lida da base de conhecimento em Markdown.
Nenhuma tabela de outro município ou estado entra no cálculo. O de-para do app
(`data/cnae_lc116.json`) também é gerado só a partir de Santarém.

O Anexo B da NFS-e **não traz CNAE**, e não existe tabela oficial CNAE ×
cTribNac (pesquisa no Portal Nacional da NFS-e em 03/10/2026). A correlação
abaixo é derivada.

```
CNAE ──(Santarém: subitem municipal NN.NN.xx)──> item LC 116 NN.NN ──(Anexo B)──> cTribNac NNNNDD
```

**Regra dos 4 dígitos:** o cTribNac sempre começa pelo item.subitem da LC 116
indicado por Santarém. Os 2 últimos dígitos são o desdobro nacional. Ex.:
subitem municipal `04.01.00` → cTribNac `040101` (Medicina) e `040102`
(Biomedicina). Nenhuma correlação sai do item indicado pela prefeitura.

| Arquivo | Papel |
|---|---|
| [`KB/cnae-lc116/Santarem_Relacao_CNAE_x_Subitem.md`](../../KB/cnae-lc116/Santarem_Relacao_CNAE_x_Subitem.md) | CNAE, descrição do CNAE e subitem municipal, como Santarém publica |
| [`KB/nfse-rtc/AnexoB_Lista_Servico_Nacional_NBS2.md`](../../KB/nfse-rtc/AnexoB_Lista_Servico_Nacional_NBS2.md) | Desdobros nacionais (cTribNac) de cada item da LC 116, Anexo B v1.01 |
| [`PROPOSTA_CNAE_x_cTribNac_Santarem.xlsx`](PROPOSTA_CNAE_x_cTribNac_Santarem.xlsx) | Planilha de trabalho: aba **CNAE x cTribNac** (uma linha por CNAE × cTribNac) e aba **Resumo** |
| [`proposta_cnae_ctribnac_santarem_resumo.json`](proposta_cnae_ctribnac_santarem_resumo.json) | Os números do resumo, para comparar entre rodadas |
| [`../../scripts/propor_cnae_ctribnac.py`](../../scripts/propor_cnae_ctribnac.py) | Script que gera a planilha |

## Como a correlação foi feita

1. **Item com um único desdobro nacional** (papel `unico`): o CNAE recebe esse
   cTribNac. O que se revisa é o enquadramento de Santarém (CNAE → subitem).
2. **Item com vários desdobros:** o mesmo CNAE é correlacionado a **todos** os
   desdobros do item, uma linha para cada, ranqueados por similaridade de texto:
   - **`principal`** (ranking 1) é o desdobro mais semelhante ao subitem
     municipal. Se Santarém indica dois subitens municipais no mesmo item
     (ex.: 07.02.02 e 07.02.03), pode haver um principal para cada um (18
     casos);
   - **`complementar`** são os demais desdobros do mesmo item, em ordem de
     pontuação.
3. **Similaridade:** TF-IDF sobre os radicais das palavras (as 5 primeiras
   letras, para que "médica" case com "Medicina"):
   - quando o subitem municipal tem desdobramento próprio (`NN.NN.01` em
     diante), o texto municipal pesa 60% e o do CNAE, 40%. Ex.: "07.01.06
     AGRONOMIA" → `070102 Agronomia e congêneres`;
   - quando o subitem municipal é o genérico (`NN.NN.00`), o texto dele só
     repete o subitem inteiro da LC 116 e não distingue os desdobros. Nesse caso
     quem decide é a descrição do CNAE, com 70% do peso. Ex.: "Gestão de espaços
     para artes cênicas, espetáculos" → `030304 auditórios, casas de
     espetáculos`;
   - há um bônus de 0,15 quando o código municipal `NN.NN.DD` é igual ao
     cTribNac e os textos se parecem. Santarém segue a numeração nacional em
     parte da tabela (07.10.02 = `071002`), mas não em toda. O bônus influiu
     em 187 principais;
   - não restou nenhum empate. Se ocorrer, desempata pela similaridade com o
     CNAE e depois pela ordem do Anexo B.
4. **`sem_desdobro`:** o subitem municipal não corresponde a nenhum item da LC
   116 nem do Anexo B (ver abaixo).

A antiga categoria "incerta" deixou de existir: todo item com vários desdobros
tem um principal escolhido pela similaridade, e as outras opções aparecem como
linhas complementares do mesmo CNAE.

## Números

| Indicador | Valor |
|---|---|
| Vínculos CNAE × subitem de Santarém lidos | 857 |
| CNAEs | 579 |
| Pares CNAE × item LC 116 | 770 |
| **Linhas CNAE × cTribNac** | **1.470** |
| `unico` | 404 |
| `principal` | 348 |
| `complementar` | 664 |
| `sem_desdobro` | 54 |
| CNAEs com algum item de vários desdobros | 261 |
| cTribNac correlacionados / existentes no Anexo B | 336 / 338 |

## Subitens de Santarém sem correspondente nacional (54 vínculos)

Esses subitens existem só na lista municipal. Ficam sem cTribNac e precisam de
decisão do revisor:

| Subitem municipal | Descrição | Vínculos | Observação |
|---|---|---|---|
| 00.00.00 | Serviços não tributáveis | 20 | Santarém indica que o CNAE não é serviço tributável pelo ISS; não há cTribNac |
| 03.01.01 a 03.01.04 | Locação de guindastes, roçadeiras, máquinas agrícolas e outros equipamentos, com operador | 12 | O item 3.01 da LC 116 foi vetado; com operador, avaliar o enquadramento na atividade executada |
| 08.03.00 / 08.04.01 a 08.04.06 | Instrução e treinamento; ensino profissionalizante; cursos preparatórios | 17 | A LC 116 só tem 8.01 e 8.02; o candidato natural é `080201` |
| 01.10.00 / 01.11.00 / 01.12.00 | Provedor de internet; hospedagem de site; editoração eletrônica | 4 | Não existem na LC 116; candidatos: `010302` (hospedagem) e o item 13 ou 17 (editoração) |
| 09.04.00 | Motel | 1 | Não existe na LC 116; candidato: `090103` (hospedagem em motéis) |

Os candidatos da coluna *Observação* são sugestões de análise e não estão
preenchidos na planilha.

## Como revisar

A planilha fica agrupada por CNAE e item. Em cada grupo, o principal (ou o
único) vem primeiro, seguido dos complementares em ordem de pontuação. As
colunas amarelas são do revisor:

| Coluna | Preenchimento |
|---|---|
| **DECISÃO** | `Aprovar` (a correlação CNAE × cTribNac vale) ou `Rejeitar` (não vale para esse CNAE). Pode haver mais de uma linha aprovada por CNAE |
| **Revisor / observação** | Nome, data e fundamento (LC 116, NBS/NEBS, manual da NFS-e). Nas linhas `sem_desdobro`, o cTribNac escolhido, se houver |

Pontos de atenção:

- **Principais discutíveis que já identifiquei:** "Casas de festas e eventos"
  ficou com `030304` (casas de espetáculos), mas `030301` (salões de festas)
  parece melhor. "Descontaminação e outros serviços de gestão de resíduos"
  ficou com `070901` (varrição e coleta), mas `070902` (tratamento e
  destinação) parece melhor. As duas alternativas estão na planilha como
  complementares.
- **Desdobros que dependem do contrato, e não da atividade:** "por administração"
  × "por empreitada" (`070201`/`070202`) e "vias e logradouros públicos" ×
  "imóveis" (`071001`/`071002`). Nesses casos o natural é aprovar os dois
  desdobros e deixar a escolha para o usuário no app.
- **Itens amplos, como o 15 (bancos):** um mesmo CNAE bancário pode
  legitimamente aprovar vários desdobros.

## Depois da revisão (não implementado)

Proposta de implementação, a confirmar depois que a planilha for revisada:

1. Gravar as linhas aprovadas como fonte própria
   `KB/cnae-ctribnac/CNAE_x_cTribNac_Santarem_revisado.md`, com revisor e data.
2. Fazer `build_dataset.py` gerar `data/cnae_ctribnac.json` só a partir dessa fonte.
3. Mostrar no resultado do CNAE o cTribNac principal, com os complementares
   aprovados como opções, ao lado do item LC 116 e com a origem "Santarém/PA,
   revisão interna".
