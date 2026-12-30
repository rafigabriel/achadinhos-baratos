(() => {
  const painel = document.getElementById("automacao-hoje");
  const form = document.getElementById("automacao-form");
  const estado = document.getElementById("automacao-estado");
  const botao = form.querySelector("button");

  async function atualizar() {
    try {
      const resposta = await fetch(painel.dataset.status);
      if (!resposta.ok) return;
      const dados = await resposta.json();
      const ligada = !dados.pausada && (dados.servico_ativo || dados.iniciando || dados.motor_externo);
      estado.textContent = dados.pausada ? "Envios pausados" : dados.servico_ativo && dados.falhas_motor
        ? "Motor em recuperação" : dados.servico_ativo ? "Envios ativos"
        : dados.motor_externo ? "Aguardando o motor externo"
        : dados.iniciando ? "Aguardando o serviço de publicação" : "Automação desligada";
      estado.dataset.active = String(!dados.pausada && dados.servico_ativo && !dados.falhas_motor);
      botao.textContent = ligada ? "Pausar automação" : "Ativar automação";
      form.elements.acao.value = ligada ? "pausar_automacao" : "ativar_automacao";
    } catch {
      estado.dataset.active = "false";
      estado.textContent = "Sem conexão com o Hub";
    }
  }

  form.addEventListener("submit", async (event) => {
    if (form.elements.acao.value !== "ativar_automacao") return;
    event.preventDefault();
    if (await HubUI.confirmar({
      titulo: "Ativar automação?",
      mensagem: "O Hub vai buscar e enviar ofertas aos grupos configurados. As ofertas em revisão continuarão aguardando aprovação.",
      rotulo: "Ativar automação",
    })) {
      form.elements.acao.value = "ativar_automacao";
      form.submit();
    }
  });
  setInterval(atualizar, 5000);
})();
