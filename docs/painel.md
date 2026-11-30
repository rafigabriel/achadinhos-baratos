# Operar o painel local

Com o banco migrado, o usuário administrativo criado e o servidor em execução conforme o [guia de instalação](../README.md), abra **http://127.0.0.1:8000/admin/** e entre com seu usuário e senha. Para experimentar o fluxo com dados preenchidos em lote, siga também a [importação de ofertas](importacao.md).

## Conferir ou lançar uma oferta (entrada assistida)

1. Na seção **Catálogo de achadinhos**, abra **Ofertas**. Pesquise por parte do título, ID do anúncio, vendedor ou variante. Use a lateral para restringir a plataforma ou categoria.
2. Confira o preço e a disponibilidade da última observação. Use **Ver observações** na linha da oferta para abrir o histórico da variante, da coleta mais recente para a mais antiga.
3. Para cadastrar um anúncio conferido manualmente no navegador sem montar JSON, clique em **Registrar observação** no canto superior direito de **Ofertas**. Para atualizar o preço ou o ranking de uma variante já existente, clique em **Nova observação** na linha da oferta — os dados da variante já vêm preenchidos.
4. Ao salvar pela entrada assistida, você pode clicar em **Salvar e vincular link de afiliado** para ir direto ao formulário de link oficial da oferta.

A edição direta de linhas antigas continua bloqueada no painel: tanto o importador JSON quanto a entrada assistida gravam pelo mesmo serviço transacional para preservar o histórico.

## Configurar contas de afiliado e canais de destino

1. Em **Contas de afiliado**, cadastre suas contas do Mercado Livre e da Shopee informando o nome e, se desejar, a etiqueta padrão ou identificador no portal.
2. Em **Canais de destino**, cadastre os canais planejados (Telegram, WhatsApp ou vitrine). Se você ainda não criou o canal no aplicativo, deixe **Endereço ou ID do canal** em branco por enquanto.
3. Marque em cada canal quais lojas ele pode receber (**Habilitado para Mercado Livre** e/ou **Habilitado para Shopee**). Conforme a regra do programa, canais habilitados para o Mercado Livre precisam ser **públicos e abertos**.

## Vincular o link oficial de afiliado

1. Na linha da oferta (em **Ofertas** ou na prévia de **Buscas salvas**), clique em **Vincular link**.
2. O topo do formulário exibe a **URL original do produto** para você abrir ou copiar na Central de Afiliados do Mercado Livre ou no portal da Shopee.
3. Gere o link oficial na sua conta (informando etiqueta no Mercado Livre ou `Sub_id` na Shopee), cole o resultado em **Link oficial de afiliado** e registre a etiqueta usada.
4. O sistema valida se o link pertence a um domínio oficial de afiliado da mesma loja, impede colar por engano a URL crua do anúncio ou reaproveitar o link de outro anúncio, e mantém um único link ativo por combinação de **oferta + canal**. Para trocar o link ativo de um canal, marque **Substituir link ativo anterior deste canal**.

## Criar e usar uma busca salva

1. Abra **Buscas salvas** e clique em **Adicionar**. Dê um nome que identifique a regra, como **Cozinha até R$ 100**, e escolha opcionalmente um **Canal de destino padrão** compatível com a plataforma filtrada.
2. Para experimentar com o arquivo de demonstração, use a categoria **Casa e cozinha**, informe **100** como preço máximo e marque a opção de disponibilidade. Deixe a plataforma em branco para considerar as duas lojas.
3. Salve. Na linha da busca, clique em **Ver resultados**. A prévia mostra o preço, o ranking, a variação de posição, a data da última coleta, a situação do **Link oficial** e o botão **Enviar à curadoria** (ou **Abrir revisão**, se já estiver na fila).

## Revisar na fila de curadoria e publicar (WhatsApp e Telegram)

1. Abra **Publicações** (ou clique em **Enviar à curadoria** a partir da prévia da busca salva).
2. No quadro **Diagnóstico da curadoria**, o painel informa:
   - horário, validade (padrão de **6 horas** em `ACHADINHOS_VALIDADE_OBSERVACAO_HORAS`), estoque e elegibilidade confirmada na última coleta — com atalho **Registrar nova conferência de preço** caso a última observação tenha vencido;
   - quantidade de dias distintos observados nos últimos 30 dias e a **mediana diária** (só anuncia queda histórica no texto quando houver pelo menos **7 dias distintos** observados);
   - eventuais pendências que travam o envio (preço antigo, falta de link oficial ativo para o canal, elegibilidade não confirmada, variante sem estoque ou **quarentena de 72 horas** sem nova queda mínima de 10% — contando inclusive publicações anteriores já marcadas como expiradas).
3. Revise ou ajuste **Mensagem preparada**. O sistema exige que o texto mantenha a identificação de `Publicidade` e o link oficial vinculado ao canal. Use **Regerar mensagem padrão** se tiver atualizado o preço ou o link da oferta.
4. Clique em **Aprovar publicação**. Se uma nova coleta registrar alta de preço, desenquadrar a oferta na busca de origem ou se a validade de 6 horas da conferência vencer antes do envio, o sistema atualiza a prévia e devolve automaticamente o item para **Em revisão**.
5. Para publicar:
   - **WhatsApp ou compartilhamento assistido:** clique em **Copiar mensagem**, envie pelo aplicativo e clique em **Confirmar publicação manual / WhatsApp** para registrar o horário e ativar a janela de 72h.
   - **Telegram automático:** com o `@seu_canal` preenchido no canal de destino e o token definido em `ACHADINHOS_TELEGRAM_TOKEN`, clique em **Publicar no Telegram**. O `message_id` retornado fica salvo na publicação para impedir envio duplicado.
   - **Recuperação de envio incerto:** se a rede cair ou ocorrer *timeout* após disparar ao Telegram, a publicação passa para **Envio incerto (conferir no canal)** e bloqueia reenvios automáticos. Confira o canal: se a mensagem apareceu, informe opcionalmente o `message_id` e clique em **Confirmar que saiu no canal**; se não apareceu, clique em **Não saiu no canal (liberar reenvio)**.
6. Quando uma promoção publicada acabar, abra a publicação e use **Marcar como expirada** (ou **Encerrar e atualizar no Telegram**, que edita a mensagem publicada acrescentando `[OFERTA ENCERRADA]`). Para recusar uma oferta ainda em análise, registre o motivo e clique em **Descartar oferta**.

## Acesso de outra pessoa da equipe

- **Consultar catálogo e prévia:** conceda visualização de **oferta**, **observação** e **busca salva**.
- **Registrar observações pelo painel:** conceda também a permissão **Pode registrar observação assistida no painel** (em Oferta).
- **Curadoria e publicação:** conceda permissões de visualizar, adicionar e alterar **publicação** (a exclusão de ofertas já publicadas ou em envio incerto é bloqueada para preservar o histórico de auditoria e a janela de 72h).
