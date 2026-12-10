/* Utilitários UI do Achadinhos Hub (Toast, Fetch CSRF, Renderizador de Bolha WhatsApp e Tema) */

const HubUI = (() => {
  function getCsrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    if (meta && meta.content) return meta.content;
    const match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  function toast(mensagem, tipo = "ok") {
    let stack = document.getElementById("hub-toast-stack");
    if (!stack) {
      stack = document.createElement("div");
      stack.id = "hub-toast-stack";
      stack.className = "toast-stack";
      document.body.appendChild(stack);
    }
    const el = document.createElement("div");
    el.className = `toast-item ${tipo === "erro" ? "erro" : ""}`;
    el.textContent = mensagem;
    stack.appendChild(el);
    setTimeout(() => {
      el.remove();
    }, 4500);
  }

  async function postJson(url, dados = {}) {
    const resp = await fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": getCsrfToken(),
      },
      body: JSON.stringify(dados),
    });
    const json = await resp.json().catch(() => ({ ok: false, erro: "Resposta inválida do servidor." }));
    if (!resp.ok || !json.ok) {
      throw new Error(json.erro || `Erro HTTP ${resp.status}`);
    }
    return json;
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatarMarkdownWhatsApp(textoBruto) {
    let html = escapeHtml(textoBruto || "");
    // Links clicáveis
    html = html.replace(
      /(https?:\/\/[^\s<]+)/g,
      '<a href="$1" target="_blank" rel="noopener">$1</a>'
    );
    // *negrito*
    html = html.replace(/\*([^*\n]+)\*/g, "<strong>$1</strong>");
    // ~riscado~
    html = html.replace(/~([^~\n]+)~/g, "<s>$1</s>");
    // De: R$ XX,XX sem til (ex.: canais Telegram) também exibe riscado visualmente na prévia
    html = html.replace(/\bDe:\s*(R\$\s*\d[\d.,]*)/g, "De: <s>$1</s>");
    // _itálico_
    html = html.replace(/(^|\s)_([^_\n]+)_(?=\s|$|[.,!?])/g, "$1<em>$2</em>");
    return html;
  }

  function alternarTema() {
    const atual = document.documentElement.getAttribute("data-theme") || "dark";
    const novo = atual === "light" ? "dark" : "light";
    document.documentElement.setAttribute("data-theme", novo);
    try {
      localStorage.setItem("achadinhos_hub_theme", novo);
    } catch {}
  }

  function inicializarTema() {
    try {
      const salvo = localStorage.getItem("achadinhos_hub_theme");
      if (salvo === "light" || salvo === "dark") {
        document.documentElement.setAttribute("data-theme", salvo);
      }
    } catch {}
  }

  inicializarTema();

  return {
    getCsrfToken,
    toast,
    postJson,
    escapeHtml,
    formatarMarkdownWhatsApp,
    alternarTema,
  };
})();
