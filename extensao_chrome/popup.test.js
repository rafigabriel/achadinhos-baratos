"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const vm = require("node:vm");

function carregar(permitido = true) {
  const campos = { "cfg-url": { value: "https://loja.example.org" }, "cfg-token": { value: "token1" } };
  const origens = [];
  const gravacoes = [];
  const contexto = vm.createContext({
    URL,
    document: { addEventListener() {}, getElementById: id => campos[id] },
    chrome: {
      permissions: { request: async pedido => { origens.push(...pedido.origins); return permitido; } },
      storage: { local: { set: async dados => gravacoes.push(dados) } },
    },
  });
  vm.runInContext(readFileSync(join(__dirname, "popup.js"), "utf8"), contexto);
  return { campos, origens, gravacoes, salvar: contexto.salvarConfigLocal };
}

test("pede acesso apenas ao domínio escolhido e recusa reaproveitar o token em outro cliente", async () => {
  const hub = carregar();
  await hub.salvar();
  assert.deepEqual(hub.origens, ["https://loja.example.org/*"]);
  hub.campos["cfg-url"].value = "https://outra.example.org";
  await assert.rejects(hub.salvar(), /token da nova instalação/);
  assert.equal(hub.gravacoes.length, 1);
});

test("recusa autorização negada, credencial na URL e HTTP remoto", async () => {
  const hub = carregar(false);
  await assert.rejects(hub.salvar(), /autorizado/);
  for (const url of ["https://senha@loja.example.org", "http://loja.example.org"]) {
    hub.campos["cfg-url"].value = url;
    await assert.rejects(hub.salvar(), /HTTPS/);
  }
  assert.equal(hub.gravacoes.length, 0);
});

test("preserva a conexão local sem pedir acesso a outro site", async () => {
  const hub = carregar();
  hub.campos["cfg-url"].value = "http://127.0.0.1:8000/";
  await hub.salvar();
  assert.equal(hub.origens.length, 0);
  assert.equal(hub.gravacoes[0].baseUrl, "http://127.0.0.1:8000");
});
