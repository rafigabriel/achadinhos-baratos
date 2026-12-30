# Achadinhos Hub · checkpoint de 29/12/2026

**Paramos após a conclusão da etapa 3.6 e do Piloto 3 aprovado no celular.** O novo cartão clicável foi validado ao vivo em cinco ofertas reais da Shopee com links de afiliado, e a etapa 3.6 entregou telemetria de modo de entrega (mantendo fallback para foto + legenda), encurtamento seguro de títulos, filtros de público/tipo na busca e conciliação idempotente de conversões Shopee (`conversionReport`) por `Sub_id` em **Resultados**.

O objetivo é que o afiliado configure categorias, filtros, grupos e horários, e o Hub selecione produtos, gere o link correto, prepare a mensagem e acompanhe a entrega. A Shopee é a integração mais testada. Mercado Livre e Amazon têm coberturas diferentes. O plano de hospedagem é uma instalação isolada por cliente.

## Estado da instalação local

Conferência em 29/12/2026, após aplicar a migração `0029` com motor e canais pausados.

- A pausa global está ligada. Os canais WhatsApp e Telegram estão pausados. O grupo **teste achadinhos** usa **Oferta com destaque** e tem a foto habilitada.
- Há uma busca Shopee não excluída. A coleta automática está configurada, com abastecimento da fila e aprovação automática desligados. Conferir essas opções antes de retomar o motor.
- A fila tem 19 publicações registradas como publicadas, 35 descartadas e uma expirada. Nenhuma em revisão, aprovada para envio ou com entrega incerta. A tabela `ConversaoShopee` já recebeu 12 conversões reais dos últimos 7 dias via `sincronizar_conversoes_shopee --dias 7` (idempotência validada em duas execuções consecutivas).
- A última migração aplicada é `0029_etapa36_entrega_e_conversoes_shopee`. Mensagens salvas anteriormente não foram reescritas (o campo `modo_entrega` fica em branco para o histórico legado e é preenchido a partir desta revisão). Para atualizar uma pendência, usar **Editar publicação → Sugerir outro texto** e revisar antes de salvar.
- A pasta de trabalho está na branch `main` com o conjunto completo das etapas 2.1 a 3.6 versionado em commits limpos (sem `.env`, `.whatsapp_session/`, `achadinhos.sqlite3` ou `.vscode/`). Este checkpoint é documental.

## O que foi implementado

| Etapa | Resultado e referência |
| --- | --- |
| 1 | Correções da fila, das validações e do tratamento de falhas. [Testes de regressão R01 a R10](../catalogo/tests/test_regressoes_operacao.py). |
| 2.1 a 2.3 | [Motor independente e provedores de WhatsApp](MOTOR_E_WHATSAPP.md) com ponte local ou Evolution API. [Perfil de produção](PRODUCAO.md) com PostgreSQL, Docker e isolamento por cliente. |
| 3.1 a 3.2.3 | [Garimpo Shopee](GARIMPO_SHOPEE.md) por categoria, termo ou ambos, filtros opcionais, pontuação, preferências e diversidade por grupo. O motor calcula vagas em 15 minutos e gera links e textos para as ofertas selecionadas. |
| 3.3 | [Estúdio e Gemini opcional](TEXTO_E_IA.md) com tom, emojis, limites por grupo, validação das frases e alternativas locais. Preço, cupom e link são controlados pelo servidor. |
| 3.4 | [Histórico e operação contínua](MOTOR_E_WHATSAPP.md#acompanhar-a-operação-contínua), retomada após falhas, fila paginada e confirmação de envio assistido. O ensaio de 48 horas usou relógio e transporte simulados. |
| 3.5 | Aberturas por produto, alternância de emojis, duas sugestões possíveis por consulta ao Gemini e filtro para reduzir confusão entre plástico PET e produtos para animais. |
| Ajuste após o piloto 2 + Piloto 3 | [Formato de referência do WhatsApp](TEXTO_E_IA.md#vitrine-do-whatsapp), [prévia clicável na ponte local](../whatsapp_bridge/vitrine.js) e [Piloto 3 validado no celular](MOTOR_E_WHATSAPP.md#terceiro-piloto-privado--cartão-clicável-do-whatsapp). |
| 3.6 | Telemetria de modo de entrega (`delivery_mode` → `Publicacao.modo_entrega`, mantendo fallback para foto + legenda), encurtamento seguro de títulos longos/truncados ([apresentacao.py](../catalogo/apresentacao.py)), filtros de público/tipo na busca ([relevancia.py](../catalogo/relevancia.py)) e conciliação idempotente de conversões Shopee por `Sub_id` ([conciliacao.py](../catalogo/conciliacao.py), migração `0029`, aba **Resultados**). |

## O que os pilotos comprovaram

Os três [pilotos privados](MOTOR_E_WHATSAPP.md#piloto-privado-de-entrega) ocorreram em **teste achadinhos**, com um participante e o motor geral pausado. O operador confirmou **onze mensagens recebidas uma vez cada** (seis no formato anterior de foto com legenda usando links diretos e cinco no novo cartão clicável usando links curtos de afiliado `s.shopee.com.br`).

| Piloto | Resultado | Limite da validação |
| --- | --- | --- |
| 1 | Brinquedo para gatos a partir de R$ 11,60. Foto, legenda e link conferidos. | A abertura precisou de revisão. A busca também encontrou embalagem de plástico PET. |
| 2 | Colcha, organizadores, toalhas, tigelas e brinquedos para cachorro. Cinco entregas com foto e legenda, com 64 a 65 segundos entre confirmações. | Seleção assistida, títulos revisados e cinco sugestões válidas do Gemini. Três começaram com “Quem”. Um brinquedo infantil em formato de cachorro precisou ser excluído. |
| 3 | Boné, fone bluetooth, garrafa térmica 1L, kit 4 potes herméticos e kit colcha casal. Cinco cartões clicáveis (`linkPreview`) com links de afiliado `s.shopee.com.br`, 5/5 aberturas distintas do Gemini e intervalos de 62,5s a 63,4s, aprovados no celular pelo operador. | Todas as cinco ofertas usaram preço mínimo da Shopee (`A partir de`); preço riscado (`De: ~...~`) e linha de cupom não foram conferidos ao vivo no aparelho. O título do fone veio truncado pela Shopee. Não mediu cliques/comissões nem incluiu identificação comercial. |

O padrão atual usa gancho em maiúsculas e negrito com emojis do produto, título com 🛍️, preço anterior riscado apenas se superior ao atual, 💥 no valor final, 🛒 **Compre aqui** na linha do link e aviso final de preço e estoque. Preserva “A partir de” para mínimos da Shopee e as condições de cupom.

Na ponte local, o cartão reutiliza a foto e o título da oferta sem acessar o link para obter a imagem, evitando enviar arquivos de imagem soltos para o armazenamento do celular dos participantes. Se a preparação falhar, a ponte usa foto com legenda antes de enviar. A Evolution API continua usando foto com legenda. A apresentação no aparelho pode variar.

## De onde retomar

1. **Definir a próxima frente do roadmap com o usuário** (ex.: homologação de operação autônoma controlada em grupo piloto, Mercado Livre C1, Amazon C2 ou homologação de deploy Docker/PostgreSQL em produção).
2. **Validações pontuais opcionais no celular e em Resultados.** Se desejado, conferir ao vivo no aparelho 1 cartão com preço riscado (`De: ~R$ ...~` / `Por:`) e/ou linha de cupom (ex.: oferta capturada no Mercado Livre) e acompanhar os cliques/conversões atribuídos por `Sub_id` na aba **Resultados** (`/hub/metricas/`).
3. **Sincronizar com o remoto (`git push`) quando o usuário autorizar.**

### Pendências para uso comercial e hospedagem

- Homologar a operação autônoma contínua, a elegibilidade dos destinos e os provedores no cenário real. Validar o fluxo do Mercado Livre e o acesso autorizado da Amazon separadamente. Consultar as frentes C1 a C3 do [plano de ação](REVISAO_E_PLANO_DE_ACAO.md#6-plano-de-ação).
- Antes de disponibilizar ao cliente, validar Docker Linux, PostgreSQL, HTTPS, isolamento e restauração de backup conforme o [guia de produção](PRODUCAO.md).

## Última validação do código

Após a etapa 3.6, passaram **231 testes Django em SQLite e 10 testes Node**, totalizando **241**. Também passaram `manage.py check`, `makemigrations --check --dry-run`, a sintaxe da ponte (`node --check`) e `git diff --check`. A migração `0029` foi aplicada ao banco local com backup prévio e o comando `sincronizar_conversoes_shopee --dias 7` foi validado ao vivo em duas execuções consecutivas (12 conversões importadas sem duplicidade). A suíte completa desta revisão não foi repetida em PostgreSQL.

Comandos para repetir os testes em uma sessão PowerShell de teste na raiz do projeto, sem carregar o arquivo `.env`.

```powershell
$env:ACHADINHOS_IGNORAR_ENV = '1'
.\.venv\Scripts\python.exe manage.py check
.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run
.\.venv\Scripts\python.exe manage.py test --noinput
node --check whatsapp_bridge/server.js
node --test extensao_chrome/popup.test.js whatsapp_bridge/reconexao.test.js whatsapp_bridge/vitrine.test.js
git diff --check
```

## Para retomar em outra conversa

> Leia o checkpoint no início de docs/CONTINUIDADE_PROJETO.md e os registros dos pilotos em docs/MOTOR_E_WHATSAPP.md. Paramos após o Piloto 3 aprovado no celular, a conclusão da etapa 3.6 (migração 0029 aplicada, 241 testes passando) e o versionamento limpo na branch main. Confira o estado atual e mantenha os envios pausados até autorização.

---

## Histórico anterior

Os registros abaixo preservam o contexto de versões anteriores. O checkpoint acima substitui as antigas instruções de retomada, contagens de testes e prioridades.

> **19/12/2026 · Etapa 3.3.** A migração 0027 adiciona [preferências editoriais, origem das frases e consumo por grupo](TEXTO_E_IA.md). O fluxo do Hub usa `catalogo/editorial.py` e preserva o título e os dados comerciais no servidor. O Estúdio respeita a opção de IA do grupo e reaproveita a prévia assinada ao salvar. O ensaio automático cobre 50 produtos em cinco nichos com frases locais e testes separados com respostas simuladas do Gemini. A pertinência das sugestões do modelo real continua pendente de avaliação humana.

> **19/12/2026 · Etapa 3.2.3.** O motor calcula [vagas por grupo e remetente](GARIMPO_SHOPEE.md#como-o-motor-calcula-as-vagas) em uma janela móvel de 15 minutos. A coleta automática da Shopee deixa a emissão de links para a seleção. Os textos são preparados fora da transação de gravação e podem ser reutilizados no mesmo ciclo. A leitura em lote fica restrita à seleção e à projeção. O ensaio com 40 publicações e cupom consumiu 14 comandos SQL em SQLite. O teste está em `catalogo/tests/test_capacidade_fila.py`. Nenhuma migração adicional após a 0026.

> **17/12/2026 · Etapa 3.2.2.** A migração 0026 adiciona preferências por grupo. O módulo `catalogo/preferencias.py` reúne os filtros de título, preço final e ganho estimado, a comparação de produtos recentes e a prévia por destino. A curadoria verifica a repetição por anúncio ou variante. Confira [como configurar e testar os grupos](GARIMPO_SHOPEE.md#como-personalizar-cada-grupo). A suíte passou em SQLite e PostgreSQL com 181 testes em cada banco. A validação com a conta real e um grupo autorizado continua pendente.

> **17/12/2026 · Etapas 3.1 e 3.2.1.** O [garimpo da Shopee](GARIMPO_SHOPEE.md) aceita categoria oficial, palavra-chave e filtros opcionais. A migração 0024 registra os dados de qualidade e os diagnósticos da coleta. A 0025 oferece a ordenação **Maior pontuação** por padrão nas novas buscas, preservando as antigas. O cálculo em `catalogo/pontuacao.py` considera oito critérios e registra os motivos no histórico do motor. Os pesos ainda precisam de avaliação com conversões reais. A consulta individual da Shopee e os campos disponíveis na conta continuam pendentes de homologação.

> **17/12/2026 · Etapa 2.3.** Perfil de produção implementado com uma instalação por cliente, migração 0023 e travas PostgreSQL. Consulte o [guia de produção](PRODUCAO.md). Antes de publicar, valide o fluxo em Docker Linux, configure domínio, HTTPS e backup externo e homologue as integrações em um grupo autorizado. Os registros abaixo descrevem fases anteriores.

> **16/12/2026 · Etapas 2.1 e 2.2.** O Hub suporta o motor em processo separado e os provedores de WhatsApp Bridge e Evolution API v2. O [guia atualizado](MOTOR_E_WHATSAPP.md) descreve a migração 0022, configuração e limites. O restante deste registro retrata as versões anteriores. A próxima etapa planejada é preparar a hospedagem, o banco e o isolamento por cliente.

<details>
<summary>Arquivo do Hub original · arquitetura, comandos e ideias da época</summary>

---

## 1. Visão Geral do Projeto e Regras Inegociáveis

- **Propósito:** HUB pessoal completo de curadoria, copywriting com IA e disparo automático 24h de ofertas de afiliado (**100% para uso próprio**, sem multi-tenant, sem planos/cobrança e **sem escopo SaaS**) com foco principal em **WhatsApp** (grupos e canais) e **Telegram**.
- **Stack tecnológica:**
  - **Backend & Web Hub:** Python 3.12 (`.venv`), Django 5.2, SQLite local (`achadinhos.sqlite3` com `transaction_mode="IMMEDIATE"`), `Pillow` (normalização das fotos do produto) e Design System próprio responsivo (`/hub/`, Dark/Light theme, Fetch/AJAX sem build externo frágil).
  - **IA de Copywriting:** Google Gemini API (`gemini-2.5-flash` via `ACHADINHOS_GEMINI_API_KEY`, com `thinkingBudget: 0` e saída JSON auditada).
  - **Ponte Local de WhatsApp (Zero Docker):** Sidecar Node.js (`whatsapp_bridge/server.js`) com `@whiskeysockets/baileys` escutando em `127.0.0.1:3001`, pareamento via QR Code direto na interface web do Hub e sessão salva em `.whatsapp_session/` (ignorada no Git).
  - **Captura no Navegador:** Extensão Chrome **Manifest V3** (`extensao_chrome/`, zero dependências externas) com extração de preço atual, preço riscado (`De`), foto, categoria, cupom e atalho para o Hub.
- **Honestidade editorial (`De / Por` real):** o motor **nunca inventa** preços riscados falsos. O bloco *"De R$ ... Por R$ ... (-XX%)"* só aparece quando comprovado por pelo menos uma de 3 fontes reais:
  1. **Mediana diária real dos últimos 30 dias** (`calcular_historico_30_dias`, mín. **7 dias distintos** observados);
  2. **Preço anterior explícito** extraído da vitrine para a mesma opção. No [garimpo da Shopee](GARIMPO_SHOPEE.md), `priceDiscountRate` serve como percentual informado pela loja. O preço mínimo do anúncio aparece como “a partir de”, sem reconstruir um preço riscado.
  3. **Cupom elegível e vigente** calculado com precisão exata em `Decimal` e revalidado no segundo exato do disparo.
- **Conformidade e Segurança:**
  - Toda mensagem contém o link oficial ativo para aquele canal. Os modelos de alta conversão também incluem o aviso de variação de preço e estoque.
  - Canais habilitados para Mercado Livre exigem `publico=True`.
  - Nenhum segredo ou sessão de WhatsApp vai para o banco ou Git (`.env` e `.whatsapp_session/` ficam fora do versionamento).

---

## 2. Arquitetura Técnica Consolidada

1. **Copywriting de Alta Conversão + Gemini IA (`catalogo/apresentacao.py` e `catalogo/curadoria.py`):**
   - `gerar_copy_conversao_oferta()` consulta `gemini-2.5-flash` pedindo JSON estruturado `{"gancho": "...", "titulo_limpo": "..."}`:
     - `gancho`: chamada curta em **CAIXA ALTA** em tom brasileiro conversacional de grupo de ofertas + 1 a 2 emojis do nicho (ex.: `ADEUS OVO QUEBRADO NA GELADEIRA 🥚✨`, `PRA ORGANIZAR A MALA É UMA BELEZA 🛍️`).
     - `titulo_limpo`: remove spam de SEO repetitivo (`Envio Imediato`, `Promoção`, palavras duplicadas) preservando fielmente números, unidades, kits, tamanhos e voltagem.
   - **Trava anti-alucinação em Python:** bloqueia qualquer preço, `%`, link ou cupom gerado pela IA e valida que todos os números presentes em `titulo_limpo` já existiam no título original do anúncio (caindo para fallback determinístico em CAIXA ALTA + limpador de SEO se houver divergência).
   - **4 Estilos de Mensagem por Canal (`EstiloMensagemCanal`):**
     - `vitrine_desconto` *(alta conversão completo)*: Gancho CAIXA ALTA + `🛍️ Título` + `😱🔻 *52% DE DESCONTO*` + `De: ~R$ 55,19~` + `💥 *Por: R$ 26,49*` + `🎟️ Cupom` (se houver) + `🛒 *Compre aqui:*` + rodapé discreto.
     - `direto_rapido` *(estilo Lobão enxuto)*: Gancho CAIXA ALTA + Título limpo + `💵 De ~R$ 85,00~ por *R$ 31,00* (-64%)` + `🎟️ Cupom: *CODIGO*` + `👉 link` + rodapé discreto.
     - `destaque` e `classico` (mantidos para total retrocompatibilidade).
   - Formatação nativa automática: canais `whatsapp` recebem `*negrito*`, `~riscado~` e `_itálico_`; canais `telegram` recebem texto limpo; o simulador visual do Hub renderiza a bolha idêntica ao celular.

2. **Shopee Open API + Auto-Enriquecimento `De/Por` (`catalogo/conectores/shopee.py`, `coleta.py`, `views_hub.py`):**
   - Query GraphQL inline assinada com `SHA256` buscando `itemId`, `shopId`, `productName`, `priceMin`, `priceDiscountRate`, `commissionRate`, `sales`, `imageUrl`, `productLink`, `offerLink` (com fallback defensivo e retry em `error [10000]`).
   - Converte `priceDiscountRate` (ex.: `52`) em `desconto_loja_percentual` e `preco_original` (`Decimal`), além de enriquecer automaticamente observações antigas ao regerar copy no Estúdio do Hub.
   - Emite `s.shopee.com.br` por canal com `Sub_id` (`canal.sub_id_shopee()`).

3. **Mercado Livre (`catalogo/conectores/mercado_livre.py` + `extensao_chrome/`):**
   - Auto-token `client_credentials` em memória (`ACHADINHOS_ML_APP_ID` + `ACHADINHOS_ML_SECRET`) alimentando o **Radar Top 20 Mais Vendidos** por categoria.
   - Extensão Chrome 1-Clique captura título, preço à vista, **preço anterior riscado (`s.andes-money-amount--previous`)**, categoria, foto e link `meli.la`.

4. **Automação de WhatsApp & Telegram no Motor 24h (`whatsapp_bridge/`, `catalogo/whatsapp.py`, `telegram.py`, `motor.py`, `servicos.py`):**
   - `whatsapp_bridge/server.js` (Node.js + Baileys em `127.0.0.1:3001`) expõe `/status`, `/connect`, `/logout`, `/chats` (lista grupos `@g.us`), `/send-media`, `/send-text` e `/edit-text`, simulando presença humana (`composing` + atraso `1.1s–2.4s`) antes de cada post.
   - `catalogo/whatsapp.py` diferencia **falha definitiva** (ex.: ponte desligada `ConnectionRefusedError` `10061` antes de conectar → mantém publicação `APROVADA` sem travar!) de **falha incerta** (timeout após envio → retém em `ENVIO_INCERTO` para evitar duplicidade no grupo).
   - **Cadência Anti-Ban compartilhada por chip:** canais `whatsapp` com `envio_automatico_whatsapp=True` compartilham automaticamente o remetente `whatsapp:padrao` (ou `identidade_remetente` customizada), com intervalo recomendado de 3–5 min + jitter determinístico `SHA-256`, foto do produto normalizada via `Pillow` e reserva durável `transaction.atomic(durable=True)`.

5. **Achadinhos Hub Web (`/hub/` — Central do Afiliado em `catalogo/views_hub.py`):**
   - **Visão Geral (`/hub/`):** KPIs do dia, progresso da cota diária por grupo, próximos disparos planejados e controle 1-clique do Motor 24h.
   - **Garimpar Ofertas (`/hub/garimpo/`):** garimpo interativo ao vivo na Shopee com filtros editáveis (nicho, ordenação, teto `R$`, comissão mín. `%`, ganho estimado `R$/venda`), envio em 1 clique para a fila, botão **Salvar Filtro no Piloto 24h**, Radar Top 20 ML e captura manual.
   - **Fila & Estúdio de Copy IA (`/hub/fila/`):** modal com **simulação em tempo real da bolha do WhatsApp** (foto do produto e Markdown), edição do `Preço "De" Riscado`, seletor de template/cupom e botão **✨ Gerar Nova Copy com Gemini IA**.
   - **Canais & WhatsApp (`/hub/canais/`):** leitura do QR Code ao vivo, botão de carregar grupos do aparelho pareado em dropdown, botão de mensagem de teste e configuração simples de janelas/cadência.
   - **Cupons & Piloto 24h (`/hub/automacao/`):** criação rápida de cupons e controle das `BuscaSalva` automáticas.
   - **Métricas & Ganhos (`/hub/metricas/`):** funil de envios por grupo/loja/categoria, comissão média e rastreio de `Sub_ids` pronto para conciliação de vendas.

---

## 3. Estado histórico do Hub original (etapas 0 a 8)

- **Migrações aplicadas:** `0001` até `0012_copy_ia_preco_original_whatsapp`.
- **Suíte de testes:** `.\.venv\Scripts\python.exe manage.py test catalogo --no-input` passa **90 testes em ~8s (`OK`, 0 avisos)**.
- **Dependências Node da ponte WhatsApp:** já instaladas em `whatsapp_bridge/node_modules/`.
- **Estado do Git:**
  - A **Etapa 8 — Achadinhos Hub + Copy IA Gemini + WhatsApp Bridge** sucede o commit `a5d7a19` (*Etapa 7 Concluida*).
- **Validação prática (09/12/2026):** a ponte foi pareada e enviou uma única oferta Shopee ao grupo de teste `teste achadinhos`, com copy gerada pelo Gemini e foto carimbada. O Hub registrou a publicação local `#9` como publicada, com foto e ID externo. A inspeção visual da mensagem recebida no aparelho fica a cargo do operador.

### Mapa dos principais arquivos novos/atualizados nesta etapa
- `catalogo/models.py` e `catalogo/migrations/0012_copy_ia_preco_original_whatsapp.py` — `Observacao.preco_original`, `desconto_loja_percentual`, `EstiloMensagemCanal` (`direto_rapido`, `vitrine_desconto`), `CanalDestino.envio_automatico_whatsapp`, `limpar_titulo_ia` e `Publicacao.titulo_exibicao`.
- `catalogo/apresentacao.py` e `catalogo/curadoria.py` — Copy estruturada Gemini 2.5 Flash + limpador de SEO + templates WhatsApp/Telegram com `De / Por` e `% DE DESCONTO`.
- `whatsapp_bridge/package.json`, `whatsapp_bridge/server.js` e `catalogo/whatsapp.py` — Ponte local WhatsApp Multi-Device (Baileys) e cliente Python com distinção definitivo/incerto.
- `catalogo/motor.py` e `catalogo/servicos.py` — Transporte automático multi-canal (WhatsApp + Telegram) sob reserva durável.
- `catalogo/views_hub.py`, `catalogo/templates/catalogo/hub/*` e `catalogo/static/catalogo/hub/*` — Aplicação web completa do Achadinhos Hub.
- `extensao_chrome/popup.html` e `extensao_chrome/popup.js` — Extração de preço riscado (`De`) no ML/Shopee e botão de atalho para `/hub/`.
- `iniciar_hub.ps1` — Inicializador unificado (Ponte WhatsApp + Hub Web + loop opcional do Motor 24h).
- `catalogo/tests/test_etapa8_hub_ia_whatsapp.py` — Testes automatizados cobrindo Copy IA, templates `De/Por`, transporte WhatsApp anti-ban e rotas/APIs do Hub.

---

## 4. Comandos Essenciais (PowerShell)

```powershell
# Subir TUDO de uma vez (Ponte WhatsApp :3001 + Achadinhos Hub :8000)
.\iniciar_hub.ps1

# Subir tudo incluindo também o loop contínuo do Motor 24h em background
.\iniciar_hub.ps1 -IncluirMotorLoop

# Rodar a suíte completa de 90 testes automatizados
.\.venv\Scripts\python.exe manage.py test catalogo --no-input

# Subir serviços separadamente (se preferir terminais individuais)
node whatsapp_bridge/server.js
.\.venv\Scripts\python.exe manage.py runserver 0.0.0.0:8000
.\.venv\Scripts\python.exe manage.py rodar_motor --executar --intervalo-ciclo 60
```

### Variáveis do `.env` (já configuradas localmente)
- `ACHADINHOS_GEMINI_API_KEY` *(ativa)*
- `ACHADINHOS_SHOPEE_APP_ID` e `ACHADINHOS_SHOPEE_SECRET` *(ativas)*
- `ACHADINHOS_ML_APP_ID` e `ACHADINHOS_ML_SECRET` *(ativas)*
- `ACHADINHOS_TELEGRAM_TOKEN` *(ativa)*
- `ACHADINHOS_EXTENSAO_TOKEN` *(opcional p/ extensão Chrome)*
- `ACHADINHOS_WHATSAPP_PORT=3001` / `ACHADINHOS_WHATSAPP_TOKEN=...` *(opcionais p/ ponte local)*

---

## 5. Próximos Passos / Pontos Futuros do Roadmap

1. **Conferência visual no WhatsApp:**
   - Abrir o grupo `teste achadinhos` e conferir a foto com carimbo, a legenda e o link da publicação enviada na validação da Etapa 8.
2. **Conciliação Real de Vendas & Comissões no Hub (`/hub/metricas/`):**
   - Integrar a query `conversionReport` da Shopee Affiliate Open API (cruzando automaticamente os `Sub_ids` de cada grupo!) e importador CSV/relatório do Mercado Livre para exibir **R$ em comissões reais, pedidos, cliques e ROI por grupo/horário/categoria** dentro da aba **Métricas & Ganhos**.
3. **Expansão Multi-Loja (Amazon & AliExpress):**
   - Estender validadores, `extensao_chrome/` e Hub para capturar e formatar ofertas da **Amazon (`amzn.to` / tag de associado)** e **AliExpress** com o mesmo padrão de copy IA e `De / Por`.
4. **Link Inteligente de Bio (`/entrar/<slug>/`) para Captação de Clientes no WhatsApp:**
   - Rota pública leve para colocar na bio do Instagram/TikTok/Reels que redireciona automaticamente os leads para o Grupo VIP de WhatsApp com vagas disponíveis (rotacionando automaticamente quando um grupo atinge ~1.000 membros) e contabiliza cliques por origem.
5. **Automação de Inicialização no Windows (Task Scheduler):**
   - Agendar `iniciar_hub.ps1 -IncluirMotorLoop` ao iniciar o Windows com reconexão automática e log rotativo.

---

</details>
