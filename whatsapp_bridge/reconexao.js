import { DisconnectReason } from "@whiskeysockets/baileys";

export function temPareamento(creds) {
  // O pareamento por QR salva me.id. O Baileys usa essa identidade para fazer login.
  return Boolean(creds?.me?.id);
}

export function tratarQueda(codigo, pareada, numeroTentativas) {
  if (codigo === DisconnectReason.loggedOut) {
    return { estado: "needs_pairing", mensagem: "O WhatsApp encerrou o vínculo. Escaneie um novo QR Code.", limpar: true };
  }
  if (codigo === DisconnectReason.connectionReplaced) {
    return { estado: "disconnected", mensagem: "Outra conexão assumiu esta sessão. Feche a outra ponte antes de reconectar." };
  }
  if (codigo === DisconnectReason.forbidden || codigo === DisconnectReason.multideviceMismatch) {
    return { estado: "disconnected", mensagem: "O WhatsApp recusou a conexão. Confira os aparelhos conectados no celular." };
  }
  if (!pareada) {
    return { estado: "needs_pairing", mensagem: "O pareamento ficou incompleto. Clique em Conectar WhatsApp para gerar outro QR Code." };
  }
  const espera = codigo === DisconnectReason.restartRequired && numeroTentativas === 0
    ? 500
    : Math.min(60_000, 2_000 * 2 ** Math.min(numeroTentativas, 5));
  return { estado: "reconnecting", mensagem: "Tentando reconectar com o pareamento salvo.", espera };
}
