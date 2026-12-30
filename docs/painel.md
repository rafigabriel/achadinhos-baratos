# Operar o painel local

Com o banco migrado, o usuário administrativo criado e o servidor em execução conforme o [guia de instalação](../README.md), abra **http://127.0.0.1:8000/admin/** e entre com seu usuário e senha. Para experimentar o fluxo com dados preenchidos em lote, siga também a [importação de ofertas](importacao.md).

## Coletar categoria no Mercado Livre ou usar entrada assistida

1. **Coleta oficial por categoria (Mercado Livre):** quando o token da sua aplicação estiver definido em `ACHADINHOS_ML_ACCESS_TOKEN`, abra **Execuções de coleta** e clique em **Coletar categoria** (ou use no terminal `python manage.py coletar_mercado_livre --categoria MLB1574 --coleta-id coleta-01 --simular`).
   - Deixe **Simular sem gravar** marcado na primeira consulta para inspecionar quantas variantes novas entrariam e eventuais candidatos ignorados.
   - Desmarque a simulação para persistir a execução. Na tela da coleta concluída, use o atalho **Criar busca nesta categoria até R$ 100** para abrir uma busca salva pré-preenchida.
2. **Conferência e entrada assistida:** na seção **Ofertas**, pesquise por título, ID do anúncio, vendedor ou variante e use **Ver observações** para abrir o histórico da variante.
   - Para cadastrar manualmente um anúncio visto no navegador sem montar JSON, clique em **Registrar observação** no topo de **Ofertas** (ou **Nova observação** na linha de uma variante já cadastrada). Se você colar a URL completa do navegador (no Mercado Livre com `/up/MLBU...` e `item_id=MLB...`, ou na Shopee com `/product/<loja>/<item>` ou `-i.<loja>.<item>`), pode deixar **ID do anúncio** e **ID do vendedor** em branco que o painel extrai os identificadores e limpa fragmentos `#...` automaticamente.
   - Ao salvar pela entrada assistida, você pode clicar em **Salvar e vincular link de afiliado** para seguir direto ao cadastro do link oficial.

A edição direta de observações passadas permanece bloqueada no painel: importação JSON, coleta MLB e entrada assistida passam pelo mesmo serviço transacional para preservar o histórico.

## Conexão do WhatsApp

Em **Grupos**, confira o provedor indicado no formulário e conecte o aparelho. Ao trocar de provedor ou de instância, use **Confirmar conexão** para cada grupo. A confirmação mantém o grupo pausado. Confira a fila antes de clicar em **Ativar envios**. Consulte o [guia do motor e da Evolution API](MOTOR_E_WHATSAPP.md) para configurar o serviço e entender os grupos restritos.

## Configurar contas de afiliado, canais de destino e janelas do motor

1. Em **Contas de afiliado**, cadastre suas contas do Mercado Livre e da Shopee informando o nome e, se desejar, a etiqueta padrão ou identificador no portal.
2. Em **Canais de destino**, cadastre os canais planejados (Telegram, WhatsApp ou vitrine). Se você ainda não criou o canal no aplicativo, deixe **Endereço ou ID do canal** em branco por enquanto.
3. Marque em cada canal quais lojas ele pode receber (**Habilitado para Mercado Livre** e/ou **Habilitado para Shopee**). Conforme a regra do programa, canais habilitados para o Mercado Livre precisam ser **públicos e abertos**.
4. Na seção **Motor de horários, cadência e repetição** do canal, ajuste:
   - **Envio automático pausado** (para segurar o motor naquele canal sem bloquear vínculo de links nem curadoria) e **Identidade do remetente** (informe o mesmo nome, ex.: `@meu_bot`, nos canais que usam o mesmo bot ou número para compartilhar o espaçamento);
   - **Fuso horário**, **Dias ativos da semana**, **Operar 24 horas** ou **Abertura / Fechamento da janela** (janelas onde o fechamento é menor que a abertura, como `20:00`–`02:00`, cruzam a meia-noite automaticamente);
   - **Limite diário de envios**, **Intervalo mínimo** (mínimo de `60s` = máx. 1 msg/min por canal e por número/bot) + **Variação adicional máxima** e **Janela sem repetir oferta** (de `1h` a `168h` = 7 dias, por `variante` ou por `anuncio` inteiro, podendo desmarcar **Permitir republicar antes da janela se cair >= 10%** para impedir qualquer repetição no período).
5. Para estancar ou liberar todos os canais de uma só vez, abra **Configuração global do motor** e marque **Pausar todos os envios do motor**.

## Vincular o link oficial de afiliado

1. Na linha da oferta (em **Ofertas** ou na prévia de **Buscas salvas**), clique em **Vincular link**.
2. O topo do formulário exibe a **URL original do produto** para você abrir ou copiar na Central de Afiliados do Mercado Livre ou no portal da Shopee.
3. Gere o link oficial na sua conta (informando etiqueta no Mercado Livre ou `Sub_id` na Shopee), cole o resultado em **Link oficial de afiliado** e registre a etiqueta usada.
4. Se a última observação da oferta veio de coleta automática com elegibilidade em aberto (`elegivel` desconhecido), marque **Confirmar elegibilidade para comissão na última observação** após validar que o portal gerou o link comissionado.
5. O sistema valida se o link pertence a um domínio oficial de afiliado da mesma loja, impede colar por engano a URL crua do anúncio ou reaproveitar o link de outro anúncio, e mantém um único link ativo por combinação de **oferta + canal**. Para trocar o link ativo de um canal, marque **Substituir link ativo anterior deste canal**.

## Cadastrar cupons inteligentes (recálculo automático no envio)

1. Abra **Cupons** e clique em **Adicionar**.
2. Informe a **Identificação**, o **Código do cupom** (ex.: `CASA20`, normalizado em maiúsculas), a **Plataforma**, o **Tipo de desconto** (`Percentual (%)` com **Teto máximo** opcional ou `Valor fixo (R$)`) e o **Pedido mínimo**.
3. Escolha a **Abrangência**:
   - **Toda a loja / plataforma**;
   - **Categoria específica** (ex.: `Casa e cozinha`); ou
   - **Lista de IDs de anúncios** (cole os códigos `MLB...` ou `SH-...` separados por vírgula ou linha).
4. Se necessário, marque **Exclusivo para pagamento no Pix** (exibido junto ao cupom na mensagem) ou **Exclusivo para 1ª compra** (nunca abatido do preço principal anunciado ao grupo). Preencha **Válido até** para que o motor omita o cupom automaticamente assim que vencer — recalculando o preço cheio antes do envio e retendo em revisão se estourar o teto da busca.

## Criar e usar uma busca salva (manual ou reposição automática da fila)

1. Abra **Buscas salvas** e clique em **Adicionar**. Dê um nome que identifique a regra, como **Cozinha até R$ 100**, escolha um **Canal de destino padrão** e, se quiser alimentar vários grupos com a mesma busca, selecione também **Outros canais/grupos de destino**.
2. Para experimentar com o arquivo de demonstração, use a categoria **Casa e cozinha**, informe **100** como preço máximo e marque a opção de disponibilidade. Deixe a plataforma em branco para considerar as duas lojas.
3. Se quiser que o motor reponha sozinho uma fila vazia a partir desta busca, marque **Abastecer fila automaticamente no motor** (e opcionalmente **Autoaprovar candidatos sem pendências**, que só aprova ofertas frescas, com link oficial ativo daquele canal e fora da janela de repetição).
4. Salve. Na linha da busca, clique em **Ver resultados**. A prévia mostra o preço, o ranking, a variação de posição, a data da última coleta, a situação do **Link oficial** e o botão **Enviar à curadoria** (ou **Abrir revisão**, se já estiver na fila).

## Capturar e preparar ofertas no Hub

Escolha o grupo em cada captura. Na extensão, confira a lista antes de confirmar vários destinos. A captura entra em revisão quando você não escolhe aprovação direta. Uma busca automática preserva os rascunhos manuais e os descartes. Pausar a busca ou retirar o grupo bloqueia os envios pendentes daquela regra.

Em **Editar mensagem**, escolha o estilo e o cupom. **Automático** recalcula o melhor desconto aplicável. **Sem cupom** mantém o preço cheio. Um código específico inválido exige nova escolha. **Sugerir outro texto** gera uma prévia válida por 30 minutos e pode consultar o Gemini. O preço anterior vem da observação registrada. Ajuste a abertura opcional e confira a mensagem. Só ao salvar ou aprovar a prévia o sistema aplica as mudanças. Salvar um rascunho devolve a oferta à revisão.

**Aprovar para a fila** permite envio posterior pelo motor. **Aprovar e enviar agora** respeita pausas, horários e limites. Se o envio imediato for recusado, o item que estava em revisão continua em revisão. Em caso de dúvida sobre a entrega, confira o grupo antes de qualquer nova tentativa.

## Revisar na fila de curadoria e publicar (WhatsApp e Telegram)

1. Abra **Publicações** (ou clique em **Enviar à curadoria** a partir da prévia da busca salva).
2. No quadro **Diagnóstico da curadoria**, o painel informa:
   - horário, validade (padrão de **6 horas** em `ACHADINHOS_VALIDADE_OBSERVACAO_HORAS`, ou em minutos via `ACHADINHOS_VALIDADE_OBSERVACAO_MINUTOS`), estoque e elegibilidade confirmada na última coleta — com atalho **Registrar nova conferência de preço** caso a última observação tenha vencido;
   - quantidade de dias distintos observados nos últimos 30 dias e a **mediana diária** (só anuncia queda histórica no texto quando houver pelo menos **7 dias distintos** observados);
   - eventuais pendências que travam o envio (observação vencida ou com data futura, falta de link oficial ativo para o canal, elegibilidade não confirmada, variante sem estoque ou **quarentena de 72 horas** sem nova queda mínima de 10% — contando inclusive publicações anteriores já marcadas como expiradas).
3. Revise **Mensagem preparada**. Preserve a identificação publicitária, o produto, os preços, o cupom e o link oficial vinculado ao canal. Use **Regerar mensagem padrão** se tiver atualizado o preço ou o link da oferta.
4. Clique em **Aprovar publicação**. Se uma nova coleta registrar mudança de preço (alta ou queda), desenquadrar a oferta na busca de origem ou se a validade da conferência vencer antes do envio, o sistema atualiza a prévia e devolve automaticamente o item para **Em revisão**.
5. Para publicar:
   - **WhatsApp ou compartilhamento assistido:** clique em **Copiar mensagem**, envie pelo aplicativo e clique em **Confirmar publicação manual / WhatsApp** para registrar o horário e ativar a janela de 72h.
   - **Telegram automático:** com o `@seu_canal` preenchido no canal de destino e o token definido em `ACHADINHOS_TELEGRAM_TOKEN`, clique em **Publicar no Telegram**. O sistema grava uma reserva durável antes da chamada HTTP e salva o `message_id` confirmado para impedir envio duplicado.
   - **Recuperação de envio incerto:** se o processo for interrompido, a rede cair ou ocorrer *timeout* durante o disparo ao Telegram, a publicação fica retida em **Envio incerto (conferir no canal)**. Aguarde ao menos dois minutos e o fim da chamada. Confira visualmente o canal e, pelo painel, use **Confirmar que saiu no canal** (informando opcionalmente o `message_id`) ou **Não saiu no canal (liberar reenvio)**. Pelo terminal, você também pode usar `python manage.py conciliar_telegram <id> --mensagem-id <msg_id>` ou `--confirmar-ausencia`.
6. Quando uma promoção publicada acabar, abra a publicação e use **Marcar como expirada** (ou **Encerrar e atualizar no Telegram**, que edita a mensagem publicada acrescentando `[OFERTA ENCERRADA]`). Para recusar uma oferta ainda em análise, registre o motivo e clique em **Descartar oferta**.

## Simular a fila do motor de horários

1. Ao revisar ou aprovar uma publicação, você pode preencher opcionalmente **Não enviar antes de** (`agendada_para`). Na tela de uma publicação **Aprovada**, o quadro de diagnóstico exibe a **Previsão no motor de horários** (se está pronta para o próximo ciclo ou retida por janela fechada, limite diário, cadência, canal manual ou pausa, além de alertar se a conferência de preço vencerá antes do horário previsto).
2. Abra **Execuções do motor** e clique em **Simular fila agora** no canto superior direito (ou execute no terminal `python manage.py rodar_motor --simular --uma-vez`). O painel grava um registro auditável mostrando quantas publicações aprovadas foram avaliadas, qual ação ocorreria em cada uma, o motivo exato e o horário previsto na fila.

## Extensão Chrome 1-Clique, Radar Top 20 ML e Controle pelo Celular (Etapa 7)

1. **Token local da extensão (`.env`):** defina `ACHADINHOS_EXTENSAO_TOKEN=sua-senha-local` no arquivo `.env` da raiz.
2. **Instalar a Extensão no Chrome / Edge / Brave:**
   - Abra `chrome://extensions`, ative **Modo do desenvolvedor** e clique em **Carregar sem compactação**.
   - Selecione a pasta `extensao_chrome` do projeto.
   - Clique no ícone da extensão, toque em `⚙️`, informe o mesmo `ACHADINHOS_EXTENSAO_TOKEN` e salve.
   - Ao abrir qualquer página de produto do **Mercado Livre** ou da **Shopee**, clique na extensão: título, preço à vista, foto e categoria são lidos automaticamente. Cole seu `meli.la` (ou deixe em branco na Shopee para o servidor emitir `s.shopee.com.br` com `Sub_id` sozinho) e clique em **Capturar e Aprovar**.
3. **Radar Top 20 Mercado Livre (`/controle/radar-ml/`):** com `ACHADINHOS_ML_APP_ID` e `ACHADINHOS_ML_SECRET` no `.env`, o servidor gera e renova o token `client_credentials` em memória sozinho e lista os mais vendidos por categoria para você abrir no Chrome e capturar em 1 clique.
4. **Controle Mobile no Wi-Fi (`/controle/`):** inicie o servidor ouvindo na rede local (`.\.venv\Scripts\python.exe manage.py runserver 0.0.0.0:8000`) e acesse `http://<IP-DO-PC>:8000/controle/` pelo celular para pausar/retomar o motor ou canais, capturar ofertas rapidamente, disparar agora ou encerrar ofertas publicadas no Telegram.

## Acesso de outra pessoa da equipe

- **Consultar catálogo e prévia:** conceda visualização de **oferta**, **observação** e **busca salva**.
- **Registrar observações pelo painel:** conceda também a permissão **Pode registrar observação assistida no painel** (em Oferta).
- **Disparar coleta oficial no Mercado Livre:** conceda visualização e adição em **execução de coleta**.
- **Simular fila no painel:** conceda visualização e adição em **execução do motor**.
- **Curadoria e publicação:** conceda permissões de visualizar, adicionar e alterar **publicação** (a exclusão de ofertas já publicadas ou em envio incerto/reservado é bloqueada para preservar o histórico de auditoria e a janela de repetição).
