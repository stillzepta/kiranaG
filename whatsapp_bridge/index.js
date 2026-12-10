import makeWASocket, {
  DisconnectReason,
  fetchLatestBaileysVersion,
  useMultiFileAuthState,
} from "@whiskeysockets/baileys";
import pino from "pino";
import qrcode from "qrcode-terminal";

const API_URL = process.env.KIRANA_API_URL || "http://127.0.0.1:8000/api/chat";
const DEMO_CUSTOMER = process.env.DEMO_CUSTOMER || ""; // Optional: force all chats to e.g. 9876543210 for demo
const ALLOW_SELF_CHAT = process.env.ALLOW_SELF_CHAT !== "false";

// Track bot-sent message IDs to prevent reply loops when testing via "Message Yourself"
const botSentIds = new Set();

function normalizePhone(jid) {
  const digits = jid.split("@")[0].split(":")[0].replace(/\D/g, "");
  return digits.length > 10 ? digits.slice(-10) : digits;
}

function extractText(msg) {
  const m = msg.message;
  if (!m) return "";
  return (
    m.conversation ||
    m.extendedTextMessage?.text ||
    m.imageMessage?.caption ||
    m.videoMessage?.caption ||
    ""
  ).trim();
}

async function startWhatsAppBridge() {
  const { state, saveCreds } = await useMultiFileAuthState("./auth_info");
  const { version } = await fetchLatestBaileysVersion();

  const sock = makeWASocket({
    version,
    auth: state,
    logger: pino({ level: "silent" }),
    printQRInTerminal: false,
  });

  sock.ev.on("creds.update", saveCreds);

  sock.ev.on("connection.update", (update) => {
    const { connection, lastDisconnect, qr } = update;
    if (qr) {
      console.log("\n📱 Scan this QR code in WhatsApp (Linked Devices -> Link a Device):\n");
      qrcode.generate(qr, { small: true });
    }
    if (connection === "open") {
      console.log("✅ WhatsApp connected to Kirana Store Agent!");
      console.log(`   Forwarding messages to: ${API_URL}`);
      if (DEMO_CUSTOMER) {
        console.log(`   Demo customer override: ${DEMO_CUSTOMER}`);
      }
    }
    if (connection === "close") {
      const statusCode = lastDisconnect?.error?.output?.statusCode;
      const shouldReconnect = statusCode !== DisconnectReason.loggedOut;
      console.log(`⚠️ Connection closed (${statusCode}). Reconnecting: ${shouldReconnect}`);
      if (shouldReconnect) {
        startWhatsAppBridge();
      } else {
        console.log("❌ Logged out. Delete whatsapp_bridge/auth_info and restart to scan QR again.");
      }
    }
  });

  sock.ev.on("messages.upsert", async ({ messages, type }) => {
    if (type !== "notify") return;

    for (const msg of messages) {
      const remoteJid = msg.key.remoteJid || "";
      if (!remoteJid || remoteJid.endsWith("@g.us") || remoteJid === "status@broadcast") {
        continue;
      }

      // Skip messages sent by this bot
      if (botSentIds.has(msg.key.id)) {
        botSentIds.delete(msg.key.id);
        continue;
      }

      // If fromMe and not self-chatting, skip
      const myJid = sock.user?.id ? sock.user.id.split(":")[0] + "@s.whatsapp.net" : "";
      const isSelfChat = remoteJid === myJid || remoteJid.endsWith("@lid");
      if (msg.key.fromMe && (!ALLOW_SELF_CHAT || !isSelfChat)) {
        continue;
      }

      const text = extractText(msg);
      if (!text) continue;

      const customerPhone = DEMO_CUSTOMER || normalizePhone(remoteJid);
      console.log(`📩 [${customerPhone}] ${text}`);

      try {
        const res = await fetch(API_URL, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ customer: customerPhone, message: text }),
        });

        if (!res.ok) {
          throw new Error(`API returned ${res.status}`);
        }

        const data = await res.json();
        const reply = data.reply || "Maaf kijiye, abhi server busy hai.";
        const sent = await sock.sendMessage(remoteJid, { text: reply });
        if (sent?.key?.id) {
          botSentIds.add(sent.key.id);
        }
        console.log(`📤 [${customerPhone}] Replied (${(data.mcp_trace || []).length} MCP calls)`);
      } catch (err) {
        console.error("❌ Error calling Kirana Agent API:", err.message);
      }
    }
  });
}

startWhatsAppBridge();
