(() => {
  const form = document.getElementById("form-busca");
  const botao = document.getElementById("busca-testar");
  const status = document.getElementById("busca-status");
  const amostra = document.getElementById("busca-amostra");

  function mostrarFiltros() {
    const loja = form.elements.plataforma.value;
    document.getElementById("busca-categoria").hidden = loja !== "mercado_livre";
    document.getElementById("busca-ordenacao").hidden = loja !== "shopee";
    document.getElementById("busca-previa").hidden = loja !== "shopee";
    document.getElementById("busca-amazon").hidden = loja !== "amazon";
    document.getElementById("busca-frequencia").hidden = loja === "amazon";
  }

  botao.addEventListener("click", async () => {
    botao.disabled = true;
    status.textContent = "Buscando uma amostra na Shopee…";
    amostra.replaceChildren();
    try {
      const dados = await HubUI.postJson(form.dataset.previa, {
        keyword: form.elements.termo.value,
        preco_maximo: form.elements.preco_maximo.value,
        comissao_minima: form.elements.comissao_minima_percentual.value,
        sort_type: form.elements.ordenacao_shopee.value,
        limite: 6,
      });
      for (const oferta of dados.ofertas) {
        const linha = document.createElement("li");
        linha.textContent = `${oferta.titulo_limpo || oferta.titulo} · R$ ${oferta.preco_fmt}`;
        amostra.append(linha);
      }
      status.textContent = dados.ofertas.length ? `${dados.ofertas.length} ofertas na amostra. Nenhum post foi enviado.`
        : "Nenhuma oferta com esses filtros. Tente outro termo ou ajuste o preço máximo.";
    } catch (erro) {
      status.textContent = erro.message;
    } finally {
      botao.disabled = false;
    }
  });
  form.elements.plataforma.addEventListener("change", mostrarFiltros);
  for (const pedido of document.querySelectorAll("[data-pedir-coleta]")) {
    pedido.addEventListener("submit", () => {
      const botao = pedido.querySelector("button");
      botao.disabled = true;
      botao.textContent = "Solicitando…";
      botao.removeAttribute("aria-label");
    });
  }
  mostrarFiltros();
})();
