# Achadinhos Hub — revisão e plano de ação

**15 de dezembro de 2026 · Revisão original da operação local de afiliados no Brasil**

[Plano de ação](#6-plano-de-ação) · [Falhas reproduzidas](#3-falhas-reproduzidas-e-testes-que-devem-passar-após-a-correção) · [Validação realizada](#7-validação-realizada)

### Atualização da etapa 1

Os cenários R01 a R10 agora têm [testes permanentes](../catalogo/tests/test_regressoes_operacao.py). O [guia de atualização](../README.md#atualização-da-fila-para-quem-já-usa-o-hub) descreve a migração 0021 e a revisão das pendências. As [decisões de implementação](arquitetura.md#proteções-da-fila-local-após-a-revisão-de-dezembro) se aplicam à instalação local.

As seções seguintes preservam o diagnóstico original e as referências de linha anteriores à correção. Permanecem pendentes os critérios mais amplos do plano, incluindo autorização por grupo e conta, validação de integrações reais, avaliação editorial por nicho e isolamento para hospedagem on-line.

## 1. Decisão recomendada

**Priorizar a Shopee até a prévia pronta para compartilhar. Manter a entrega assistida nos grupos comuns de WhatsApp.** A primeira versão útil deve encontrar produtos adequados ao grupo, confirmar os dados comerciais, obter o link correto e preparar uma mensagem que a pessoa possa conferir em segundos. Automatizar a entrega somente para combinações de conta, loja, tipo de mensagem e destino que permitam isso.

O maior risco atual é perder o controle sobre **o que sai, para quem e com qual preço**. Em testes locais, uma oferta descartada retornou aprovada, um grupo removido continuou apto a receber uma publicação e um texto de R$ 1,00 foi liberado para um produto de R$ 100,00. Esses casos têm prioridade sobre adicionar outra loja.

O objetivo continua sendo a automação completa onde ela for permitida. Para medir o avanço, acompanhar quantas ofertas chegam prontas e corretas por grupo, quantas exigem intervenção e quantas geram comissão confirmada. Volume de mensagens sozinho é um indicador insuficiente.

### Cobertura atual por loja

| Etapa | Shopee | Mercado Livre | Amazon Brasil |
|---|---|---|---|
| Descoberta | API, termo, ordenação e paginação. Categoria usada como texto e rótulo | Radar e coleta por categoria MLB, com caminhos diferentes para obter detalhes | Entrada manual por ASIN e filtros no catálogo local |
| Preço e elegibilidade | Preço mínimo e comissão positiva da API. Estoque presumido | Preço de venda e estoque quando acessíveis. Comissão inicialmente desconhecida | Preço informado pela pessoa, obrigatório na captura, omitido no modelo padrão de mensagem |
| Link | Geração oficial por canal com Sub_id e reaproveitamento | Portal, extensão ou importação assistida de até 30 pares | URL completa com tag e conferência do ASIN na captura |
| Texto | IA opcional em estilos compatíveis | Mesmo gerador após obter dados válidos | Título e link. IA desativada nesse fluxo |
| Próximo objetivo | Piloto completo de seleção e preparação | Resolver a etapa de elegibilidade e vinculação sem perder itens entre coletas | Validar autorização de uso e canal antes de integrar dados remotos |

**O que preservar.** Identidade por loja, anúncio, vendedor e variante, histórico com mediana diária, dinheiro em `Decimal`, vigência e restrições de cupons, janelas por fuso, alternância entre lojas, reserva durável, unicidade de publicação aberta por oferta e canal, distinção entre recusa e resposta incerta. Manter Django e SQLite no uso pessoal enquanto as medições indicarem capacidade suficiente.

## 2. Limites de operação e possíveis inconformidades

As orientações abaixo são uma avaliação técnica das regras públicas consultadas nesta data. A autorização específica da conta e dos grupos permanece por verificar. Uma caixa marcada no Hub registra uma escolha do operador, sem comprovar autorização externa.

| Tema | Constatação e decisão proposta |
|---|---|
| WhatsApp | A ponte usa Baileys, sessão por QR e simulação de digitação (`whatsapp_bridge/server.js:6–10, 326–410`). As [diretrizes do WhatsApp](https://www.whatsapp.com/legal/messaging-guidelines?lang=pt_BR) restringem clientes não oficiais e o [aviso sobre automação](https://faq.whatsapp.com/5957850900902049/?category=5245250&locale=pt_BR) descreve o risco de bloqueio. Intervalos servem ao conforto do público e à cadência. Retirar promessas de proteção contra banimento e deixar a ponte fora da operação padrão. |
| Grupos oficiais | A [Groups API da Meta](https://developers.facebook.com/documentation/business-messaging/whatsapp/groups) exige Official Business Account, admite até **8 participantes**, funciona por convite e apresenta restrições de número, tipos de mensagem e edição. A documentação não sustenta a migração direta de grupos comuns grandes. Validar elegibilidade e formato promocional antes de qualquer piloto. Para grupos maiores, preparar foto, legenda e link, compartilhar manualmente no aplicativo e confirmar no Hub. |
| Permissão do público | A [política de mensagens empresariais](https://business.whatsapp.com/policy?lang=pt_BR) exige adesão e respeito à saída. Registrar finalidade do grupo, forma de adesão, autorização de publicação, como sair e data da última verificação. A permissão técnica de administrador sozinha não demonstra interesse em ofertas. Evitar armazenar listas de participantes sem necessidade. |
| Identificação comercial | As migrações 0013 e 0014 e os testes de curadoria retiram ou verificam a ausência dos avisos. A [Shopee exige identificação publicitária](https://help.shopee.com.br/portal/10/article/163046-Saiba-Onde-Compartilhar-Seus-Links-de-Afiliado). Os [arts. 36 e 37 do CDC](https://www.planalto.gov.br/ccivil_03/leis/l8078compilado.htm) tratam de identificação e publicidade enganosa. Propor uma linha visível no início como **Publicidade · Link de afiliado. Posso receber comissão pela compra.** Aplicar também ao copiar, editar e reenviar. Conferir as mídias cadastradas segundo os [termos da Shopee](https://help.shopee.com.br/portal/10/article/124094?seo=1). |
| Mercado Livre | O [guia de listas](https://www.mercadolivre.com.br/l/crie-listas) menciona compartilhamento em grupos. Há [páginas excluídas da geração de links](https://www.mercadolivre.com.br/l/afiliados-gerar-link), inclusive categoria e ranking. Não consegui validar a íntegra dos termos específicos de produtos individuais em grupos. Manter a restrição local a destinos públicos até conferir modalidade, mídia e conta. O sinalizador `publico` é autodeclarado no WhatsApp. |
| Amazon | As [políticas brasileiras](https://associados.amazon.com.br/help/operating/policies) admitem mensagens diretas solicitadas sob condições e restringem uso de conteúdo, preços e rastreamento. Isso não confirma autorização geral para grupos. Manter o envio a grupos bloqueado até validação. Atender à [identificação junto aos links e à conta](https://associados.amazon.com.br/help/node/topic/GPXFHVYZMTGPUMPE) e ao [contrato vigente](https://associados.amazon.com.br/help/operating/agreement). Validar direitos de imagem, armazenamento e eventual processamento por IA antes de ampliar o modelo atual. |

## 3. Falhas reproduzidas e testes que devem passar após a correção

Cenários com banco SQLite em memória, contas e produtos fictícios, conexões de saída e subprocessos bloqueados. Quando necessário, a resposta do fornecedor foi simulada. **Pronta** significa que o planejador autorizou a tentativa. Nenhuma mensagem real foi enviada. Os números de linha são da cópia de trabalho revisada.

| ID | Como reproduzir e resultado observado | Critério de aceitação |
|---|---|---|
| R01 | Na captura com dois canais Shopee compatíveis, informar `canais_ids=[]` e aprovação direta. Os dois receberam publicações aprovadas. A extensão marca todos os compatíveis ao abrir. `extensao_chrome/popup.js:309–327, 433–451`, `catalogo/captura.py:461–493, 566`. | Sem destino explícito, nenhuma publicação ou aprovação. Seleção em massa exige ação deliberada, resumo e confirmação. Rejeitar valores ambíguos de aprovação. |
| R02 | Criar rascunho manual em revisão com link e executar abastecimento de uma busca automática coincidente. O rascunho foi aprovado sem origem de busca. Descartá-lo e abastecer novamente criou uma nova aprovação. `catalogo/motor.py:616–653`, `catalogo/servicos.py:1159–1173`. | Aprovação automática somente para itens da própria regra, sem veto ou revisão humana pendente. Descarte bloqueia a mesma oferta no grupo até liberação ou condição expressa de retorno. |
| R03 | Aprovar item originado por busca e pausá-la. Em outro cenário, trocar o destino da busca de A para B. A publicação para A continuou pronta. `catalogo/views_hub.py:569–575, 1353–1368`, `catalogo/curadoria.py:506–512, 568–584`. | Reter pendências da regra pausada e exigir confirmação ao mudar destinos. Nenhum novo envio ao destino retirado. Separar “parar de buscar” de “pausar também os envios” se ambos forem necessários. |
| R04 | Aprovar produto de R$ 100,00 com texto livre de R$ 1,00 e o link vinculado. O plano liberou o envio. `catalogo/models.py:1348–1362`, `catalogo/servicos.py:589–629`. | Conteúdo comercial calculado no servidor e protegido contra edição divergente. Comparar preço, cupom, URL exata, variante e identificação antes de aprovar, copiar ou publicar. |
| R05 | No Estúdio, selecionar “Sem cupom” com cupom de 10% ativo. O cálculo voltou a R$ 90,00 sobre R$ 100,00. Em publicação já enviada, a regeneração devolveu erro 400 e mesmo assim gravou um novo preço anterior de R$ 200,00. `catalogo/views_hub.py:997–1038`, `catalogo/cupons.py:138–189`. | Persistir a escolha automático, sem cupom ou específico. Recusar cupom inválido sem substituição silenciosa. Prévia não altera observação histórica, canal ou publicação. Erro deixa tudo intacto. |
| R06 | Liberar uma reserva um segundo após seu início foi aceito. Em transporte simulado com liberação durante a chamada, o motor registrou “enviada”, mas o item ficou aprovado, sem ID e pronto novamente. Após vencimento, outra liberação deixou o item em revisão com reserva ainda preenchida. `catalogo/servicos.py:632–667, 1045–1095`, `catalogo/motor.py:1114–1128, 1198–1229`. | Separar tentativa em curso de resultado incerto. Impedir conciliação durante envio e tratar reserva divergente como conflito. Só liberar após conferência de ausência. Nenhum estado incoerente, segundo disparo ou sucesso fictício. |
| R07 | No Estúdio, pedir “Enviar agora” para item em revisão com grupo pausado. A resposta foi erro 400, mas a oferta permaneceu aprovada para depois. `catalogo/views_hub.py:1071–1088, 1255–1259`. | Envio imediato recusado mantém a decisão anterior. Agendamento posterior exige escolha clara. Exibir se houve envio, retenção ou agendamento. |
| R08 | Duas coletas simuladas da mesma busca Shopee, com itens diferentes e seis minutos de intervalo. A primeira oferta vigente voltou para revisão só porque saiu do lote mais recente. `catalogo/models.py:1110–1127`, `catalogo/curadoria.py:568–583`. | Separar descoberta de revalidação. Ausência em outra página não prova descumprimento de filtro. Revalidar a oferta individual por fonte permitida ou pedir conferência se faltarem dados. |
| R09 | Simular o motor com dois candidatos, estilo de oferta, IA ativa e chave fictícia acionou duas tentativas de consulta ao Gemini, interceptadas no teste. O banco reverteu a fila. `catalogo/motor.py:1269–1276`, `catalogo/servicos.py:405–465`. | Simulação local com zero rede, custo, envio ou publicação persistida. Identificar consultas reais de prévia separadamente. |
| R10 | O validador aceitou “Cafeteira 2 L” para “Chaleira 2 L 220V” e uma frase sobre preparar café para um fone Bluetooth. Foram entradas artificiais no validador. `catalogo/apresentacao.py:250–270, 424–446`. | Bloquear troca do produto e perda de especificações essenciais. Gancho incompatível recebe alternativa factual ou revisão. |

O primeiro conjunto de regressão deve transformar R01–R10 em testes permanentes. As reproduções desta revisão foram temporárias.

## 4. O que está impedindo um garimpo confiável

### Shopee

- **Categoria, ranking e estoque.** A consulta envia `keyword` e usa a categoria digitada como rótulo. A posição na página pode virar frase de ranking de categoria. `priceMin` vira preço de uma variante chamada “padrao” e a disponibilidade é gravada como verdadeira. Separar termo, categoria oficial, posição na busca, faixa de preço e estoque verificado. Sem variante confirmada, usar “a partir de” quando comprovado e impedir associação enganosa com a foto ou o kit. Conferir os campos e as ordenações no contrato da API disponível à conta. Ver `catalogo/conectores/shopee.py:198–214, 305–342` e `catalogo/curadoria.py:130–141`.
- **Preço riscado.** A inversão de 33% sobre R$ 100,00 produziu R$ 149,25. Um percentual arredondado não comprova o preço anterior exato. O modelo ainda pode escolher a maior base entre a mediana e o preço de loja. Mostrar separadamente “preço anterior informado pela loja”, “mediana observada em 30 dias” e “sem cupom”. Omitir o “De” sem evidência da mesma variante. Ver `catalogo/curadoria.py:187–209` e `catalogo/captura.py:577–588`.
- **Seleção.** O garimpo interativo compara o preço bruto. A busca automática pode incluir cupons. A lista local volta a ordenar por menor preço e o motor corta nos primeiros 50. Usar a mesma avaliação na prévia, fila e reserva. Preservar a preferência de ordenação escolhida e explicar exclusões. Ver `catalogo/views_hub.py:747–775`, `catalogo/models.py:1098–1158` e `catalogo/motor.py:519–535, 592`.
- **Atribuição.** A geração antecipada pode pedir até 45 links por grupo para uma busca de três páginas de 15 resultados antes de filtrar a fila. O link ativo é reaproveitado mesmo em outra campanha e o Sub_id pode derivar do identificador externo do grupo. Usar identificadores opacos, rastrear o Sub_id realmente emitido e gerar apenas para finalistas. Ver `catalogo/coleta.py:153–196, 279–306` e `catalogo/models.py:572–577`.

### Mercado Livre

A coleta agenda consultas, mas grava `elegivel=None`. O formulário do Hub exige elegibilidade positiva. A importação de links muda a última observação para elegível e a próxima coleta cria outra sem confirmação. Assim, uma nova medição de preço pode interromper o fluxo mesmo com link ativo. O radar interativo também pode apresentar itens que o coletor não consegue detalhar. Ver `catalogo/coleta.py:86–101`, `catalogo/forms_hub.py:110–116`, `catalogo/servicos.py:143–151` e `catalogo/views_hub.py:1403–1425`.

Separar medição de preço, prova de elegibilidade com validade e vínculo do link. Mostrar a fila **Falta confirmar comissão ou gerar link**. Oferecer lote com identificação de vendedor e variante, erros por linha e conferência final. Um domínio aceito, uma etiqueta digitada ou uma URL diferente da original não comprovam crédito. O mesmo vale para links manuais da Shopee. Avaliar API de afiliação apenas com acesso documentado para essa conta.

O conector prioriza `client_credentials` e aceita token fixo. A variável de renovação do exemplo não é utilizada ali. Para recursos que exigem autorização do usuário, validar o [fluxo oficial do Mercado Livre](https://developers.mercadolivre.com.br/pt_br/gerenciamento-perguntas-respostas/autenticacao-e-autorizacao), com renovação e persistência segura. Distinguir token expirado, acesso negado a dados de terceiros e produto fora de catálogo. A renovação por si só não concede acesso. Ver `catalogo/conectores/mercado_livre.py:54–137, 333–379, 420`.

### Amazon

O Hub aceita uma oferta manual com ASIN e tag e a busca local funciona sobre esses registros. O selo “destino validado” é um campo booleano. A captura confere o ASIN, mas a validação geral de URL exige apenas presença da tag no domínio esperado. Vincular a tag à conta autorizada em todos os caminhos. Impedir que texto livre ou envio de mídia contornem as limitações do formato. Ver `catalogo/captura.py:559–564`, `catalogo/models.py:130–156, 386`, `catalogo/servicos.py:237–238` e `catalogo/curadoria.py:252–256`.

Se o programa autorizar o cenário, prototipar [SearchItems da Creators API](https://associados.amazon.com.br/creatorsapi/docs/en-us/api-reference/operations/search-items) para a conta e o mercado brasileiro. Isolar regras de armazenamento, preço, imagens, atualização e expiração. Verificar a restrição de rastreamento de preços antes de reutilizar o histórico geral. Na ausência de permissão, manter somente os usos assistidos autorizados.

### Texto específico para o produto

Grupos novos do Hub herdam estilo clássico e IA desativada. O formulário não oferece a configuração de IA por grupo. O Estúdio pode forçar uma sugestão em estilos compatíveis, mas a resposta `gemini_ativo` indica presença de chave. Uma falha pode resultar em frase local sem explicação. O padrão `gemini-2.5-flash` está obsoleto. Segundo o [registro oficial do Google](https://ai.google.dev/gemini-api/docs/changelog), desde 01/12/2026 as requisições são redirecionadas ao modelo 3.5 Flash-Lite com a tarifa dele. Testar o modelo explícito e os parâmetros antes de migrar. Ver `catalogo/models.py:458–495`, `catalogo/forms_hub.py:20–39`, `catalogo/apresentacao.py:466–553` e `catalogo/views_hub.py:1030–1051`.

**Proposta editorial**

1. Criar uma ficha verificável com produto, uso, variante, quantidade, dimensões, capacidade, material, voltagem e condições conhecidas. Separar texto do vendedor das instruções do modelo.
2. Definir por grupo o nicho, tom, comprimento, uso de emojis e assuntos excluídos. Pedir à IA uma frase curta baseada em um atributo da ficha. O título pode ser montado localmente para preservar o modelo.
3. Validar produto, números com suas unidades, exclusões e coerência. Evitar urgência, experiência pessoal inventada e benefícios sem fonte. Comparar com as últimas aberturas daquele grupo. Se faltar evidência, usar uma frase factual ou só o título.
4. Montar preço, condições, aviso comercial e link no servidor. Guardar a versão aprovada, a origem da frase, o modelo efetivo e o motivo de eventual substituição. Se a informação comercial mudar, reapresentar a mensagem conforme a preferência de revisão.

**Exemplo ilustrativo de prévia para um grupo de cozinha**

> **Publicidade · Link de afiliado. Posso receber comissão pela compra.**
>
> Pra quem gosta de deixar as porções da semana separadas 🍱
>
> Kit com 5 potes de 500 ml cada
>
> **R$ 44,90 no Pix** com o cupom COZINHA5  
> Sem cupom, R$ 49,90. Desconto de R$ 5,00.
>
> Ver na Shopee → [link verificado deste grupo]  
> Preço e estoque podem mudar.

Com a mesma estrutura, um fone com estojo de recarga pode abrir com “O estojo também recarrega os fones entre um uso e outro” se essa característica estiver confirmada. Uma chaleira de 220 V deve preservar a voltagem mesmo quando o título for encurtado.

## 5. Desempenho e operação contínua

### Medição repetível

Medi somente `planejar_fila_motor` com `CaptureQueriesContext`, SQLite em memória, um grupo WhatsApp fictício 24h com cota 100, uma busca local Shopee por “Chaleira”, uma observação de R$ 100,00 e um link por produto. Todas as publicações estavam aprovadas e ligadas à mesma busca. Os números incluem consultas e comandos de controle do Django. São contagens locais, sem projeção de tempo de produção.

| Publicações | Condição | Comandos SQL |
|---:|---|---:|
| 1 | Teto de R$ 110,00, sem cupom ativo | 17 |
| 10 | Mesma condição | 86 |
| 40 | Mesma condição | 326 |
| 40 | Teto de R$ 95,00, cupom de 10% ativo para toda a loja | **1.966** |

Na última medição, 1.680 consultas acessaram a tabela de cupons. Para cada diagnóstico, a busca pode percorrer todas as candidatas acima do teto, consultando cupons uma a uma. A tela Hoje planeja a fila inteira para exibir seis horários. Ver `catalogo/curadoria.py:522–571`, `catalogo/models.py:1133–1158`, `catalogo/cupons.py:150–156` e `catalogo/views_hub.py:195–198`.

**Ordem de otimização**

1. Avaliar filtros de uma oferta diretamente e carregar cupons vigentes por loja uma vez por ciclo. Buscar observações, vínculos e envios recentes em lote. Revalidar com dados atuais na reserva. Meta inicial proposta de até 100 comandos na medição de 40 itens com cupom, preservando as decisões.
2. Limitar preparação às vagas disponíveis antes do vencimento. Separar coleta, preparação de texto e despacho. O motor hoje usa o mesmo instante anterior à coleta para revalidar e registrar o envio. Atualizar o relógio na reserva e registrar o horário de confirmação separadamente. Testar virada do dia, fechamento de janela e cupom que vence durante coleta lenta. Ver `catalogo/motor.py:1261–1325`.
3. Tirar Gemini de transações de escrita do SQLite em `catalogo/servicos.py:405–465, 496–539`. Buscar dados, chamar o serviço fora da transação, gravar somente se a versão não mudou. Reutilizar frases validadas por produto, atributos, perfil e versão. Aplicar limite de custo e tempo.
4. Consolidar a execução contínua iniciada por Hub, script e comando. Uma única instância responsável, sinal de vida durante ciclos longos, reinício controlado e espera progressiva em falhas. Mostrar última coleta válida e próximo passo por fonte. Evitar repetição imediata após recusa persistente. Ver `catalogo/automacao_hub.py`, `catalogo/management/commands/rodar_motor.py:121–154` e `catalogo/motor.py:544–548, 1179–1196`.
5. Definir retenção das decisões detalhadas de cada ciclo e compactar ciclos ociosos. Medir consultas com dados maiores e analisar os planos antes de criar índices. Paginar a fila, hoje limitada aos primeiros 40 itens em `catalogo/views_hub.py:344`. Exibir total filtrado e permitir acessar o item 41.

### Proteção do ambiente e manutenção

- O script inicia o servidor de desenvolvimento em todas as interfaces com depuração ativa. Reservar o padrão para acesso local. Criar perfil explícito para celular com hosts restritos, HTTPS, cookies seguros e configuração adequada ao servidor. O diagnóstico de implantação é relevante para acesso em rede. Ver `iniciar_hub.ps1` e `achadinhos/settings.py`.
- A ponte escuta no endereço local, mas aceita operar sem token e carrega o arquivo de ambiente geral. Restringir as credenciais ao componente que as usa. Proteger sessão, QR e logs, tornar o pareamento deliberado e separar permissão de administrar integrações da permissão de revisar publicações. Ver `whatsapp_bridge/server.js:20–45, 217–236`, `catalogo/whatsapp.py:149–164` e `catalogo/views_hub.py:111–121`.
- Unificar regras de envio no Hub, painel antigo, administração e comandos. O controle móvel e o admin chamam diretamente o serviço de Telegram sem as mesmas verificações de agenda do planejador. Exigir confirmação separada para qualquer exceção intencional. Ver `catalogo/views_operacao.py:350–355`, `catalogo/admin.py:966` e `catalogo/servicos.py:737–784`.
- Evitar que a edição de um grupo redirecione publicações aprovadas para outro endereço. Validar unicidade do destino real por conta e aplicativo. Ao trocar endereço ou conta, invalidar as aprovações afetadas e rever links. Congelar o destino e o conteúdo no registro de cada tentativa.
- Manter cópia privada verificável do banco e ensaiar restauração com todos os envios impedidos. Documentar as versões suportadas e fixar dependências testadas. O README indica Python 3.13, o ambiente local usa 3.12.3 e o documento de continuidade cita 90 testes e migrações até 0012. A cópia revisada chega a 0020.

## 6. Plano de ação

**P0** cobre condições para operar com controle. **P1** entrega a primeira rotina diária completa de preparação. **P2** amplia fontes, canais e medição de retorno. A ordem abaixo é uma proposta. Os critérios numéricos são metas iniciais para validar em teste.

| Ordem | Entrega e dependência | Critério de conclusão |
|---|---|---|
| A0 · P0 | Preservar a cópia de trabalho, verificar restauração em ambiente isolado e registrar os testes R01–R10 antes das correções. Criar modo de ensaio que bloqueie integrações externas. | Instalação a partir de uma cópia limpa, migrações e suíte reproduzíveis. Testes novos demonstram cada falha. R09 corrigido. |
| A1 · P0 | Depois de A0, separar preparação, aprovação, autorização do destino e entrega. Criar matriz por loja, conta, grupo e modalidade. Estabelecer compartilhamento assistido como padrão. Fechar envio automático em destinos sem autorização confirmada e proteger o acesso local. | A pessoa pode coletar com entregas desligadas. Nenhum caminho envia a grupo não autorizado. Seleção vazia não cria itens. R01 resolvido. |
| A2 · P0 | Depois de A1, corrigir revisão humana, descarte, troca de grupo, pausa e intenção de envio imediato. Aplicar as mesmas regras no Hub, admin, extensão, celular e comandos. | R02, R03 e R07 resolvidos, inclusive com buscas sobrepostas e dois dispositivos. A confirmação de ativação no painel corresponde ao comportamento real. |
| A3 · P0 | Depois de A2, registrar tentativas com ID único, distinguir em curso, aceita pelo provedor, incerta e confirmada manualmente. Atualizar o relógio imediatamente antes da reserva. | R06 resolvido. Testes com dois trabalhadores, queda após envio, resposta tardia, expiração do cupom e reinício produzem no máximo uma tentativa ativa. Incerteza exige conferência, sem repetição automática. |
| A4 · P0 | Depois de A2, proteger os dados da mensagem, manter edição em prévia isolada, tratar os três modos de cupom, validar vínculo do link e restaurar identificação publicitária por loja. Revisar pendências antigas por nova migração, sem reescrever o histórico enviado. | R04 e R05 resolvidos. Mensagem copiada e mensagem aprovada têm os mesmos dados. Mudança material invalida a versão. Produto, preço e aviso comercial sobrevivem à edição e à troca de estilo. |
| B1 · P1 | Após A1–A4, completar a Shopee. Separar busca de revalidação, testar categoria oficial, qualidade da observação, estoque, variante e procedência do desconto. | R08 resolvido. Dois grupos, três páginas, buscas sobrepostas e itens ausentes na rodada seguinte não geram perda indevida nem duplicação. Cada exclusão informa a causa. |
| B2 · P1 | Após B1, implementar seleção por grupo e orçamento de fila. Gerar links e frases só para as melhores candidatas. Otimizar consultas e separar chamadas de rede das gravações. | Repetir o ensaio de 40 ofertas com cupom em até 100 comandos SQL. Com o mesmo conjunto de entrada, ordem e justificativas são reproduzíveis. Falha em uma loja não interrompe outras. |
| B3 · P1 | Após A4 e B1, disponibilizar perfil editorial, modelo de IA configurável, validação factual, prévia e indicação de origem da frase. | R10 resolvido. Em 50 produtos de pelo menos cinco nichos, zero divergência em dados obrigatórios e pelo menos 45 frases avaliadas como pertinentes. Medir também quantas foram substituídas por texto local. |
| B4 · P1 | Após B2 e B3, consolidar serviço contínuo, histórico de diagnóstico, paginação e fluxo de compartilhar, confirmar ou indicar dúvida. | Piloto de 48h com relógio controlado e transporte fictício, incluindo indisponibilidade, reinício e expiração. Zero envio indevido ou duplicado. Depois, piloto assistido autorizado em um único grupo. |
| C1 · P2 | Mercado Livre após A4. Conferir escopos, elegibilidade independente da medição e lote de links. | Produto novo aparece com pendência clara. Próxima coleta preserva prova ainda válida e bloqueia elegibilidade vencida. Lote com variante ambígua pede seleção. |
| C2 · P2 | Amazon após A1 e confirmação das condições da conta. Avaliar Creators API e aprovar uma política própria para conteúdo e retenção. | Busca remota e link com tag correta somente quando autorizados. Preço, imagem, IA e destinos permanecem restritos conforme a licença. Sem acesso, a interface apresenta explicitamente o limite. |
| C3 · P2 | Após B4, habilitar uma integração oficial de entrega somente se compatível com o público real. Manter o fluxo assistido disponível. | Prova de elegibilidade da conta, grupo e mensagem, teste autorizado em destino controlado, tratamento de retorno e comando de pausa. Se os grupos excederem o limite, concluir com entrega assistida. |
| C4 · P2 | Após B1, conciliar relatórios oficiais de comissão por loja, link, campanha e grupo conforme dados disponíveis. | Importar o mesmo relatório duas vezes não duplica resultados. Distinguir valor estimado, pendente, aprovado, cancelado e pago. Exibir “sem atribuição” quando o relatório não identificar o grupo. |

### Como selecionar bons achados

1. **Restrições obrigatórias.** Destino permitido, loja, categoria ou termo, termos excluídos, variante identificada, disponibilidade, janela de validade, preço final e elegibilidade. Guardar ofertas sem link na etapa de vinculação, fora da fila pronta.
2. **Preferências.** Permitir faixa de preço, economia mínima sobre a mediana, comissão percentual e estimada em reais, número de vendas, reputação, avaliação e quantidade de avaliações quando a fonte fornecer. Tratar informação ausente como desconhecida e desabilitar filtros sem suporte.
3. **Ordenação.** Priorizar afinidade com o grupo, economia comprovada, confiança nos dados, diversidade e só então retorno estimado. Permitir que a pessoa escolha outra prioridade. Evitar várias versões do mesmo anúncio e produtos quase idênticos em sequência.
4. **Explicação na prévia.** Mostrar, por exemplo, “Cozinha · dentro do teto de R$ 60 · 12% abaixo da mediana observada · 9 dias de histórico · comissão estimada de R$ 3,59”. Separar o que interessa ao operador do texto que o público recebe.
5. **Capacidade.** Calcular quantas vagas restam antes de cada oferta vencer, considerando outros grupos do mesmo remetente. Se cabem quatro posts, preparar primeiro os quatro melhores e manter alternativas em espera. Repor quando uma oferta vencer ou for descartada.

### Acompanhamento e reversão

Em **Hoje**, mostrar por grupo o próximo horário, quantas ofertas aguardam link, revisão ou confirmação, estado da coleta e motivo da última falha. Em **Métricas**, separar produtos encontrados, elegíveis, aprovados, compartilhados, aceitos pelo provedor e vendas confirmadas. Hoje a comissão média é calculada pelas observações da Shopee, inclusive repetidas, e vários agrupamentos usam todo o histórico (`catalogo/views_hub.py:635–681`). Indicar período e denominador. Acompanhar tempo de curadoria por oferta, custo de IA por texto aproveitado e comissão confirmada por publicação.

Liberar uma mudança por vez, primeiro em simulação. Se houver envio indevido, preço divergente ou incerteza em série, interromper novas reservas, manter o histórico, conferir tentativas pendentes e retomar em modo assistido. Nunca restaurar uma cópia antiga com disparos habilitados sem conciliar o que já saiu.

**Primeira execução sugerida quando solicitada** — A0 e A1, seguidas de A2–A4 antes de qualquer piloto real. Não há necessidade demonstrada de migrar de banco ou adotar serviços distribuídos nesta fase.

## 7. Validação realizada

- Base examinada em `main`, commit local `42641be`. Antes deste relatório, `git status` indicava 38 arquivos modificados e 27 novos. Entre os novos estão as migrações 0013–0020, formulários, controle do motor, interface e testes. A revisão considera a árvore local. Uma cópia somente do commit não reproduz o mesmo sistema.
- Escopo de leitura técnica abrangeu configuração, fluxos do Hub, extensão Chrome, controle móvel, caminhos administrativos, modelos e migrações, conectores, captura, links, cupons, curadoria, IA, mídia, planejamento, transporte, comandos, documentação e testes. O foco foi o percurso da oferta e as decisões que autorizam envio.
- Python 3.12.3, Django 5.2.19 e Pillow 13.0.0. `manage.py check` limpo, `makemigrations --check --dry-run` sem diferenças e `pip check` sem dependências quebradas. **112 testes Django e 3 testes Node passaram**. Verificação de sintaxe dos arquivos JavaScript externos do Hub, extensão e servidor da ponte sem erro.
- `check --deploy` apontou cinco avisos de implantação relacionados a HSTS, redirecionamento HTTPS, cookies seguros de sessão e CSRF e depuração ativa. Isso descreve a configuração de desenvolvimento, sem comprovar exposição pública.
- Os testes e ensaios usaram banco separado. Não foram aplicadas migrações no banco de operação, acionados serviços reais, testadas credenciais ou realizadas compras, disparos e consultas de comissão. A análise da interface foi feita pelo código e testes de requisição, sem ensaio visual em navegador ou celular. A aceitação real das APIs, a atribuição de vendas e a autorização de cada destino seguem pendentes.
