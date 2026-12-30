# Motor independente e WhatsApp

## Escolher o modo de operação

| Configuração no `.env` | Comportamento |
|---|---|
| `ACHADINHOS_MOTOR_MODO=local` | O botão do Hub pode iniciar um processo do motor. |
| `ACHADINHOS_MOTOR_MODO=externo` | O operador inicia o motor separadamente. O Hub controla a pausa pelo banco e mostra o sinal de vida. |
| `ACHADINHOS_WHATSAPP_PROVEDOR=bridge` | Usa a ponte Node. No modo local, o Hub pode iniciá-la automaticamente. |
| `ACHADINHOS_WHATSAPP_PROVEDOR=evolution` | Usa uma instância já criada da Evolution API v2. A ponte Node do projeto fica fora do fluxo. |

As escolhas são independentes. Na ausência das variáveis, o Hub usa `local` e `bridge`. A configuração atual suporta uma conexão por instalação. Não há troca automática de provedor após falha.

## Atualizar uma instalação

1. Pause o motor pelo Hub e encerre os processos do painel e do motor. Confira as mensagens incertas no WhatsApp antes de mudar a conta.
2. Faça backup do banco fechado e preserve seu `.env`. Os nomes das variáveis estão em [.env.example](../.env.example).
3. Na pasta do projeto, execute `.\.venv\Scripts\python.exe manage.py migrate`. A migração 0022 preserva o histórico e a fila. Se a 0021 ainda estiver pendente, consulte o [procedimento de revisão de mensagens antigas](../README.md#atualização-da-fila-para-quem-já-usa-o-hub).
4. Mantenha os envios pausados até conferir os destinos. Para continuar com a ponte padrão, basta reiniciar o Hub.

## Testar a Evolution API

Prepare uma instância com suporte a pareamento por QR e grupos. O Hub não cria nem exclui instâncias. Prefira a credencial específica da instância. No `.env` do servidor, ajuste as linhas abaixo com os dados do seu serviço. Mantenha a chave fora do navegador e do Git.

```dotenv
ACHADINHOS_WHATSAPP_PROVEDOR=evolution
ACHADINHOS_EVOLUTION_URL=http://127.0.0.1:8080
ACHADINHOS_EVOLUTION_INSTANCIA=achadinhos
ACHADINHOS_EVOLUTION_API_KEY=
```

Use a URL base da API, sem o caminho do gerenciador. O endereço de exemplo pressupõe a API no mesmo computador. Para outro host, use HTTPS. O cliente recusa redirecionamentos. Para o nome da instância, use letras sem acento, números, ponto, hífen ou sublinhado.

1. Inicie o painel em `.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000`. Abra **Grupos**, confira se aparece **Conexão via Evolution API** e clique em **Conectar WhatsApp**. Se necessário, leia o QR em **Aparelhos conectados**.
2. Clique em **Atualizar lista de grupos**. A integração aceita grupos com identificador `@g.us`. Contatos privados, canais de notícias e comunidades ficam de fora. A consulta padrão dispensa a lista de participantes.
3. Para um grupo em que só administradores podem publicar, configure opcionalmente `ACHADINHOS_EVOLUTION_NUMERO` com o número da conta conectada, incluindo DDI e DDD, somente dígitos. Isso solicita dados de participantes ao provedor para conferir o papel do remetente. O adaptador descarta esses dados depois da conferência. Se a resposta não permitir identificar o administrador, o grupo fica indisponível.
4. Confirme a conexão dos grupos que serão usados. A confirmação exige que o grupo esteja disponível na instância e mantém os envios pausados. Na fila, revise as mensagens cujo destino mudou. Se a conta do WhatsApp mudar dentro da mesma instância, pause e confira manualmente os grupos antes de retomar. Use um nome de instância por conta.
5. Para ensaiar sem disparar, execute `.\.venv\Scripts\python.exe manage.py rodar_motor --simular --uma-vez`. A simulação avalia a fila e registra o diagnóstico. Ela não testa as credenciais nem a entrega remota. O botão de **teste** do grupo envia uma mensagem real. Use-o em destino controlado e autorizado.
6. Quando estiver pronto, ative os envios do grupo escolhido e retome a automação. Confirme o primeiro envio e a associação do link à conta de afiliado.

O cliente usa as rotas de [instância](https://github.com/evolution-foundation/evolution-api/blob/main/src/api/routes/instance.router.ts), [grupos](https://github.com/evolution-foundation/evolution-api/blob/main/src/api/routes/group.router.ts), [mensagens](https://github.com/evolution-foundation/evolution-api/blob/main/src/api/routes/sendMessage.router.ts) e [edição de texto](https://github.com/evolution-foundation/evolution-api/blob/main/src/api/routes/chat.router.ts). Os testes locais simulam o protocolo. A compatibilidade final depende da versão e do tipo da instância instalada.

## Rodar o motor externo no mesmo computador

Defina `ACHADINHOS_MOTOR_MODO=externo` no mesmo ambiente usado pelos dois processos. Reinicie o painel. Se continuar usando `bridge`, inicie separadamente `node whatsapp_bridge/server.js`. A inicialização automática da ponte fica desativada no modo externo.

**O comando a seguir é de execução real.** Confira a pausa global antes de iniciá-lo. Ao iniciar com a automação liberada, as ofertas elegíveis poderão sair imediatamente.

```powershell
.\.venv\Scripts\python.exe manage.py rodar_motor --executar --intervalo-ciclo 15
```

- Mantenha o terminal do motor aberto. Use Ctrl+C para encerrar. Um segundo motor real no mesmo banco e diretório temporário é recusado. Use o mesmo usuário do sistema e o mesmo caminho do banco nos processos.
- **Aguardando o motor externo** indica que a automação está liberada e não há sinal recente do processo. Os botões de pausa e retomada alteram o banco. O processo renova o sinal no início de cada rodada e a cada 20 segundos, inclusive durante coletas e esperas longas. O painel considera o sinal vencido depois de dois minutos.
- Enquanto os envios estão pausados, o processo continua disponível para pedidos explícitos de **Buscar agora**. Essas consultas podem acessar a loja. O Hub mantém a prévia, o teste de conexão e a ação explícita de envio imediato como operações síncronas.
- A aceitação com ID confirma a resposta do provedor. A entrega aos participantes depende do WhatsApp. Timeout, erro de servidor ou confirmação duvidosa retêm a publicação para conciliação. Confira o grupo antes de liberar uma nova tentativa.

## Acompanhar a operação contínua

A etapa 3.4 usa a migração 0028. Ao atualizar, siga o procedimento de backup e migração acima. A atualização preserva a pausa global, os horários, a fila, as reservas de envio e o histórico existente.

- **Visão geral → Histórico do motor** separa as execuções reais das simulações. Confira o horário do último sinal e os ciclos concluídos. O sinal indica que o processo está vivo. Um ciclo que permanece em andamento merece investigação mesmo com sinal recente. A presença da chave de uma integração indica configuração. Consulte a última coleta para verificar o resultado.
- **Busca automática** mostra a última busca concluída de cada fonte e o próximo passo. A falha preserva a última coleta válida. **Buscar agora** pode antecipar uma tentativa. A consulta explícita é consumida mesmo em caso de erro. As buscas locais continuam usando as ofertas cadastradas.
- **Publicações** mostra 40 itens por página e o total após os filtros. A classificação editorial se aplica aos itens da página atual. O motor continua avaliando toda a fila elegível, independentemente da página aberta.
- Para grupos manuais, **Compartilhar** revalida a oferta e abre o compartilhamento do dispositivo com o texto e o link. Se indisponível, o Hub oferece a cópia. A escolha do grupo é manual. Confira o destino antes de usar **Marcar como Enviada**. Em caso de dúvida, use **Não sei se chegou**. O item fica em **Conferir**. Espere dois minutos e verifique o grupo antes de confirmar ou liberar. Uma oferta vencida volta para revisão.

### Falhas e retomada

O Hub, o script com `-IncluirMotorLoop` e o comando usam `rodar_motor` com exclusividade por banco. O script e o Hub verificam a fila a cada 15 segundos entre ciclos. Esse intervalo não altera a cadência de envio dos grupos. O comando aceita `--intervalo-ciclo` para escolher outro intervalo.

A espera após falhas consecutivas é de 1, 2, 4, 8, 16 e depois 30 minutos. O motor respeita também o intervalo mínimo do ciclo. Cada busca e cada grupo com recusa de envio automático têm contagens próprias. Os prazos persistem após reinício. Um sucesso zera a contagem correspondente. Uma resposta incerta continua exigindo conferência humana.

O serviço contínuo tenta outro ciclo após uma falha operacional. O comando `saude_motor` sinaliza erro durante a recuperação com envios liberados. Se o processo terminar, o Compose aplica sua política de reinício. No ambiente local, reative pelo Hub ou reinicie o comando original. Uma falha de configuração ou perda da sessão de exclusividade do PostgreSQL interrompe o executor. Na próxima inicialização exclusiva, ciclos reais incompletos são marcados como falha. Reservas pendentes permanecem em conferência.

A manutenção do serviço roda ao iniciar e a cada 24 horas. Ela limpa as decisões detalhadas de ciclos concluídos há mais de 30 dias e conserva os resumos. Ciclos contínuos consecutivos sem coleta, abastecimento, avaliação ou erro na mesma hora ficam agrupados. Simulações e execuções avulsas permanecem separadas.

### Validação da etapa 3.4

O [ensaio automatizado](../catalogo/tests/test_operacao_motor.py) percorre 48 horas com relógio controlado e WhatsApp fictício. Inclui recusa, reinício, autorização após espera, resposta incerta e preço vencido. Para um piloto real, escolha um único grupo autorizado, mantenha os outros pausados e confira a mensagem, o preço e o link antes de ampliar o uso.

### Piloto privado de entrega

Em 29/12/2026 às 20h10 de Brasília, a ponte local aceitou uma única mensagem com foto, legenda e endereço direto da Shopee em um grupo com um participante. O operador confirmou uma única entrega e conferiu os três elementos. A fila real permaneceu intacta e o motor geral, os grupos e a busca continuaram pausados.

A coleta real em banco isolado registrou 16 observações na busca de produtos pet até R$ 50 e comissão mínima de 10%. O item selecionado custava a partir de R$ 11,60. A Shopee confirmou o preço e a imagem. O link de afiliado foi gerado e usado apenas na simulação de dois ciclos. O teste privado usou o endereço direto sem rastreamento de afiliado. O envio avulso não registrou uma publicação comercial no Hub.

O Gemini não forneceu uma abertura aproveitável em duas tentativas. A primeira falhou e a segunda não passou na validação de tamanho. A legenda foi revisada antes do envio. A busca também trouxe uma embalagem de plástico PET. Antes de automatizar esse grupo, convém distinguir o material de produtos para animais e validar a qualidade das aberturas.

O teste confirma a entrega privada. A atribuição de comissão, os disparos contínuos reais e a geração de texto sem revisão permanecem sem validação neste piloto. Para ofertas com comissão, consulte a [orientação da Shopee sobre identificação comercial](https://help.shopee.com.br/portal/10/article/163046-Saiba-Onde-Compartilhar-Seus-Links-de-Afiliado).

### Segundo piloto privado · etapa 3.5

Em 29/12/2026, entre 22h09 e 22h13 de Brasília, o operador confirmou o recebimento de cinco ofertas distintas no grupo privado de um participante. Cada mensagem chegou uma vez, com foto e legenda corretas. O teste avulso usou um intervalo mínimo de um minuto e registrou intervalos de 64 a 65 segundos entre confirmações. O motor geral e os grupos permaneceram pausados. A configuração normal de cadência foi preservada.

- Seis consultas à Shopee resultaram em 89 produtos distintos após a recuperação de erros de consulta. Foram escolhidos uma colcha, organizadores, toalhas, tigelas e brinquedos para cachorro. A seleção foi assistida.
- O Gemini retornou cinco aberturas válidas em cinco chamadas. Todas coincidiram com opções locais fornecidas ao modelo. Os emojis variaram, mas três aberturas começaram com “Quem”. Os títulos foram encurtados na revisão.
- Foram gerados cinco links de afiliado. Em banco isolado, o motor simulou 93 ciclos com cinco envios únicos. As mensagens reais do teste privado usaram links diretos, sem atribuição de comissão.
- A reprodução do caso do galão PET com dados simulados confirmou o descarte da embalagem. A busca real por brinquedos para cachorro também encontrou um brinquedo infantil em formato de cachorro, excluído manualmente.

Pontos a revisar antes de uma operação autônoma incluem distinguir o público do produto, variar o início das frases, encurtar os títulos com segurança e verificar as condições de divulgação comissionada. O piloto não mediu vendas ou comissões.

### Terceiro piloto privado · cartão clicável do WhatsApp

Em 29/12/2026, entre 22h40 e 22h44 de Brasília, o operador confirmou no aparelho o recebimento de cinco ofertas distintas da Shopee no grupo privado **teste achadinhos** (um participante), avaliando o resultado do novo cartão clicável como perfeito. A ponte local foi reiniciada com `whatsapp_bridge/vitrine.js` antes do ensaio. O motor geral, os grupos e a fila real permaneceram pausados e intactos.

- Oito consultas à Shopee resultaram em 28 candidatos após recuperação de erros `10000`. Foram selecionados cinco produtos de nichos distintos: boné aba curva, fone bluetooth TWS, garrafa térmica 1L, kit 4 potes herméticos e kit 3 peças de colcha casal.
- O `gemini-3.5-flash-lite` retornou cinco aberturas válidas e distintas em cinco chamadas, sem repetição de início e com alternância de emojis por produto (`🧢✨`, `🎧`, `☕`, `🍲`, `🛏️✨`). Os títulos foram mantidos da preparação automática (o do fone veio truncado pela Shopee em “À Prova”).
- Foram gerados cinco links curtos oficiais de afiliado (`s.shopee.com.br`) com `Sub_id` do grupo e marcador `piloto3`, validados previamente em simulação local contra `vitrine.js` como cartão clicável (`linkPreview`, sem envio de imagem solta para a galeria do aparelho).
- Os cinco envios foram confirmados entre `22:40:04` e `22:44:16`, com intervalos de `62,5s` a `63,4s`, sem falhas ou entregas incertas.

Limites deste piloto: todas as ofertas saíram no formato de preço mínimo da Shopee (`A partir de`), pois a API do Mercado Livre retornou HTTP 403 nas consultas de preço de anúncio; a apresentação no aparelho de preço riscado (`De: ~...~`) e linha de cupom permanece sem conferência visual ao vivo. O piloto também não mediu cliques, vendas ou atribuição de comissões, e as legendas padrão não incluem identificação comercial automática — ponto a revisar antes de divulgar links comissionados em grupos com terceiros.

## Voltar à ponte local

Pause os envios e encerre os processos. Restaure `ACHADINHOS_WHATSAPP_PROVEDOR=bridge` e `ACHADINHOS_MOTOR_MODO=local`. Reinicie o Hub, confira a conta, confirme os grupos e revise a fila. Só então retome os envios.

As instruções acima cobrem a instalação local. Para hospedar o Hub de um cliente, use o [perfil de produção](PRODUCAO.md) com o motor externo e o banco dedicado.
