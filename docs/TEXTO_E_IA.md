# Texto das ofertas e IA por grupo · etapa 3.5

## Vitrine do WhatsApp

O formato **Oferta com destaque** abre com uma chamada curta em maiúsculas e negrito. O Hub prioriza emojis relacionados ao produto. Abaixo está um exemplo com um endereço ilustrativo.

```text
*BONÉ PRA COMPLETAR O LOOK!* 🧢✨

🛍️ Boné Brasileira Bordado Aba Curva Ajustável Unissex Frase

De: ~R$ 64,90~
💥 *Por: R$ 28,60*

🛒 *Compre aqui:* https://meli.la/exemplo

⚠️ *Promoção sujeita à alteração de preço e estoque do site*
```

O preço riscado só aparece quando existe uma referência válida superior ao preço final. As condições de cupom aparecem junto ao preço quando aplicáveis. Quando a Shopee informa o mínimo entre variantes, o Hub usa “A partir de” e recomenda conferir a opção no anúncio.

Em **Grupos → Opções de publicação**, mantenha **Incluir foto do produto** marcado para usar a prévia clicável na ponte local. A ponte monta o cartão com a foto já preparada, o título e o link presentes no texto. Ela não abre o link de afiliado. A apresentação final depende do WhatsApp. Se a ponte não conseguir preparar o cartão, mantém o fallback para foto com legenda. Se a imagem não estiver disponível, o envio segue em texto. Na etapa 3.6, a ponte devolve `delivery_mode` (`card`, `photo` ou `text`) e o Hub registra o modo efetivo em `Publicacao.modo_entrega` (`Cartão clicável`, `Foto com legenda`, `Texto` ou `Manual`), exibido em **Publicações** e resumido em **Resultados**. A Evolution API mantém a foto com legenda. Reinicie a ponte local após atualizar o código para usar a telemetria.

Na etapa 3.6, a limpeza determinística de títulos também remove ruídos recorrentes de SEO e caudas truncadas no limite da loja (como terminações cortadas em “À Prova” ou preposições soltas) e encurta títulos acima de 92 caracteres somente quando a trava comprova preservação integral de números, medidas, quantidades e códigos de modelo.

A escolha dos emojis considera as três últimas aberturas do grupo. O modo discreto restringe o emoji à abertura. O modo sem emojis preserva a formatação de preço e o endereço do produto. A mesma publicação mantém o texto até uma nova edição ou revisão.

A etapa 3.5 não exige migração. As mensagens anteriores ficam intactas. Se uma pendência contiver o cabeçalho anterior, abra **Editar publicação → Sugerir outro texto** para conferir o novo formato antes de aprovar.

**Atenção ao divulgar.** A legenda padrão da Shopee e do Mercado Livre não inclui mais um rótulo comercial automático. O link continua rastreável. A [Shopee exige identificação de conteúdo que gera comissão](https://help.shopee.com.br/portal/10/article/163046-Saiba-Onde-Compartilhar-Seus-Links-de-Afiliado). O formato sem identificação pode contrariar essa regra. O campo **Abertura opcional** permite acrescentar um aviso antes de aprovar. O aviso de associado da Amazon continua obrigatório no sistema.

## Configuração

1. Para atualizar uma instalação anterior, pare o Hub e o motor, faça backup e execute `python manage.py migrate`. A migração 0027 adiciona as preferências editoriais, a origem das aberturas e o consumo diário. Ela preserva as mensagens e configurações anteriores. Reinicie os dois processos.
2. Em **Grupos → Editar → Texto das ofertas**, selecione **Oferta curta**, **Oferta com destaque** ou **Oferta em blocos**. O formato em blocos precisa incluir a abertura na ordem definida no administrador. A oferta detalhada e a Amazon mantêm o formato sem abertura. O Hub sugere **Oferta com destaque** ao cadastrar um grupo novo.
3. Defina o público, o tom e os emojis. A abertura admite até 55, 85 ou 110 caracteres antes da formatação. Esse limite afeta só a frase inicial. Para uma mensagem curta, combine o formato curto com uma abertura de 55 caracteres. A lista de termos a evitar se aplica à abertura gerada. Os termos excluídos em **Preferências de ofertas** continuam filtrando os produtos pelo título.
4. Para usar o Gemini, configure `ACHADINHOS_GEMINI_API_KEY` no ambiente da instalação e marque a opção do grupo. O modelo padrão é `gemini-3.5-flash-lite`. Uma configuração explícita em `ACHADINHOS_GEMINI_MODEL` prevalece sobre o padrão e a escolha no grupo prevalece sobre ambas. Confira os [modelos disponíveis](https://ai.google.dev/gemini-api/docs/models) para a sua conta.
5. Em **Publicações**, abra o Estúdio e clique em **Sugerir outro texto**. Confira a origem e a prévia antes de salvar. Se o perfil ou a oferta mudar durante a edição, gere outra prévia. Salvar a prévia assinada reutiliza a sugestão. O complemento manual aparece separado da autoria da frase gerada.

## O que sai do servidor

Quando habilitado, o Gemini recebe a ficha do produto, o público, o tom, o comprimento, os termos a evitar e até três aberturas recentes. Evite dados pessoais nesses campos. O Hub mantém o endereço do grupo, o link de afiliado, os cupons e o cálculo do preço fora das instruções de geração. O título é preparado localmente. O servidor calcula o preço e preserva o link de afiliado. O Gemini pode devolver duas sugestões na mesma consulta. O Hub utiliza a primeira que passa na validação.

O Hub compara a abertura com até dez frases recentes do grupo, inclusive na fila. A validação usa regras de vocabulário, medidas, termos excluídos e usos reconhecidos a partir do título. Um acessório pode aparecer sem benefício presumido. Se faltar chave, a cota acabar, a API falhar ou a sugestão for recusada, o Hub tenta uma frase local. Se não houver opção válida e distinta, mantém só os demais blocos. Em **Publicações**, consulte o motivo e o modelo registrado. Quando a API não informa a versão do modelo, aparece o modelo solicitado.

## Controle de consumo

O limite inicial é de 20 tentativas diárias por grupo, no fuso do grupo. Zero suspende as consultas. A reserva da cota ocorre antes da chamada externa e inclui erros e prévias que não forem salvas. A simulação do motor não chama o Gemini. No mesmo ciclo, o motor pode reaproveitar uma sugestão compatível com o produto, o perfil e o histórico. Só o grupo que originou a solicitação consome uma consulta.

Em **Grupos**, acompanhe consultas, frases da IA aceitas pela validação e tokens totais informados pela [API do Gemini](https://ai.google.dev/api/generate-content). Uma tentativa sem metadados pode não incluir tokens na contagem. A aceitação mede a validação do texto, independentemente de aprovação ou envio. O limite controla chamadas e não estabelece um teto de cobrança em reais.

## Verificação

O [ensaio automatizado](../catalogo/tests/test_editorial.py) usa 50 produtos em cinco nichos para conferir frases locais e preservação de títulos. As respostas do Gemini são simuladas. Antes de ativar a publicação automática, confira sugestões da conta real em **Revisar antes de publicar**, especialmente para kits, acessórios e medidas. Os filtros de linguagem são aproximados.
