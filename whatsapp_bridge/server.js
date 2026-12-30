import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { fileURLToPath } from "node:url";
import makeWASocket, {
  areJidsSameUser,
  fetchLatestBaileysVersion,
  useMultiFileAuthState,
} from "@whiskeysockets/baileys";
import pino from "pino";
import QRCode from "qrcode";
import { temPareamento, tratarQueda } from "./reconexao.js";
import { conteudoOferta, modoConteudo } from "./vitrine.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT_DIR = path.resolve(__dirname, "..");
const SESSION_DIR = path.join(ROOT_DIR, ".whatsapp_session");
const ENV_PATH = path.join(ROOT_DIR, ".env");

function carregarDotenvRaiz() {
  if (!fs.existsSync(ENV_PATH)) return;
  const conteudo = fs.readFileSync(ENV_PATH, "utf8");
  for (const linhaBruta of conteudo.split(/\r?\n/)) {
    const linha = linhaBruta.trim();
    if (!linha || linha.startsWith("#") || !linha.includes("=")) continue;
    const idx = linha.indexOf("=");
    const chave = linha.slice(0, idx).trim();
    let valor = linha.slice(idx + 1).trim();
    if (
      (valor.startsWith('"') && valor.endsWith('"')) ||
      (valor.startsWith("'") && valor.endsWith("'"))
    ) {
      valor = valor.slice(1, -1);
    }
    if (["ACHADINHOS_WHATSAPP_PORT", "ACHADINHOS_WHATSAPP_TOKEN"].includes(chave) && !(chave in process.env)) {
      process.env[chave] = valor;
    }
  }
}

carregarDotenvRaiz();

const HOST = "127.0.0.1";
const PORT = Number(process.env.ACHADINHOS_WHATSAPP_PORT || 3001);
const BRIDGE_TOKEN = (process.env.ACHADINHOS_WHATSAPP_TOKEN || "").trim();

const logger = pino({ level: "silent" });

let sock = null;
let estadoConexao = "needs_pairing";
let qrDataUrl = "";
let usuarioConectado = null;
let ultimoErro = "";
let atualizadoEm = new Date().toISOString();
let inicializando = false;
let fechando = false;
let geracaoSessao = 0;
let timerReconexao = null;
let tentativas = 0;
let gravacaoCredenciais = Promise.resolve();
let versaoBaileys;

function atualizarEstado(novoEstado, erro = "") {
  estadoConexao = novoEstado;
  ultimoErro = erro;
  atualizadoEm = new Date().toISOString();
}

function atrasoHumanoMs(min = 1200, max = 2300) {
  const duracao = Math.floor(min + Math.random() * (max - min));
  return new Promise((resolve) => setTimeout(resolve, duracao));
}

function limparSessaoDisco() {
  if (!fs.existsSync(SESSION_DIR)) return;
  for (const arquivo of fs.readdirSync(SESSION_DIR, { withFileTypes: true })) {
    if (arquivo.isFile() && arquivo.name.endsWith(".json")) {
      fs.unlinkSync(path.join(SESSION_DIR, arquivo.name));
    }
  }
}

async function encerrarSessao(mensagem, revogar = false) {
  if (fechando) return;
  fechando = true;
  cancelarReconexao();
  tentativas = 0;
  geracaoSessao++;
  inicializando = false;
  const anterior = sock;
  sock = null;
  qrDataUrl = "";
  usuarioConectado = null;
  atualizarEstado("needs_pairing", mensagem);
  try {
    if (revogar && anterior) await anterior.logout().catch(() => {});
    await gravacaoCredenciais;
    limparSessaoDisco();
  } finally {
    fechando = false;
  }
}

function cancelarReconexao() {
  clearTimeout(timerReconexao);
  timerReconexao = null;
}

function aplicarQueda(queda) {
  atualizarEstado(queda.estado, queda.mensagem);
  if (queda.espera === undefined || timerReconexao !== null || fechando) return;
  tentativas++;
  timerReconexao = setTimeout(() => {
    timerReconexao = null;
    iniciarSocketWhatsApp({ somentePareada: true }).catch(() => {});
  }, queda.espera);
}

async function iniciarSocketWhatsApp({ somentePareada = false } = {}) {
  if (inicializando || sock || fechando) return;
  cancelarReconexao();
  const geracao = geracaoSessao;
  inicializando = true;
  let pareada = somentePareada;
  if (estadoConexao !== "reconnecting") atualizarEstado("connecting");
  try {
    await gravacaoCredenciais;
    if (geracao !== geracaoSessao) return;
    fs.mkdirSync(SESSION_DIR, { recursive: true });
    const { state, saveCreds } = await useMultiFileAuthState(SESSION_DIR);
    pareada = temPareamento(state.creds);
    if (geracao !== geracaoSessao) return;
    if (somentePareada && !pareada) {
      atualizarEstado("needs_pairing", "Clique em Conectar WhatsApp para vincular o aparelho.");
      return;
    }

    versaoBaileys ??= fetchLatestBaileysVersion().catch(() => null);
    const versao = await versaoBaileys;
    if (geracao !== geracaoSessao) return;
    const instancia = makeWASocket({
      ...(versao?.version ? { version: versao.version } : {}),
      logger,
      auth: state,
      printQRInTerminal: false,
      browser: ["Achadinhos Hub", "Chrome", "122.0.0"],
      syncFullHistory: false,
      markOnlineOnConnect: false,
    });
    sock = instancia;
    let qrMaisRecente;

    instancia.ev.on("creds.update", () => {
      if (sock !== instancia || geracao !== geracaoSessao) return;
      gravacaoCredenciais = gravacaoCredenciais.then(saveCreds).catch(() => {
        console.error("[Achadinhos WhatsApp Bridge] Não foi possível salvar o pareamento.");
      });
    });

    instancia.ev.on("connection.update", async (update) => {
      if (sock !== instancia || geracao !== geracaoSessao) return;
      const { connection, lastDisconnect, qr } = update;
      if (connection === "open") {
        cancelarReconexao();
        tentativas = 0;
        qrDataUrl = "";
        const user = instancia.user || {};
        usuarioConectado = {
          id: user.id || "",
          nome: user.name || user.verifiedName || "WhatsApp Conectado",
        };
        atualizarEstado("connected");
        console.log("[Achadinhos WhatsApp Bridge] WhatsApp conectado.");
        return;
      }

      if (connection === "close") {
        const codigo = lastDisconnect?.error?.output?.statusCode;
        sock = null;
        usuarioConectado = null;
        qrDataUrl = "";
        const queda = tratarQueda(codigo, temPareamento(state.creds), tentativas);
        if (queda.limpar) {
          await encerrarSessao(queda.mensagem).catch(() => {
            console.error("[Achadinhos WhatsApp Bridge] Não foi possível remover o vínculo encerrado.");
          });
        } else {
          aplicarQueda(queda);
        }
        console.log("[Achadinhos WhatsApp Bridge] Conexão encerrada.", codigo ?? "sem código", estadoConexao);
        return;
      }

      if (qr) {
        qrMaisRecente = qr;
        try {
          const imagem = await QRCode.toDataURL(qr, { margin: 1, width: 280 });
          if (sock !== instancia || estadoConexao === "connected" || qrMaisRecente !== qr) return;
          qrDataUrl = imagem;
          atualizarEstado("qr_ready");
        } catch {
          if (sock === instancia && estadoConexao !== "connected") {
            atualizarEstado("connecting", "Falha ao exibir o QR Code. Aguardando um novo código.");
          }
        }
      }
    });
  } catch {
    if (geracao !== geracaoSessao) return;
    if (pareada) aplicarQueda(tratarQueda(undefined, true, tentativas));
    else atualizarEstado("disconnected", "Não foi possível iniciar o WhatsApp. Tente novamente.");
  } finally {
    if (geracao === geracaoSessao) inicializando = false;
  }
}

function statusConexao() {
  return {
    ok: true,
    bridge_online: true,
    state: estadoConexao,
    connected: estadoConexao === "connected",
    me: usuarioConectado,
    qr_data_url: estadoConexao === "qr_ready" ? qrDataUrl : "",
    last_error: ultimoErro,
    updated_at: atualizadoEm,
  };
}

function autenticado(req) {
  if (!BRIDGE_TOKEN) return true;
  const enviado = String(req.headers["x-whatsapp-token"] || "").trim();
  if (!enviado) return false;
  const a = Buffer.from(enviado, "utf8");
  const b = Buffer.from(BRIDGE_TOKEN, "utf8");
  if (a.length !== b.length) return false;
  return crypto.timingSafeEqual(a, b);
}

function responderJson(res, status, payload) {
  const corpo = JSON.stringify(payload);
  res.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": Buffer.byteLength(corpo),
  });
  res.end(corpo);
}

function lerJsonRequisicao(req, maxBytes = 10_000_000) {
  return new Promise((resolve, reject) => {
    const pedacos = [];
    let total = 0;
    req.on("data", (chunk) => {
      total += chunk.length;
      if (total > maxBytes) {
        reject(new Error("Payload excedeu 10 MB."));
        req.destroy();
        return;
      }
      pedacos.push(chunk);
    });
    req.on("end", () => {
      try {
        const texto = Buffer.concat(pedacos).toString("utf8");
        resolve(texto ? JSON.parse(texto) : {});
      } catch {
        reject(new Error("JSON inválido."));
      }
    });
    req.on("error", reject);
  });
}

function normalizarJid(jidBruto) {
  const limpo = String(jidBruto || "").trim();
  if (!limpo) return "";
  if (limpo.includes("@")) return limpo;
  const digitos = limpo.replace(/\D/g, "");
  if (digitos.length >= 10 && digitos.length <= 15) {
    return `${digitos}@s.whatsapp.net`;
  }
  return limpo;
}

const server = http.createServer(async (req, res) => {
  if (!autenticado(req)) {
    return responderJson(res, 401, {
      ok: false,
      code: "unauthorized",
      error: "Token X-WhatsApp-Token inválido.",
    });
  }

  const url = new URL(req.url || "/", `http://${HOST}:${PORT}`);
  const rota = url.pathname;

  try {
    if (req.method === "GET" && rota === "/status") {
      return responderJson(res, 200, statusConexao());
    }

    if (req.method === "POST" && rota === "/connect") {
      if (!sock) {
        iniciarSocketWhatsApp().catch(() => {});
      }
      // Aguarda até ~4.5s para já devolver o QR Code pronto no primeiro clique
      const limite = Date.now() + 4500;
      while (
        Date.now() < limite &&
        ["connecting", "reconnecting"].includes(estadoConexao)
      ) {
        await new Promise((r) => setTimeout(r, 250));
      }
      return responderJson(res, 200, statusConexao());
    }

    if (req.method === "POST" && rota === "/logout") {
      await encerrarSessao("Reconecte pelo QR Code quando quiser vincular outro aparelho.", true);
      return responderJson(res, 200, statusConexao());
    }

    if (req.method === "GET" && rota === "/chats") {
      if (!sock || estadoConexao !== "connected") {
        return responderJson(res, 409, {
          ok: false,
          code: "not_connected",
          error: "Conecte o WhatsApp via QR Code antes de listar os grupos.",
        });
      }
      const gruposMap = await sock.groupFetchAllParticipating();
      const identidades = [sock.user?.id, sock.user?.lid].filter(Boolean);
      const grupos = Object.values(gruposMap || {}).map((g) => {
        const participantes = g.participants || [];
        const remetente = participantes.find((p) => [p.id, p.phoneNumber, p.lid].filter(Boolean)
          .some((id) => identidades.some((meuId) => areJidsSameUser(id, meuId))));
        return {
          jid: g.id,
          nome: g.subject || g.id,
          tipo: "grupo",
          participantes: participantes.length,
          somente_admin: Boolean(g.announce),
          pode_publicar: !g.announce || Boolean(remetente?.admin || remetente?.isAdmin || remetente?.isSuperAdmin),
        };
      });
      grupos.sort((a, b) => a.nome.localeCompare(b.nome, "pt-BR"));
      return responderJson(res, 200, { ok: true, chats: grupos });
    }

    if (req.method === "POST" && rota === "/send-text") {
      if (!sock || estadoConexao !== "connected") {
        return responderJson(res, 409, {
          ok: false,
          code: "not_connected",
          error: "WhatsApp desconectado na ponte local.",
        });
      }
      const body = await lerJsonRequisicao(req);
      const jid = normalizarJid(body.jid);
      const texto = String(body.texto || "").trim();
      if (!jid || !texto) {
        return responderJson(res, 400, {
          ok: false,
          code: "invalid_input",
          error: "Informe jid e texto.",
        });
      }
      try {
        await sock.sendPresenceUpdate("composing", jid);
      } catch {}
      await atrasoHumanoMs(1100, 2100);
      try {
        await sock.sendPresenceUpdate("paused", jid);
      } catch {}
      const enviado = await sock.sendMessage(jid, { text: texto });
      const msgId = enviado?.key?.id || "";
      return responderJson(res, 200, { ok: true, message_id: msgId, delivery_mode: "text" });
    }

    if (req.method === "POST" && rota === "/send-media") {
      if (!sock || estadoConexao !== "connected") {
        return responderJson(res, 409, {
          ok: false,
          code: "not_connected",
          error: "WhatsApp desconectado na ponte local.",
        });
      }
      const body = await lerJsonRequisicao(req);
      const jid = normalizarJid(body.jid);
      const legenda = String(body.legenda || "").trim();
      const base64 = String(body.imagem_base64 || "").trim();
      if (!jid || !legenda || !base64) {
        return responderJson(res, 400, {
          ok: false,
          code: "invalid_input",
          error: "Informe jid, legenda e imagem_base64.",
        });
      }
      const bufferImg = Buffer.from(base64, "base64");
      try {
        await sock.sendPresenceUpdate("composing", jid);
      } catch {}
      await atrasoHumanoMs(1300, 2400);
      const conexao = sock;
      const conteudo = await conteudoOferta(legenda, bufferImg, conexao.waUploadToServer);
      const enviado = await conexao.sendMessage(jid, conteudo);
      const msgId = enviado?.key?.id || "";
      return responderJson(res, 200, {
        ok: true,
        message_id: msgId,
        delivery_mode: modoConteudo(conteudo),
      });
    }

    if (req.method === "POST" && rota === "/edit-text") {
      if (!sock || estadoConexao !== "connected") {
        return responderJson(res, 409, {
          ok: false,
          code: "not_connected",
          error: "WhatsApp desconectado na ponte local.",
        });
      }
      const body = await lerJsonRequisicao(req);
      const jid = normalizarJid(body.jid);
      const messageId = String(body.message_id || "").trim();
      const texto = String(body.texto || "").trim();
      if (!jid || !messageId || !texto) {
        return responderJson(res, 400, {
          ok: false,
          code: "invalid_input",
          error: "Informe jid, message_id e texto.",
        });
      }
      await sock.sendMessage(jid, {
        text: texto,
        edit: { remoteJid: jid, fromMe: true, id: messageId },
      });
      return responderJson(res, 200, { ok: true });
    }

    return responderJson(res, 404, { ok: false, error: "Rota não encontrada." });
  } catch (err) {
    return responderJson(res, 500, {
      ok: false,
      code: "internal_error",
      error: String(err?.message || err),
    });
  }
});

process.on("unhandledRejection", (err) => {
  atualizarEstado(estadoConexao, String(err?.message || err || ""));
});

process.on("uncaughtException", (err) => {
  atualizarEstado("disconnected", String(err?.message || err || ""));
});

server.on("error", (err) => {
  console.error(`[Achadinhos WhatsApp Bridge] Falha no servidor HTTP: ${err.message}`);
  process.exitCode = 1;
});

server.listen(PORT, HOST, () => {
  console.log(`[Achadinhos WhatsApp Bridge] Escutando em http://${HOST}:${PORT}`);
  if (fs.existsSync(path.join(SESSION_DIR, "creds.json"))) {
    iniciarSocketWhatsApp({ somentePareada: true }).catch(() => {});
  }
});
