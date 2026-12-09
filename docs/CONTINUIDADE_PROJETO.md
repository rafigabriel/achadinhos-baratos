# Overview Geral, Histórico Completo e Próximos Passos · Achadinhos 24h

> **Objetivo deste documento:** servir como ponto único de contexto para iniciar uma nova conversa na pasta `c:\Users\rafi_\Projetos\achadinhos-baratos` com 100% do histórico técnico, regras de negócio, estado atual do código/banco e opções de próximos passos.

---

## 1. Visão Geral do Projeto e Regras Inegociáveis

- **Propósito:** motor pessoal de curadoria e disparo 24h de ofertas de afiliado (**100% para uso próprio**, sem multi-tenant, sem cobrança/planos e **sem escopo SaaS**) para monetizar grupos/canais de **Telegram** e **WhatsApp**.
- **Stack tecnológica:** Python 3.12/3.13 (`.venv`), Django 5.2, SQLite local (`achadinhos.sqlite3` com `transaction_mode="IMMEDIATE"`), `Pillow` (marca d'água `@canal` nas fotos) e Extensão própria do Chrome em **Manifest V3** (`extensao_chrome/`, zero dependências externas).
- **Honestidade editorial (`De/Por` real):** o motor **nunca inventa** preços riscados falsos. O preço *"De R$ ..."* só aparece quando comprovado por:
  1. **Mediana diária real dos últimos 30 dias** (`calcular_historico_30_dias`, exigindo ao menos **7 dias distintos** observados e queda real); ou
  2. **Cupom elegível e vigente** calculado com precisão exata em `Decimal`.
- **Conformidade e Segurança:**
  - Toda mensagem publicada contém identificação explícita de `Publicidade`, aviso de comissão e link oficial ativo da conta para aquele canal.
  - Canais habilitados para o Mercado Livre exigem `publico=True`.
  - Nenhum token ou segredo vai para o banco SQLite ou para o Git — tudo fica no arquivo local `.env` (ignorado no `.gitignore` e carregado automaticamente por `achadinhos/env.py`).

---

## 2. Arquitetura Híbrida e Descobertas Técnicas Validadas ao Vivo

1. **Shopee (100% Autônoma 24h via Open API + 1-Clique opcional):**
   - Usa `https://open-api.affiliate.shopee.com.br/graphql` assinada por requisição com `SHA256(AppId + Timestamp + Payload + Secret)` (credenciais `ACHADINHOS_SHOPEE_APP_ID` e `ACHADINHOS_SHOPEE_SECRET` não expiram).
   - **Particularidade técnica resolvida:** o servidor GraphQL da Shopee Brasil retorna `error [10000]: System Error` se receber `$variables` externas; por isso `catalogo/conectores/shopee.py` envia argumentos inline escapados com `json.dumps` e JSON compacto `separators=(",", ":")`, com 1x retry automático.
   - `commissionRate` vem como fração decimal (ex.: `"0.11"` = `11,00%`), já convertido para percentual em `Observacao.taxa_comissao`.
   - Gera links curtos `s.shopee.com.br` automaticamente por canal com `Sub_id` (`canal.sub_id_shopee()`).
2. **Mercado Livre (Radar Oficial c/ Auto-Token + Extensão Chrome 1-Clique):**
   - **Particularidade técnica resolvida:** o `PolicyAgent` da API do Mercado Livre bloqueia (`HTTP 403`) `GET /items/MLB...` de vendedores terceiros e oculta `buy_box_winner` mesmo com token OAuth de usuário, além de não existir API pública para emitir `meli.la`. Em compensação, `/highlights/MLB/category/MLB...` (Top 20 Mais Vendidos) e `/products/MLB...` funcionam com `200 OK` usando apenas `client_credentials`.
   - **Solução implementada (sem scraping de servidor arriscado):**
     - `obter_token_ml_automatico()` em `catalogo/conectores/mercado_livre.py` gera e renova o `access_token` sozinho em memória usando `ACHADINHOS_ML_APP_ID` + `ACHADINHOS_ML_SECRET` (nunca precisa logar nem trocar token manual no `.env`).
     - A tela **Radar Top 20 ML (`/controle/radar-ml/`)** lista os mais vendidos por categoria para abrir no navegador em 1 clique.
     - A **Extensão Chrome (`extensao_chrome/`)** lê título, preço à vista, categoria e foto direto da aba aberta e envia junto com seu link `meli.la` (e cupom opcional) em 1 clique para a fila do motor.
3. **Motor Anti-Ban, Reserva Durável e Mídia (`catalogo/motor.py`, `servicos.py`, `telegram.py`, `apresentacao.py`):**
   - **Piso rígido de `60s` (`1 msg/min`)** + variação determinística (`SHA-256`) compartilhada por `identidade_remetente` (mesmo bot ou chip entre múltiplos grupos).
   - **Bloqueio de repetição (`1h` a `168h` = 7 dias)** por `variante` ou por `anuncio` inteiro, com opção de bloquear inclusive novas quedas (`permitir_republicacao_queda=False`).
   - **Reserva durável pré-envio:** grava `estado = envio_incerto` com `transaction.atomic(durable=True)` antes do HTTP ao Telegram, evitando post duplicado em queda de rede/energia.
   - **Foto carimbada + IA segura:** baixa a imagem da oferta com validação anti-SSRF, aplica selo `@canal` via `Pillow`, envia por `sendPhoto` (com fallback transparente para `sendMessage` em texto se a mídia falhar) e edita legenda/texto com `[OFERTA ENCERRADA]` quando a oferta expira. O gancho opcional com Gemini (`ACHADINHOS_GEMINI_API_KEY`) trava preços/códigos no Python e cai para gancho determinístico se houver qualquer número alucinado.

---

## 3. O que já foi feito (Etapas 0 a 7 Concluídas · 85 Testes `OK`)

Todas as migrações `0001` a `0011` estão aplicadas e `.\.venv\Scripts\python.exe manage.py test catalogo --no-input` passa **85 testes em ~7s (`OK`)**.

| Etapa | Escopo Principal | Status |
|---|---|---|
| **Etapas 0 a 2** | Catálogo por variante, mediana 30d (mín. 7 dias), vínculos de afiliado, reserva durável Telegram, motor de janelas/meia-noite, piso rígido `60s` por remetente, quarentena `1h`–`168h` e auto-abastecimento multi-grupo. | **Concluídas** |
| **Etapa 3** | Piloto real ao vivo no grupo Telegram `@BeneBenito` (`CanalDestino` `pk=1`), trava de 72h comprovada e edição `[OFERTA ENCERRADA]` validada ao vivo. | **Concluída ao vivo** |
| **Etapa 4** | Garimpo automático 24h na Shopee Open API (`productOfferV2` + `generateShortLink` com `Sub_id`), comando `coletar_shopee` e coleta periódica acoplada ao `rodar_motor`. | **Concluída ao vivo** |
| **Etapa 5** | Modelo `Cupom` em `Decimal` (`%` com teto, fixo, mínimo, escopo loja/categoria/anúncios, Pix, 1ª compra, validade) + recálculo obrigatório no instante do envio. | **Concluída ao vivo** |
| **Etapa 6** | Layout Destaque por blocos configuráveis, foto com marca d'água `@BeneBenito` (`Pillow` + `sendPhoto` + `editMessageCaption`), gancho IA Gemini opcional e carregador automático de `.env`. | **Concluída ao vivo** |
| **Etapa 7** | Extensão Chrome Manifest V3 (`extensao_chrome/`), API local `/api/extensao/` protegida por `ACHADINHOS_EXTENSAO_TOKEN`, Radar Top 20 ML com auto-token (`/controle/radar-ml/`) e Controle Mobile no Wi-Fi (`/controle/`). | **Código e 85 testes concluídos** *(pronta para teste prático no navegador/celular e commit Git)* |

### Estado atual do Git e do Banco Local
- **Último commit Git (`HEAD`):** `8b7b28f` (*Etapas 5 e 6 Concluidas*). Os arquivos modificados/novos na árvore de trabalho atual correspondem exclusivamente à **Etapa 7**.
- **Banco local (`achadinhos.sqlite3`):**
  - `CanalDestino` `pk=1`: **Telegram Teste BeneBenito** (`@BeneBenito`), ativo com `estilo_mensagem="destaque"`, `enviar_foto=True`, `carimbar_marca_foto=True` e `texto_marca_foto="@BeneBenito"`.
  - Ofertas reais do Mercado Livre (`https://meli.la/24pK9UL`) e da Shopee já testadas e entregues com sucesso no grupo `@BeneBenito`.

---

## 4. Mapa Rápido do Código e Configuração `.env`

### Principais arquivos
- `achadinhos/env.py` e `achadinhos/settings.py` — Carregamento automático do `.env` e liberação automática de IPs privados da rede Wi-Fi local em `ALLOWED_HOSTS`.
- `achadinhos/urls.py` — Rotas `/admin/`, `/controle/`, `/controle/radar-ml/` e `/api/extensao/*`.
- `catalogo/models.py` — `Oferta`, `Observacao`, `ContaAfiliado`, `CanalDestino`, `LinkAfiliado`, `Cupom`, `BuscaSalva`, `Publicacao`, `ConfiguracaoMotor`, `ExecucaoMotor`, `ExecucaoColeta`.
- `catalogo/conectores/shopee.py` e `catalogo/conectores/mercado_livre.py` — Conectores oficiais Shopee Open API e Mercado Livre (com auto-token `client_credentials` e Radar Top 20).
- `catalogo/cupons.py`, `catalogo/curadoria.py`, `catalogo/apresentacao.py` — Motor de cupons em `Decimal`, regras editoriais/mediana 30d, layout por blocos, `Pillow` watermark e gancho Gemini.
- `catalogo/servicos.py`, `catalogo/telegram.py`, `catalogo/motor.py` — Transações de fila, envio/edição Telegram com reserva durável e ciclo 24h do motor.
- `catalogo/captura.py`, `catalogo/views_operacao.py`, `catalogo/templates/catalogo/` — Serviços e telas da Etapa 7 (API 1-clique, Controle Mobile e Radar Top 20 ML).
- `extensao_chrome/` — Extensão Chrome Manifest V3 (`manifest.json`, `popup.html`, `popup.css`, `popup.js`, `icons/`).

### Variáveis do `.env` (na raiz do projeto)
```ini
ACHADINHOS_TELEGRAM_TOKEN=...
ACHADINHOS_SHOPEE_APP_ID=...
ACHADINHOS_SHOPEE_SECRET=...
ACHADINHOS_ML_APP_ID=...
ACHADINHOS_ML_SECRET=...
ACHADINHOS_EXTENSAO_TOKEN=achadinhos-local-2026
# Opcionais:
# ACHADINHOS_GEMINI_API_KEY=...
# ACHADINHOS_ALLOWED_HOSTS=...
```

### Comandos essenciais (PowerShell)
```powershell
# Rodar suíte completa de testes (85 testes)
.\.venv\Scripts\python.exe manage.py test catalogo --no-input

# Subir painel Admin + Controle Mobile (/controle/) + API da Extensão Chrome na rede Wi-Fi local
.\.venv\Scripts\python.exe manage.py runserver 0.0.0.0:8000

# Simular ou executar 1 ciclo do motor
.\.venv\Scripts\python.exe manage.py rodar_motor --simular --uma-vez
.\.venv\Scripts\python.exe manage.py rodar_motor --executar --uma-vez --canal 1

# Rodar o motor continuamente em loop
.\.venv\Scripts\python.exe manage.py rodar_motor --executar --intervalo-ciclo 60
```

---

## 5. Possíveis Próximos Passos (Para escolher na nova conversa)

1. **Validação ao vivo da Etapa 7 + Commit no Git (Recomendado primeiro):**
   - Carregar `extensao_chrome/` em `chrome://extensions` (Modo do desenvolvedor → Carregar sem compactação), testar uma captura real em 1 clique no Mercado Livre (`meli.la`) e na Shopee (geração automática de `s.shopee.com.br`), conferir `/controle/radar-ml/` e `/controle/` no celular pelo Wi-Fi, e fazer `git commit` + `git push` da Etapa 7.
2. **Automação do Loop 24h no Windows:**
   - Criar script/tarefa no **Agendador de Tarefas do Windows (Task Scheduler)** para manter o `rodar_motor --executar` (e/ou `runserver`) rodando em segundo plano automaticamente ao ligar o PC, com log rotativo simples.
3. **Etapa 8 · Expansão Final do Roteiro (pode ser implementada em partes independentes):**
   - **8A · Bio Inteligente (`/entrar/<slug>/`):** link único para bio de Instagram/TikTok que redireciona automaticamente para o grupo de WhatsApp/Telegram com vagas disponíveis, registrando cliques separados de ingressos confirmados.
   - **8B · Conciliação de Comissões e Painel de Ganhos:** importação/consulta de relatórios de comissão da Shopee (por `Sub_id`) e do Mercado Livre (por etiqueta) para visualizar no painel quais canais, categorias e horários estão gerando mais vendas reais.
   - **8C · Multi-Loja (Amazon, AliExpress e Listas recorrentes):** estender validadores de URL/link e o extrator da `extensao_chrome/` para capturar ofertas da Amazon (`amzn.to` / tag de associado) e AliExpress em 1 clique.
   - **8D · Ponte Local de WhatsApp (Opcional, em chip pré-pago dedicado):** criar `catalogo/whatsapp.py` integrando com WAHA ou Evolution API local em **chip exclusivo** (nunca no número pessoal), reutilizando toda a reserva durável, foto carimbada e cadência anti-ban de `60s+` do motor.

---

## 6. Prompt Pronto para Iniciar a Nova Conversa

Basta copiar e colar na primeira mensagem da nova conversa aberta nesta pasta:

```text
Leia o arquivo docs/CONTINUIDADE_PROJETO.md para carregar o contexto completo do projeto Achadinhos 24h. Confira rapidamente com git status e manage.py test catalogo se os 85 testes seguem passando e me ajude a escolher/executar o próximo passo (validar ao vivo e commitar a Etapa 7 ou iniciar os módulos da Etapa 8).
```
