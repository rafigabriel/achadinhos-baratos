# Garimpo, pontuação e fila por grupo · etapas 3.1 a 3.2.3

## Atualização

Com o motor e o painel parados, faça backup do banco e aplique `python manage.py migrate` no ambiente da aplicação. A migração 0024 adiciona filtros e informações de qualidade do anúncio. Ela marca observações antigas vinculadas a coletas Shopee como preços mínimos. O histórico permanece no banco. Confira as prévias antigas antes de retomar o motor, pois a mudança de dados pode exigir nova coleta e revisão.

## Como configurar

1. Em **Ofertas**, use o termo, o ID numérico de uma categoria oficial ou os dois. Os números sugeridos nos cartões vêm de `productCatIds`. Selecionar um número limpa a palavra-chave e permite pesquisar a categoria inteira. O nome de categoria do catálogo é um rótulo local.
2. Ajuste os filtros. A avaliação vai até 5. O desconto mínimo considera o percentual da loja antes do cupom. A comissão mínima é percentual. Um filtro ativo que dependa de um dado ausente exclui o item e informa a causa.
3. Confira o preço final e as condições do cupom. O teto da prévia considera cupons elegíveis cadastrados no Hub. Nas buscas salvas, vale a preferência de considerar cupom no teto, habilitada por padrão. A reserva verifica novamente o cupom da publicação. A prévia do cartão é assinada pelo servidor e expira em cinco minutos.
4. Salve a busca, selecione os grupos e teste a amostra. A lista de ocorrências mostra recusas na coleta e no abastecimento da fila por grupo. Uma observação repetida pode ser reaproveitada em duas buscas. O mesmo produto permanece em uma única publicação aberta por grupo.

## Como usar a pontuação

Em **Busca automática → Mais filtros → Ordenar por**, selecione **Maior pontuação**. Essa é a opção inicial nas novas buscas do Hub. A migração 0025 registra essa opção no Django e preserva a escolha de cada busca existente. Na linha de comando, use `coletar_shopee --ordenacao 6`.

O Hub consulta os mais vendidos da Shopee, aplica os filtros e compara as ofertas elegíveis do lote. No garimpo interativo, a nota ordena a amostra. Na busca automática, ela compara até três páginas juntas. Em caso de empate, a ordem de descoberta é mantida. Quem preferir outra ordenação pode escolhê-la e continuar consultando as notas.

Abra **Ver critérios** no cartão, na amostra da busca ou em **Publicações** para conferir os valores usados. A nota é uma regra de priorização de 0 a 100. Uma nota 80 não significa 80% de chance de venda. Os pesos iniciais ainda precisam ser avaliados com dados reais de conversão.

| Critério | Pontos | Regra |
|---|---:|---|
| Desconto da loja | 20 | Proporcional até 40%. Se houver preço anterior explícito para a mesma opção, usa a diferença percentual. |
| Histórico | 20 | Proporcional até 25% abaixo da mediana, antes de cupons. Para mínimos do anúncio, o limite é 10 pontos. |
| Avaliação | 15 | Cresce de 3 a 5 estrelas. |
| Vendas | 12 | Soma 2 pontos ao atingir cada marca de 1, 10, 50, 100, 500 e 1.000 vendas. |
| Cupom | 10 | Proporcional à economia efetiva até 20%, incluindo o teto de desconto. |
| Comissão | 8 | Proporcional até 15% de comissão. |
| Ganho estimado | 5 | Proporcional até R$ 15 por venda, usando o preço após cupom. |
| Qualidade dos dados | 10 | Foto vale 3, estoque confirmado vale 4 e preço único vale 3. |

Cada critério é arredondado ao inteiro mais próximo. Dados ausentes não somam pontos. O histórico exige sete dias distintos nos 30 dias anteriores. Cada dia contribui com sua mediana. As séries são separadas por vendedor, anúncio, variante e tipo de preço. O histórico dos mínimos serve apenas para comparação interna, sem alegação de queda no texto do grupo.

O motor recalcula as notas com os cupons aplicáveis no planejamento. Só troca a ordem das publicações automáticas aptas do mesmo grupo que usam **Maior pontuação**, respeitando horários marcados e a alternância de lojas. Os empates conservam a ordem da fila. O histórico de decisões guarda as notas e justificativas calculadas no planejamento. A pontuação não aparece na mensagem enviada ao grupo.

## Como personalizar cada grupo

Em **Grupos → Editar**, abra **Preferências de ofertas** e **Diversidade e repetição**. A migração 0026 preserva a janela e o tipo de bloqueio dos grupos existentes, deixa os novos filtros em branco e a diversidade em zero. Para grupos novos criados no Hub, a sugestão inicial é comparar os dois últimos posts e bloquear repetições por anúncio.

| Configuração | Efeito |
|---|---|
| Termos preferidos | Dão prioridade na fila automática. Outras ofertas continuam concorrendo com a mesma nota de 0 a 100. |
| Termos excluídos | Bloqueiam ofertas cujo título contenha uma das expressões. Separe os termos por vírgula. A comparação usa palavras inteiras em sequência e ignora acentos e maiúsculas. |
| Preço mínimo e máximo | Cada limite é opcional e inclui o valor informado. O cálculo considera o preço final com o cupom aplicável. |
| Ganho mínimo na Shopee | Exige um valor estimado em reais por venda, calculado sobre o preço final e a taxa de comissão. Se o grupo exigir esse valor, a falta da taxa bloqueia a oferta. |
| Diversidade | Compara de 1 a 10 posts recentes. Zero desliga a comparação. O motor intercala produtos diferentes quando há alternativas disponíveis. |
| Repetição | Bloqueia por variante ou pelo anúncio inteiro durante 1 a 168 horas. Se habilitada, a exceção exige queda de pelo menos 10% no preço final da mesma variante em relação à publicação anterior. Outra variante mais barata não comprova queda. |

As exclusões e os limites também valem para aprovações manuais. Na fila automática, o motor considera os envios recentes do grupo e as posições já planejadas. Compara o anúncio e as palavras relevantes dos títulos, ignorando, por exemplo, cores comuns e medidas. Essa comparação é aproximada. Se todas as alternativas forem parecidas, prioriza a que lembra o produto publicado há mais tempo. Nos empates, considera os termos preferidos e depois a ordem original. Só troca posições automáticas da mesma loja e do mesmo grupo, preservando escolhas manuais e agendamentos.

Para testar, configure um grupo com preferência por “cafeteira” e outro por “panela de pressão”. Em **Busca automática**, selecione os dois grupos, escolha uma categoria de cozinha e clique em **Testar busca**. Compare a ordem e os motivos de exclusão da amostra por destino. O teste consulta a Shopee sem gerar links nem enviar mensagens. A fila efetiva também depende das ofertas já pendentes e das condições verificadas antes do envio.

## Como o motor calcula as vagas

A etapa 3.2.3 entra em vigor ao reiniciar o Hub e o processo do motor com o código atualizado. Quem já aplicou a migração 0026 pode manter o banco atual. A atualização preserva publicações existentes e controla novas entradas automáticas.

1. **Descoberta.** A coleta da Shopee registra ofertas e preços. Consulta até três páginas quando há vaga ou quando o operador solicita a coleta. Sem vaga, a coleta periódica consulta uma página para atualizar o catálogo. A consulta individual continua obrigatória antes do envio de ofertas obtidas pela API.
2. **Capacidade.** A cada ciclo o motor estima horários nos próximos 15 minutos, limitados pela validade da conferência. Considera os dias e horários do grupo, fuso, cota diária, intervalo e variação, outros grupos do mesmo remetente e tentativas com resultado incerto. Publicações vigentes em revisão e aprovadas ocupam vagas. O motor preserva espaço para agendamentos. As buscas de um grupo dividem as mesmas vagas.
3. **Seleção.** O motor avalia até 50 candidatas por busca. Aplica os filtros, a repetição e as prioridades do grupo, compara as notas das buscas que usam pontuação e respeita a alternância de lojas. Se o preço, a promoção ou o cupom usado vencer antes do horário estimado, tenta outra candidata. O limite de preparação é independente do limite de disparos por ciclo.
4. **Preparação.** O motor reutiliza o link oficial ativo do destino ou solicita um link da Shopee para a oferta selecionada. Quando a emissão falha por erro da API, suspende novas solicitações de link naquele grupo durante o ciclo. Ofertas com link válido podem continuar. O texto é preparado antes da transação de escrita e pode ser reutilizado na mesma rodada para o mesmo produto, observação e estilo. Cada grupo recebe o próprio link. Alteração do produto ou estilo durante a preparação invalida o texto.
5. **Reposição.** Quando uma vaga abre, o motor volta a comparar os resultados disponíveis da busca. Uma oferta que ficou fora pode entrar se ainda estiver elegível e presente nos resultados. Os motivos aparecem em **Busca automática → Suas buscas → Última busca** nas coletas da Shopee.

Por exemplo, se restam quatro envios no dia, a janela comporta os quatro e já há uma publicação em revisão, o motor prepara até três novas ofertas. Uma publicação descartada libera espaço para o ciclo seguinte. Esse cálculo é uma previsão. O motor verifica as condições novamente antes da reserva.

No modo **Revisar antes de publicar**, um item que ainda precisa de vínculo manual pode entrar em revisão sem consumir IA externa. Para aprovar ou enviar, continua obrigatório ter o link ativo do grupo e a elegibilidade confirmada. A simulação usa apenas dados locais e não solicita links.

## O que o motor verifica

- A descoberta avança até três páginas por rodada, preserva a ordem devolvida pela Shopee e registra a página de retomada. Sair da página ou da rodada seguinte não invalida uma publicação vigente.
- A consulta de `productOfferV2` por `shopId` e `itemId` ocorre antes da reserva para envios automáticos e imediatos do Hub de itens obtidos pela API. Essa consulta não depende da palavra-chave original. Uma falha de transporte adia o envio. Anúncio ausente, comissão insuficiente, divergência comercial ou promoção expirada exigem conferência. Consulte o motivo na fila e no histórico do motor.
- O menor preço pode corresponder a outra opção do anúncio. A mensagem usa “a partir de” e avisa sobre a foto. A posição na busca não comprova liderança na categoria. Um percentual arredondado não comprova o preço anterior. Essas amostras ficam fora do histórico de queda por variante.
- Por padrão, o saldo de estoque permanece desconhecido. Se o contrato da conta expuser o campo numérico `stock` ou o booleano `isAvailable`, configure apenas o campo confirmado em `ACHADINHOS_SHOPEE_CAMPO_ESTOQUE`. Quando configurado, a coleta exige retorno positivo. Uma API que rejeite esse campo interrompe a consulta. O saldo do anúncio não confirma uma cor, tamanho ou kit específico.
- A simulação do motor continua local. O comando `coletar_shopee --simular` consulta a API real sem gravar as ofertas. Os argumentos `--categoria-shopee-id`, `--avaliacao-minima`, `--vendas-minimas` e `--desconto-minimo` também funcionam na linha de comando.

## Homologação da conta

Teste uma categoria conhecida no painel, compare os campos com o anúncio e confira os motivos de descarte. Verifique o acesso à consulta individual e a devolução da faixa de preço, vigência e categorias. Mantenha a revisão manual durante essa validação. Os testes automatizados usam respostas simuladas e não certificam a disponibilidade desses campos na conta do afiliado.

## Filtros de relevância e conciliação · etapa 3.6

- **Filtros de relevância (`catalogo/relevancia.py`):** além da distinção entre plástico PET e produtos para animais, a coleta e a curadoria bloqueiam itens infantis/de bebê em buscas voltadas a pets (sem indicação explícita de uso animal), toalhas ou lenços umedecidos em buscas por toalha de banho, e acessórios/refis iniciados por capa, película, refil ou peça de reposição quando a consulta busca o produto principal. Cada exclusão informa o motivo no diagnóstico da coleta.
- **Conciliação de conversões (`conversionReport`):** o conector em `catalogo/conectores/shopee.py` e o serviço `catalogo/conciliacao.py` importam conversões da Shopee com paginação `scrollId` e persistência idempotente em `ConversaoShopee` (migração `0029`). O cruzamento associa cada `utmContent` (`Sub_ids`) ao grupo correspondente (`sub_id_padrao`, `sub_id_shopee()` ou `LinkAfiliado.etiqueta`) e classifica entradas sem grupo identificado como **Sem atribuição**. Use o botão **Sincronizar Shopee** em **Resultados** (`/hub/metricas/`) ou o comando `.\.venv\Scripts\python.exe manage.py sincronizar_conversoes_shopee --dias 30`.
