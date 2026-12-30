import { prepareWAMessageMedia } from "@whiskeysockets/baileys";

// O bloco final da vitrine é fixo. A abertura é opcional e pode ser editada.
function dadosVitrine(legenda) {
  const blocos = legenda.split("\n\n");
  if (blocos.length < 4) return null;
  const [produto, precos, compra, aviso] = blocos.slice(-4);
  if (!/^(?:⚠️ )?\*Promoção sujeita à alteração de preço e estoque do site\*$/.test(aviso)
      || !/^(?:💥 )?\*(?:Por:|A partir de) R\$ [\d.]+,\d{2}\*$/m.test(precos)) return null;
  const titulo = produto.replace(/^🛍️ /, "").trim();
  const link = compra.match(/^(?:🛒 )?\*Compre aqui:\* (https:\/\/\S+)$/)?.[1];
  if (!titulo || !link || legenda.match(/https?:\/\//gi)?.length !== 1 || !URL.canParse(link)) return null;
  const url = new URL(link);
  if (url.username || url.password || url.port || url.pathname === "/") return null;
  const loja = /^(meli\.la|shope\.ee)$/.test(url.hostname)
    || /(^|\.)(mercadolivre|shopee)\.com\.br$/.test(url.hostname)
    || (/^(www\.)?mercadolivre\.com$/.test(url.hostname) && url.pathname.startsWith("/sec/"));
  return loja ? { titulo, link } : null;
}

export function modoConteudo(conteudo) {
  if (conteudo?.linkPreview) return "card";
  if (conteudo?.image) return "photo";
  return "text";
}

export async function conteudoOferta(legenda, imagem, upload) {
  const foto = { image: imagem, caption: legenda, mimetype: "image/jpeg" };
  const dados = dadosVitrine(legenda);
  if (!dados || !upload) return foto;

  // Não acesse o link de afiliado. Use o JPEG já conferido pelo Hub.
  try {
    const { imageMessage } = await prepareWAMessageMedia(
      { image: imagem, mimetype: "image/jpeg" },
      { upload, mediaTypeOverride: "thumbnail-link", mediaUploadTimeoutMs: 6500 },
    );
    if (!imageMessage?.directPath || !imageMessage.jpegThumbnail?.length) return foto;
    return {
      text: legenda,
      linkPreview: {
        "matched-text": dados.link,
        "canonical-url": dados.link,
        title: dados.titulo,
        jpegThumbnail: imageMessage.jpegThumbnail,
        highQualityThumbnail: imageMessage,
      },
    };
  } catch {
    // Só há alternativa antes de chamar sendMessage. Nunca repita um envio incerto.
    return foto;
  }
}
