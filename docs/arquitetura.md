# Arquitetura e evolução do projeto

## Fluxo implementado

1. O operador alimenta observações de anúncios por lote JSON ([formato de importação](importacao.md)) ou pela **entrada assistida** no painel (`OfertaAdmin.registrar_assistida`). Ambos os caminhos convergem para `registrar_observacao` em transação atômica.
2. O catálogo identifica a oferta por **plataforma + anúncio + vendedor + variante**. O horário da observação distingue coletas da mesma oferta. Uma reimportação idêntica preserva o histórico, e observações fora de ordem não sobrescrevem metadados mais recentes.
3. O operador cadastra **Contas de afiliado** (`ContaAfiliado`) e **Canais de destino** (`CanalDestino`), definindo quais plataformas cada canal está autorizado a divulgar. O identificador externo do canal é opcional até que o canal no Telegram ou WhatsApp seja criado.
4. Cada oferta recebe **Links de afiliado** (`LinkAfiliado`) vinculados a uma conta ativa da mesma loja e a um canal habilitado, registrando `url_original`, `url_afiliado`, `etiqueta`/`Sub_id`, `origem` (`portal_manual` ou `api_oficial`) e `gerado_em`.
5. A **busca salva** (`BuscaSalva`) filtra sobre a observação mais recente, indica presença de link ativo no canal padrão e permite enviar candidatos à **fila de curadoria** (`Publicacao`).
6. Na curadoria (`catalogo/curadoria.py` e `catalogo/servicos.py`), o sistema calcula a **mediana diária de 30 dias** (exigindo ao menos 7 dias distintos observados antes de anunciar queda histórica), monta a mensagem com aviso de publicidade e frase verificável, revalida preço/estoque/elegibilidade/busca antes do disparo, aplica a **quarentena de 72 horas** por canal (liberando antes apenas com nova queda $\ge 10\%$), oferece cópia pronta para WhatsApp e publica via **Telegram Bot API** (`catalogo/telegram.py`) guardando `message_id`.

## Organização do código

| Local | Responsabilidade |
|---|---|
| `achadinhos/settings.py` e `urls.py` | Configuração local, autenticação, idioma e rota do painel. |
| `catalogo/conectores/manual.py` | Leitura e normalização do JSON para os dois marketplaces. |
| `catalogo/management/commands/importar_ofertas.py` | Interface de linha de comando, simulação e transação por lote. |
| `catalogo/curadoria.py` | Mediana diária de 30 dias, geração de frases verificáveis e mensagem pronta, diagnóstico de prontidão e regra de repetição de 72h. |
| `catalogo/telegram.py` | Cliente HTTP padrão (`urllib.request`) para `sendMessage` e `editMessageText` na Telegram Bot API, com ocultação de token em erros. |
| `catalogo/servicos.py` | Operações transacionais de observação, vínculo de link, enfileiramento, aprovação, revalidação pré-envio, publicação (manual e Telegram), descarte e encerramento. |
| `catalogo/models.py` e `migrations/` | Modelos de catálogo, afiliados e publicações, máquina de estados e restrições de integridade no banco. |
| `catalogo/forms.py` | Formulários de entrada assistida, links de afiliado e curadoria de publicações. |
| `catalogo/admin.py` e `templates/` | Painel administrativo completo de catálogo, entrada assistida, links de afiliado, prévia de buscas e fila de curadoria com cópia rápida. |
| `catalogo/tests/` e `catalogo/test_importacao.py` | Suíte automatizada cobrindo catálogo, afiliados, curadoria, Telegram simulado, painel/permissões e importação. |

## Decisões arquiteturais vigentes

- **Django e SQLite local.** O painel e o banco funcionam em uma estação sem instalar serviço externo. Migrar para PostgreSQL quando entrarem coleta contínua em segundo plano e múltiplos processos de escrita.
- **Imutabilidade do histórico e transições controladas.** `Oferta` e `Observacao` só mudam via `registrar_observacao`. Na `Publicacao`, transições de estado passam exclusivamente pelos serviços de `catalogo/servicos.py`, e publicações já enviadas não podem ser apagadas pelo painel.
- **Mediana histórica conservadora.** `calcular_historico_30_dias` calcula primeiro a mediana de cada dia local nos últimos 30 dias (evitando viés de múltiplas coletas no mesmo dia) e só autoriza anunciar queda histórica com pelo menos **7 dias distintos** observados.
- **Frescor do preço e revalidação pré-envio.** `diagnosticar_publicacao` exige que a última observação esteja dentro de `ACHADINHOS_VALIDADE_OBSERVACAO_HORAS` (padrão 6h). Se o preço subir, se a oferta sair da `BuscaSalva` de origem ou se a conferência vencer após a aprovação, o serviço atualiza a prévia e devolve o item para `em_revisao` em transação confirmada antes de interromper o envio. A quarentena de 72h avalia qualquer publicação efetivamente enviada (`publicada_em` não nulo nos estados `publicada` ou `expirada`).
- **Credenciais fora do banco e proteção contra envio incerto no Telegram.** O token do bot vem exclusivamente de `ACHADINHOS_TELEGRAM_TOKEN` e é mascarado em qualquer falha. Erros 4xx da API mantêm o registro em `aprovada` (envio certamente recusado), enquanto *timeouts*, quedas de rede ou respostas 5xx/truncadas gravam `envio_incerto`, bloqueando reenvios duplicados até conferência explícita do operador (`confirmar_envio_incerto` ou `liberar_reenvio_apos_incerteza`).

## Próximas entregas e como validá-las

| Etapa | Alteração | Evidência para aceitar |
|---|---|---|
| Coleta oficial | Implementar os conectores de Mercado Livre (Tendências / Mais Vendidos) e Shopee (Open API) conforme credenciais liberadas na conta, mapeando anúncios reais para `registrar_observacao`, com limites de taxa, agendamento e registro de falhas. | Duas coletas em horários diferentes atualizam a mesma variante. Reprocessar uma resposta preserva o histórico. Uma falha da fonte mantém os dados anteriores com o horário original. |
| Comissão e retorno | Conciliar relatórios oficiais por etiqueta/`Sub_id` ou campanha, associando pedidos e comissões (estimada, pendente, aprovada, cancelada e paga) por canal e por busca salva. | Um período reconciliado confere com os totais do painel do marketplace no mesmo nível de detalhe e permite comparar o retorno por busca salva. |
