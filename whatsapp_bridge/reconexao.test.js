import assert from "node:assert/strict";
import { test } from "node:test";
import { DisconnectReason } from "@whiskeysockets/baileys";
import { temPareamento, tratarQueda } from "./reconexao.js";

test("reaproveita o pareamento por QR mesmo com registered falso", () => {
  const creds = { me: { id: "teste@s.whatsapp.net" }, registered: false };
  assert.equal(temPareamento(creds), true);
  assert.equal(tratarQueda(DisconnectReason.restartRequired, temPareamento(creds), 0).espera, 500);
  assert.equal(tratarQueda(DisconnectReason.connectionLost, temPareamento(creds), 0).estado, "reconnecting");
});

test("espaça as tentativas após quedas repetidas sem limpar o pareamento", () => {
  for (const [tentativas, espera] of [[0, 2000], [1, 4000], [10, 60_000]]) {
    const queda = tratarQueda(DisconnectReason.unavailableService, true, tentativas);
    assert.equal(queda.espera, espera);
    assert.equal(queda.limpar, undefined);
  }
});

test("distingue encerramento do vínculo, QR incompleto e conexão substituída", () => {
  assert.equal(tratarQueda(DisconnectReason.loggedOut, true, 0).limpar, true);
  const incompleta = tratarQueda(DisconnectReason.timedOut, temPareamento({ registered: false }), 0);
  assert.equal(incompleta.estado, "needs_pairing");
  assert.equal(incompleta.limpar, undefined);
  const substituida = tratarQueda(DisconnectReason.connectionReplaced, true, 0);
  assert.equal(substituida.estado, "disconnected");
  assert.equal(substituida.espera, undefined);
});
