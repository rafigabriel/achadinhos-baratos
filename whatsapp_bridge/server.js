import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { fileURLToPath } from "node:url";
import makeWASocket, {
  DisconnectReason,
  fetchLatestBaileysVersion,
  useMultiFileAuthState,
} from "@whiskeysockets/baileys";
import pino from "pino";
import QRCode from "qrcode";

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
    if (chave && !(chave in process.env)) {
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
let estadoConexao = "disconnected"; // disconnected | connecting | qr_ready | connected
let qrDataUrl = "";
let usuarioConectado = null;
let ultimoErro = "";
let atualizadoEm = new Date().toISOString();
let inicializando = false;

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
  if (fs.existsSync(SESSION_DIR)) {
    fs.rmSync(SESSION_DIR, { recursive: true, force: true });
  }
}

async function iniciarSocketWhatsApp() {
  if (inicializando) return;
  inicializando = true;
  try {
    fs.mkdirSync(SESSION_DIR, { recursive: true });
    const { state, saveCreds } = await useMultiFileAuthState(SESSION_DIR);
    let version = [2, 3000, 1017531287];
    try {
      const latest = await fetchLatestBaileysVersion();
      if (latest && latest.version) version = latest.version;
    } catch {
      // Mantém versão fallback estável caso esteja sem internet no boot
    }

    atualizarEstado("connecting");
    const instancia = makeWASocket({
      version,
      logger,
      auth: state,
      printQRInTerminal: false,
      browser: ["Achadinhos Hub", "Chrome", "122.0.0"],
      syncFullHistory: false,
      markOnlineOnConnect: false,
    });
    sock = instancia;

    instancia.ev.on("creds.update", saveCreds);

    instancia.ev.on("connection.update", async (update) => {
      const { connection, lastDisconnect, qr } = update;
      if (qr) {
        try {
          qrDataUrl = await QRCode.toDataURL(qr, { margin: 1, width: 280 });
          atualizarEstado("qr_ready");
        } catch (err) {
          atualizarEstado("disconnected", "Falha ao renderizar QR Code.");
        }
      }

      if (connection === "open") {
        qrDataUrl = "";
        const user = instancia.user || {};
        usuarioConectado = {
          id: user.id || "",
          nome: user.name || user.verifiedName || "WhatsApp Conectado",
        };
        atualizarEstado("connected");
      }

      if (connection === "close") {
        const codigo = lastDisconnect?.error?.output?.statusCode;
        const deslogado = codigo === DisconnectReason.loggedOut;
        sock = null;
        usuarioConectado = null;
        qrDataUrl = "";
        if (deslogado) {
          limparSessaoDisco();
          atualizarEstado("disconnected", "Sessão desconectada pelo aparelho.");
        } else {
          atualizarEstado("connecting", "Reconectando automaticamente...");
          setTimeout(() => {
            iniciarSocketWhatsApp().catch(() => {});
          }, 3500);
        }
      }
    });
  } catch (err) {
    atualizarEstado("disconnected", String(err?.message || err));
  } finally {
    inicializando = false;
  }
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
      return responderJson(res, 200, {
        ok: true,
        state: estadoConexao,
        connected: estadoConexao === "connected",
        me: usuarioConectado,
        qr_data_url: estadoConexao === "qr_ready" ? qrDataUrl : "",
        last_error: ultimoErro,
        updated_at: atualizadoEm,
      });
    }

    if (req.method === "POST" && rota === "/connect") {
      if (!sock || estadoConexao === "disconnected") {
        iniciarSocketWhatsApp().catch(() => {});
      }
      return responderJson(res, 200, {
        ok: true,
        state: estadoConexao,
        qr_data_url: qrDataUrl,
      });
    }

    if (req.method === "POST" && rota === "/logout") {
      try {
        if (sock) await sock.logout();
      } catch {
        // Ignora erro se já desconectado
      }
      sock = null;
      usuarioConectado = null;
      qrDataUrl = "";
      limparSessaoDisco();
      atualizarEstado("disconnected");
      return responderJson(res, 200, { ok: true, state: "disconnected" });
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
      const grupos = Object.values(gruposMap || {}).map((g) => ({
        jid: g.id,
        nome: g.subject || g.id,
        tipo: "grupo",
        participantes: Array.isArray(g.participants) ? g.participants.length : 0,
        somente_admin: Boolean(g.announce),
      }));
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
      return responderJson(res, 200, { ok: true, message_id: msgId });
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
      const enviado = await sock.sendMessage(jid, {
        image: bufferImg,
        caption: legenda,
        mimetype: "image/jpeg",
      });
      const msgId = enviado?.key?.id || "";
      return responderJson(res, 200, { ok: true, message_id: msgId });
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

server.listen(PORT, HOST, () => {
  console.log(`[Achadinhos WhatsApp Bridge] Escutando em http://${HOST}:${PORT}`);
  iniciarSocketWhatsApp().catch(() => {});
});
