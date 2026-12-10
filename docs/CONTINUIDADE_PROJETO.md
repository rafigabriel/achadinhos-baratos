# Checkpoint & Continuidade Completa · Achadinhos Hub 24h

> **Objetivo deste documento:** servir como ponto único de contexto para iniciar uma nova conversa na pasta `c:\Users\rafi_\Projetos\achadinhos-baratos` com 100% do histórico técnico, regras de negócio, estado atual do código/banco e próximos passos planejados.

---

## 1. Visão Geral do Projeto e Regras Inegociáveis

- **Propósito:** HUB pessoal completo de curadoria, copywriting com IA e disparo automático 24h de ofertas de afiliado (**100% para uso próprio**, sem multi-tenant, sem planos/cobrança e **sem escopo SaaS**) com foco principal em **WhatsApp** (grupos e canais) e **Telegram**.
- **Stack tecnológica:**
  - **Backend & Web Hub:** Python 3.12 (`.venv`), Django 5.2, SQLite local (`achadinhos.sqlite3` com `transaction_mode="IMMEDIATE"`), `Pillow` (marca d'água `@canal` nas fotos) e Design System próprio responsivo (`/hub/`, Dark/Light theme, Fetch/AJAX sem build externo frágil).
  - **IA de Copywriting:** Google Gemini API (`gemini-2.5-flash` via `ACHADINHOS_GEMINI_API_KEY`, com `thinkingBudget: 0` e saída JSON auditada).
  - **Ponte Local de WhatsApp (Zero Docker):** Sidecar Node.js (`whatsapp_bridge/server.js`) com `@whiskeysockets/baileys` escutando em `127.0.0.1:3001`, pareamento via QR Code direto na interface web do Hub e sessão salva em `.whatsapp_session/` (ignorada no Git).
  - **Captura no Navegador:** Extensão Chrome **Manifest V3** (`extensao_chrome/`, zero dependências externas) com extração de preço atual, preço riscado (`De`), foto, categoria, cupom e atalho para o Hub.
- **Honestidade editorial (`De / Por` real):** o motor **nunca inventa** preços riscados falsos. O bloco *"De R$ ... Por R$ ... (-XX%)"* só aparece quando comprovado por pelo menos uma de 3 fontes reais:
  1. **Mediana diária real dos últimos 30 dias** (`calcular_historico_30_dias`, mín. **7 dias distintos** observados);
  2. **Desconto oficial informado pela própria plataforma** (`priceDiscountRate` da Shopee Open API convertido em `Observacao.preco_original`, ou preço riscado oficial extraído da vitrine do Mercado Livre/Shopee);
  3. **Cupom elegível e vigente** calculado com precisão exata em `Decimal` e revalidado no segundo exato do disparo.
- **Conformidade e Segurança:**
  - Toda mensagem contém aviso de variação de preço/estoque e identificação de `Publicidade` (posicionada discretamente no rodapé nos templates de alta conversão para não poluir o gancho de abertura) + link oficial ativo para aquele canal.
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
   - **Cadência Anti-Ban compartilhada por chip:** canais `whatsapp` com `envio_automatico_whatsapp=True` compartilham automaticamente o remetente `whatsapp:padrao` (ou `identidade_remetente` customizada), com intervalo recomendado de 3–5 min + jitter determinístico `SHA-256`, foto carimbada via `Pillow` e reserva durável `transaction.atomic(durable=True)`.

5. **Achadinhos Hub Web (`/hub/` — Central do Afiliado em `catalogo/views_hub.py`):**
   - **Visão Geral (`/hub/`):** KPIs do dia, progresso da cota diária por grupo, próximos disparos planejados e controle 1-clique do Motor 24h.
   - **Garimpar Ofertas (`/hub/garimpo/`):** garimpo interativo ao vivo na Shopee com filtros editáveis (nicho, ordenação, teto `R$`, comissão mín. `%`, ganho estimado `R$/venda`), envio em 1 clique para a fila, botão **Salvar Filtro no Piloto 24h**, Radar Top 20 ML e captura manual.
   - **Fila & Estúdio de Copy IA (`/hub/fila/`):** modal com **simulação em tempo real da bolha do WhatsApp** (foto + selo `@canal` + Markdown), edição do `Preço "De" Riscado`, seletor de template/cupom e botão **✨ Gerar Nova Copy com Gemini IA**.
   - **Canais & WhatsApp (`/hub/canais/`):** leitura do QR Code ao vivo, botão de carregar grupos do aparelho pareado em dropdown, botão de mensagem de teste e configuração simples de janelas/cadência.
   - **Cupons & Piloto 24h (`/hub/automacao/`):** criação rápida de cupons e controle das `BuscaSalva` automáticas.
   - **Métricas & Ganhos (`/hub/metricas/`):** funil de envios por grupo/loja/categoria, comissão média e rastreio de `Sub_ids` pronto para conciliação de vendas.

---

## 3. Estado Atual do Projeto (Etapas 0 a 8-Hub Concluídas · 90 Testes `OK`)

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

## 6. Prompt Pronto para Colar na Próxima Conversa

```text
Leia o arquivo docs/CONTINUIDADE_PROJETO.md para carregar todo o contexto atualizado do projeto Achadinhos Hub 24h (Django + Copy Gemini IA + Achadinhos Hub Web + WhatsApp Bridge Node.js). Confira rapidamente com git status e manage.py test catalogo se os 90 testes seguem passando e me ajude a escolher/executar o próximo passo.
```
