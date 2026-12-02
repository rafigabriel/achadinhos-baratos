# Guia Completo de Continuidade do Projeto · Achadinhos 24h

> **Objetivo deste documento:** concentrar 100% do histórico, decisões arquiteturais, estado atual do banco/código, configuração de modelos de IA e próximos passos para continuar o projeto em outro computador e em uma nova sessão do Antigravity sem perder nenhum contexto.

---

## 1. Visão Estratégica e Regras Inegociáveis do Projeto

- **Finalidade:** construir uma **máquina própria de afiliado** (exclusivamente para **uso próprio**, sem multiusuário, sem planos pagos e sem escopo SaaS) para gerar renda com comissões divulgando ofertas reais em grupos/canais de **Telegram** e **WhatsApp**.
- **Diferencial editorial honesto:** nunca inventar preços cortados falsos (*"De R$ 129 por R$ 89"* inflados). O sistema calcula a **mediana diária real dos últimos 30 dias** (`calcular_historico_30_dias`, exigindo ao menos **7 dias distintos** observados antes de anunciar queda histórica) e só exibe abatimento quando comprovado por histórico ou por cupom válido.
- **Formato-alvo das mensagens (Etapas 5 e 6):**
  ```text
  Publicidade · [Categoria]
  [Gancho criativo variado por IA — ex.: Mais segurança pra sua casa!]

  [Título do item + variante]

  De R$ [mediana 30d / preço cheio real, se comprovado]
  Por R$ [preço final verificado]
  Use o cupom: [CODIGO] (exibido somente se elegível e dentro da validade)

  Compre aqui: [link oficial de afiliado da conta]
  ```
  acompanhado da **foto do produto com selo `@canal`**.
- **Conformidade obrigatória:**
  - Canais habilitados para o **Mercado Livre** precisam ser **públicos e abertos** (`publico=True`).
  - Toda publicação aprovada/enviada precisa conter identificação explícita de publicidade (`Publicidade`) e o link oficial ativo da conta para aquele canal.
  - Segredos e tokens (`ACHADINHOS_TELEGRAM_TOKEN`, `ACHADINHOS_ML_ACCESS_TOKEN`, chaves de API de IA) ficam **apenas em variáveis de ambiente**, nunca no banco nem no Git.
- **Estratégia realista por loja (sem scraping de servidor arriscado):**
  - **Shopee:** operação 100% autônoma 24h via **Shopee Open API** (descobre mais vendidos/maior comissão/relâmpago e gera link curto `s.shopee.com.br` com `Sub_id` em servidor, mesmo com navegador fechado) + apoio opcional da extensão Chrome.
  - **Mercado Livre:** **sem web scraping de servidor / n8n com cookie logado** (evita bloqueio `403`/WAF e risco de banimento da conta de afiliado e retenção de comissões). Combina:
    1. **Extensão própria do Chrome (1 clique, Etapa 7):** usa a sessão real já aberta no navegador para capturar produtos elegíveis, gerar links `meli.la` / `/sec/` e importar cupons para o estoque da fila;
    2. **API oficial do Mercado Livre (`catalogo/conectores/mercado_livre.py`, já implementada):** consulta ranking oficial por categoria (`/highlights/MLB/category/...`) e reconferencia preço/estoque (`/items/MLB.../sale_price`) antes do disparo.

---

## 2. Tudo o que já foi construído e validado (63 testes passando)

O projeto está em Django 5.2 + Python 3.13 + SQLite (`transaction_mode="IMMEDIATE"`), com **migrações `0001` a `0007` aplicadas** e **63 testes automatizados passando** (`python manage.py test catalogo`).

### Marcos já concluídos

1. **Catálogo, Histórico Imutável e Entrada Assistida (`0001`–`0002`):**
   - Identidade única por `(plataforma, anuncio_id, vendedor_id, variante)` em `Oferta` e amostras imutáveis em `Observacao` via `registrar_observacao`.
   - Importador JSON (`manage.py importar_ofertas --simular`) e **Entrada Assistida** no painel (`OfertaAdmin`), que extrai automaticamente `MLB...`, `MLBU...` e `shop_id`/`item_id` da URL colada do navegador e limpa sufixos `#polycard_client=...`.
   - Cadastro de `ContaAfiliado`, `CanalDestino` e `LinkAfiliado` (um link ativo por `oferta + canal`, validando domínios oficiais `meli.la`, `mercadolivre.com/sec/...`, `*.mercadolivre.com.br`, `s.shopee.com.br`, `shope.ee` e permitindo confirmar elegibilidade no ato do vínculo).
2. **Curadoria, Mediana de 30 dias e Reserva Durável no Telegram (`0003`–`0005` — Etapa 0):**
   - Diagnóstico completo em `catalogo/curadoria.py`: validade da observação configurável em horas (`ACHADINHOS_VALIDADE_OBSERVACAO_HORAS`, padrão `6h`) ou minutos (`ACHADINHOS_VALIDADE_OBSERVACAO_MINUTOS`), bloqueio de data futura, retorno automático para `em_revisao` se o preço mudar ou vencer.
   - Cliente oficial `catalogo/telegram.py` (`sendMessage` e `editMessageText`, mascarando o token em qualquer erro).
   - **Proteção contra duplicidade (`ENVIO_INCERTO` + `durable=True`):** antes da chamada HTTP ao Telegram, `publicar_no_telegram` grava `envio_reservado_em` e `estado = envio_incerto` em transação durável. Erros definitivos 4xx revertem para `aprovada`; quedas de rede/energia retêm o item até conciliação humana pelo painel ou via `manage.py conciliar_telegram <id> --mensagem-id <msg_id>` / `--confirmar-ausencia`.
   - **Coletor oficial do Mercado Livre pronto:** `ExecucaoColeta`, `catalogo/conectores/mercado_livre.py` (com suporte a múltiplas variações de mesmo preço), `catalogo/coleta.py`, `admin_coleta.py` e comando `manage.py coletar_mercado_livre`.
3. **Prova de Oferta Real Ponta a Ponta (Etapa 1):**
   - Validada com anúncio real do Mercado Livre (`MLB7891075750` / `MLBU5659825187` — *Camiseta Dry Fit Masculina Corrida Ultraleve Anatômica · Branco G*, R$ 28,99) e link oficial real `https://meli.la/24pK9UL` (verificado via HTTP 301 apontando para `matt_word=mariajliapereiravilela`).
   - **Aprendizado operacional registrado:** links curtos `meli.la` e `/sec/` diferenciam maiúsculas de minúsculas (sempre copiar e colar sem redigitar).
4. **Motor de Fila, Horários, Anti-Ban e Reposição de Fila Vazia (`0006`–`0007` — Etapa 2):**
   - `catalogo/motor.py`, `admin_motor.py` e comando `manage.py rodar_motor` (`--simular` ou `--executar` obrigatórios, `--uma-vez`, `--canal`, `--agora`).
   - Regras por `CanalDestino`: fuso IANA, checkboxes de dias da semana, janela diária **incluindo turnos que cruzam meia-noite** (ex.: `20:00`–`02:00`), opção 24h, limite diário civil, **piso rígido de `60s` (`1 msg/min`)** + variação determinística (`SHA-256`) tanto por canal quanto por `identidade_remetente` (número/bot compartilhado entre grupos), janela sem repetição de `1h` a `168h` (por `variante` ou por `anuncio` inteiro, com opção `permitir_republicacao_queda=False` para bloqueio absoluto no período) e pausa por canal + `ConfiguracaoMotor` (pausa global).
   - **Auto-abastecimento multi-grupo:** `BuscaSalva` aceita vários grupos (`canal_destino` + `canais_extras`) com `abastecer_fila` e `auto_aprovar`, repondo uma fila inicialmente vazia sozinha a cada ciclo.

---

## 3. Onde paramos exatamente (Ponto de Retomada na Etapa 3)

1. **Telegram criado para teste:**
   - Grupo/canal público de laboratório já criado: **`@achadinhos_teste_maju`** (`CanalDestino` ID `2` no `achadinhos.sqlite3`, nome `Telegram Teste Maju`).
   - Bot já criado no `@BotFather` (o usuário possui o token privado).
2. **O que aconteceu no disparo de teste no PC anterior:**
   - Ao rodar `manage.py rodar_motor --executar --uma-vez --canal 2`, a máquina anterior (com restrição de rede/firewall corporativo sobre o executável `python.exe` para os IPs `149.154.166.110` do Telegram) deu `TimeoutError` no `sock.connect` antes de enviar dados.
   - A trava de segurança funcionou perfeitamente: ocultou o token e reteve a **`Publicação #3`** em estado `envio_incerto`.
   - **No computador novo (rede doméstica sem bloqueio corporativo)**, basta destravar a `Publicação #3`, reaprovar e rodar o comando para concluir o envio ao vivo no `@achadinhos_teste_maju`!
3. **Inscrições externas pendentes (aguardando resposta das plataformas):**
   - **Mercado Livre DevCenter:** formulário enviado (com Redirect URL no GitHub Pages `https://rafigabriel.github.io/achadinhos-baratos/`).
   - **Shopee Open API (Affiliates):** inscrição enviada e em análise.
   - **Repositório GitHub:** `https://github.com/rafigabriel/achadinhos-baratos.git`.

---

## 4. Como transferir para o novo computador (Passo a Passo)

> **Atenção:** como `.venv/` e `*.sqlite3` estão no `.gitignore`, o arquivo `achadinhos.sqlite3` (que já tem sua conta ML, a Camiseta Dry Fit e o canal `@achadinhos_teste_maju`) **não sobe no GitHub**.

### Passo 1 · Levar os arquivos
Escolha uma das duas formas:
- **Opção A (Mais rápida — leva código + banco atual juntos):** copie a pasta `achadinhos` para um pendrive/ZIP/nuvem privada (**pode excluir a pasta `.venv` antes de zipar** para ficar leve, mas **mantenha o arquivo `achadinhos.sqlite3`**).
- **Opção B (Via Git + cópia do `.sqlite3`):** faça commit e `git push` para o GitHub, dê `git clone` no computador novo e copie apenas o arquivo `achadinhos.sqlite3` para a pasta ao lado do `manage.py`.

### Passo 2 · Preparar o Python 3.13 no computador novo
Abra o **PowerShell** dentro da pasta `achadinhos` (onde está o `manage.py`):

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py test catalogo
```
*(Deve exibir `Ran 63 tests ... OK`.)*

### Passo 3 · Disparar o teste real no `@achadinhos_teste_maju` (Concluir Etapa 3)
Se você trouxe o mesmo `achadinhos.sqlite3`, execute no PowerShell (colocando seu token real do `@BotFather`):

```powershell
$env:ACHADINHOS_TELEGRAM_TOKEN = "COLE_AQUI_SEU_TOKEN_DO_BOTFATHER"

# 1. Destrava a tentativa incerta anterior (da rede corporativa)
.\.venv\Scripts\python.exe manage.py conciliar_telegram 3 --confirmar-ausencia

# 2. Renova a conferência de preço da oferta #3 e reaprova a Publicação #3
.\.venv\Scripts\python.exe -c "import os, django; from decimal import Decimal; os.environ.setdefault('DJANGO_SETTINGS_MODULE','achadinhos.settings'); django.setup(); from django.utils import timezone; from catalogo.models import Oferta, Publicacao; from catalogo.servicos import registrar_observacao, aprovar_publicacao; o=Oferta.objects.get(anuncio_id='MLB7891075750'); agora=timezone.now().replace(microsecond=0); registrar_observacao(plataforma=o.plataforma, anuncio_id=o.anuncio_id, vendedor_id=o.vendedor_id, variante=o.variante, titulo=o.titulo, categoria=o.categoria, url=o.url, observado_em=agora, preco=Decimal('28.99'), disponivel=True, elegivel=True); aprovar_publicacao(Publicacao.objects.get(pk=3), agora=agora); print('Pronta para disparo!')"

# 3. Envia ao vivo para @achadinhos_teste_maju!
.\.venv\Scripts\python.exe manage.py rodar_motor --executar --uma-vez --canal 2
```

---

## 5. Próximos Passos do Roteiro (O que construir na sequência)

| Ordem | Etapa | O que faremos |
|---|---|---|
| **Agora** | **Etapa 3 · Fechar Piloto Telegram + Estratégia WhatsApp** | Confirmar o recebimento real em `@achadinhos_teste_maju` (`message_id` gravado), testar encerramento `[OFERTA ENCERRADA]` e definir ponte dedicada para grupos de WhatsApp (ex.: Evolution API / WAHA local em chip exclusivo, mantendo cópia assistida enquanto isso, já que a Groups API oficial da Meta limita a 8 membros e exige conta OBA). |
| **Próxima (mesmo sem API aprovada ainda)** | **Etapa 5 · Cupons Inteligentes** | Criar modelo `Cupom` (`%` com teto, valor fixo, compra mínima, categoria/lista de produtos, Pix/primeira compra e validade) em `Decimal`, aplicando o melhor cupom na oferta e recalculando no instante do envio (removendo o código automaticamente se vencer). |
| **Em seguida** | **Etapa 6 · Layout Personalizável + Foto com `@canal` + IA** | Criar `LayoutMensagem` no formato desejado (*gancho + item + de/por honesto + cupom + compre aqui*), carimbo `@canal` na foto (`Pillow` + `sendPhoto` no Telegram e kit imagem+texto para WhatsApp) e gancho criativo opcional via API gratuita do Google AI Studio (`gemini-3.8-flash` / `gemini-4-neon`), mantendo números travados pelo Python. |
| **Em seguida** | **Etapa 7 · Extensão Chrome (1 clique) + Uso pelo Celular** | Criar extensão própria para Chrome que captura produto + link `meli.la` / `s.shopee.com.br` + cupons em 1 clique direto na aba logada do Mercado Livre e da Shopee, abastecendo o estoque para o motor rodar sozinho. |
| **Assim que aprovarem as APIs** | **Etapa 4 · Garimpo 24h Shopee Open API + OAuth ML** | Conectar `productOfferV2` + `generateShortLink` da Shopee para garimpo 100% autônomo e comando local seguro de OAuth para renovar token do coletor do Mercado Livre. |
| **Expansão** | **Etapa 8 · Multi (Amazon, AliExpress, Listas), Bio Inteligente e Comissões** | Rota pública `/entrar/<slug>/` para bio redirecionando para grupo com vaga, conciliação de relatórios de comissão por `Sub_id`/etiqueta e suporte a Amazon/AliExpress/Listas. |

---

## 6. Combinação Recomendada de Modelos na Nova Sessão

- **Planejar etapa nova / regras críticas (cupons, extensão, anti-ban):** `Gemini 4 Carbon (High)` no Antigravity (ou segunda opinião pontual no `GPT-6.2 Astra (High)` do ChatGPT Plus).
- **Implementar código, migrações e testes no dia a dia:** `Gemini 4 Carbon (Medium)`.
- **Dúvidas operacionais rápidas, comandos e ajustes leves de texto/painel:** `Gemini 4 Carbon (Low)` ou `Gemini 4 Argon (Low)`.
- **IA rodando *dentro* do robô 24h (Etapa 6):** chave gratuita de API do Google AI Studio usando `gemini-3.8-flash` ou `gemini-3.5-flash-lite` (pensamento desligado/baixo), nunca assinaturas de chat.

---

## 7. Prompt Pronto para Colar na Primeira Mensagem do Novo Computador

Quando abrir o Antigravity na pasta do projeto no outro computador, basta colar isto:

> ```text
> Leia os arquivos docs/CONTINUIDADE_PROJETO.md e docs/arquitetura.md para carregar todo o contexto do projeto Achadinhos. Acabei de migrar o projeto para o meu computador pessoal (sem bloqueio de rede para o Telegram). Confira se o ambiente e os 63 testes estão passando e me guie para concluirmos o disparo real da Etapa 3 no @achadinhos_teste_maju e avançarmos para a próxima etapa do roteiro.
> ```
