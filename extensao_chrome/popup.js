"use strict";

const ESTADO = {
  baseUrl: "http://127.0.0.1:8000",
  token: "",
  plataformaDetectada: "",
  anuncioIdDetectado: "",
  vendedorIdDetectado: "",
  shopeeAuto: false,
  canais: [],
};

/**
 * Executada dentro da aba ativa via chrome.scripting.executeScript.
 * Permanece autocontida (sem referências externas).
 */
function extrairDadosDaAbaNoDom() {
  const url = window.location.href || "";
  const host = (window.location.hostname || "").toLowerCase();
  const dados = {
    url,
    plataforma: "",
    titulo: "",
    preco: "",
    preco_original: "",
    categoria: "",
    imagem_url: "",
    anuncio_id: "",
    vendedor_id: "",
    url_afiliado: "",
    dica_cupom: "",
  };

  const lerMeta = (seletor) => {
    const el = document.querySelector(seletor);
    return el ? (el.getAttribute("content") || "").trim() : "";
  };

  const lerJsonLdProduto = () => {
    const scripts = document.querySelectorAll('script[type="application/ld+json"]');
    for (const sc of scripts) {
      try {
        const bruto = JSON.parse(sc.textContent || "{}");
        const lista = Array.isArray(bruto) ? bruto : [bruto];
        for (const item of lista) {
          if (item && (item["@type"] === "Product" || item["@type"] === " IndividualProduct")) {
            return item;
          }
        }
      } catch (_) {
        // Ignora blocos JSON-LD inválidos
      }
    }
    return null;
  };

  // --- MERCADO LIVRE ---
  if (host === "mercadolivre.com.br" || host.endsWith(".mercadolivre.com.br")) {
    dados.plataforma = "mercado_livre";

    const h1 = document.querySelector(".ui-pdp-title") || document.querySelector("h1");
    dados.titulo = (h1 ? h1.textContent : lerMeta('meta[property="og:title"]')).replace(/\s+/g, " ").trim();

    // Preço principal à vista / oferta (ignora riscado e ignora parcelas)
    const containerPreco =
      document.querySelector(".ui-pdp-price__second-line") ||
      document.querySelector(".ui-pdp-price__main-container") ||
      document.querySelector(".ui-pdp-price");

    if (containerPreco) {
      const candidatos = containerPreco.querySelectorAll(".andes-money-amount");
      for (const bloco of candidatos) {
        if (
          bloco.tagName.toLowerCase() === "s" ||
          bloco.classList.contains("andes-money-amount--previous") ||
          bloco.closest(".ui-pdp-price__subtitles") ||
          bloco.closest(".ui-pdp-price__original-value")
        ) {
          continue;
        }
        const frac = bloco.querySelector(".andes-money-amount__fraction");
        if (frac && frac.textContent.trim()) {
          const cent = bloco.querySelector(".andes-money-amount__cents");
          const fTxt = frac.textContent.replace(/[^\d]/g, "");
          const cTxt = cent ? cent.textContent.replace(/[^\d]/g, "") : "00";
          if (fTxt) {
            dados.preco = `${fTxt},${cTxt.padStart(2, "0")}`;
            break;
          }
        }
      }
    }

    if (!dados.preco) {
      const metaPreco = lerMeta('meta[itemprop="price"]');
      if (metaPreco) {
        dados.preco = metaPreco.replace(".", ",");
      } else {
        const ld = lerJsonLdProduto();
        const of = ld && ld.offers ? (Array.isArray(ld.offers) ? ld.offers[0] : ld.offers) : null;
        if (of && (of.price || of.lowPrice)) {
          dados.preco = String(of.price || of.lowPrice).replace(".", ",");
        }
      }
    }

    // Preço anterior riscado oficial do Mercado Livre (se houver desconto ativo)
    const blocoAnterior =
      document.querySelector("s.andes-money-amount--previous") ||
      document.querySelector(".ui-pdp-price__original-value .andes-money-amount");
    if (blocoAnterior) {
      const fracAnt = blocoAnterior.querySelector(".andes-money-amount__fraction");
      if (fracAnt && fracAnt.textContent.trim()) {
        const centAnt = blocoAnterior.querySelector(".andes-money-amount__cents");
        const fA = fracAnt.textContent.replace(/[^\d]/g, "");
        const cA = centAnt ? centAnt.textContent.replace(/[^\d]/g, "") : "00";
        if (fA) {
          dados.preco_original = `${fA},${cA.padStart(2, "0")}`;
        }
      }
    }

    // Categoria pelo breadcrumb
    const migalhas = Array.from(document.querySelectorAll(".andes-breadcrumb__item a"))
      .map((a) => (a.textContent || "").replace(/\s+/g, " ").trim())
      .filter(Boolean);
    if (migalhas.length > 0) {
      dados.categoria = migalhas[0];
    }

    // Imagem principal HTTPS
    const imgGaleria = document.querySelector(".ui-pdp-gallery__figure img");
    const srcGaleria = imgGaleria
      ? imgGaleria.getAttribute("data-zoom") || imgGaleria.getAttribute("src") || ""
      : "";
    dados.imagem_url = (srcGaleria || lerMeta('meta[property="og:image"]')).replace(/^http:\/\//i, "https://");

    // Link afiliado caso a barra/modal de afiliado do ML já tenha gerado meli.la ou /sec/ na tela
    const camposTexto = document.querySelectorAll("input, textarea");
    for (const campo of camposTexto) {
      const val = (campo.value || "").trim();
      if (/^https:\/\/(meli\.la\/|(?:www\.)?mercadolivre\.com\/sec\/)\S+/i.test(val)) {
        dados.url_afiliado = val;
        break;
      }
    }

    // Dica visual se houver pílula de cupom no anúncio
    const pilulaCupom =
      document.querySelector(".ui-pdp-promotions-pill-label") ||
      document.querySelector('[class*="coupon-awareness"]');
    if (pilulaCupom && pilulaCupom.textContent) {
      const txtCupom = pilulaCupom.textContent.replace(/\s+/g, " ").trim();
      if (/cupom|off|%/i.test(txtCupom)) {
        dados.dica_cupom = txtCupom.slice(0, 45);
      }
    }

    return dados;
  }

  // --- SHOPEE ---
  if (host === "shopee.com.br" || host.endsWith(".shopee.com.br")) {
    dados.plataforma = "shopee";

    const mSlug = window.location.pathname.match(/-i\.(\d+)\.(\d+)(?:$|[/?])/);
    const mProd = window.location.pathname.match(/\/product\/(\d+)\/(\d+)(?:$|[/?])/);
    if (mSlug) {
      dados.vendedor_id = mSlug[1];
      dados.anuncio_id = mSlug[2];
    } else if (mProd) {
      dados.vendedor_id = mProd[1];
      dados.anuncio_id = mProd[2];
    }

    const ld = lerJsonLdProduto();
    const h1 = document.querySelector('[data-sqe="name"]') || document.querySelector("h1");
    dados.titulo = (
      (h1 && h1.textContent) ||
      (ld && ld.name) ||
      lerMeta('meta[property="og:title"]')
    )
      .replace(/\s*\|\s*Shopee Brasil.*$/i, "")
      .replace(/\s+/g, " ")
      .trim();

    // Tenta preço visível primeiro (pega promoções relâmpago ao vivo no SPA)
    const nodosPreco = Array.from(document.querySelectorAll("div, span")).filter((el) => {
      if (el.children.length > 0) return false;
      const t = (el.textContent || "").trim();
      return /^R\$\s*\d{1,5}(?:\.\d{3})*,\d{2}$/.test(t) && !el.closest("del, s");
    });
    if (nodosPreco.length > 0) {
      dados.preco = nodosPreco[0].textContent.replace(/[^\d,]/g, "");
    } else if (ld && ld.offers) {
      const of = Array.isArray(ld.offers) ? ld.offers[0] : ld.offers;
      const pRaw = of ? of.lowPrice || of.price : "";
      if (pRaw) {
        dados.preco = String(pRaw).replace(".", ",");
      }
    }

    // Preço riscado original na Shopee (se exibido na vitrine)
    const nodosRiscados = Array.from(document.querySelectorAll("del, s")).filter((el) => {
      const t = (el.textContent || "").trim();
      return /^R\$\s*\d{1,5}(?:\.\d{3})*,\d{2}$/.test(t);
    });
    if (nodosRiscados.length > 0) {
      dados.preco_original = nodosRiscados[0].textContent.replace(/[^\d,]/g, "");
    }

    const imgLd = ld && ld.image ? (Array.isArray(ld.image) ? ld.image[0] : ld.image) : "";
    dados.imagem_url = (imgLd || lerMeta('meta[property="og:image"]')).replace(/^http:\/\//i, "https://");

    const migalhasSh = Array.from(document.querySelectorAll('a[href*="-cat."]'))
      .map((a) => (a.textContent || "").replace(/\s+/g, " ").trim())
      .filter(Boolean);
    if (migalhasSh.length > 0) {
      dados.categoria = migalhasSh[0];
    }

    return dados;
  }

  return dados;
}

function el(id) {
  return document.getElementById(id);
}

function definirStatus(texto, classe) {
  const pilula = el("status-conexao");
  pilula.textContent = texto;
  pilula.className = `status-pill ${classe}`;
}

function mostrarResultado(sucesso, titulo, linhasExtras = [], previaTexto = "") {
  const caixa = el("caixa-resultado");
  caixa.textContent = "";
  caixa.className = `result-box ${sucesso ? "result-ok" : "result-err"}`;

  const negrito = document.createElement("strong");
  negrito.textContent = titulo;
  caixa.appendChild(negrito);

  for (const linha of linhasExtras) {
    const div = document.createElement("div");
    div.textContent = linha;
    div.style.marginTop = "3px";
    caixa.appendChild(div);
  }

  if (previaTexto) {
    const pre = document.createElement("div");
    pre.className = "result-preview";
    pre.textContent = previaTexto;
    caixa.appendChild(pre);
  }

  caixa.classList.remove("hidden");
}

async function carregarConfigLocal() {
  return new Promise((resolve) => {
    chrome.storage.local.get(["baseUrl", "token"], (itens) => {
      try {
        ESTADO.baseUrl = origemHub(itens.baseUrl || "http://127.0.0.1:8000");
        ESTADO.token = (itens.token || "").trim();
      } catch {
        ESTADO.baseUrl = "http://127.0.0.1:8000";
        ESTADO.token = "";
        el("painel-cfg").classList.remove("hidden");
      }
      el("cfg-url").value = ESTADO.baseUrl;
      el("cfg-token").value = ESTADO.token;
      resolve();
    });
  });
}

function origemHub(valor) {
  const url = new URL(valor);
  const local = ["http://localhost:8000", "http://127.0.0.1:8000"].includes(url.origin);
  if ((!local && url.protocol !== "https:") || url.username || url.password ||
      url.pathname !== "/" || url.search || url.hash) {
    throw new Error("Informe o endereço HTTPS do Hub ou use o endereço local padrão.");
  }
  return url.origin;
}

async function salvarConfigLocal() {
  const origem = origemHub(el("cfg-url").value.trim() || "http://127.0.0.1:8000");
  const novoToken = el("cfg-token").value.trim();
  if (origem !== ESTADO.baseUrl && novoToken && novoToken === ESTADO.token) {
    throw new Error("Informe o token da nova instalação antes de trocar o endereço.");
  }
  if (origem.startsWith("https://")) {
    if (!novoToken) throw new Error("Informe o token desta instalação.");
    const permitido = await chrome.permissions.request({ origins: [origem + "/*"] });
    if (!permitido) throw new Error("O acesso ao domínio do Hub não foi autorizado.");
  }
  await chrome.storage.local.set({ baseUrl: origem, token: novoToken });
  ESTADO.baseUrl = origem;
  ESTADO.token = novoToken;
}

function cabecalhosApi() {
  const h = {
    "Content-Type": "application/json",
    "X-Requested-With": "AchadinhosExtensao",
  };
  if (ESTADO.token) {
    h["X-Achadinhos-Token"] = ESTADO.token;
  }
  return h;
}

function renderizarCanais() {
  const box = el("lista-canais");
  box.textContent = "";

  if (!ESTADO.canais.length) {
    const sp = document.createElement("span");
    sp.className = "muted-txt";
    sp.textContent = "Nenhum canal ativo encontrado.";
    box.appendChild(sp);
    return;
  }

  const plat = ESTADO.plataformaDetectada;
  for (const c of ESTADO.canais) {
    const compativel =
      !plat ||
      (plat === "mercado_livre" && c.aceita_mercado_livre) ||
      (plat === "shopee" && c.aceita_shopee);

    const lbl = document.createElement("label");
    lbl.className = "canal-item";
    if (!compativel) {
      lbl.style.opacity = "0.45";
    }

    const chk = document.createElement("input");
    chk.type = "checkbox";
    chk.name = "canal_destino";
    chk.value = String(c.id);
    chk.checked = false;
    chk.disabled = !compativel;

    const txt = document.createElement("span");
    txt.textContent = c.pausado ? `${c.nome} (⏸)` : c.nome;

    lbl.appendChild(chk);
    lbl.appendChild(txt);
    box.appendChild(lbl);
  }

  const mostrarDicaShopee = ESTADO.plataformaDetectada === "shopee" && ESTADO.shopeeAuto;
  el("dica-shopee-auto").classList.toggle("hidden", !mostrarDicaShopee);
}

async function consultarContextoMotor() {
  try {
    const resp = await fetch(`${ESTADO.baseUrl}/api/extensao/contexto/`, {
      method: "GET",
      redirect: "error",
      headers: cabecalhosApi(),
    });
    const dados = await resp.json();
    if (!resp.ok || !dados.ok) {
      definirStatus("Token pendente (clique em ⚙️)", "status-err");
      el("painel-cfg").classList.remove("hidden");
      return;
    }

    ESTADO.canais = dados.canais || [];
    ESTADO.shopeeAuto = Boolean(dados.shopee_api_configurada);
    const filaTxt = `${dados.fila.aprovadas} prontas · ${dados.fila.em_revisao} rev.`;
    const motorTxt = dados.motor.pausa_global ? "Motor Pausado" : "Conectado";
    definirStatus(
      `${motorTxt} · ${filaTxt}`,
      dados.motor.pausa_global ? "status-warn" : "status-ok"
    );
    renderizarCanais();
  } catch (_) {
    definirStatus("Motor offline (rode runserver)", "status-err");
  }
}

async function lerAbaAtiva() {
  try {
    const [aba] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!aba || !aba.id || !/^https?:\/\//i.test(aba.url || "")) {
      el("badge-plataforma").textContent = "Abra um produto ML/Shopee";
      return;
    }

    const resultados = await chrome.scripting.executeScript({
      target: { tabId: aba.id },
      func: extrairDadosDaAbaNoDom,
    });
    const info = resultados && resultados[0] ? resultados[0].result : null;
    if (!info) return;

    ESTADO.plataformaDetectada = info.plataforma || "";
    ESTADO.anuncioIdDetectado = info.anuncio_id || "";
    ESTADO.vendedorIdDetectado = info.vendedor_id || "";

    const badge = el("badge-plataforma");
    if (info.plataforma === "mercado_livre") {
      badge.textContent = "Mercado Livre";
      badge.className = "plat-badge plat-ml";
      el("cp-plataforma").value = "mercado_livre";
    } else if (info.plataforma === "shopee") {
      badge.textContent = "Shopee";
      badge.className = "plat-badge plat-sh";
      el("cp-plataforma").value = "shopee";
    } else {
      badge.textContent = "Site não suportado";
      badge.className = "plat-badge";
    }

    if (info.url) el("of-url").value = info.url;
    if (info.titulo) el("of-titulo").value = info.titulo;
    if (info.preco) el("of-preco").value = info.preco;
    if (info.preco_original) el("of-preco-original").value = info.preco_original;
    if (info.categoria) el("of-categoria").value = info.categoria;
    if (info.url_afiliado) el("of-link-afiliado").value = info.url_afiliado;

    if (info.imagem_url) {
      el("of-imagem").value = info.imagem_url;
      el("preview-foto").src = info.imagem_url;
      el("preview-foto").classList.remove("hidden");
    } else {
      el("preview-foto").classList.add("hidden");
    }

    el("id-detectado").textContent = info.anuncio_id
      ? `ID: ${info.anuncio_id}`
      : info.url.replace(/^https?:\/\/(www\.)?/, "").slice(0, 44);

    if (info.dica_cupom) {
      el("dica-cupom-pagina").textContent = `🎟️ ${info.dica_cupom}`;
      el("dica-cupom-pagina").classList.remove("hidden");
    } else {
      el("dica-cupom-pagina").classList.add("hidden");
    }

    renderizarCanais();
  } catch (_) {
    el("badge-plataforma").textContent = "Sem acesso à aba atual";
  }
}

async function enviarCaptura(aprovarDireto) {
  const canaisMarcados = Array.from(
    document.querySelectorAll('input[name="canal_destino"]:checked')
  ).map((c) => Number(c.value));

  if (!canaisMarcados.length) {
    mostrarResultado(false, "Escolha pelo menos um grupo para a oferta.");
    return;
  }
  if (canaisMarcados.length > 1) {
    const grupos = ESTADO.canais.filter((c) => canaisMarcados.includes(Number(c.id)));
    const acao = aprovarDireto ? "Aprovar" : "Enviar para revisão";
    if (!window.confirm(`${acao} em ${grupos.length} grupos?\n${grupos.map((c) => c.nome).join("\n")}`)) return;
  }

  const payload = {
    plataforma: ESTADO.plataformaDetectada,
    anuncio_id: ESTADO.anuncioIdDetectado,
    vendedor_id: ESTADO.vendedorIdDetectado,
    url: el("of-url").value.trim(),
    titulo: el("of-titulo").value.trim(),
    preco: el("of-preco").value.trim(),
    preco_original: el("of-preco-original").value.trim(),
    categoria: el("of-categoria").value.trim(),
    imagem_url: el("of-imagem").value.trim(),
    url_afiliado: el("of-link-afiliado").value.trim(),
    canais_ids: canaisMarcados,
    aprovar_direto: aprovarDireto,
  };

  const cupomValor = el("of-cupom-valor").value.trim();
  if (cupomValor) {
    payload.cupom = {
      codigo: el("of-cupom-codigo").value.trim(),
      tipo_desconto: el("of-cupom-tipo").value,
      valor_desconto: cupomValor,
      teto_desconto: el("of-cupom-teto").value.trim(),
      valido_ate_horas: el("of-cupom-horas").value.trim(),
      somente_pix: el("of-cupom-pix").checked,
    };
  }

  el("btn-aprovar").disabled = true;
  el("btn-revisao").disabled = true;

  try {
    const resp = await fetch(`${ESTADO.baseUrl}/api/extensao/capturar/`, {
      method: "POST",
      redirect: "error",
      headers: cabecalhosApi(),
      body: JSON.stringify(payload),
    });
    const dados = await resp.json();
    if (!resp.ok || !dados.ok) {
      mostrarResultado(false, "Falha ao capturar:", [dados.erro || `HTTP ${resp.status}`]);
      return;
    }

    const linhas = (dados.publicacoes || []).map(
      (p) => `✓ ${p.canal_nome}: ${p.estado_rotulo} (R$ ${p.preco_final})`
    );
    for (const av of dados.avisos || []) {
      linhas.push(`⚠️ ${av}`);
    }
    const primeiraPrevia =
      dados.publicacoes && dados.publicacoes[0] ? dados.publicacoes[0].texto_mensagem : "";

    mostrarResultado(true, `Oferta salva (${dados.anuncio_id})!`, linhas, primeiraPrevia);
    await consultarContextoMotor();
  } catch (_) {
    mostrarResultado(false, "Não foi possível conectar ao Hub.", [
      "Verifique se 'manage.py runserver' está aberto no PC.",
    ]);
  } finally {
    el("btn-aprovar").disabled = false;
    el("btn-revisao").disabled = false;
  }
}

async function enviarCupomAvulso(ev) {
  ev.preventDefault();
  const payload = {
    plataforma: el("cp-plataforma").value,
    codigo: el("cp-codigo").value.trim(),
    tipo_desconto: el("cp-tipo").value,
    valor_desconto: el("cp-valor").value.trim(),
    teto_desconto: el("cp-teto").value.trim(),
    pedido_minimo: el("cp-minimo").value.trim(),
    valido_ate_horas: el("cp-horas").value.trim(),
    escopo: el("cp-escopo").value,
    categoria: el("cp-categoria").value.trim(),
    somente_pix: el("cp-pix").checked,
  };

  try {
    const resp = await fetch(`${ESTADO.baseUrl}/api/extensao/cupons/`, {
      method: "POST",
      redirect: "error",
      headers: cabecalhosApi(),
      body: JSON.stringify(payload),
    });
    const dados = await resp.json();
    if (!resp.ok || !dados.ok) {
      mostrarResultado(false, "Erro ao salvar cupom:", [dados.erro || `HTTP ${resp.status}`]);
      return;
    }
    const c = dados.cupons[0];
    mostrarResultado(true, `Cupom ${c.codigo || c.nome} salvo no estoque!`, [
      `Plataforma: ${c.plataforma} · Desconto: ${c.valor_desconto} (${c.tipo_desconto})`,
    ]);
    el("cp-codigo").value = "";
    el("cp-valor").value = "";
  } catch (_) {
    mostrarResultado(false, "Falha de conexão com o Hub.");
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  await carregarConfigLocal();

  el("btn-toggle-cfg").addEventListener("click", () => {
    el("painel-cfg").classList.toggle("hidden");
  });

  el("btn-abrir-hub").addEventListener("click", () => {
    chrome.tabs.create({ url: `${ESTADO.baseUrl}/hub/` });
  });

  el("btn-salvar-cfg").addEventListener("click", async () => {
    try {
      await salvarConfigLocal();
    } catch (erro) {
      mostrarResultado(false, erro.message);
      return;
    }
    el("painel-cfg").classList.add("hidden");
    await consultarContextoMotor();
  });

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-pane").forEach((p) => p.classList.add("hidden"));
      btn.classList.add("active");
      el(btn.dataset.tab).classList.remove("hidden");
    });
  });

  el("cp-escopo").addEventListener("change", () => {
    el("wrap-cp-categoria").classList.toggle("hidden", el("cp-escopo").value !== "categoria");
  });

  el("btn-reler").addEventListener("click", lerAbaAtiva);

  el("btn-colar-link").addEventListener("click", async () => {
    try {
      const texto = (await navigator.clipboard.readText()).trim();
      if (texto) {
        el("of-link-afiliado").value = texto;
      }
    } catch (_) {
      el("of-link-afiliado").focus();
    }
  });

  el("form-oferta").addEventListener("submit", (ev) => {
    ev.preventDefault();
    enviarCaptura(true);
  });

  el("btn-revisao").addEventListener("click", () => {
    enviarCaptura(false);
  });

  el("form-cupom").addEventListener("submit", enviarCupomAvulso);

  await Promise.all([consultarContextoMotor(), lerAbaAtiva()]);
});
