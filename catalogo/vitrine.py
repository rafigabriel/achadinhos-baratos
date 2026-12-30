"""Aberturas de WhatsApp ancoradas em sinais do título do anúncio."""
from hashlib import sha256
import re

from .apresentacao import EMOJIS_GANCHO
from .preferencias import normalizar


# Cada frase é vinculada ao tipo de item. O nicho do grupo não basta.
_TEMAS = (
    (r"colchas?|cobre leito|edredons?|jogo de cama", "🛏️", (
        "Cama arrumada, quarto de cara nova!",
        "Olha esse achado pra dar outra cara ao quarto!",
        "Um toque de aconchego pro quarto!",
    )),
    (r"caixas? organizadoras?|organizador(?:es)? de (?:roupas|armario)", "📦", (
        "Um achado pra dar um jeito na bagunça!",
        "Tudo no seu lugar com esse organizador!",
        "Cadê o time da organização?",
    )),
    (r"toalhas? de banho|jogo (?:de )?banho", "🛁", (
        "Toalhas pra renovar o banheiro!",
        "Olha esse achado pra hora do banho!",
        "Hora de trocar as toalhas por aí?",
    )),
    (r"tigelas?|bowls?|bacias? de cozinha", "🥣", (
        "Quem cozinha sabe que uma tigela só é pouco!",
        "Tigela pra deixar a receita no jeito!",
        "Olha esse achado pra cozinha!",
    )),
    (r"brinquedos?|varinhas?|molas?", "🐱", (
        "Bora brincar com o bichano?",
        "Hora da brincadeira com o gatinho!",
        "Olha o que apareceu pra diversão do gatinho!",
    )),
    (r"mordedor(?:es)?|bolinhas?|brinquedos?", "🐶", (
        "Diversão pro cachorro da casa!",
        "Bora brincar com o doguinho?",
        "Olha o achado pra diversão do seu cão!",
    )),
    (r"potes? (?:hermeticos?|de cozinha|para alimentos)", "🍲", (
        "Já separou as porções da semana?",
        "Potes pra organizar a cozinha!",
        "Sobrou comida? Olha onde guardar!",
    )),
    (r"balancas? (?:digitais |digital )?(?:de |para )?cozinha", "⚖️", (
        "Receita em gramas? Olha essa balança!",
        "Balança pra seguir a receita à risca!",
        "Olha o achado pra acertar as medidas na cozinha!",
    )),
    (r"garrafas? termicas?", "☕", (
        "Garrafa térmica pra hora do café!",
        "Uma garrafa dessas na mesa do café, hein?",
        "Time do café ou time do chá?",
    )),
    (r"jogos? de panelas? (?:[0-9]+ pecas? )?(?:teflon )?antiaderentes?", "🍳", (
        "Panelas antiaderentes pra renovar a cozinha!",
        "Jogo de panelas pro almoço de domingo!",
        "Olha esse jogo de panelas antiaderentes!",
    )),
    (r"panelas?", "🍳", (
        "Panela nova pro almoço de domingo!",
        "Já pensou no almoço de domingo?",
        "Olha o achado pra quem ama cozinhar!",
    )),
    (r"cafeteiras?", "☕", (
        "Cafeteira pra começar bem o dia!",
        "Quem aí já acorda pensando em café?",
        "Olha o achado pra hora do café!",
    )),
    (r"chaleiras?", "🫖", (
        "Vai um chazinho por aí?",
        "Chaleira pra hora do café!",
        "Quem aí é do time do chá?",
    )),
    (r"fones? (?:de ouvido|bluetooth|sem fio)|headphones?", "🎧", (
        "Fone pra curtir sua playlist!",
        "Bora dar play na playlist?",
        "Cadê quem não sai de casa sem fone?",
    )),
    (r"camisetas? (?:masculinas? |femininas? )?dry ?fit", "🏃", (
        "Camiseta dry-fit pro treino!",
        "Bora treinar de dry-fit!",
        "Camiseta dry-fit pra hora de malhar!",
    )),
    (r"(?:sandalias?|chinelos?) (?:feminin[ao]s? |masculin[ao]s? )?slide", "🩴", (
        "Slide pra sair por aí!",
        "Olha esse slide pro fim de semana!",
        "É só calçar o slide e partir pro rolê!",
    )),
    (r"bones?", "🧢", (
        "Boné pra completar o look!",
        "Boné pra fechar a produção!",
        "O toque final do look é o boné!",
    )),
    (r"vestidos?|blusas?|camisetas?|saias?|calcas?|conjunto feminino", "👗", (
        "Já pensou no look com essa peça?",
        "Um achado pra renovar o look!",
        "Vai combinar com o quê?",
    )),
)
_ACESSORIO = re.compile(r"\b(?:capa|suporte|refil|peca|case|pelicula|filtro|estojo|tampa|cabo|bolsa|base|porta|para)\b")


def tema_vitrine(nome):
    alvo = normalizar(nome)
    for padrao, emoji, frases in _TEMAS:
        encontrado = re.search(r"\b(?:" + padrao + r")\b", alvo)
        if not encontrado or _ACESSORIO.search(alvo[:encontrado.start()]):
            continue
        if emoji == "🐱" and not re.search(r"\b(?:gatos?|gatinhos?|felinos?|catnip)\b", alvo):
            continue
        if emoji == "🐶" and not re.search(r"\b(?:cao|caes|cachorros?|dog|canino)\b", alvo):
            continue
        if emoji == "🥣" and re.search(r"\b(?:pet|gatos?|caes|cachorros?|racao)\b", alvo):
            continue
        return emoji, frases
    return "", ()


def alternar(opcoes, identidade):
    inicio = sha256(str(identidade).encode()).digest()[0] % len(opcoes)
    return opcoes[inicio:] + opcoes[:inicio]


def decorar(frase, ficha, canal, anuncio, anteriores):
    if canal.emojis_editoriais == "sem":
        return frase
    tema, _ = tema_vitrine(ficha["produto"])
    opcoes = ["😍", "🤩", "✨", "👀", "🥰", "🙌"]
    preferidos = []
    if tema:
        if canal.emojis_editoriais == "padrao":
            preferidos.append(tema + ("💪" if tema == "🏃" else "✨"))
        preferidos.append(tema)
    if canal.emojis_editoriais == "padrao":
        opcoes += ["😍🫶", "🤩💛"]
    usados = set("".join(EMOJIS_GANCHO.findall(" ".join(anteriores[:3])))) - {"\ufe0f", "\u200d"}
    for emoji in preferidos + alternar(opcoes, anuncio):
        if not usados.intersection(emoji) and len(frase) + len(emoji) + 1 <= canal.tamanho_abertura:
            return f"{frase} {emoji}"
    return frase
