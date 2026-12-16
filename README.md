# Achadinhos · base local

O painel reúne ofertas do Mercado Livre e da Shopee e acompanha o preço real por variante. Hoje você pode importar um lote JSON, registrar uma observação pelo painel (com extração automática de IDs da URL) ou consultar o ranking do Mercado Livre com um token de acesso. Buscas salvas podem abastecer e autoaprovar candidatas para múltiplos canais/grupos, e o motor despacha respeitando janela de horário, cota diária, piso mínimo de 60s por número/bot e janela sem repetição de 1h a 7 dias.

O objetivo final — **exclusivamente para uso próprio como afiliado** — é configurar categorias, grupos e horários uma vez e operar tanto o ciclo 24h via API (Shopee e Mercado Livre) quanto a captura rápida em 1 clique por extensão do Chrome, com cálculo automático de cupons no envio e foto do produto. [Roteiro de produto do motor](docs/arquitetura.md#roteiro-de-produto-do-motor-pessoal-24h)

## Atualização da fila para quem já usa o Hub

1. Pare o motor e o painel. Faça uma cópia do banco configurado em `ACHADINHOS_DB` e guarde-a até conferir a atualização.
2. Execute `.\.venv\Scripts\python.exe manage.py migrate`. A migração `0021_protecoes_da_fila` devolve para **Em revisão** as aprovações antigas sem reserva, horário de publicação ou ID externo. Preserva o histórico e as tentativas incertas. Reverter a migração não restaura as aprovações automaticamente.
3. Recarregue a extensão em `chrome://extensions` e reinicie o painel. Antes de retomar o motor, confira os grupos. Para reaproveitar cada mensagem antiga, use **Editar mensagem → Sugerir outro texto**, revise os valores e o link, depois aprove. No admin, use **Regerar mensagem padrão**.

O [guia do painel](docs/painel.md) detalha o envio imediato, a seleção de cupons e a recuperação de envios incertos.

## Primeiro uso no Windows

Use Python 3.13 e PowerShell. Abra o terminal **na pasta deste README**, onde está o arquivo `manage.py`. A instalação das dependências requer internet. Depois dela, o painel e a demonstração funcionam localmente.

### 1. Preparar o ambiente

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py createsuperuser
```

O último comando pede nome de usuário, e-mail e senha para seu acesso ao painel. A senha fica oculta durante a digitação. Os comandos deste guia chamam o Python do ambiente diretamente e funcionam com a ativação de scripts do PowerShell desabilitada. Se você já tinha um banco local de uma versão anterior, execute `.\.venv\Scripts\python.exe manage.py migrate` antes de iniciar o painel.

Se o Windows não localizar `py`, use `python -m venv .venv` com o Python 3.13 no PATH. Em instalações do gerenciador Python na pasta do usuário, outra opção para o primeiro comando é:

```powershell
& "$env:LOCALAPPDATA\Python\pythoncore-3.13-64\python.exe" -m venv .venv
```

### 2. Abrir o painel com duas ofertas de exemplo

```powershell
.\.venv\Scripts\python.exe manage.py importar_ofertas exemplos/ofertas.json --simular
.\.venv\Scripts\python.exe manage.py importar_ofertas exemplos/ofertas.json
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
```

Em um banco vazio, o importador grava **duas ofertas e três observações**. Deixe o terminal aberto, acesse o [painel no seu computador](http://127.0.0.1:8000/admin/) e entre com o usuário criado no passo anterior.

### 3. Obter o primeiro resultado ponta a ponta

1. Em **Ofertas**, encontre a chaleira e abra **Ver observações**. Compare os dois preços e as posições no ranking. Use **Registrar observação** no topo (ou **Nova observação** na linha) quando quiser lançar uma conferência direto pelo painel.
2. Cadastre sua **Conta de afiliado** e um **Canal de destino** (mesmo que o canal no Telegram ou WhatsApp ainda esteja em preparação, deixando o endereço externo em branco) e marque quais lojas estão autorizadas nele.
3. Em **Buscas salvas**, crie **Cozinha até R$ 100**, escolha o canal padrão, informe a categoria `Casa e cozinha`, o preço máximo `100` e marque **Apenas disponíveis**. Salve e abra **Ver resultados**.
4. Na linha da chaleira, clique em **Nova observação** se quiser registrar uma conferência recente (o envio exige preço conferido nas últimas 6 horas), clique em **Vincular link** para informar o link oficial da sua conta e, em seguida, clique em **Enviar à curadoria**.
5. Na tela da **Publicação**, confira o diagnóstico (estoque, elegibilidade, mediana de 30 dias e quarentena de 72h), clique em **Aprovar publicação**, use **Copiar mensagem** para o WhatsApp ou **Publicar no Telegram** (quando o bot estiver configurado).
6. Para encerrar, pressione `Ctrl+C` no terminal. Na próxima sessão, execute apenas o comando `runserver`.

## Usar com ofertas próprias

Para usar o WhatsApp, instale o Node.js e rode `npm ci --prefix whatsapp_bridge` na raiz do projeto uma vez. Tanto `manage.py runserver` quanto `iniciar_hub.ps1` iniciam a ponte local automaticamente ou reaproveitam a que já estiver rodando. Se a ponte falhar, o terminal avisa e o Hub continua disponível.

Abra [o Achadinhos Hub](http://127.0.0.1:8000/hub/). Em **Grupos**, conecte o WhatsApp ou confirme um grupo do Telegram e escolha os dias, horários, limite de posts e intervalo. Um grupo novo começa pausado. Em **Busca automática**, salve os filtros e escolha os grupos e se as ofertas passam por revisão. Em **Hoje**, use **Ativar automação** quando os destinos estiverem prontos. O computador que roda o Hub deve permanecer ligado para continuar os envios.

Uma conta comum do Django com a permissão **Pode operar o Achadinhos Hub** pode usar o Hub. Para acessar pelo celular na mesma rede, inicie o Hub com `iniciar_hub.ps1`, inclua o endereço local do computador em `ACHADINHOS_ALLOWED_HOSTS` e abra `/hub/` nesse endereço. Os dois dispositivos compartilham as mesmas configurações e a mesma fila.

Você pode lançar ofertas reais direto pelo botão **Registrar observação** descrito no [guia do painel](docs/painel.md) ou usar lotes em arquivo conforme o [guia de importação](docs/importacao.md). O [guia do painel](docs/painel.md) cobre contas de afiliado, canais de destino, geração assistida de links, fila de curadoria, envio ao Telegram/WhatsApp e permissões de equipe. A [arquitetura e o roteiro de evolução](docs/arquitetura.md) explicam a identidade das ofertas, a mediana de 30 dias, as travas de publicação e onde conectar as futuras APIs.

Os guias também mostram comandos abreviados com `python`. No Windows, você pode sempre substituí-lo por `.\.venv\Scripts\python.exe`. No Linux ou macOS, crie o ambiente com `python3.13 -m venv .venv` e use `.venv/bin/python` nos mesmos comandos.

## Banco local e cópia de segurança

O banco padrão é `achadinhos.sqlite3`, ao lado de `manage.py`. Ele contém o catálogo, as buscas, os links, a fila de publicações e os usuários. Para começar um catálogo real separado do exemplo, escolha **um arquivo novo** antes de migrar, criar o usuário e importar. Use o mesmo valor em todos os terminais que acessarem esse catálogo.

```powershell
$env:ACHADINHOS_DB = Join-Path $PWD "catalogo-real.sqlite3"
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py createsuperuser
```

Para voltar ao banco padrão, remova a variável da sessão com `Remove-Item Env:ACHADINHOS_DB`. Para fazer backup, encerre o servidor e todas as importações normalmente e copie o arquivo do banco fechado para um local privado. Para verificar a cópia, aponte `ACHADINHOS_DB` para ela, inicie o painel e confira o histórico. Preserve o arquivo original.

## Diagnóstico e testes

```powershell
.\.venv\Scripts\python.exe manage.py check
.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run
.\.venv\Scripts\python.exe manage.py test catalogo
```

A suíte usa um banco de teste separado e cobre ingestão, filtros, afiliados, curadoria, quarentena de 72h, Telegram simulado, permissões do painel e reversão de lotes. Se o painel indicar tabela ausente, confira qual banco está selecionado e rode `migrate`. Se a porta estiver ocupada, use `runserver 127.0.0.1:8001` e abra o endereço com essa porta.

## Ambiente, APIs e manutenção

Esta configuração é para uma estação local, com Django em modo de desenvolvimento e horário de exibição de São Paulo. A chave de sessão é aleatória por processo. Após reiniciar o servidor, pode ser necessário fazer login novamente. Para manter sessões entre reinícios, forneça uma chave aleatória privada e estável na variável `ACHADINHOS_SECRET_KEY`.

A validade padrão de uma conferência de preço antes do envio é de 6 horas (`ACHADINHOS_VALIDADE_OBSERVACAO_HORAS`), podendo também ser ajustada em minutos para ofertas relâmpago via `ACHADINHOS_VALIDADE_OBSERVACAO_MINUTOS`.

Quando criar o seu bot no `@BotFather` e/ou obtiver o token de acesso do Mercado Livre, defina as credenciais apenas em variáveis de ambiente na sessão do PowerShell antes de operar:

```powershell
$env:ACHADINHOS_TELEGRAM_TOKEN = "000000000:SEU_TOKEN_PRIVADO"
$env:ACHADINHOS_ML_ACCESS_TOKEN = "SEU_ACCESS_TOKEN_ML"
.\.venv\Scripts\python.exe manage.py coletar_mercado_livre --categoria MLB1574 --coleta-id piloto-01 --simular
.\.venv\Scripts\python.exe manage.py rodar_motor --simular --uma-vez
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
```

O comando `rodar_motor` exige explicitamente `--simular` (projeção segura da fila, janelas de horário, cota diária e cadência sem disparar mensagens) ou `--executar` (despacho real para canais de Telegram ativos, usado a partir do piloto da Etapa 3). Você também pode ensaiar horários específicos com `--simular --uma-vez --agora "2026-12-01T23:30:00-03:00"` ou clicar em **Simular fila agora** em **Execuções do motor** no painel.

Se uma tentativa de envio ao Telegram sofrer queda de rede ou interrupção, a publicação ficará retida como `envio_incerto` até conferência no painel ou via `.\.venv\Scripts\python.exe manage.py conciliar_telegram <id_publicacao> --confirmar-ausencia` (ou `--mensagem-id <id>`).

Ao alterar filtros, fontes, comandos ou modelos, atualize no mesmo trabalho o guia correspondente, o exemplo afetado e as instruções de migração. Registre decisões de arquitetura e o roteiro de evolução em [Arquitetura](docs/arquitetura.md).
