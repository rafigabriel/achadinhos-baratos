(() => {
  const byId = (id) => document.getElementById(id);
  const form = byId("form-grupo");
  const tipo = form.elements.tipo;
  const destino = form.elements.identificador_externo;
  const nome = form.elements.nome;
  const lista = byId("wa-grupo");
  const estadoWhatsApp = byId("wa-estado");
  let tipoAnterior = tipo.value;
  let consulta;
  let validadeQr = 0;

  function mostrarAplicativo() {
    byId("grupo-whatsapp").hidden = tipo.value !== "whatsapp";
    byId("grupo-telegram").hidden = tipo.value !== "telegram";
    if (tipo.value !== tipoAnterior) {
      destino.value = "";
      lista.value = "";
      tipoAnterior = tipo.value;
    }
  }

  function mostrarResumo() {
    const limite = form.elements.limite_diario.value;
    const intervalo = Number(form.elements.intervalo.value.replace(",", "."));
    const inicio = form.elements.janela_inicio.value;
    const fim = form.elements.janela_fim.value;
    const diaInteiro = form.elements.operar_24h.checked;
    byId("faixa-horario").hidden = diaInteiro;
    const janela = diaInteiro ? "a qualquer horário" : `das ${inicio} às ${fim}${fim < inicio ? " do dia seguinte" : ""}`;
    const dias = form.querySelectorAll('input[name="dias"]:checked').length;
    const resumo = `Até ${limite || "—"} posts por dia, ${janela}, em ${dias} dia(s) da semana. O intervalo mínimo é de ${intervalo || "—"} min.`;
    const minutos = (hora) => Number(hora.slice(0, 2)) * 60 + Number(hora.slice(3));
    const duracao = diaInteiro ? 1440 : (minutos(fim) - minutos(inicio) + 1440) % 1440;
    const capacidade = intervalo > 0 && duracao > 0 ? Math.ceil(duracao / intervalo) : 0;
    byId("resumo-grupo").textContent = capacidade && capacidade < Number(limite)
      ? `${resumo} Com esse horário cabem até ${capacidade} posts, antes de considerar outros grupos.`
      : resumo;
  }

  function atualizarWhatsApp(whatsapp, grupos) {
    // A Evolution só retorna o QR em /connect. A consulta de estado não deve apagá-lo.
    const imagem = byId("wa-qr-imagem");
    if (whatsapp.qr_data_url) {
      imagem.src = whatsapp.qr_data_url;
      validadeQr = Date.now() + 60000;
    }
    const mostrarQr = whatsapp.bridge_online && !whatsapp.connected && (
      whatsapp.qr_data_url || (whatsapp.provedor === "evolution" && validadeQr > Date.now())
    );
    if (!mostrarQr) {
      imagem.removeAttribute("src");
      validadeQr = 0;
    }
    byId("wa-qr").hidden = !mostrarQr;
    estadoWhatsApp.textContent = whatsapp.last_error || (whatsapp.connected ? "WhatsApp conectado"
      : !whatsapp.bridge_online ? "WhatsApp indisponível. Confira o serviço configurado."
      : mostrarQr ? "Escaneie o QR Code com o celular."
      : whatsapp.state === "needs_pairing" ? "Clique em Conectar WhatsApp para obter outro QR Code."
      : "Aguardando conexão do WhatsApp.");
    byId("wa-conectar").textContent = whatsapp.connected ? "Reconectar WhatsApp" : "Conectar WhatsApp";
    if (whatsapp.connected || !whatsapp.bridge_online || (!mostrarQr && ["needs_pairing", "disconnected"].includes(whatsapp.state))) {
      clearInterval(consulta);
    }
    if (Array.isArray(grupos)) {
      lista.replaceChildren(new Option("Escolha pelo nome", ""));
      for (const grupo of grupos) {
        const opcao = new Option(grupo.pode_publicar === false ? `${grupo.nome} (sem permissão de publicar)` : grupo.nome, grupo.jid);
        opcao.disabled = grupo.pode_publicar === false;
        lista.add(opcao);
      }
      lista.value = destino.value;
    }
  }

  async function buscarWhatsApp() {
    try {
      const resposta = await fetch(`${form.dataset.status}?incluir_grupos=1`, {cache: "no-store"});
      if (!resposta.ok) throw new Error();
      const dados = await resposta.json();
      atualizarWhatsApp(dados.whatsapp, dados.grupos);
    } catch {
      clearInterval(consulta);
      byId("wa-estado").textContent = "Não foi possível atualizar o WhatsApp. Tente novamente.";
    }
  }

  byId("wa-conectar").addEventListener("click", async (event) => {
    const botao = event.currentTarget;
    botao.disabled = true;
    try {
      const dados = await HubUI.postJson(form.dataset.whatsapp, { acao: "conectar" });
      atualizarWhatsApp(dados.whatsapp);
      clearInterval(consulta);
      if (dados.whatsapp.connected) await buscarWhatsApp();
      else if (["connecting", "reconnecting", "qr_ready"].includes(dados.whatsapp.state)) {
        consulta = setInterval(buscarWhatsApp, 3000);
      }
    } catch (erro) {
      byId("wa-estado").textContent = erro.message;
    } finally {
      botao.disabled = false;
    }
  });
  byId("wa-atualizar").addEventListener("click", buscarWhatsApp);
  lista.value = destino.value;
  lista.addEventListener("change", () => {
    destino.value = lista.value;
    if (lista.value) nome.value = lista.selectedOptions[0].text;
  });

  async function telegram(event, acao) {
    const botao = event.currentTarget;
    botao.disabled = true;
    try {
      const dados = await HubUI.postJson(form.dataset.telegram, { acao, endereco: byId("tg-endereco").value });
      if (dados.comando) {
        byId("tg-instrucao").textContent = `Adicione @${dados.bot} ao grupo e envie o comando abaixo. Depois, clique em Conferir código.`;
        byId("tg-mensagem").hidden = false;
        byId("tg-comando").value = dados.comando;
        byId("tg-conferir").hidden = false;
      } else {
        destino.value = dados.destino.id;
        nome.value = dados.destino.nome;
        form.elements.publico.checked = dados.destino.publico;
        byId("tg-instrucao").textContent = `${dados.destino.nome} confirmado. O bot pode publicar.`;
        byId("tg-conferir").hidden = true;
        byId("tg-mensagem").hidden = true;
      }
    } catch (erro) {
      byId("tg-instrucao").textContent = erro.message;
    } finally {
      botao.disabled = false;
    }
  }
  byId("tg-codigo").addEventListener("click", (e) => telegram(e, "gerar_codigo"));
  byId("tg-conferir").addEventListener("click", (e) => telegram(e, "conferir_codigo"));
  byId("tg-verificar").addEventListener("click", (e) => telegram(e, "verificar_endereco"));
  tipo.addEventListener("change", mostrarAplicativo);
  form.addEventListener("input", mostrarResumo);
  const dialogoExclusao = byId("exclusao-grupo");
  if (dialogoExclusao) {
    const conteudo = byId("exclusao-grupo-conteudo");
    const aviso = byId("exclusao-grupo-aviso");
    const carregando = byId("exclusao-grupo-carregando");
    const links = document.querySelectorAll("[data-abrir-exclusao-grupo]");
    let pedido;

    async function abrirExclusao(link, revisar = false) {
      if (dialogoExclusao.open) return;
      pedido?.abort();
      const atual = new AbortController();
      pedido = atual;
      conteudo.replaceChildren();
      carregando.hidden = false;
      aviso.textContent = "Carregando as buscas vinculadas…";
      aviso.hidden = false;
      dialogoExclusao.showModal();
      const url = new URL(link.href);
      url.searchParams.set("popup", "1");

      try {
        const resposta = await fetch(url, { signal: atual.signal, cache: "no-store" });
        if (atual.signal.aborted || !dialogoExclusao.open) return;
        if (resposta.redirected) {
          window.location.assign(link.href);
          return;
        }
        if (!resposta.ok) throw new Error();
        const pagina = new DOMParser().parseFromString(await resposta.text(), "text/html");
        const fragmento = pagina.querySelector("[data-conteudo-exclusao-grupo]");
        if (!fragmento) throw new Error();
        if (atual.signal.aborted) return;
        conteudo.replaceChildren(fragmento);
        carregando.hidden = true;
        aviso.hidden = !revisar;
        if (revisar) aviso.textContent = "Confira os vínculos atualizados antes de confirmar.";
        fragmento.querySelector("[data-cancelar-exclusao-grupo]").focus();
      } catch {
        if (!atual.signal.aborted) aviso.textContent = "Não foi possível carregar os vínculos. Feche o pop-up e tente novamente.";
      }
    }

    for (const link of links) {
      link.addEventListener("click", (event) => {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        abrirExclusao(link);
      });
      if (link.dataset.abrirExclusaoGrupo === dialogoExclusao.dataset.revisar) abrirExclusao(link, true);
    }
    dialogoExclusao.addEventListener("click", (event) => {
      if (event.target.closest("[data-cancelar-exclusao-grupo]")) dialogoExclusao.close();
    });
    dialogoExclusao.addEventListener("close", () => {
      if (!dialogoExclusao.open) pedido?.abort();
    });
  }
  mostrarAplicativo();
  mostrarResumo();
  if (["connecting", "reconnecting", "qr_ready"].includes(estadoWhatsApp.dataset.estado)) {
    consulta = setInterval(buscarWhatsApp, 3000);
  }
})();
