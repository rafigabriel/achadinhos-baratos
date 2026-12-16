# Plano de execução da interface do Achadinhos Hub

O Hub deve permitir que a operadora organize grupos, escolha quando publicar e encontre ofertas da Shopee, do Mercado Livre e da Amazon, tanto no computador quanto no celular. Nos dois dispositivos, a primeira tela deve mostrar se os envios estão funcionando, qual oferta sai a seguir e o que precisa de atenção.

A primeira entrega deve resolver a configuração de grupos e a busca automática da Shopee. A evolução seguinte coloca as três lojas sob o botão **Ativar automação**, com uma fila comum e alternância de lojas por grupo. A origem das ofertas varia conforme o acesso de cada conta.

## Diagnóstico do Hub atual

| Área | O que existe | O que precisa mudar |
| --- | --- | --- |
| Navegação | Seis áreas no computador. A barra inferior do celular tem cinco entradas e deixa a automação de fora. | Usar os mesmos nomes e destinos principais em qualquer tela. Dar acesso direto à busca automática no celular. |
| Grupos | A conexão do WhatsApp já disponibiliza uma lista de grupos. O cadastro atual reúne identificador externo, etiqueta de rastreio, modelo da mensagem, horários e opções de envio num só formulário. No Telegram, o endereço ou identificador é informado manualmente. | Dividir em conexão, escolha do destino e programação. Acrescentar a identificação guiada do Telegram e validar permissões antes de liberar posts. |
| Programação | O Django já representa dias da semana, horários, limite diário, intervalo mínimo e pausas. O Hub mostra parte desses controles e o planejador já calcula os próximos horários possíveis. | Expor os controles mais usados com um resumo legível. Distinguir a configuração de envio da disponibilidade real do serviço em segundo plano. |
| Busca automática | No Hub, a regra Shopee é criada a partir do garimpo, com intervalo fixado em 60 minutos. O modelo já aceita vários grupos e intervalo configurável. Se o destino vier vazio, a ação escolhe o primeiro canal elegível. Ao retomar uma regra, o Hub atual liga a aprovação automática. | Criar uma tela própria para montar, testar, editar e pausar regras. Exigir grupos escolhidos explicitamente e preservar a preferência de revisão ao retomar. |
| Lojas | A Shopee já tem pesquisa e coleta recorrente. O Mercado Livre tem radar por categoria e captura pela extensão. A Amazon ainda não faz parte do modelo de lojas do catálogo. | Unificar a apresentação dos resultados e oferecer, para cada loja, apenas as ações que de fato funcionam. |
| Acesso e resultados | As rotas exigem acesso de equipe e redirecionam para o login administrativo. As métricas atuais mostram atividade de publicação e indicadores estimados. | Usar uma entrada visual do Hub com permissão própria de operação. Mostrar dados de envios como atividade. Exibir vendas e comissões recebidas quando houver dados conciliados. |

## Navegação e linguagem

| Área | Função na primeira tela | Ação principal |
| --- | --- | --- |
| Hoje | Envios feitos, próximo horário possível e pendências que pedem ação. No primeiro acesso, orientar a conexão do primeiro grupo. | Resolver a pendência mais importante ou abrir as próximas publicações. |
| Ofertas | Pesquisa por loja, resultados e opção de adicionar um produto por link. Mostrar nome, preço, loja e foto do produto. | Buscar ofertas ou abrir uma oferta para revisão. |
| Publicações | Três listas com os estados **Para revisar**, **Prontas para enviar** e **Enviadas**. Destacar situações que exigem conferência. | Revisar a próxima publicação. |
| Grupos | Lista com nome, WhatsApp ou Telegram, programação e situação do envio. | Adicionar grupo. |
| Busca automática | Lista de regras com filtros, lojas habilitadas, grupos escolhidos, modo de revisão e horário da última busca. | Criar busca automática. |

As cinco áreas têm os mesmos nomes e ações no computador e no celular. Cupons ficam em **Ofertas**, e histórico e resultados ficam acessíveis a partir de **Hoje**. Configurações técnicas ficam na área administrativa com acesso restrito. Na interface, usar **Buscar agora**, **Pausar envios**, **Editar mensagem** e **Confirmar no grupo** no lugar de nomes como “Rodar ciclo”, “Motor”, “Copy IA” e “Envio incerto”.

## Uso no computador e no celular

| Área | Computador | Celular |
| --- | --- | --- |
| Navegação e início | Menu lateral com as cinco áreas. A tela **Hoje** pode mostrar próximos envios e pendências lado a lado. | Barra inferior com as mesmas cinco áreas. Pendências aparecem primeiro, seguidas pelos próximos envios. |
| Grupos e programação | Lista de grupos com programação e situação visíveis. No cadastro, mostrar o resumo ao lado do formulário quando houver espaço. O QR do WhatsApp pode ser aberto no computador e escaneado pelo celular. | Lista em uma coluna com nome, situação e horário. Cadastro por etapas curtas, com o resumo antes de salvar. |
| Ofertas, filtros e revisão | Filtros ao lado dos resultados da busca. Na revisão de uma publicação, mostrar o editor e a prévia lado a lado. A extensão Chrome continua disponível para capturas compatíveis. | Filtros em seção expansível. Editor e prévia em sequência. A opção de colar um link fica visível para as lojas com captura compatível. |

Grupos, regras, rascunhos, aprovações e pausas são salvos no mesmo Hub. Uma publicação preparada no computador pode ser revisada e aprovada mais tarde pelo celular. Ao abrir uma tela ou executar uma ação, verificar o estado atual no servidor. Se a publicação já tiver sido aprovada ou enviada no outro dispositivo, atualizar a tela e evitar uma segunda ação. Se houver duas edições concorrentes do mesmo rascunho, avisar que existe uma versão mais recente antes de sobrescrevê-la.

## Fluxos principais

### Adicionar um grupo e escolher quando publicar

1. **Escolher o aplicativo.** A operadora seleciona WhatsApp ou Telegram.
2. **Conectar e escolher o grupo.** No WhatsApp, reaproveitar a conexão existente. Se for preciso parear, mostrar o QR e instruções curtas. Quando o Hub estiver no mesmo celular do WhatsApp, explicar como abrir o QR em outra tela. Listar os grupos por nome, permitir busca e destacar se o número pode postar. No Telegram, orientar a adição do bot, identificar o grupo por uma confirmação de uso único e mostrar o nome encontrado. Para um canal público, oferecer a opção de informar o `@nome` e validar se o bot pode publicar. [Recebimento de mensagens por bots do Telegram](https://core.telegram.org/bots/faq#what-messages-will-my-bot-get)
3. **Programar os envios.** Selecionar dias, horário inicial e final, máximo de posts por dia e intervalo mínimo, em minutos. Mostrar as lojas habilitadas e explicar quando um destino ainda precisa ser verificado para uma loja. Oferecer edição da programação depois do cadastro.
4. **Conferir e salvar.** Mostrar o nome do grupo, as lojas e a programação. Separar **Salvar grupo**, **Enviar mensagem de teste** e **Ativar envios**. O teste mostra o destino e pede uma confirmação explícita. Grupos existentes preservam suas configurações na atualização.

**Exemplo de resumo da programação**

> Segunda a sexta, das 9h às 20h  
> Até 10 posts por dia, com pelo menos 30 minutos entre eles  
> Horário de Brasília

O limite diário é um teto. O próximo horário é calculado pelo planejador existente e pode mudar quando faltam ofertas prontas, quando dois grupos compartilham o mesmo remetente ou quando há uma pausa. Se a programação atravessar a meia-noite, a tela indica o dia de término e a simulação usa a regra real de contagem do Hub. Uma janela curta que não comporta a quantidade desejada recebe uma explicação e uma ação para ajustar os horários.

### Criar uma busca automática da Shopee

1. **Escolher o que procurar.** Começar por uma palavra-chave ou sugestão de categoria. Exibir **Preço máximo** e deixar **Comissão mínima**, **Ordenar por** e **Buscar a cada** recolhidos em **Mais filtros**. A frequência da busca deve aparecer separada da frequência dos posts.
2. **Testar a busca.** Mostrar uma amostra de ofertas e os filtros aplicados, mantendo as escolhas se houver erro. A prévia consulta a Shopee sem adicionar produtos à fila nem enviar mensagens. Se vier vazia, explicar qual filtro vale revisar.
3. **Escolher os grupos.** Exibir os destinos aptos a receber ofertas da Shopee. A operadora seleciona um ou mais grupos pelo nome e pode abrir a programação de cada um.
4. **Escolher o que acontece com as ofertas.** A opção inicial é **Quero revisar antes de publicar**. A alternativa **Publicar automaticamente** depende de ativação explícita e continua sujeita ao horário, ao intervalo, à validação da oferta e à disponibilidade de cada grupo. Depois de salvar, a operadora pode editar filtros, pausar e retomar com a preferência preservada.

### Revisar uma oferta e entender o que aconteceu

Na revisão, mostrar foto sem carimbo, mensagem editável, link da loja, destino e próximo horário disponível. **Salvar rascunho**, **Aprovar para envio** e **Enviar agora** são operações distintas. **Enviar agora** informa o grupo e só fica disponível quando o envio respeitar a programação e os limites do destino. Se houver oferta vencida, falta de link ou desconexão, a tela explica o problema e oferece a ação correspondente. Quando a entrega não puder ser confirmada, orientar a conferência no grupo e manter a proteção contra duplicidade.

## Automação com as três lojas

### Um botão para publicar no ritmo escolhido

Em **Hoje**, o botão **Ativar automação** inicia a primeira busca das lojas configuradas e mantém as próximas buscas e publicações programadas. No primeiro uso, a tela confirma os grupos, as lojas, os horários e a escolha entre revisar ou publicar automaticamente. Nos usos seguintes, retoma a configuração salva. Enquanto estiver ligada, a ação vira **Pausar automação**. O painel mostra o próximo envio e o que cada loja precisa, com estados como **Buscando ofertas**, **3 ofertas prontas**, **Faltam links de afiliado** e **Sem ofertas disponíveis**.

O botão atual do Hub executa um ciclo, e a coleta remota dentro desse ciclo só consulta a Shopee. A nova ação deve manter um estado de automação no servidor e iniciar a primeira rodada em segundo plano. Um segundo clique ou uma segunda aba deve mostrar a rodada em andamento. A interface só confirma a ativação quando o processo responsável responder. Cada loja segue sua frequência de busca, e uma falha em uma fonte não impede as demais de abastecer a fila.

### Como cada loja abastece a fila

| Loja | Descoberta de produtos | Como uma oferta fica pronta |
| --- | --- | --- |
| Shopee | Usar a Open API já integrada ao Hub para buscar automaticamente por palavra-chave e filtros. | Gerar o link oficial com a conta da afiliada e a etiqueta do grupo quando aplicável. A ajuda da Shopee inclui WhatsApp e Telegram como destinos para links de afiliado. [Ajuda da Shopee sobre divulgação](https://help.shopee.com.br/portal/10/article/170264-%5BFAQ%5D%20Onde%20posso%20divulgar%20meus%20links%20de%20Afiliado%3F) |
| Mercado Livre | Usar o radar oficial de mais vendidos por categoria quando a credencial responder. Complementar com **Ofertas do dia**, produtos recomendados e listas próprias na Central de Afiliados. O computador pode usar a extensão que o Hub já tem. No celular, a operadora pode colar no Hub o link que criou no aplicativo. | O ranking vira sugestão. Para publicar um produto, usar o link gerado pelo Mercado Livre na conta da operadora e vincular ao produto certo. Quando o link faltar, mostrar **Gerar link no Mercado Livre**. Oferecer colagem de vários links já gerados, um por linha, para abastecer a fila de uma vez. [Ranking oficial](https://developers.mercadolivre.com.br/pt_br/publique-seus-anuncios-novamente/mais-vendidos-no-mercado-livre) · [Como escolher produtos](https://www.mercadolivre.com.br/l/escolha-produtos-para-recomendar) · [Como gerar links](https://www.mercadolivre.com.br/l/afiliados-primeiros-passos) |
| Amazon | Começar com **Adicionar pelo link** usando links criados no SiteStripe. Se a conta tiver acesso à **Creators API**, integrar a busca oficial e a consulta de produtos e ofertas da Amazon Brasil. | Registrar o link de associado oficial e a identificação do produto. Para conteúdo com preço, disponibilidade ou imagem, usar apenas fontes e formatos permitidos para o destino. Se o acesso à API faltar, a publicação assistida continua disponível onde o programa permitir. [Acesso à Creators API](https://associados.amazon.com.br/creatorsapi/docs/en-us/onboarding/register-for-creators-api) · [Busca de produtos](https://associados.amazon.com.br/creatorsapi/docs/en-us/migrating-to-creatorsapi-from-paapi) · [Políticas da Amazon](https://associados.amazon.com.br/help/operating/policies) |

Para o Mercado Livre, a primeira entrega automatiza a descoberta pelo radar e o agendamento das ofertas prontas. A emissão do link continua no gerador oficial da afiliada. Só adicionar emissão automática se a conta tiver acesso comprovado a uma API ou integração autorizada que gere links atribuídos a ela. O Hub também pode guardar um **link oficial de lista pública** como publicação de lista, com título e descrição próprios. O guia do Mercado Livre recomenda compartilhar essas listas em WhatsApp e Telegram. Esse fluxo funciona com o link da lista e independe de importar todos os produtos internos. [Listas de afiliados do Mercado Livre](https://www.mercadolivre.com.br/l/crie-listas)

**Descobrir produtos e poder publicá-los são etapas distintas.** O Mercado Livre tem materiais públicos com orientações diferentes para recomendações em WhatsApp e Telegram. Para produtos individuais, verificar os termos aplicáveis à conta e o destino cadastrado antes de liberar a combinação loja e grupo. O grupo fechado fica fora para o Mercado Livre. Na Amazon, a política admite links em mensagens diretas solicitadas sob condições e estabelece restrições para uso de conteúdo e distribuição via software. A modalidade de grupo precisa de confirmação específica antes de entrar no rodízio. Se um destino ficar inelegível, o Hub mantém as ofertas disponíveis para revisão e para outros destinos permitidos. [Orientações do Mercado Livre](https://www.mercadolivre.com.br/l/afiliados-aproveite-o-programa) · [Termos do programa do Mercado Livre](https://www.mercadolivre.com.br/ajuda/30228) · [Políticas da Amazon](https://associados.amazon.com.br/help/operating/policies)

### Revezamento dos posts

- Em **Grupos**, oferecer **Alternar lojas** como padrão quando houver mais de uma loja habilitada. Exemplo com três lojas aptas: 9h Shopee, 9h30 Mercado Livre, 10h Amazon. Os horários dependem da programação do grupo e da disponibilidade do remetente.
- Quando chegar a hora, selecionar a próxima loja que tenha uma oferta aprovada e válida para aquele grupo. Se o Mercado Livre estiver sem link pronto, passar para a Amazon ou a Shopee. Quando voltar a ter ofertas aptas, retomar o revezamento sem acumular posts atrasados. Se nenhuma loja tiver oferta válida, aguardar e mostrar o motivo.
- Antes de reservar o envio, conferir produto e variante, preço e estoque conforme a fonte, cupom, link do titular, destino permitido e histórico recente. Enviar pelo processo atual de reserva e confirmar o envio antes de avançar a vez da loja. Manter a vez registrada por grupo entre reinícios. Preservar a prioridade dos posts com horário explicitamente marcado.
- Na primeira versão, usar alternância simples. Se o teste revelar necessidade, acrescentar **Preferir uma loja** em opções avançadas. O limite diário e o intervalo definido pela operadora continuam valendo para o total do grupo.

## Direção visual e acessibilidade

- Usar tema claro como ponto de partida, fundo neutro, superfícies brancas, texto escuro e uma cor principal para ações. Reservar as cores de estado para mensagens que exigem interpretação. Usar rótulos de texto em todos os estados e botões, sem emojis, figurinhas, efeitos decorativos ou ícones de navegação ambíguos.
- Trabalhar com uma família tipográfica de boa leitura, corpo padrão de 16 px, espaçamento com base de 4 e 8 px e bordas discretas. Priorizar listas e formulários curtos. Usar fotos onde ajudam a escolher uma oferta. Organizar as telas em uma coluna no celular e limitar a largura dos formulários no computador.
- Projetar para teclado, leitor de tela e toque. Associar rótulos aos campos, mostrar foco visível, anunciar erros e carregamentos e devolver o foco ao fechar janelas. Adotar WCAG 2.2 AA e alvos de toque de 44 px como meta do projeto. [Diretrizes de acessibilidade do W3C](https://www.w3.org/TR/WCAG22/)
- Demonstrar cada fluxo com conteúdo realista e com estados de carregamento, lista vazia, erro, salvamento e desconexão. Evitar que a barra do celular cubra botões ou mensagens, inclusive quando o teclado estiver aberto.

## Ordem de implementação

| Etapa | Entrega | Critério para concluir |
| --- | --- | --- |
| 1. Projeto visual e protótipo | Esboços de **Hoje**, **Adicionar grupo**, **Programação** e **Nova busca automática**, com versões de celular e computador. Definir componentes, paleta, tipografia e vocabulário. | A operadora entende o que será enviado, quando e para qual grupo ao navegar pelo protótipo. |
| 2. Base do Hub e programação | Aplicar a navegação e a linguagem aos templates Django existentes. Criar a entrada para a operadora e o fluxo WhatsApp. Reaproveitar `CanalDestino` e o planejador de fila. Registrar um sinal periódico do serviço em segundo plano para distinguir atividade real de uma simulação ou envio manual. | É possível configurar, editar, pausar e retomar um grupo pelo computador e pelo celular. A previsão acompanha as regras existentes. |
| 3. Telegram e busca automática | Acrescentar a identificação e a verificação de permissões do Telegram. Conectar a tela da Shopee a `BuscaSalva` e ajustar as ações de criar, editar, testar e pausar. Salvar os destinos e a preferência de revisão de forma consistente. | Um grupo do Telegram é identificado pelo nome. Uma regra da Shopee funciona em dois grupos e conserva o modo escolhido depois de uma pausa. |
| 4. Ofertas, Mercado Livre e automação | Unificar entrada e revisão, conectar o radar do Mercado Livre à lista de sugestões, importar links de afiliado e entregar o botão **Ativar automação** com revezamento por grupo. | Com Shopee e Mercado Livre aptos no mesmo destino, a fila alterna as lojas. A falta de link de um produto não trava a fila. |
| 5. Entrada da Amazon | Adicionar catálogo e links oficiais em fluxo assistido. Integrar a Creators API depois de confirmar acesso da conta e regras de uso dos dados em cada destino. | A Amazon entra no revezamento dos destinos validados. A tela distingue ofertas adicionadas manualmente de ofertas encontradas pela API. |

Manter Django, templates e os serviços atuais de curadoria e envio. Evoluir os componentes compartilhados em `catalogo/templates/catalogo/hub/` e `catalogo/static/catalogo/hub/`. Usar `catalogo/views_hub.py` para ligar as telas às ações existentes e aos novos fluxos. A identificação de grupos do Telegram e o suporte à Amazon são entregas de integração, com validação própria.

## Validação antes de usar no dia a dia

- A operadora, sem instruções durante o teste, consegue conectar um grupo de cada aplicativo, configurar **10 posts por dia entre 9h e 20h com intervalo mínimo de 30 minutos**, ativar uma busca Shopee em modo de revisão e depois pausá-la. Repetir as tarefas principais nos dois dispositivos. Registrar onde ela hesita ou precisa de ajuda e corrigir esses pontos antes da entrega.
- Preparar uma publicação no computador e retomar a revisão no celular. Depois, pausar um grupo pelo celular e conferir a mudança no computador. Testar a tentativa de aprovar a mesma publicação em duas telas abertas.
- Conferir no navegador a 320, 390, 768, 1280 e 1440 px e nos dois dispositivos que ela usa. Validar teclado e foco no computador, toque no celular, mensagens de erro, leitura do QR em outra tela e acesso à busca automática pelas duas navegações.
- Cobrir seleção explícita de destinos, retomada sem mudança de modo, horários que cruzam a meia-noite, grupos que compartilham o remetente e queda da conexão. Simular antes do primeiro teste real e usar um grupo de teste por aplicativo.
- Verificar se os dois dispositivos acessam a mesma instalação e os mesmos dados. Como o Hub roda no computador local, validar a abertura pelo celular na rede local com login e com os serviços em execução. Mostrar o último sinal de atividade e distinguir **Envios pausados**, **Conexão perdida** e **Aguardando a próxima oferta**.
- Testar o revezamento com as três lojas aptas, uma fonte vazia, um produto com preço vencido, um destino inelegível e uma falha temporária da loja. Simular clique repetido em **Ativar automação** e reiniciar o processo com publicações pendentes para confirmar que a vez de cada grupo é preservada e que não há duplicatas.
- Manter a suíte Django passando e registrar as configurações existentes antes de alterar fluxos de cadastro ou pausa. Validar ao menos um link de teste da própria conta da operadora por loja e por tipo de destino antes de habilitar a publicação automática.

## Entrega local

A migração `0015_operacao_hub` habilita a nova interface, a permissão de operação, a programação de grupos e o revezamento. O Hub já recebe ofertas pelo link oficial da Amazon, consulta a Shopee e usa o radar do Mercado Livre com vínculo assistido de links. A busca remota da Amazon ainda depende de acesso à Creators API e da validação dos destinos. A publicação de listas públicas como um item próprio fica para uma evolução do catálogo.

O teste isolado confirmou a entrada da operadora, a criação de uma busca no celular e o início do serviço sem disparos. A conferência nos dispositivos da operadora e o primeiro envio controlado para cada aplicativo ficam na validação de uso.
