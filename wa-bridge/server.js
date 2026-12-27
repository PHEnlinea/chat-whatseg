import http from 'node:http';
import { mkdir, appendFile, rm, writeFile } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn } from 'node:child_process';
import QRCode from 'qrcode';
import pino from 'pino';
import {
  DisconnectReason,
  downloadMediaMessage,
  fetchLatestBaileysVersion,
  getContentType,
  makeWASocket,
  useMultiFileAuthState
} from '@whiskeysockets/baileys';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PORT = Number(process.env.WA_BRIDGE_PORT || 3025);
const HOST = process.env.WA_BRIDGE_HOST || '127.0.0.1';
const TOKEN = process.env.WA_BRIDGE_TOKEN || 'change-me-local-token';
const APP_INGEST_URL = process.env.APP_INGEST_URL || 'http://127.0.0.1:8010/api/bridge/messages';
const APP_INGEST_TOKEN = process.env.APP_INGEST_TOKEN || TOKEN;
const AUTH_DIR = path.join(__dirname, 'auth');
const ACCOUNTS_AUTH_DIR = path.join(__dirname, 'auth-accounts');
const EVENTS_FILE = path.join(__dirname, 'events.ndjson');
const DELIVERY_EVENTS_FILE = path.join(__dirname, 'delivery-events.ndjson');
const MEDIA_DIR = path.join(__dirname, '..', 'data', 'media');

const sessions = new Map();
const DEFAULT_ACCOUNT_ID = '1';

function normalizeAccountId(value) {
  const clean = String(value || DEFAULT_ACCOUNT_ID).replace(/\D/g, '');
  return clean || DEFAULT_ACCOUNT_ID;
}

function authDirForAccount(accountId) {
  return accountId === DEFAULT_ACCOUNT_ID
    ? AUTH_DIR
    : path.join(ACCOUNTS_AUTH_DIR, accountId);
}

function createSession(accountId) {
  return {
    accountId,
    authDir: authDirForAccount(accountId),
    sock: null,
    connection: 'stopped',
    lastQr: '',
    lastQrDataUrl: '',
    me: null,
    lastConnectedAt: '',
    lastStateAt: new Date().toISOString(),
    lastError: '',
    lastPairingCode: '',
    lastPairingPhone: '',
    starting: false,
    recentMessages: [],
    pairingTimer: null,
    seenMessageKeys: new Set(),
    profilePictureCache: new Map()
  };
}

function sessionFor(accountId) {
  const normalized = normalizeAccountId(accountId);
  if (!sessions.has(normalized)) {
    sessions.set(normalized, createSession(normalized));
  }
  return sessions.get(normalized);
}

const logger = pino({ level: process.env.WA_BRIDGE_LOG_LEVEL || 'silent' });

function jsonResponse(res, status, payload) {
  const body = JSON.stringify(payload);
  res.writeHead(status, {
    'content-type': 'application/json; charset=utf-8',
    'content-length': Buffer.byteLength(body)
  });
  res.end(body);
}

function readJson(req) {
  return new Promise((resolve, reject) => {
    let body = '';
    req.on('data', chunk => {
      body += chunk;
      if (body.length > 35_000_000) {
        req.destroy();
        reject(new Error('Request body too large'));
      }
    });
    req.on('end', () => {
      if (!body) {
        resolve({});
        return;
      }
      try {
        resolve(JSON.parse(body));
      } catch (error) {
        reject(error);
      }
    });
    req.on('error', reject);
  });
}

function requireToken(req, res) {
  const auth = req.headers.authorization || '';
  const token = auth.startsWith('Bearer ') ? auth.slice(7) : '';
  if (token !== TOKEN) {
    jsonResponse(res, 401, { ok: false, error: 'unauthorized' });
    return false;
  }
  return true;
}

function normalizePhone(phone) {
  return String(phone || '').replace(/\D/g, '');
}

function jidForPhone(phone) {
  const clean = normalizePhone(phone);
  if (!clean) {
    throw new Error('phone is required');
  }
  return `${clean}@s.whatsapp.net`;
}

function cleanJid(jid) {
  const value = String(jid || '').trim();
  return /^[0-9A-Za-z_.:-]+@(s\.whatsapp\.net|lid|g\.us)$/.test(value) ? value : '';
}

function jidForPayload(payload) {
  const directJid = cleanJid(payload.jid || payload.replyJid || payload.remoteJid);
  if (directJid) {
    return directJid;
  }
  return jidForPhone(payload.phone);
}

function phoneFromJid(jid) {
  return String(jid || '').replace(/@.+$/, '').replace(/:.+$/, '').replace(/\D/g, '');
}

function phoneForMessage(message, remoteJid) {
  const key = message.key || {};
  const candidates = [
    key.senderPn,
    key.participantPn,
    key.participant,
    remoteJid
  ];
  for (const candidate of candidates) {
    const jid = String(candidate || '');
    if (!jid) {
      continue;
    }
    if (jid.includes('@s.whatsapp.net')) {
      return phoneFromJid(jid);
    }
  }
  return phoneFromJid(remoteJid);
}

function uniqueValues(values) {
  return [...new Set(values.filter(Boolean))];
}

function profileJidsForMessage(message, remoteJid) {
  const key = message.key || {};
  const phone = phoneForMessage(message, remoteJid);
  return uniqueValues([
    cleanJid(key.senderPn),
    cleanJid(key.participantPn),
    cleanJid(key.participant),
    phone ? jidForPhone(phone) : '',
    cleanJid(remoteJid)
  ]);
}

function mediaInfo(message) {
  const messageType = getContentType(message.message || {});
  const content = message.message?.[messageType] || {};
  const mimeType = content.mimetype || '';
  const caption = content.caption || '';
  const labels = {
    imageMessage: 'Imagen recibida',
    videoMessage: 'Video recibido',
    audioMessage: 'Audio recibido',
    documentMessage: 'Documento recibido',
    stickerMessage: 'Sticker recibido'
  };
  return {
    messageType,
    mediaKind: labels[messageType] ? messageType.replace('Message', '') : '',
    mediaLabel: labels[messageType] || '',
    mimeType,
    caption
  };
}

async function profilePictureForJid(session, jid) {
  if (!session.sock || !jid || jid.endsWith('@g.us')) {
    return '';
  }
  const cached = session.profilePictureCache.get(jid);
  if (cached && Date.now() - cached.at < 6 * 60 * 60 * 1000) {
    return cached.url;
  }
  try {
    const url = await session.sock.profilePictureUrl(jid, 'image');
    session.profilePictureCache.set(jid, { url: url || '', at: Date.now() });
    return url || '';
  } catch {
    session.profilePictureCache.set(jid, { url: '', at: Date.now() });
    return '';
  }
}

async function profilePictureForJids(session, jids) {
  for (const jid of uniqueValues(jids)) {
    if (!jid || jid.endsWith('@g.us')) {
      continue;
    }
    const url = await profilePictureForJid(session, jid);
    if (url) {
      return { url, jid };
    }
  }
  return { url: '', jid: '' };
}

function isVisibleMessage(message) {
  const messageType = getContentType(message.message || {});
  if (!messageType || messageType === 'protocolMessage' || messageType === 'senderKeyDistributionMessage') {
    return false;
  }
  return true;
}

function mediaExtension(mimeType, messageType) {
  if (mimeType.includes('png')) return 'png';
  if (mimeType.includes('webp')) return 'webp';
  if (mimeType.includes('gif')) return 'gif';
  if (mimeType.includes('mp4')) return 'mp4';
  if (mimeType.includes('mpeg')) return 'mp3';
  if (mimeType.includes('ogg')) return 'ogg';
  if (mimeType.includes('pdf')) return 'pdf';
  if (messageType === 'imageMessage') return 'jpg';
  if (messageType === 'videoMessage') return 'mp4';
  if (messageType === 'audioMessage') return 'ogg';
  return 'bin';
}

function outboundMediaKind(mimeType) {
  if (mimeType.startsWith('image/')) return 'image';
  if (mimeType.startsWith('video/')) return 'video';
  if (mimeType.startsWith('audio/')) return 'audio';
  return 'document';
}

function runFfmpeg(args) {
  const ffmpeg = process.env.FFMPEG_PATH || 'ffmpeg';
  return new Promise((resolve, reject) => {
    const child = spawn(ffmpeg, args, { windowsHide: true });
    let stderr = '';
    child.stderr.on('data', (chunk) => {
      stderr += chunk.toString();
    });
    child.on('error', reject);
    child.on('close', (code) => {
      if (code === 0) {
        resolve();
        return;
      }
      reject(new Error(stderr.trim() || `ffmpeg exited with ${code}`));
    });
  });
}

async function prepareAudioForWhatsApp(filePath, mimeType) {
  const normalizedMime = mimeType.split(';')[0].trim().toLowerCase();
  if (normalizedMime === 'audio/ogg' || normalizedMime === 'audio/opus') {
    return { filePath, mimeType: 'audio/ogg; codecs=opus', converted: false };
  }
  const parsed = path.parse(filePath);
  const outputPath = path.join(parsed.dir, `${parsed.name}.wa.ogg`);
  await runFfmpeg([
    '-y',
    '-i',
    filePath,
    '-avoid_negative_ts',
    'make_zero',
    '-ac',
    '1',
    '-c:a',
    'libopus',
    outputPath
  ]);
  return { filePath: outputPath, mimeType: 'audio/ogg; codecs=opus', converted: true };
}

async function mediaSendContent(payload) {
  const filePath = String(payload.filePath || '');
  const mimeType = String(payload.mimeType || 'application/octet-stream');
  const caption = String(payload.caption || '').trim();
  const fileName = String(payload.fileName || path.basename(filePath) || 'archivo');
  if (!filePath || !existsSync(filePath)) {
    throw new Error('filePath is required and must exist');
  }
  const kind = outboundMediaKind(mimeType);
  if (kind === 'image') {
    return { content: { image: { url: filePath }, caption, mimetype: mimeType }, kind };
  }
  if (kind === 'video') {
    return { content: { video: { url: filePath }, caption, mimetype: mimeType }, kind };
  }
  if (kind === 'audio') {
    try {
      const audio = await prepareAudioForWhatsApp(filePath, mimeType);
      return {
        content: { audio: { url: audio.filePath }, mimetype: audio.mimeType, ptt: true },
        kind
      };
    } catch (error) {
      console.warn(`No se pudo convertir audio con ffmpeg: ${error.message || error}`);
      return {
        content: {
          document: { url: filePath },
          mimetype: mimeType.split(';')[0] || 'audio/webm',
          fileName,
          caption: caption || 'Nota de voz'
        },
        kind: 'document'
      };
    }
  }
  return {
    content: {
      document: { url: filePath },
      mimetype: mimeType,
      fileName,
      caption
    },
    kind
  };
}

function sendMessageWithTimeout(session, jid, content, timeoutMs = 25000) {
  return Promise.race([
    session.sock.sendMessage(jid, content),
    new Promise((_, reject) => {
      setTimeout(() => reject(new Error('WhatsApp no respondio al envio a tiempo')), timeoutMs);
    })
  ]);
}

async function downloadMedia(session, entry, message) {
  if (!entry.mediaKind) {
    return entry;
  }
  try {
    await mkdir(MEDIA_DIR, { recursive: true });
    const buffer = await downloadMediaMessage(
      message,
      'buffer',
      {},
      { logger, reuploadRequest: session.sock?.updateMediaMessage }
    );
    const ext = mediaExtension(entry.mimeType, entry.messageType);
    const safeId = (entry.id || `${Date.now()}`).replace(/[^a-z0-9_-]/gi, '');
    const fileName = `${safeId}.${ext}`;
    await writeFile(path.join(MEDIA_DIR, fileName), buffer);
    entry.mediaUrl = `/media/${fileName}`;
  } catch (error) {
    entry.mediaError = error.message || String(error);
  }
  return entry;
}

async function recordMessage(session, direction, message) {
  if (!isVisibleMessage(message)) {
    return null;
  }
  const remoteJid = message.key?.remoteJid || '';
  const info = mediaInfo(message);
  const text =
    message.message?.conversation ||
    message.message?.extendedTextMessage?.text ||
    info.caption ||
    '';
  const profilePicture = await profilePictureForJids(session, profileJidsForMessage(message, remoteJid));
  const entry = {
    accountId: session.accountId,
    at: new Date().toISOString(),
    direction,
    id: message.key?.id || '',
    remoteJid,
    replyJid: remoteJid,
    phone: phoneForMessage(message, remoteJid),
    senderPn: message.key?.senderPn || '',
    fromMe: Boolean(message.key?.fromMe),
    pushName: message.pushName || '',
    profilePicUrl: profilePicture.url,
    profilePicJid: profilePicture.jid,
    accountPhone: normalizeProfile(session.me)?.phone || '',
    accountName: normalizeProfile(session.me)?.name || '',
    text: text || info.mediaLabel,
    messageType: info.messageType,
    mediaKind: info.mediaKind,
    mediaLabel: info.mediaLabel,
    mimeType: info.mimeType,
    mediaUrl: '',
    mediaError: ''
  };
  if (!entry.id && !entry.text) {
    return null;
  }
  await downloadMedia(session, entry, message);
  const messageKey = `${entry.direction}:${entry.remoteJid}:${entry.id || entry.text}`;
  const existingIndex = session.recentMessages.findIndex(item => {
    const itemKey = `${item.direction}:${item.remoteJid}:${item.id || item.text}`;
    return itemKey === messageKey;
  });
  if (existingIndex >= 0) {
    session.recentMessages[existingIndex] = {
      ...session.recentMessages[existingIndex],
      ...entry,
      at: session.recentMessages[existingIndex].at,
      pushName: entry.pushName || session.recentMessages[existingIndex].pushName,
      text: entry.text || session.recentMessages[existingIndex].text
    };
    await sendToPlatform(session.recentMessages[existingIndex]);
    return session.recentMessages[existingIndex];
  }
  if (session.seenMessageKeys.has(messageKey)) {
    return null;
  }
  session.seenMessageKeys.add(messageKey);
  if (session.seenMessageKeys.size > 500) {
    session.seenMessageKeys.clear();
    for (const item of session.recentMessages) {
      session.seenMessageKeys.add(`${item.direction}:${item.remoteJid}:${item.id || item.text}`);
    }
  }
  session.recentMessages.unshift(entry);
  session.recentMessages = session.recentMessages.slice(0, 50);
  await appendFile(EVENTS_FILE, `${JSON.stringify(entry)}\n`, 'utf8');
  await sendToPlatform(entry);
  return entry;
}

async function sendToPlatform(entry) {
  if (!APP_INGEST_URL) {
    return;
  }
  try {
    await fetch(APP_INGEST_URL, {
      method: 'POST',
      headers: {
        authorization: `Bearer ${APP_INGEST_TOKEN}`,
        'content-type': 'application/json'
      },
      body: JSON.stringify(entry)
    });
  } catch {
    // The local panel may be offline. The event is still kept in events.ndjson.
  }
}

async function recordDeliveryEvent(session, kind, payload) {
  const entry = {
    accountId: session.accountId,
    at: new Date().toISOString(),
    kind,
    payload
  };
  await appendFile(DELIVERY_EVENTS_FILE, `${JSON.stringify(entry)}\n`, 'utf8');
}

async function startSocket(session) {
  if (session.starting || session.connection === 'open') {
    return;
  }
  if (session.connection === 'logged_out') {
    await rm(session.authDir, { recursive: true, force: true });
    session.me = null;
    session.lastQr = '';
    session.lastQrDataUrl = '';
  }
  session.starting = true;
  session.connection = 'starting';
  session.lastStateAt = new Date().toISOString();
  session.lastError = '';
  await mkdir(session.authDir, { recursive: true });

  try {
    const { state, saveCreds } = await useMultiFileAuthState(session.authDir);
    const { version } = await fetchLatestBaileysVersion();

    session.sock = makeWASocket({
      auth: state,
      version,
      logger,
      printQRInTerminal: false,
      syncFullHistory: false,
      markOnlineOnConnect: false,
      browser: ['Ubuntu', 'Chrome', '120.0.0']
    });

    session.sock.ev.on('creds.update', saveCreds);

    session.sock.ev.on('connection.update', async update => {
      const { connection: current, lastDisconnect, qr } = update;
      if (qr) {
        session.lastQr = qr;
        session.lastQrDataUrl = await QRCode.toDataURL(qr, { margin: 1, width: 320 });
        session.lastPairingCode = '';
        session.connection = 'qr';
        session.lastStateAt = new Date().toISOString();
        startPairingTimeout(session);
      }
      if (current === 'open') {
        session.connection = 'open';
        session.lastQr = '';
        session.lastQrDataUrl = '';
        session.lastPairingCode = '';
        session.me = session.sock.user || null;
        session.lastConnectedAt = new Date().toISOString();
        session.lastStateAt = session.lastConnectedAt;
        clearPairingTimeout(session);
      }
      if (current === 'close') {
        clearPairingTimeout(session);
        const statusCode = lastDisconnect?.error?.output?.statusCode;
        const message = lastDisconnect?.error?.message || '';
        session.lastError = `Desconexion ${statusCode || 'sin codigo'}${message ? `: ${message}` : ''}`;
        console.error(`[${session.accountId}] ${session.lastError}`);
        const restartRequired = statusCode === DisconnectReason.restartRequired || statusCode === 515;
        const loggedOut = statusCode === DisconnectReason.loggedOut;
        session.connection = loggedOut ? 'logged_out' : 'closed';
        session.lastStateAt = new Date().toISOString();
        session.me = null;
        session.sock = null;
        if (restartRequired) {
          session.connection = 'restarting';
          setTimeout(() => startSocket(session).catch(error => {
            session.lastError = error.message || String(error);
            console.error(`[${session.accountId}] ${session.lastError}`);
          }), 1000);
        } else if (!loggedOut) {
          setTimeout(() => startSocket(session).catch(() => {}), 2500);
        }
      }
    });

    session.sock.ev.on('messages.upsert', async event => {
      for (const message of event.messages || []) {
        if (!message.message) {
          continue;
        }
        await recordMessage(session, message.key?.fromMe ? 'outbound' : 'inbound', message);
      }
    });

    session.sock.ev.on('messages.update', async updates => {
      await recordDeliveryEvent(session, 'messages.update', updates);
    });

    session.sock.ev.on('message-receipt.update', async updates => {
      await recordDeliveryEvent(session, 'message-receipt.update', updates);
    });
  } finally {
    session.starting = false;
  }
}

async function requestPhonePairingCode(session, phone) {
  const cleanPhone = normalizePhone(phone);
  if (cleanPhone.length < 8) {
    throw new Error('phone is required with country code');
  }
  if (!session.sock || session.connection === 'logged_out' || session.connection === 'closed' || session.connection === 'stopped') {
    await resetSession(session);
    await startSocket(session);
  }

  const startedAt = Date.now();
  while (!session.sock && Date.now() - startedAt < 15000) {
    await new Promise(resolve => setTimeout(resolve, 250));
  }
  if (!session.sock) {
    throw new Error('socket is not ready');
  }

  const code = await session.sock.requestPairingCode(cleanPhone);
  session.lastPairingCode = String(code || '').match(/.{1,4}/g)?.join('-') || String(code || '');
  session.lastPairingPhone = cleanPhone;
  session.lastQr = '';
  session.lastQrDataUrl = '';
  session.connection = 'pairing_code';
  session.lastStateAt = new Date().toISOString();
  startPairingTimeout(session);
  return { code: session.lastPairingCode, phone: cleanPhone };
}

function clearPairingTimeout(session) {
  if (session.pairingTimer) {
    clearTimeout(session.pairingTimer);
    session.pairingTimer = null;
  }
}

function startPairingTimeout(session) {
  clearPairingTimeout(session);
  session.pairingTimer = setTimeout(async () => {
    if (session.connection !== 'qr') {
      return;
    }
    session.lastError = 'El QR fue leido, pero WhatsApp no termino el emparejamiento. Genera un QR nuevo e intenta otra vez.';
    console.error(`[${session.accountId}] ${session.lastError}`);
    try {
      await resetSession(session);
      await startSocket(session);
    } catch (error) {
      session.lastError = error.message || String(error);
      console.error(`[${session.accountId}] ${session.lastError}`);
    }
  }, 60000);
}

async function logout(session) {
  if (session.sock) {
    await session.sock.logout();
  }
  session.sock = null;
  session.me = null;
  session.connection = 'logged_out';
  session.lastStateAt = new Date().toISOString();
  session.lastError = '';
  session.lastQr = '';
  session.lastQrDataUrl = '';
  await rm(session.authDir, { recursive: true, force: true });
}

async function resetSession(session) {
  if (session.sock) {
    try {
      await session.sock.logout();
    } catch {}
  }
  session.sock = null;
  session.me = null;
  session.connection = 'stopped';
  session.lastStateAt = new Date().toISOString();
  session.lastQr = '';
  session.lastQrDataUrl = '';
  session.lastPairingCode = '';
  session.lastPairingPhone = '';
  session.lastConnectedAt = '';
  session.lastError = '';
  await rm(session.authDir, { recursive: true, force: true });
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, `http://${req.headers.host}`);
  const accountId = normalizeAccountId(url.searchParams.get('accountId'));
  const session = sessionFor(accountId);

  if (url.pathname === '/health') {
    jsonResponse(res, 200, { ok: true, connection: session.connection });
    return;
  }

  if (!requireToken(req, res)) {
    return;
  }

  try {
    if (req.method === 'POST' && url.pathname === '/start') {
      await startSocket(session);
      jsonResponse(res, 200, { ok: true, accountId: session.accountId, connection: session.connection });
      return;
    }

    if (req.method === 'POST' && url.pathname === '/logout') {
      await logout(session);
      jsonResponse(res, 200, { ok: true, accountId: session.accountId, connection: session.connection });
      return;
    }

    if (req.method === 'POST' && url.pathname === '/reset') {
      await resetSession(session);
      await startSocket(session);
      jsonResponse(res, 200, { ok: true, accountId: session.accountId, connection: session.connection });
      return;
    }

    if (req.method === 'POST' && url.pathname === '/pairing-code') {
      const payload = await readJson(req);
      const targetSession = sessionFor(payload.accountId || accountId);
      const result = await requestPhonePairingCode(targetSession, payload.phone);
      jsonResponse(res, 200, { ok: true, accountId: targetSession.accountId, connection: targetSession.connection, ...result });
      return;
    }

    if (req.method === 'GET' && url.pathname === '/status') {
      jsonResponse(res, 200, {
        ok: true,
        accountId: session.accountId,
        connection: session.connection,
        hasQr: Boolean(session.lastQrDataUrl),
        qrDataUrl: session.lastQrDataUrl,
        me: session.me,
        profile: normalizeProfile(session.me),
        lastConnectedAt: session.lastConnectedAt,
        lastStateAt: session.lastStateAt,
        lastError: session.lastError,
        pairingCode: session.lastPairingCode,
        pairingPhone: session.lastPairingPhone,
        authExists: existsSync(session.authDir)
      });
      return;
    }

    if (req.method === 'GET' && url.pathname === '/messages') {
      jsonResponse(res, 200, { ok: true, accountId: session.accountId, messages: session.recentMessages });
      return;
    }

    if (req.method === 'POST' && url.pathname === '/profile-picture') {
      const payload = await readJson(req);
      const targetSession = sessionFor(payload.accountId || accountId);
      if (!targetSession.sock || targetSession.connection !== 'open') {
        jsonResponse(res, 409, { ok: false, error: 'whatsapp is not connected' });
        return;
      }
      const phone = normalizePhone(payload.phone);
      const jids = uniqueValues([
        cleanJid(payload.jid),
        cleanJid(payload.replyJid),
        cleanJid(payload.remoteJid),
        phone ? jidForPhone(phone) : ''
      ]);
      const profilePicture = await profilePictureForJids(targetSession, jids);
      jsonResponse(res, 200, {
        ok: true,
        accountId: targetSession.accountId,
        url: profilePicture.url,
        jid: profilePicture.jid
      });
      return;
    }

    if (req.method === 'POST' && url.pathname === '/send') {
      const payload = await readJson(req);
      const targetSession = sessionFor(payload.accountId || accountId);
      if (!targetSession.sock || targetSession.connection !== 'open') {
        jsonResponse(res, 409, { ok: false, error: 'whatsapp is not connected' });
        return;
      }
      const phone = normalizePhone(payload.phone);
      const targetJid = jidForPayload(payload);
      const text = String(payload.text || payload.body || '').trim();
      if (!phone || !text) {
        jsonResponse(res, 400, { ok: false, error: 'phone and text are required' });
        return;
      }
      const result = await sendMessageWithTimeout(targetSession, targetJid, { text });
      jsonResponse(res, 200, { ok: true, accountId: targetSession.accountId, id: result?.key?.id || '', jid: targetJid });
      return;
    }

    if (req.method === 'POST' && url.pathname === '/send-media') {
      const payload = await readJson(req);
      const targetSession = sessionFor(payload.accountId || accountId);
      if (!targetSession.sock || targetSession.connection !== 'open') {
        jsonResponse(res, 409, { ok: false, error: 'whatsapp is not connected' });
        return;
      }
      const phone = normalizePhone(payload.phone);
      const targetJid = jidForPayload(payload);
      if (!phone) {
        jsonResponse(res, 400, { ok: false, error: 'phone is required' });
        return;
      }
      const { content, kind } = await mediaSendContent(payload);
      const result = await sendMessageWithTimeout(targetSession, targetJid, content);
      jsonResponse(res, 200, { ok: true, accountId: targetSession.accountId, id: result?.key?.id || '', mediaKind: kind, jid: targetJid });
      return;
    }

    jsonResponse(res, 404, { ok: false, error: 'not found' });
  } catch (error) {
    jsonResponse(res, 500, { ok: false, error: error.message || String(error) });
  }
});

function normalizeProfile(user) {
  if (!user) {
    return null;
  }
  const id = String(user.id || '');
  return {
    id,
    phone: id.replace(/@.+$/, '').replace(/:.+$/, '').replace(/\D/g, ''),
    name: user.name || user.notify || '',
    platform: user.platform || '',
    raw: user
  };
}

server.listen(PORT, HOST, () => {
  console.log(`WhatsApp bridge listening on http://${HOST}:${PORT}`);
});
