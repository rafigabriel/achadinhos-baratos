import assert from "node:assert/strict";
import { test } from "node:test";
import { generateWAMessageContent } from "@whiskeysockets/baileys";
import sharp from "sharp";
import { conteudoOferta, modoConteudo } from "./vitrine.js";

const titulo = "Boné Brasileira Bordado Aba Curva Ajustável Unissex Frase";
const link = "https://meli.la/exemplo";
const legenda = [
  "*BONÉ PRA COMPLETAR O LOOK!* 🧢✨",
  "🛍️ " + titulo,
  "De: ~R$ 64,90~\n💥 *Por: R$ 28,60*",
  "🛒 *Compre aqui:* " + link,
  "⚠️ *Promoção sujeita à alteração de preço e estoque do site*",
].join("\n\n");
const imagem = await sharp({
  create: { width: 400, height: 300, channels: 3, background: "#225599" },
}).jpeg().toBuffer();

test("a vitrine vira uma única mensagem com título, link intacto e miniatura grande", async () => {
  for (const [texto, destino] of [
    [legenda, link],
    [legenda.replace(link, "https://s.shopee.com.br/teste?a=1&b=2")
      .replace("De: ~R$ 64,90~\n💥 *Por:", "*A partir de")
      .replace(/🛍️ |🛒 |⚠️ | 🧢✨/gu, ""), "https://s.shopee.com.br/teste?a=1&b=2"],
  ]) {
    const conteudo = await conteudoOferta(texto, imagem, async () => ({ directPath: "/local/teste" }));
    assert.equal(modoConteudo(conteudo), "card");
    const mensagem = await generateWAMessageContent(conteudo, {
      getUrlInfo: () => assert.fail("A ponte não deve consultar o link de afiliado"),
    });
    const previa = mensagem.extendedTextMessage;
    assert.ok(!mensagem.imageMessage);
    assert.equal(previa?.text, texto);
    assert.equal(previa.title, titulo);
    assert.equal(previa.matchedText, destino);
    assert.equal(previa.thumbnailDirectPath, "/local/teste");
    assert.equal(previa.thumbnailWidth, 400);
    assert.equal(previa.thumbnailHeight, 300);
    assert.ok(previa.jpegThumbnail.length > 0);
  }
});

test("outras legendas e links ambíguos ficam no formato de foto", async () => {
  let tentativas = 0;
  for (const texto of ["Foto comum", legenda.replace(link, "https://meli.la.example/teste"),
      legenda.replace(titulo, "https://meli.la/outro"), legenda.replace("Por:", "POR:")]) {
    const conteudo = await conteudoOferta(texto, imagem, async () => { tentativas++; });
    assert.equal(conteudo.image, imagem);
    assert.equal(conteudo.caption, texto);
  }
  assert.equal(tentativas, 0);
});

test("falha na preparação preserva a foto e a legenda", async () => {
  const conteudo = await conteudoOferta(legenda, imagem, async () => { throw new Error("offline"); });
  assert.equal(modoConteudo(conteudo), "photo");
  assert.equal(conteudo.image, imagem);
  assert.equal(conteudo.caption, legenda);
});

test("modoConteudo distingue cartão, foto e texto", () => {
  assert.equal(modoConteudo({ text: "Oferta", linkPreview: { title: "X" } }), "card");
  assert.equal(modoConteudo({ image: imagem, caption: "Oferta" }), "photo");
  assert.equal(modoConteudo({ text: "Oferta" }), "text");
});
