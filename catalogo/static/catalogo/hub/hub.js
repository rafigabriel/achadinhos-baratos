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
      stack.setAttribute("aria-live", "polite");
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

  function confirmar({ titulo, mensagem, rotulo = "Confirmar", perigosa = false }) {
    const dialogo = document.getElementById("hub-confirmacao");
    if (!dialogo || dialogo.open) return Promise.resolve(false);

    dialogo.querySelector("h2").textContent = titulo;
    dialogo.querySelector("p").textContent = mensagem;
    dialogo.toggleAttribute("data-perigo", perigosa);
    dialogo.querySelector('[data-icone-confirmacao="normal"]').hidden = perigosa;
    dialogo.querySelector('[data-icone-confirmacao="perigo"]').hidden = !perigosa;
    const botao = dialogo.querySelector('[value="confirmar"]');
    botao.textContent = rotulo;
    botao.classList.toggle("btn-danger", perigosa);
    botao.classList.toggle("btn-primary", !perigosa);
    dialogo.returnValue = "cancelar";
    return new Promise((resolver) => {
      dialogo.addEventListener("close", () => resolver(dialogo.returnValue === "confirmar"), { once: true });
      dialogo.showModal();
    });
  }

  document.addEventListener("click", (event) => {
    event.target.closest("button[data-abrir-confirmacao]")?.form?.requestSubmit();
  });

  document.addEventListener("submit", async (event) => {
    const formulario = event.target;
    const { confirmarTitulo, confirmarMensagem, confirmarRotulo, confirmarPerigo } = formulario.dataset;
    if (event.defaultPrevented || !confirmarTitulo) return;
    event.preventDefault();
    if (await confirmar({
      titulo: confirmarTitulo, mensagem: confirmarMensagem, rotulo: confirmarRotulo,
      perigosa: confirmarPerigo !== undefined,
    })) {
      HTMLFormElement.prototype.submit.call(formulario);
    }
  });

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatarMarkdownWhatsApp(textoBruto) {
    return String(textoBruto || "").split(/(https?:\/\/[^\s<>"']+)/g).map((parte, indice) => {
      if (indice % 2) {
        try {
          const url = new URL(parte);
          if (url.protocol === "http:" || url.protocol === "https:") {
            return `<a href="${escapeHtml(url.href)}" target="_blank" rel="noopener noreferrer">${escapeHtml(parte)}</a>`;
          }
        } catch {}
        return escapeHtml(parte);
      }
      return escapeHtml(parte)
        .replace(/\*([^*\n]+)\*/g, "<strong>$1</strong>")
        .replace(/~([^~\n]+)~/g, "<s>$1</s>")
        .replace(/\bDe:\s*(R\$\s*\d[\d.,]*)/g, "De: <s>$1</s>")
        .replace(/(^|\s)_([^_\n]+)_(?=\s|$|[.,!?])/g, "$1<em>$2</em>");
    }).join("");
  }

  function aplicarTema(tema) {
    document.documentElement.dataset.theme = tema;
    document.querySelector("[data-theme-toggle]")?.setAttribute("aria-pressed", String(tema === "dark"));
  }

  function alternarTema() {
    const atual = document.documentElement.dataset.theme;
    const novo = atual === "light" ? "dark" : "light";
    aplicarTema(novo);
    try {
      localStorage.setItem("achadinhos_hub_theme", novo);
    } catch {}
  }

  function inicializarTema() {
    try {
      const salvo = localStorage.getItem("achadinhos_hub_theme");
      if (salvo === "light" || salvo === "dark") {
        aplicarTema(salvo);
      }
    } catch {}
  }

  inicializarTema();
  document.addEventListener("DOMContentLoaded", () => {
    aplicarTema(document.documentElement.dataset.theme);
    document.querySelector("[data-theme-toggle]")?.addEventListener("click", alternarTema);
  });
  window.addEventListener("storage", (event) => {
    if (event.key === "achadinhos_hub_theme" && ["light", "dark"].includes(event.newValue)) aplicarTema(event.newValue);
  });

  return {
    getCsrfToken,
    toast,
    postJson,
    confirmar,
    escapeHtml,
    formatarMarkdownWhatsApp,
  };
})();
