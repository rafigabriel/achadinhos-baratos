# Importar ofertas observadas manualmente

O comando `importar_ofertas` lê um arquivo JSON local e alimenta o catálogo e o histórico de preços. Nesta etapa você confere o anúncio na plataforma, registra o que viu e importa o lote. O arquivo de exemplo é fictício e serve para testar o fluxo, inclusive sem conexão. Seus endereços e condições comerciais são ilustrativos.

## Experimentar com o lote de exemplo

Após concluir a instalação e as migrações descritas no [guia inicial](../README.md), execute na pasta que contém `manage.py`, com o ambiente virtual ativado:

```powershell
python manage.py importar_ofertas exemplos/ofertas.json --simular
python manage.py importar_ofertas exemplos/ofertas.json
python manage.py importar_ofertas exemplos/ofertas.json
```

Com banco vazio, a simulação informa três observações novas e deixa o banco intacto. A primeira importação persiste três observações de duas ofertas. A segunda informa zero novas e três já existentes. No painel, a chaleira tem duas observações: o preço mais recente é R$ 89,90 e a posição registrada passou da 15ª para a 6ª.

## Preparar dados próprios

Copie [exemplos/ofertas.json](../exemplos/ofertas.json) para um arquivo seu, como `meu-lote.json`. Mantenha a lista delimitada por `[` e `]` mesmo para um único registro. Use UTF-8, aspas duplas e os valores JSON `true`, `false` e `null`. Cada objeto registra uma oferta em um instante. Identificadores entram como texto para preservar zeros à esquerda.

| Campo | Obrigatório | Preenchimento |
|---|---|---|
| `plataforma` | Sim | `mercado_livre` ou `shopee`. |
| `anuncio_id` | Sim | Identificador estável do anúncio na plataforma. |
| `vendedor_id` | Sim | Identificador estável do vendedor, preferencialmente o ID exibido pela fonte. |
| `variante` | Sim | Identificador da versão observada, como `inox-127v`. Use `padrao` para uma versão única. |
| `titulo` | Sim | Nome do produto e, quando ajudar a reconhecê-lo, tamanho ou capacidade. |
| `categoria` | Sim | Categoria de comparação. Mantenha nomenclatura consistente entre lotes. |
| `url` | Sim | Endereço HTTPS do anúncio sob `mercadolivre.com.br` ou `shopee.com.br`, conforme a plataforma. Use o endereço direto do produto. |
| `observado_em` | Sim | Instante da conferência com fuso horário, como `2026-11-28T10:00:00-03:00`. |
| `preco` | Sim | Preço positivo em reais como texto, com ponto decimal e até duas casas, por exemplo `"89.90"`. Use condições equivalentes de pagamento nas observações que deseja comparar. |
| `disponivel` | Sim | `true` se a variante estiver disponível ou `false` se esgotada. |
| `posicao` | Opcional | Inteiro a partir de 1 para a posição no ranking da categoria. Use o mesmo ranking nas observações ou deixe `null` se desconhecido. |
| `elegivel` | Opcional | `true` se a elegibilidade à comissão foi conferida na sua conta, `false` se inelegível, ou `null` se desconhecida. |

Confira o resultado com `python manage.py importar_ofertas meu-lote.json --simular`. Para gravar, execute `python manage.py importar_ofertas meu-lote.json`. Se o caminho contiver espaços, coloque-o entre aspas. A importação guarda observações. A geração de um link de afiliado e a publicação são etapas posteriores do projeto.

## Repetir e corrigir uma importação

- A combinação de plataforma, anúncio, vendedor e variante identifica a oferta. Uma nova conferência usa a mesma combinação com o **horário efetivo da nova observação**. Isso acrescenta um ponto ao histórico.
- Reimportar os mesmos valores no mesmo instante é uma operação idempotente. O comando identifica a observação já gravada. Uma divergência de preço, estoque, posição ou elegibilidade nesse instante é sinalizada como conflito.
- Se qualquer registro falhar, o lote inteiro é revertido. A mensagem identifica o registro pela posição na lista, começando em 1. Corrija a informação no arquivo e reexecute. Se o banco já contiver o histórico correto, ajuste o arquivo para coincidir com o registro ou remova a linha conflitante do lote.
- Erros de sintaxe do JSON indicam a linha e a coluna quando disponíveis. Campos inesperados e campos duplicados são recusados para que erros de digitação fiquem visíveis.
