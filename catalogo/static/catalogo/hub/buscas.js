(() => {
  const form = document.getElementById("form-busca");
  const botao = document.getElementById("busca-testar");
  const status = document.getElementById("busca-status");
  const amostra = document.getElementById("busca-amostra");

  function mostrarFiltros() {
    const loja = form.elements.plataforma.value;
    document.getElementById("busca-categoria").hidden = loja !== "mercado_livre";
    const shopee = document.getElementById("busca-shopee");
    shopee.hidden = loja !== "shopee";
    for (const campo of shopee.querySelectorAll("input")) campo.disabled = shopee.hidden;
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
        destinos: new FormData(form).getAll("destinos"),
        categoria_shopee_id: form.elements.categoria_shopee_id.value,
        desconto_minimo_percentual: form.elements.desconto_minimo_percentual.value,
        vendas_minimas: form.elements.vendas_minimas.value,
        avaliacao_minima: form.elements.avaliacao_minima.value,
        preco_maximo: form.elements.preco_maximo.value,
        comissao_minima: form.elements.comissao_minima_percentual.value,
        sort_type: form.elements.ordenacao_shopee.value,
        limite: 6,
      });
      function mostrarOferta(oferta, motivo = "") {
        const linha = document.createElement("li");
        linha.textContent = `${oferta.titulo_limpo || oferta.titulo} · A partir de R$ ${oferta.preco_final_fmt} ${oferta.cupom}`;
        if (motivo) {
          const aviso = document.createElement("p");
          aviso.textContent = motivo;
          linha.append(aviso);
        }
        const detalhes = document.createElement("details");
        const resumo = document.createElement("summary");
        resumo.textContent = `Pontuação ${oferta.pontuacao}/100 · Ver critérios`;
        detalhes.append(resumo);
        for (const motivo of oferta.motivos_pontuacao) {
          const criterio = document.createElement("div");
          criterio.textContent = motivo;
          detalhes.append(criterio);
        }
        linha.append(detalhes);
        amostra.append(linha);
      }
      function mostrarTexto(texto) {
        const linha = document.createElement("li");
        linha.textContent = texto;
        amostra.append(linha);
      }
      if (dados.previas_grupos.length) {
        for (const previa of dados.previas_grupos) {
          mostrarTexto(`${previa.grupo} · ${previa.ordem.length} oferta(s) para o grupo`);
          for (const item of previa.ordem) mostrarOferta(dados.ofertas[item.indice], item.motivo);
          for (const motivo of previa.ignorados) mostrarTexto(motivo);
        }
      } else {
        for (const oferta of dados.ofertas) mostrarOferta(oferta);
      }
      for (const motivo of dados.ignorados) {
        mostrarTexto(motivo);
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
