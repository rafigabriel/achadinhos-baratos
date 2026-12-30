# Arquitetura e evolução do projeto

## Fluxo implementado (Etapas 0, 1 e 2 + Auto-abastecimento de Fila)

1. O operador alimenta observações de anúncios por três caminhos que convergem para `registrar_observacao` em transação atômica:
   - lote JSON ([formato de importação](importacao.md));
   - **entrada assistida** no painel (`OfertaAdmin.registrar_assistida`), com extração automática de `MLB`/`MLBU` e `shop_id`/`item_id` a partir da URL original;
   - **coleta oficial do ranking do Mercado Livre** (`catalogo/conectores/mercado_livre.py`, `catalogo/coleta.py`, comando `coletar_mercado_livre` e visão `ExecucaoColetaAdmin`), com modo de simulação (`--simular`), retomada por `coleta_id` e registro de descartes.
2. O catálogo identifica a oferta por **plataforma + anúncio + vendedor + variante**. O horário da observação distingue coletas da mesma oferta. Uma reimportação idêntica preserva o histórico, e observações fora de ordem não sobrescrevem metadados mais recentes. No Mercado Livre, anúncios com múltiplas variações de mesmo preço nominal são medidos por variante, descartando automaticamente candidatos com preços divergentes não confirmados por variante.
3. O operador cadastra **Contas de afiliado** (`ContaAfiliado`) e **Canais de destino** (`CanalDestino`), definindo quais plataformas cada canal está autorizado a divulgar, fuso horário, dias ativos, janela diária (inclusive cruzando meia-noite ou 24h), limite diário, **intervalo mínimo com piso rígido de 60 segundos (`1 msg/min`)** + variação determinística por canal e por `identidade_remetente`, escopo/janela de repetição (`1h` a `168h`, por variante ou por anúncio inteiro, com opção de bloquear inclusive quedas de preço via `permitir_republicacao_queda=False`) e pausa por canal. Canais habilitados para o Mercado Livre precisam ser públicos e abertos.
4. Cada oferta recebe **Links de afiliado** (`LinkAfiliado`) vinculados a uma conta ativa da mesma loja e a um canal habilitado, registrando `url_original`, `url_afiliado`, `etiqueta`/`Sub_id`, `origem` (`portal_manual` ou `api_oficial`) e `gerado_em`. Quando uma observação coletada via API chega com `elegivel=None`, o operador pode confirmar a elegibilidade no ato de vincular o link oficial gerado no portal, sem alterar o horário original de conferência do preço.
5. A **busca salva** (`BuscaSalva`) filtra sobre a observação mais recente, aceita **múltiplos canais/grupos de destino** (`canal_destino` + `canais_extras`) e possui os controles `abastecer_fila` e `auto_aprovar`, permitindo que uma fila inicialmente vazia seja reposta automaticamente a cada ciclo do motor quando houver candidatos frescos e com link oficial ativo.
6. Na curadoria (`catalogo/curadoria.py` e `catalogo/servicos.py`), o sistema calcula a **mediana diária de 30 dias** (exigindo ao menos 7 dias distintos observados antes de anunciar queda histórica), monta a mensagem com o link oficial e os sinais verificáveis, revalida preço/estoque/elegibilidade/busca/frescor antes do disparo, aplica a **quarentena configurável por canal** (`1h` a `168h`), oferece cópia pronta para WhatsApp e publica via **Telegram Bot API** (`catalogo/telegram.py`) com reserva durável pré-envio e conciliação explícita.
7. O **motor de fila e horários** (`catalogo/motor.py`, `ConfiguracaoMotor`, `ExecucaoMotor`, comando `rodar_motor` e `ExecucaoMotorAdmin`) primeiro repõe a fila pelas buscas automáticas (`abastecer_fila_pelas_buscas`) e em seguida avalia ofertas `aprovadas` respeitando pausa global/canal, agendamento (`agendada_para`), janela de horário, cota diária local e espaçamento determinístico $\ge 60\text{s}$ por canal e por número/bot compartilhado. Em `--simular`, executa todo o percurso sobre transação revertida (`set_rollback`), projetando inclusive o auto-abastecimento de uma fila vazia sem gravar publicações; em `--executar`, reserva sob `transaction.atomic(durable=True)` impedindo duplicidade sob concorrência ou reinício.

## Organização do código

| Local | Responsabilidade |
|---|---|
| `achadinhos/settings.py` e `urls.py` | Configuração local, autenticação, idioma, validade de observações (horas ou minutos) e rota do painel. |
| `catalogo/conectores/manual.py` | Leitura e normalização de lotes JSON para Mercado Livre e Shopee. |
| `catalogo/conectores/mercado_livre.py` | Consulta autenticada ao ranking oficial `/highlights/MLB/category/...`, resolução de item/produto/vendedor, validação de variantes e `sale_price`. |
| `catalogo/coleta.py` e `admin_coleta.py` | Coordenação transacional de `ExecucaoColeta`, retomada idempotente por ID, modo simulação e interface administrativa de coleta. |
| `catalogo/motor.py` e `admin_motor.py` | Auto-abastecimento de fila vazia por buscas multi-grupo, janelas/meia-noite/fuso, cota diária, piso de 60s por canal/remetente, projeção de fila e despacho com lock durável. |
| `catalogo/management/commands/` | Comandos `importar_ofertas`, `coletar_mercado_livre`, `conciliar_telegram` e `rodar_motor`. |
| `catalogo/curadoria.py` | Mediana diária de 30 dias, geração de frases verificáveis e mensagem padrão, diagnóstico de prontidão, frescor em minutos/horas, bloqueio de data futura e quarentena estrita ou editorial por canal. |
| `catalogo/automacao_hub.py` e `servico_motor.py` | Controle pelo painel, sinal de vida, atendimento das solicitações e exclusão entre processos locais. |
| `catalogo/entregas.py` | Seleção de transporte, preparação da imagem, envio de texto, foto e testes de conexão. |
| `catalogo/whatsapp.py` e `catalogo/provedores/` | Interface comum para a ponte local e a Evolution API v2. Identidade de conexão por grupo. |
| `catalogo/telegram.py` | Cliente HTTP padrão (`urllib.request`) para `sendMessage` e `editMessageText` na Telegram Bot API, diferenciando falha definitiva (4xx) de falha incerta e ocultando o token em erros. |
| `catalogo/servicos.py` | Operações transacionais de observação, vínculo de link, curadoria, aprovação, reserva durável pré-envio, publicação (manual e Telegram), conciliação de incerteza, descarte e encerramento. |
| `catalogo/models.py` e `migrations/` | Modelos de catálogo, coletas, afiliados, publicações e motor, máquina de estados e restrições de integridade no banco. |
| `catalogo/forms.py`, `admin.py` e `templates/` | Painel administrativo de catálogo, coletas, motor, entrada assistida, links de afiliado, buscas multi-grupo e fila de curadoria. |
| `catalogo/tests/` e `catalogo/test_importacao.py` | Suíte automatizada cobrindo catálogo, conector ML, coleta, piloto, afiliados, curadoria, motor (incluindo fila vazia multi-grupo, piso 60s e repetição estrita), painel/permissões e importação. |

## Decisões arquiteturais vigentes

- **Uma operação por instalação.** A pessoa afiliada pode operar o projeto localmente ou usar um Hub hospedado com banco, domínio e integrações dedicados. Usuários de uma mesma instalação compartilham os dados do cliente.
- **Arquitetura híbrida realista por marketplace (API 24h + Extensão Chrome).** Na **Shopee**, a Open API oficial permite busca de ofertas e geração de links curtos em servidor 24h com navegador fechado. No **Mercado Livre** e na **Amazon**, como não há API pública de emissão de links curtos para qualquer conta, a operação combina **coleta/reconferência de preço** com **captura em 1 clique por Extensão Chrome** (usando a sessão autenticada do afiliado para gerar links e importar cupons periodicamente, abastecendo o estoque da fila).
- **Imutabilidade do histórico, piso de 60s e repetição controlável.** `Oferta` e `Observacao` preservam histórico por instante. `CanalDestino` impõe no banco `intervalo_minimo_segundos >= 60` e permite travar repetição por anúncio inteiro sem exceção de queda (`escopo_quarentena="anuncio"`, `permitir_republicacao_queda=False`) ou permitir republicação editorial com queda $\ge 10\%$.
- **Reserva durável pré-envio e proteção contra duplicidade.** Antes de abrir chamada externa, o envio grava `estado = envio_incerto` e `envio_reservado_em` com `transaction.atomic(durable=True)`, retendo falhas de rede/processo até conciliação explícita.

### Proteções da fila local após a revisão de dezembro

- A captura exige grupo explícito. A busca pode aprovar somente publicações novas criadas pela própria execução. O descarte mais recente para aquela oferta e canal impede reposição automática até uma nova inclusão manual.
- `consulta_shopee` guarda termo e categoria da descoberta. A lista mais recente serve ao garimpo. Para um item da fila, a revalidação usa a oferta individual, os filtros vigentes e o preço efetivo. A ausência em outra página não renova a validade da observação.
- A prévia do Estúdio é assinada pelo Django, expira em 30 minutos e vincula as opções à mensagem, ao destino e à observação. O servidor compara o corpo comercial, o produto e o link. Uma alteração de endereço depois da aprovação exige nova revisão.
- A simulação desliga o uso externo de IA no contexto da execução. As regras de título e gancho são heurísticas. A avaliação de pertinência em uma amostra por nicho continua pendente.
- A tentativa recebe UUID antes do transporte. O retorno só vale para a mesma reserva. Uma trava de arquivo no diretório temporário impede conciliação durante a chamada entre processos locais que compartilham esse diretório. Antes de usar servidores ou contêineres separados, substituir essa trava por coordenação compartilhada e testar falhas entre processos.
- Para um envio imediato, o motor aprova e reserva na mesma transação. Uma recusa no planejamento desfaz a aprovação. O admin aguarda o commit do formulário antes de chamar o motor. Resposta incerta exige conferência humana.

A migração e a recuperação das aprovações anteriores estão no [guia de atualização](../README.md#atualização-da-fila-para-quem-já-usa-o-hub).

### Separação dos serviços em 16 de dezembro de 2026

O Hub grava as decisões em banco. No modo externo, o processo iniciado por `rodar_motor` processa as buscas solicitadas e conduz o ciclo de publicação. A simulação, a edição, o teste de conexão e a entrega imediata solicitada pelo operador continuam síncronos. O envio imediato passa pelo mesmo planejamento e pela reserva durável. A lista de provedores disponíveis fica em `catalogo/whatsapp.py`. Cada adaptador implementa `ProvedorWhatsApp`. O motor recebe a confirmação ou a classificação do erro pelo serviço de entregas.

A migração 0022 registra em cada grupo a identificação da conexão aceita. A ponte padrão mantém o valor vazio por compatibilidade. Para uma instância Evolution, usa-se o resumo SHA-256 da configuração pública de roteamento, sem a chave de API. Uma troca exige confirmar novamente o grupo e revisar mensagens aprovadas para a conexão anterior. Essa identificação não verifica uma troca de conta feita dentro da mesma instância.

A [configuração operacional](MOTOR_E_WHATSAPP.md) assume um banco local, uma instalação e um diretório temporário compartilhado. O perfil de produção descrito abaixo usa PostgreSQL para coordenar os processos.

### Etapa 2.3 em 17 de dezembro de 2026

O [perfil de produção](PRODUCAO.md) dedica uma implantação completa a cada cliente. O endereço do site é fixo e o painel e o motor exigem o vínculo de cliente e domínio registrado no banco. Toda pessoa com acesso ao mesmo Hub compartilha o catálogo dessa instalação. As permissões de operador e de administrador são distintas.

O PostgreSQL coordena o processo contínuo e cada tentativa de envio por meio de travas consultivas de sessão em conexões dedicadas. O motor mantém uma sessão de controle, além da conexão de trabalho. Cada chamada de entrega em andamento mantém outra sessão apenas durante o transporte. SQLite continua com travas de arquivo. As consultas com relações opcionais travam a linha de publicação com `select_for_update(of=("self",))`.

O serviço `preparar` aplica migrações e vincula o banco antes do início dos processos. O Gunicorn serve a aplicação, o WhiteNoise serve os estáticos, o Caddy no host termina o HTTPS e o serviço `backup` grava cópias diárias. Os testes de produção cobrem autenticação, limites e bloqueio de troca indevida de instalação. A validação em contêineres está em `.github/workflows/producao.yml`.

## Roteiro de produto do Motor Pessoal 24h

O objetivo operacional é escolher uma vez as categorias, os grupos/canais, a identidade visual e os horários, e fazer os grupos receberem ofertas todos os dias com preço conferido, cupom válido recalculado no instante do envio, foto do produto e link comissionado da sua conta — tanto por garimpo recorrente via API (Shopee / ML) quanto pelo estoque abastecido em 1 clique pela extensão do Chrome.

### Onde estamos em relação às cinco referências visuais

| Referência | O que o projeto já cobre | O que falta implementar |
|---|---|---|
| 1. Publicação pronta no grupo | Layout por blocos configurável por canal (`EstiloMensagemCanal.DESTAQUE`), gancho criativo via IA com fallback determinístico, foto do produto (`Pillow` + `sendPhoto` no Telegram e kit `.jpg` + texto para WhatsApp). | Ponte opcional local em chip exclusivo para WhatsApp. |
| 2. Configurar uma vez e rodar todos os dias | `BuscaSalva` multi-grupo com `coletar_shopee_automaticamente`, `abastecer_fila` e `auto_aprovar` descobre ofertas na Shopee Open API, emite `s.shopee.com.br` com `Sub_id` por canal e despacha por dias seguidos sem ação manual (`test_shopee_etapa4.py`), somada à Extensão Chrome 1-clique para Mercado Livre (`test_etapa7_extensao_mobile_radar.py`). | Expansão para Amazon/AliExpress (Etapa 8). |
| 3. Ritmo anti-ban e não repetição | Piso rígido de `60s` + variação determinística por número/bot entre grupos, janela com meia-noite e bloqueio estrito de `1h` a `168h` por anúncio sem exceção de queda. | Concluído no motor (`test_motor.py`). |
| 4. Cupom refletido no preço | Modelo `Cupom` em `Decimal` (`%` com teto, fixo, pedido mínimo, categoria/lista de anúncios, Pix/1ª compra e vigência), recálculo obrigatório no envio (`test_cupons.py`) e captura/importação em 1 clique via Extensão Chrome (`/api/extensao/cupons/`). | Concluído. |
| 5. Captura em 1 clique + celular + redes | Extensão Chrome Manifest V3 (`extensao_chrome/`), API local protegida por `ACHADINHOS_EXTENSAO_TOKEN`, Radar Top 20 ML com auto-token `client_credentials` (`/controle/radar-ml/`) e Controle Mobile (`/controle/`). | Redes sociais (Instagram/Facebook/etc.) apenas como expansão opcional futura. |

### Marcos e critérios de aceite

| Etapa | Escopo | Critério de aceite |
|---|---|---|
| **0 a 2. Base, oferta real ML e motor de fila** *(Concluídas)* | Catálogo por variante, coleta ML, reserva durável Telegram, prova real com link `meli.la`, motor com janelas/meia-noite, piso de 60s por remetente, bloqueio estrito de 1h–7d e auto-abastecimento multi-grupo de fila vazia. | 63 testes automatizados passando, incluindo fila vazia abastecida sozinha em 2 grupos do mesmo remetente por 2 dias seguidos em ambiente simulado. |
| **3. Piloto nos canais reais (Telegram + diagnóstico WhatsApp)** *(Concluída)* | Validar envio real, pausa, reinício e encerramento em canal/grupo de Telegram do operador; definir transporte viável para grupos reais de WhatsApp sem risco ao número pessoal (mantendo cópia assistida até ativar ponte local em chip exclusivo, já que a Groups API oficial da Meta exige OBA e limita a 8 membros). | Envios reais confirmados em `@BeneBenito` (`message_id = 3` gravado), trava de 72h comprovada em ciclo subsequente, retenção `envio_incerto` e reversão limpa em erro 400 validadas, e edição ao vivo `[OFERTA ENCERRADA]` confirmada no grupo. |
| **4. Garimpo automático Shopee + coleta agendada ML** *(Concluída)* | Implementar conector da Shopee Open API (mais vendidos, maior comissão, menor preço e emissão automática de `s.shopee.com.br` com `Sub_id` do canal), comando `coletar_shopee`, visão no painel e acoplamento da coleta periódica antes de `abastecer_fila_pelas_buscas`; documentar no ML o uso de `/highlights` + `/products` junto à captura por extensão Chrome (dado o bloqueio `PolicyAgent` em `/items/` de terceiros). | Credenciais reais da Shopee Open API validadas ao vivo (`productOfferV2` + `generateShortLink`); partindo de fila e catálogo vazios, o ciclo autônomo descobre variantes, gera links por grupo e despacha por 2 dias seguidos sem ação manual (`test_shopee_etapa4.py`). |
| **5. Cupons inteligentes e recálculo no envio** *(Concluída)* | Cadastrar/importar cupons uma vez (código, loja, vigência, `%` com teto, valor fixo, pedido mínimo, categoria ou lista de produtos, Pix/primeira compra) em `Decimal`; recalcular no instante da reserva, removendo o cupom se vencer e revalidando se o preço cheio ainda atende à busca. | Em R$ 89,90, cupom de 20% anuncia **R$ 71,92** (ou **R$ 79,90** com teto de R$ 10); pedido mínimo de R$ 100 ou 1ª compra anuncia **R$ 89,90**; cupom vencido na fila recalcula sem código inválido no disparo ou retém em revisão se exceder o teto da busca (`test_cupons.py`). |
| **6. Layout por canal, foto do produto e variação por IA** *(Concluída)* | Blocos ordenáveis por canal, preparação da foto do produto (`Pillow` + `sendPhoto`/`editMessageCaption` no Telegram e download `.jpg` + texto copiável para WhatsApp) e redação variável do gancho via API Gemini opcional (`ACHADINHOS_GEMINI_API_KEY`) com dados comerciais travados pelo Python e fallback determinístico. | Prévia e mensagem entregue batem em valores, ordem e foto; `De/Por` só aparece com mediana/histórico real ou cupom vigente; alucinação de preço na IA ou falha de imagem faz fallback automático sem parar a fila (`test_etapa6_layout_foto_ia.py`). |
| **7. Extensão Chrome (1 clique) e controle pelo celular** *(Concluída)* | Extensão leve Manifest V3 (`extensao_chrome/`), endpoints `/api/extensao/` protegidos por `ACHADINHOS_EXTENSAO_TOKEN`, auto-token `client_credentials` + Radar Top 20 ML (`/controle/radar-ml/`) e Controle Mobile (`/controle/`) liberado para Wi-Fi local. | 85 testes automatizados passando: captura em 1 clique (com cupom no ML e `s.shopee.com.br` automático na Shopee), despacho posterior pelo motor com Chrome fechado respeitando validade/reconferência e controle mobile (`test_etapa7_extensao_mobile_radar.py`). |
| **8. Expansão Multi (Amazon, AliExpress, Listas), Bio inteligente e Comissões** | Suporte a Amazon, AliExpress e Listas de produtos como fonte recorrente; rota `/entrar/<slug>/` para bio encaminhando para grupo com vaga; conciliação de relatórios de comissão por etiqueta/`Sub_id`; automação opcional futura para redes sociais (Instagram/Facebook). | Cada nova loja comprova link atribuível; cupons de vitrine/lista só entram em produtos do escopo; clique na bio e ingresso confirmado são medidos separadamente; comissões batem com o portal. |

### Ensaio de aceite do ciclo diário autônomo

1. Com a fila vazia, configurar uma categoria, dois grupos/canais autorizados que compartilham o mesmo remetente, uma janela diária, `24h` sem repetir anúncio (`escopo_quarentena="anuncio"`, `permitir_republicacao_queda=False`) e layout com foto do produto. Conferir em `--simular` e ativar `abastecer_fila` + `auto_aprovar`.
2. Rodar por duas janelas em dias consecutivos com navegador e painel fechados, comprovando ofertas novas no segundo dia sem aprovação manual.
3. Verificar que o remetente espaça disparos por pelo menos `60s` + variação configurada entre os dois grupos, e que nem outra variante nem nova queda de preço furam as `24h` no mesmo grupo.
4. Forçar vencimento de cupom entre prévia e reserva (recalculando sem código inválido) e simular interrupção de rede em um envio (exigindo conciliação de `envio_incerto` antes de qualquer reenvio).
