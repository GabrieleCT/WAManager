process.env.NODE_TLS_REJECT_UNAUTHORIZED = '0';
const { default: makeWASocket, useMultiFileAuthState, DisconnectReason, fetchLatestBaileysVersion, getAggregateVotesInPollMessage, decryptPollVote, downloadMediaMessage } = require('@whiskeysockets/baileys');
const express = require('express');
const bodyParser = require('body-parser');
const axios = require('axios');
const cors = require('cors');
const fs = require('fs');
const path = require('path');
const LOG_FILE = path.join(__dirname, 'gateway.log');
const POLLS_FILE = path.join(__dirname, 'baileys_polls.json');
const LID_CACHE_FILE = path.join(__dirname, 'lid_cache.json');
const INBOUND_MEDIA_DIR = path.join(__dirname, 'inbound_media');
if (!fs.existsSync(INBOUND_MEDIA_DIR)) {
    try { fs.mkdirSync(INBOUND_MEDIA_DIR, { recursive: true }); } catch (_) {}
}
let lidToPhoneMap = new Map();
if (fs.existsSync(LID_CACHE_FILE)) {
    try {
        const raw = JSON.parse(fs.readFileSync(LID_CACHE_FILE, 'utf8'));
        for (const [k, v] of Object.entries(raw)) {
            lidToPhoneMap.set(k, v);
        }
        logToFile(`Caricati ${lidToPhoneMap.size} mapping LID da lid_cache.json`);
    } catch (e) {
        logToFile("Errore caricamento lid_cache.json: " + e.message);
    }
}

function saveLidCache() {
    try {
        const obj = {};
        for (const [k, v] of lidToPhoneMap.entries()) {
            obj[k] = v;
        }
        fs.writeFileSync(LID_CACHE_FILE, JSON.stringify(obj, null, 2));
    } catch (e) {
        logToFile("Errore salvataggio lid_cache.json: " + e.message);
    }
}

// Cache in memoria dei metadati dei gruppi per 10 minuti per evitare 'rate-overlimit'
const groupMetaCache = new Map();
async function getCachedGroupMetadata(groupId) {
    const now = Date.now();
    const cached = groupMetaCache.get(groupId);
    if (cached && (now - cached.timestamp < 10 * 60 * 1000)) {
        return cached.meta;
    }
    if (!sock) return null;
    const meta = await sock.groupMetadata(groupId);
    if (meta) {
        groupMetaCache.set(groupId, { meta, timestamp: now });
        if (Array.isArray(meta.participants)) {
            let updated = false;
            for (const p of meta.participants) {
                const actualNumber = p.phoneNumber ? p.phoneNumber : (p.id && !p.id.includes('@lid') ? p.id : null);
                const lid = p.lid || (p.id && p.id.includes('@lid') ? p.id : null);
                if (lid && actualNumber && !lidToPhoneMap.has(lid)) {
                    lidToPhoneMap.set(lid, actualNumber);
                    updated = true;
                }
            }
            if (updated) {
                saveLidCache();
            }
        }
    }
    return meta;
}
const AUTH_DIR = path.join(__dirname, 'baileys_auth_info');
const pino = require('pino');
const qrcode = require('qrcode-terminal');
const qrcodeData = require('qrcode');

let globalSettings = { debugMode: false };

let currentStatus = 'INITIALIZING';
let currentQrDataUrl = null;

const app = express();
app.use(cors());
app.use(bodyParser.json({ limit: '50mb' }));
app.use(bodyParser.urlencoded({ limit: '50mb', extended: true }));

const PORT = 4002;
const DJANGO_PORT = process.env.DJANGO_PORT || '8000';
const DJANGO_BASE_URL = process.env.DJANGO_BASE_URL || (fs.existsSync('/.dockerenv') ? 'http://backend:8000' : ('http://127.0.0.1:' + DJANGO_PORT));
const DJANGO_WEBHOOK_URL = process.env.DJANGO_WEBHOOK_URL || (DJANGO_BASE_URL + '/api/webhook/poll-vote/');

function logToFile(msg) {
    const logMsg = new Date().toISOString() + ' - ' + msg + '\n';
    fs.appendFileSync(LOG_FILE, logMsg);
    console.log(msg);
}

async function sendWebhookWithRetry(url, payload, maxRetries = 3) {
    for (let attempt = 1; attempt <= maxRetries; attempt++) {
        try {
            const resp = await axios.post(url, payload, { timeout: 30000 });
            logToFile(`Webhook response: ${JSON.stringify(resp.data)}`);
            return resp;
        } catch (err) {
            logToFile(`Errore risposta webhook (tentativo ${attempt}/${maxRetries}): ${err.message}`);
            if (attempt < maxRetries) {
                await new Promise(res => setTimeout(res, 1000 * attempt));
            }
        }
    }
}


process.on('uncaughtException', (err) => {
    logToFile('[UNCAUGHT EXCEPTION] ' + (err ? (err.message + '\n' + err.stack) : 'Unknown error'));
});

process.on('unhandledRejection', (reason, promise) => {
    logToFile('[UNHANDLED REJECTION] ' + (reason && reason.stack ? reason.stack : String(reason)));
});

// Gestione manuale dei sondaggi in memoria per decifrare i voti senza usare makeInMemoryStore
// POLLS_FILE defined above
let sentPolls = {};
if (fs.existsSync(POLLS_FILE)) {
    try {
        sentPolls = JSON.parse(fs.readFileSync(POLLS_FILE, 'utf8'));
    } catch (e) {
        logToFile("Errore caricamento baileys_polls.json: " + e.message);
    }
}
function savePoll(msgId, messageObj) {
    sentPolls[msgId] = messageObj;
    fs.writeFileSync(POLLS_FILE, JSON.stringify(sentPolls, null, 2));
}

const sentBotMessageIds = new Set();

// I 7 Gruppi WhatsApp dei Corsi (NON i gruppi scuola o chat personali)
const COURSE_GROUPS = new Set([
    '120363413142077023@g.us', // Ripamonti - Avanzato 21:30
    '120363429231746469@g.us', // Ripamonti - Intermedio 20:30
    '120363413761223316@g.us', // Ripamonti - Principiante 19:30
    '120363428160652062@g.us', // San Donato - Intermedio 20:30
    '120363430543730835@g.us', // San Donato - Intermedio 21:30
    '120363409906978742@g.us', // San Donato - Principiante 19:30
    '120363429253408231@g.us', // San Donato - Principiante 20:30
]);

let dynamicCourseGroups = new Set(COURSE_GROUPS);

async function refreshCourseGroups() {
    try {
        const res = await axios.get(DJANGO_BASE_URL + '/api/corsi/');
        if (Array.isArray(res.data)) {
            const newSet = new Set(COURSE_GROUPS);
            for (const c of res.data) {
                if (c.gruppo_whatsapp && c.gruppo_whatsapp.trim()) {
                    let gid = c.gruppo_whatsapp.trim();
                    if (!gid.endsWith('@g.us')) gid += '@g.us';
                    newSet.add(gid);
                }
            }
            dynamicCourseGroups = newSet;
        }
    } catch (_) {}
}
setInterval(refreshCourseGroups, 120000);
refreshCourseGroups();

let sock = null;
let isConnecting = false;
let lastDisconnectReason = null;

function clearAuthDir() {
    try {
        if (!fs.existsSync(AUTH_DIR)) return;
        for (const entry of fs.readdirSync(AUTH_DIR)) {
            const fullPath = path.join(AUTH_DIR, entry);
            try {
                fs.rmSync(fullPath, { recursive: true, force: true });
            } catch (errEntry) {
                logToFile(`Errore rimozione file auth ${entry}: ${errEntry.message}`);
            }
        }
        logToFile('Contenuto di baileys_auth_info svuotato con successo.');
    } catch (err) {
        logToFile('Errore pulizia baileys_auth_info: ' + err.message);
    }
}

async function connectToWhatsApp() {
    if (isConnecting) return;
    isConnecting = true;
    try {
        logToFile("Inizializzazione Baileys...");
        const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);

        let socketOpts = {
            auth: state,
            printQRInTerminal: true,
            logger: pino({ level: "silent" })
        };
        try {
            const { version } = await fetchLatestBaileysVersion();
            if (version) {
                socketOpts.version = version;
            }
        } catch (vErr) {
            logToFile("Avviso fetchLatestBaileysVersion fallito (uso versione default): " + vErr.message);
        }

        sock = makeWASocket(socketOpts);

        sock.ev.on('creds.update', saveCreds);

        sock.ev.on('connection.update', async (update) => {
            const { connection, lastDisconnect, qr } = update;
            if (qr) {
                logToFile('QR Code ricevuto, per favore scansionalo.');
                qrcode.generate(qr, { small: true });
                try {
                    currentQrDataUrl = await qrcodeData.toDataURL(qr);
                    currentStatus = 'QR';
                    lastDisconnectReason = null;
                } catch (err) {
                    console.error("Errore generazione QR image", err);
                }
            }
            if (connection === 'close') {
                const statusCode = lastDisconnect?.error?.output?.statusCode;
                const reasonMsg = lastDisconnect?.error ? lastDisconnect.error.message : 'sconosciuto';
                const shouldReconnect = statusCode !== DisconnectReason.loggedOut;
                lastDisconnectReason = statusCode ? `${reasonMsg} (code ${statusCode})` : reasonMsg;
                logToFile('Connessione chiusa. Motivo: ' + lastDisconnectReason + ' | Riconnessione: ' + shouldReconnect);
                currentStatus = 'DISCONNECTED';
                currentQrDataUrl = null;
                if (shouldReconnect) {
                    setTimeout(connectToWhatsApp, 2000);
                } else {
                    // Se è loggedOut (401), le credenziali non sono più valide.
                    // Svuotiamo il contenuto di baileys_auth_info (senza rimuovere il mountpoint Docker) e rigeneriamo il QR.
                    logToFile('Credenziali invalidate (Logout). Svuoto baileys_auth_info e riavvio...');
                    clearAuthDir();
                    setTimeout(connectToWhatsApp, 2000);
                }
            } else if (connection === 'open') {
                logToFile('Client WhatsApp pronto! (Baileys)');
                currentStatus = 'CONNECTED';
                currentQrDataUrl = null;
                lastDisconnectReason = null;
            }
        });

    sock.ev.on('messages.upsert', async m => {
        for (const msg of m.messages) {
            if (!msg.message) continue;

            const remoteJid = msg.key.remoteJid || '';

            // Estrazione sicura del messaggio interno (gestisce wrapper annidati)
            let innerMsg = msg.message;
            for (let depth = 0; depth < 6 && innerMsg; depth++) {
                if (innerMsg.ephemeralMessage?.message) {
                    innerMsg = innerMsg.ephemeralMessage.message;
                } else if (innerMsg.viewOnceMessage?.message) {
                    innerMsg = innerMsg.viewOnceMessage.message;
                } else if (innerMsg.viewOnceMessageV2?.message) {
                    innerMsg = innerMsg.viewOnceMessageV2.message;
                } else if (innerMsg.viewOnceMessageV2Extension?.message) {
                    innerMsg = innerMsg.viewOnceMessageV2Extension.message;
                } else if (innerMsg.documentWithCaptionMessage?.message) {
                    innerMsg = innerMsg.documentWithCaptionMessage.message;
                } else if (innerMsg.editedMessage?.message) {
                    innerMsg = innerMsg.editedMessage.message;
                } else {
                    break;
                }
            }

            // Salva allegati multimediali (immagini e documenti) inviati dagli allievi (chat 1:1 o gruppi)
            try {
                const isIncoming = !msg.key.fromMe;
                const hasMedia = innerMsg && (innerMsg.imageMessage || innerMsg.documentMessage);
                if (isIncoming && hasMedia) {
                    const sender = msg.key.participant || remoteJid;
                    const altJid = msg.key.participant ? msg.key.participantAlt : msg.key.remoteJidAlt;
                    let realPhone = sender;

                    if (altJid && !String(altJid).includes('@lid')) {
                        realPhone = altJid;
                        if (sender && sender.includes('@lid') && !lidToPhoneMap.has(sender)) {
                            lidToPhoneMap.set(sender, altJid);
                            saveLidCache();
                        }
                    } else if (realPhone && realPhone.includes('@lid')) {
                        if (lidToPhoneMap.has(realPhone)) {
                            realPhone = lidToPhoneMap.get(realPhone);
                        } else if (sock?.signalRepository?.lidMapping?.getPNForLID) {
                            try {
                                const pn = await sock.signalRepository.lidMapping.getPNForLID(realPhone);
                                if (pn) {
                                    realPhone = pn;
                                    lidToPhoneMap.set(sender, pn);
                                    saveLidCache();
                                }
                            } catch (_) {}
                        }
                        if (realPhone && realPhone.includes('@lid') && remoteJid.includes('@g.us')) {
                            try {
                                const groupMeta = await getCachedGroupMetadata(remoteJid);
                                const p = groupMeta?.participants?.find(part => part.id === sender || part.lid === sender);
                                const actualNumber = p?.phoneNumber || (p?.id && !p.id.includes('@lid') ? p.id : null);
                                if (actualNumber) {
                                    realPhone = actualNumber;
                                    lidToPhoneMap.set(sender, actualNumber);
                                    saveLidCache();
                                }
                            } catch (_) {}
                        }
                    }

                    let cleanPhone = String(realPhone || '').split('@')[0].split(':')[0].replace(/\D/g, '');
                    if (cleanPhone.startsWith('00')) cleanPhone = cleanPhone.slice(2);
                    if (cleanPhone) {
                        const contactMediaDir = path.join(INBOUND_MEDIA_DIR, cleanPhone);
                        if (!fs.existsSync(contactMediaDir)) {
                            fs.mkdirSync(contactMediaDir, { recursive: true });
                        }
                        const isDoc = !!innerMsg.documentMessage;
                        const mediaMsg = isDoc ? innerMsg.documentMessage : innerMsg.imageMessage;
                        const mimeLower = String(mediaMsg.mimetype || '').toLowerCase();
                        let ext = 'jpg';
                        if (isDoc) {
                            const origName = String(mediaMsg.fileName || '').trim();
                            const rawExt = origName.includes('.') ? origName.split('.').pop().trim().toLowerCase().replace(/[^a-z0-9]/g, '') : '';
                            if (rawExt) {
                                ext = rawExt;
                            } else if (mimeLower.includes('pdf')) {
                                ext = 'pdf';
                            } else if (mimeLower.includes('png')) {
                                ext = 'png';
                            } else if (mimeLower.includes('webp')) {
                                ext = 'webp';
                            } else if (mimeLower.includes('jpeg') || mimeLower.includes('jpg')) {
                                ext = 'jpg';
                            } else {
                                ext = 'bin';
                            }
                        } else if (mimeLower) {
                            if (mimeLower.includes('png')) ext = 'png';
                            else if (mimeLower.includes('webp')) ext = 'webp';
                            else if (mimeLower.includes('pdf')) ext = 'pdf';
                            else ext = 'jpg';
                        }
                        const msgTimestamp = Number(msg.messageTimestamp) ? Number(msg.messageTimestamp) * 1000 : Date.now();
                        const safeMsgId = (msg.key.id || 'msg_' + Date.now()).replace(/[^a-zA-Z0-9_-]/g, '');
                        const targetFile = path.join(contactMediaDir, `${msgTimestamp}_${safeMsgId}.${ext}`);
                        if (!fs.existsSync(targetFile)) {
                            downloadMediaMessage(msg, 'buffer', {}, {
                                logger: pino({ level: 'silent' }),
                                reuploadRequest: (msg) => sock.updateMediaMessage(msg)
                            }).then(buffer => {
                                if (buffer && buffer.length > 0) {
                                    fs.writeFileSync(targetFile, buffer);
                                    const metaFile = targetFile + '.meta.json';
                                    const metaData = {
                                        id: msg.key.id,
                                        timestamp: msgTimestamp,
                                        fileName: mediaMsg.fileName || path.basename(targetFile),
                                        mimetype: mediaMsg.mimetype || (isDoc ? 'application/pdf' : 'image/jpeg'),
                                        caption: mediaMsg.caption || '',
                                        size: buffer.length,
                                        sender: cleanPhone
                                    };
                                    fs.writeFileSync(metaFile, JSON.stringify(metaData, null, 2));
                                    logToFile(`[INBOUND MEDIA] Salvato allegato per ${cleanPhone}: ${path.basename(targetFile)} (${buffer.length} bytes)`);
                                }
                            }).catch(err => {
                                logToFile(`[INBOUND MEDIA] Errore download media per ${cleanPhone}: ${err.message}`);
                            });
                        }
                    }
                }
            } catch (errMedia) {
                logToFile(`[INBOUND MEDIA] Errore elaborazione media: ${errMedia.message}`);
            }

            // VERIFICA RIGOROSA: Intercetta SOLO i messaggi inviati nei 7 gruppi dei corsi!
            // I gruppi generali della scuola (es. San Donato 120363421055382619@g.us, Ripamonti),
            // le chat personali 1:1 e qualsiasi altro gruppo vengono TOTALMENTE IGNORATI.
            if (!dynamicCourseGroups.has(remoteJid)) {
                continue;
            }

            // Salta i messaggi inviati automaticamente dalle API del gateway
            if (msg.key && msg.key.id && sentBotMessageIds.has(msg.key.id)) {
                sentBotMessageIds.delete(msg.key.id);
                continue;
            }

            // 1. Estrazione del testo (gestisce conversation, extendedTextMessage, immagini/video/documenti con didascalia, ephemeral, viewOnce)

            const text = (
                innerMsg.conversation ||
                innerMsg.extendedTextMessage?.text ||
                innerMsg.imageMessage?.caption ||
                innerMsg.videoMessage?.caption ||
                innerMsg.documentMessage?.caption ||
                innerMsg.templateButtonReplyMessage?.selectedDisplayText ||
                innerMsg.buttonsResponseMessage?.selectedDisplayText ||
                innerMsg.listResponseMessage?.title ||
                ''
            ).trim();
            if (text) {
                let sender = msg.key.participant;
                if (!sender && msg.key.fromMe && sock && sock.user) {
                    sender = sock.user.id.split(':')[0] + '@s.whatsapp.net';
                }
                if (!sender) {
                    sender = remoteJid;
                }

                logToFile(`[CORSO WA] Messaggio intercettato nel gruppo corso ${remoteJid}: "${text}" da ${sender}`);

                // Risoluzione LID se necessario (da cache o metadati)
                let realSenderJid = sender;
                if (realSenderJid && realSenderJid.includes('@lid')) {
                    if (lidToPhoneMap.has(realSenderJid)) {
                        realSenderJid = lidToPhoneMap.get(realSenderJid);
                        logToFile(`[TEXT LID] LID ${sender} risolto da CACHE in numero reale: ${realSenderJid}`);
                    } else if (remoteJid.includes('@g.us')) {
                        try {
                            const groupMeta = await getCachedGroupMetadata(remoteJid);
                            if (groupMeta && Array.isArray(groupMeta.participants)) {
                                const p = groupMeta.participants.find(part => part.id === realSenderJid || (part.lid && part.lid === realSenderJid));
                                if (p) {
                                    const actualNumber = p.phoneNumber ? p.phoneNumber : (p.id && !p.id.includes('@lid') ? p.id : null);
                                    if (actualNumber) {
                                        realSenderJid = actualNumber;
                                        lidToPhoneMap.set(sender, realSenderJid);
                                        saveLidCache();
                                        logToFile(`[TEXT LID] LID ${sender} risolto via metadati in numero reale: ${realSenderJid}`);
                                    }
                                }
                            }
                        } catch (err) {
                            logToFile(`[TEXT LID] Errore metadati gruppo: ${err.message}`);
                        }
                    }
                }

                // Invia il messaggio al webhook di Django con retry automatico
                const payload = {
                    messageId: msg.key.id,
                    voter: realSenderJid,
                    groupId: remoteJid,
                    text: text,
                    pushName: msg.pushName || '',
                    action: 'text_message'
                };
                sendWebhookWithRetry(DJANGO_BASE_URL + '/api/webhook/whatsapp-message/', payload);
            }

            // 2. Gestione degli aggiornamenti ai SONDAGGI (Voti)
            if (msg.message.pollUpdateMessage) {
                try {
                    const pollCreationMsgKey = msg.message.pollUpdateMessage.pollCreationMessageKey;
                    const pollMsgId = pollCreationMsgKey.id;
                    const remoteJid = msg.key.remoteJid;

                    // Cerca il messaggio originale in memoria
                    const originalMsg = sentPolls[pollMsgId];
                    if (originalMsg) {
                        // Assicuriamoci che messageSecret sia un Buffer (potrebbe essere stato convertito in Base64 in JSON)
                        if (originalMsg.messageContextInfo && originalMsg.messageContextInfo.messageSecret) {
                            if (typeof originalMsg.messageContextInfo.messageSecret === 'string') {
                                originalMsg.messageContextInfo.messageSecret = Buffer.from(originalMsg.messageContextInfo.messageSecret, 'base64');
                            } else if (originalMsg.messageContextInfo.messageSecret.type === 'Buffer') {
                                originalMsg.messageContextInfo.messageSecret = Buffer.from(originalMsg.messageContextInfo.messageSecret.data);
                            }
                        }

                        const pollEncKey = originalMsg.messageContextInfo.messageSecret;
                        // Visto che salviamo solo i sondaggi inviati dal bot in sentPolls, il creator siamo sempre noi!
                        // WhatsApp Community bug: l'algoritmo di firma AES-GCM fallisce se il pollCreatorJid
                        // o il voterJid non matchano ESATTAMENTE quelli usati dal telefono per crittografare (JID vs LID).
                        const pollCreatorJids = [
                            sock.user.id.split(':')[0] + '@s.whatsapp.net',
                            sock.user.lid ? sock.user.lid.split(':')[0] + '@lid' : null,
                            msg.message.pollUpdateMessage.pollCreationMessageKey.participant
                        ].filter(Boolean);

                        const voterJids = [
                            msg.key.participant,
                            msg.key.remoteJid
                        ].filter(Boolean);

                        let dec = null;
                        let successCombo = null;

                        for (let creator of pollCreatorJids) {
                            for (let voter of voterJids) {
                                try {
                                    dec = decryptPollVote(msg.message.pollUpdateMessage.vote, {
                                        pollCreatorJid: creator,
                                        pollMsgId,
                                        pollEncKey,
                                        voterJid: voter
                                    });
                                    successCombo = { creator, voter };
                                    break;
                                } catch (err) { }
                            }
                            if (dec) break;
                        }

                        let selectedOptions = [];

                        if (!dec) {
                            logToFile(`DEBUG DECRYPT COMPLETELY FAILED per Utente: ${msg.key.participant || msg.key.remoteJid}. Tentati creator: ${pollCreatorJids}`);
                        } else {
                            logToFile(`DEBUG DECRYPT SUCCESS! Combo usata: ${JSON.stringify(successCombo)}`);
                            
                            // Abbiamo decrittato i voti (dec.selectedOptions contiene array di Uint8Array hash)
                            // Facciamo un manual map con gli hash SHA256 delle opzioni
                            const crypto = require('crypto');
                            const opts = originalMsg.pollCreationMessage?.options || [];
                            
                            for (const voteHash of dec.selectedOptions) {
                                const voteHashStr = Buffer.from(voteHash).toString('hex');
                                
                                for (const opt of opts) {
                                    const optHashBuffer = crypto.createHash('sha256').update(Buffer.from(opt.optionName || '')).digest();
                                    const optHashStr = optHashBuffer.toString('hex');
                                    
                                    if (voteHashStr === optHashStr) {
                                        selectedOptions.push(opt.optionName);
                                    }
                                }
                            }
                        }

                        // Risoluzione LID -> Numero di telefono (JID)
                        const voterJid = msg.key.participant || msg.key.remoteJid;
                        let realSenderJid = voterJid;
                        if (realSenderJid && realSenderJid.includes('@lid')) {
                            if (lidToPhoneMap.has(realSenderJid)) {
                                realSenderJid = lidToPhoneMap.get(realSenderJid);
                                logToFile(`[POLL LID] LID ${voterJid} risolto da CACHE in numero reale: ${realSenderJid}`);
                            } else if (msg.key.remoteJid.endsWith('@g.us')) {
                                try {
                                    const groupMeta = await getCachedGroupMetadata(msg.key.remoteJid);
                                    if (groupMeta && Array.isArray(groupMeta.participants)) {
                                        const p = groupMeta.participants.find(p => p.id === voterJid || p.lid === voterJid);
                                        if (p) {
                                            const actualNumber = p.phoneNumber ? p.phoneNumber : (p.id && !p.id.includes('@lid') ? p.id : null);
                                            if (actualNumber) {
                                                realSenderJid = actualNumber;
                                                lidToPhoneMap.set(voterJid, realSenderJid);
                                                saveLidCache();
                                                logToFile(`[POLL LID] LID ${voterJid} risolto via metadati in numero reale: ${realSenderJid}`);
                                            }
                                        }
                                    }
                                } catch (err) {
                                    logToFile(`Errore recupero metadati gruppo per risolvere LID: ${err.message}`);
                                }
                            }
                        }

                        logToFile(`Voto sondaggio rilevato! Utente Reale: ${realSenderJid}, Scelte: ${JSON.stringify(selectedOptions)}`);

                        const payload = {
                            pollMessageId: pollMsgId,
                            voter: realSenderJid,
                            selectedOptions: selectedOptions,
                            action: 'vote_update'
                        };

                        await sendWebhookWithRetry(DJANGO_WEBHOOK_URL, payload);
                    } else {
                        logToFile(`Messaggio sondaggio originale non trovato in memoria per ID: ${pollMsgId}. Impossibile decifrare il voto.`);
                    }
                } catch (err) {
                    logToFile("Errore poll update: " + err.message);
                }
            }
        }
    });
    } catch (err) {
        lastDisconnectReason = err.message || String(err);
        logToFile('Errore in connectToWhatsApp: ' + lastDisconnectReason + '. Riprovo tra 5s...');
        currentStatus = 'DISCONNECTED';
        currentQrDataUrl = null;
        setTimeout(connectToWhatsApp, 5000);
    } finally {
        isConnecting = false;
    }
}

connectToWhatsApp();

// Endpoint API per aggiornare le impostazioni dal backend
app.post('/api/settings', (req, res) => {
    if (req.body.debug_mode !== undefined) {
        globalSettings.debugMode = req.body.debug_mode;
        logToFile(`Debug mode impostato a: ${globalSettings.debugMode}`);
    }
    res.json({ success: true, settings: globalSettings });
});

// Endpoint API per inviare messaggi (o sondaggi) dal backend
app.post('/api/send', async (req, res) => {
    const { to, message, isGroup, isPoll, pollOptions } = req.body;
    
    try {
        if (!sock || currentStatus !== 'CONNECTED') {
            return res.status(503).json({
                success: false,
                error: 'Client WhatsApp non connesso (stato attuale: ' + currentStatus + ')'
            });
        }

        let chatId = String(to || '').trim();
        if (isGroup) {
            if (!chatId.endsWith('@g.us')) {
                chatId = `${chatId.replace('+', '').replace('@c.us', '')}@g.us`;
            }
        } else {
            if (chatId.endsWith('@lid')) {
                // Mantieni JID @lid invariato
            } else {
                let digits = chatId.replace('@s.whatsapp.net', '').replace('@c.us', '').replace(/\D/g, '');
                if (digits.startsWith('00')) {
                    digits = digits.substring(2);
                }
                if (digits.length >= 9 && digits.length <= 10 && digits.startsWith('3')) {
                    digits = '39' + digits;
                }
                chatId = `${digits}@s.whatsapp.net`;
            }
        }

        const sendWithTimeout = (promise, targetJid) => {
            return Promise.race([
                promise,
                new Promise((_, reject) =>
                    setTimeout(() => reject(new Error(`Timeout: la consegna a ${targetJid} non ha risposto entro 60s. Verifica che il numero sia valido e attivo su WhatsApp.`)), 60000)
                )
            ]);
        };
        
        if (isPoll && pollOptions && pollOptions.length > 0) {
            logToFile(`Invio sondaggio a ${chatId}...`);
            const response = await sendWithTimeout(sock.sendMessage(chatId, {
                poll: {
                    name: message,
                    values: pollOptions,
                    selectableCount: pollOptions.length // permesse scelte multiple
                }
            }), chatId);
            // Baileys restituisce un oggetto messaggio, prendiamo l'ID
            const msgId = response.key.id;
            // Salviamo il messaggio in memoria per decifrare i voti successivi
            savePoll(msgId, response.message);
            
            res.json({ success: true, response: { id: { _serialized: msgId } } });
        } else if (req.body.fileBase64 || req.body.documentBase64) {
            const rawB64 = req.body.fileBase64 || req.body.documentBase64;
            const fileBuffer = Buffer.from(rawB64, 'base64');
            const fileName = req.body.fileName || 'documento.pdf';
            const mimetype = req.body.mimetype || 'application/pdf';
            logToFile(`Invio documento (${fileName}, ${fileBuffer.length} bytes) a ${chatId}...`);
            const response = await sendWithTimeout(sock.sendMessage(chatId, {
                document: fileBuffer,
                mimetype: mimetype,
                fileName: fileName,
                caption: message || ''
            }), chatId);
            const msgId = response.key.id;
            res.json({ success: true, response: { id: { _serialized: msgId } } });
        } else {
            logToFile(`Invio messaggio testo a ${chatId}...`);
            const response = await sendWithTimeout(sock.sendMessage(chatId, { text: message }), chatId);
            const msgId = response.key.id;
            sentBotMessageIds.add(msgId);
            setTimeout(() => sentBotMessageIds.delete(msgId), 300000);
            res.json({ success: true, response: { id: { _serialized: msgId } } });
        }
    } catch (error) {
        logToFile("Errore invio messaggio: " + (error.message || error));
        res.status(500).json({ success: false, error: error.message || String(error) });
    }
});

app.post('/api/logout', async (req, res) => {
    try {
        logToFile('Richiesta di logout / reset sessione WhatsApp ricevuta.');
        if (sock) {
            try {
                await sock.logout();
            } catch (eLogout) {
                logToFile('Avviso durante sock.logout (procedo con pulizia locale): ' + (eLogout?.message || eLogout));
            }
            sock = null;
        }
        clearAuthDir();
        currentStatus = 'DISCONNECTED';
        currentQrDataUrl = null;
        setTimeout(connectToWhatsApp, 1500);
        res.json({ success: true, message: 'Sessione WhatsApp resettata. Nuovo QR in generazione...' });
    } catch (error) {
        logToFile("Errore logout: " + error);
        res.status(500).json({ success: false, error: error.message || error });
    }
});

app.listen(PORT, () => {
    console.log(`Gateway API in ascolto su porta ${PORT}`);
});

// Proxy HTTP porta 8082 -> Django (porta 50082) per callback Google OAuth e retrocompatibilita
try {
    const http = require('http');
    const proxy8082 = http.createServer((req, res) => {
        const targetPort = parseInt(DJANGO_PORT) || 50082;
        const options = {
            hostname: '127.0.0.1',
            port: targetPort,
            path: req.url,
            method: req.method,
            headers: { ...req.headers, host: `127.0.0.1:${targetPort}` }
        };
        const proxyReq = http.request(options, (proxyRes) => {
            res.writeHead(proxyRes.statusCode, proxyRes.headers);
            proxyRes.pipe(res, { end: true });
        });
        proxyReq.on('error', (err) => {
            res.writeHead(502, { 'Content-Type': 'text/plain' });
            res.end('Proxy Error (8082 -> ' + targetPort + '): ' + err.message);
        });
        req.pipe(proxyReq, { end: true });
    });
    proxy8082.listen(8082, '0.0.0.0', () => {
        console.log(`Proxy porta 8082 -> Django (${DJANGO_PORT || '50082'}) attivo per callback OAuth.`);
    });
    proxy8082.on('error', (err) => {
        console.log(`Avviso: proxy su porta 8082 non avviato (${err.message})`);
    });
} catch (e) {
    console.log(`Avviso inizializzazione proxy 8082: ${e.message}`);
}

// Endpoint per stato connessione e QR
app.get('/api/status', (req, res) => {
    res.json({
        status: currentStatus,
        qr: currentQrDataUrl,
        lastDisconnectReason: lastDisconnectReason
    });
});

// Endpoint per elencare tutti i gruppi WhatsApp a cui partecipa l'account
app.get('/api/groups', async (req, res) => {
    try {
        if (!sock || currentStatus !== 'CONNECTED') {
            return res.status(503).json({
                success: false,
                error: 'Client WhatsApp non connesso (stato attuale: ' + currentStatus + ')'
            });
        }
        logToFile('Recupero elenco gruppi partecipanti...');
        const allGroups = await sock.groupFetchAllParticipating();
        const list = Object.values(allGroups).map(g => ({
            id: g.id,
            subject: g.subject || 'Senza nome',
            participantsCount: g.participants ? g.participants.length : 0,
            creation: g.creation,
            owner: g.owner
        }));
        // Ordina alfabeticamente per nome gruppo
        list.sort((a, b) => a.subject.localeCompare(b.subject));
        res.json({
            success: true,
            count: list.length,
            groups: list
        });
    } catch (e) {
        logToFile(`Errore recupero elenco gruppi: ${e.message || e}`);
        res.status(500).json({ success: false, error: e.message || String(e) });
    }
});

// Endpoint per recuperare partecipanti di un gruppo WhatsApp (supporta JID @g.us e codici/link d'invito)
app.get('/api/groups/:groupId/participants', async (req, res) => {
    try {
        if (!sock || currentStatus !== 'CONNECTED') {
            return res.status(503).json({
                success: false,
                error: 'Client WhatsApp non connesso (stato attuale: ' + currentStatus + ')'
            });
        }

        let inputParam = (req.params.groupId || '').trim();
        let targetJid = inputParam;
        let inviteCode = null;

        // Estrai l'eventuale codice d'invito (anche se terminante con @g.us o prefissato da URL)
        let clean = inputParam.replace('https://chat.whatsapp.com/', '').replace('http://chat.whatsapp.com/', '').replace('@g.us', '').trim();
        const isRealJid = clean.startsWith('120363') || clean.includes('-');
        if (!isRealJid && clean.length >= 18 && clean.length <= 32) {
            inviteCode = clean;
        }

        // Se abbiamo individuato un codice d'invito, proviamo a risolverlo nel JID reale
        if (inviteCode) {
            logToFile(`Risoluzione codice di invito ${inviteCode}...`);
            try {
                const inviteInfo = await sock.groupGetInviteInfo(inviteCode);
                if (inviteInfo && inviteInfo.id) {
                    targetJid = inviteInfo.id;
                    logToFile(`Codice d'invito ${inviteCode} risolto in JID reale: ${targetJid} (${inviteInfo.subject})`);
                }
            } catch (invErr) {
                logToFile(`Tentativo groupGetInviteInfo fallito per ${inviteCode}: ${invErr.message}`);
            }
        }

        if (!targetJid.endsWith('@g.us')) {
            targetJid = `${targetJid}@g.us`;
        }
        targetJid = targetJid.replace('+', '');

        logToFile(`Recupero partecipanti per gruppo: ${targetJid}...`);
        let groupMeta = null;
        try {
            groupMeta = await sock.groupMetadata(targetJid);
        } catch (metaErr) {
            // Se fallisce, cerchiamo tra tutti i gruppi a cui partecipa l'account
            logToFile(`groupMetadata fallito per ${targetJid}, cerco tra i gruppi partecipanti...`);
            try {
                const participating = await sock.groupFetchAllParticipating();
                const found = Object.values(participating).find(g => 
                    g.id === targetJid ||
                    (inviteCode && g.id.includes(inviteCode)) ||
                    g.subject.toLowerCase() === inputParam.toLowerCase()
                );
                if (found) {
                    groupMeta = found;
                    targetJid = found.id;
                    logToFile(`Gruppo trovato tra i partecipanti: ${found.subject} (${found.id})`);
                } else {
                    throw metaErr;
                }
            } catch (pErr) {
                throw metaErr;
            }
        }

        if (!groupMeta || !groupMeta.participants) {
            return res.status(404).json({
                success: false,
                error: 'Gruppo non trovato o nessun partecipante disponibile'
            });
        }

        const participants = groupMeta.participants.map(p => {
            const rawId = p.phoneNumber || p.id || '';
            const phone = rawId.split('@')[0].replace('+', '');
            return {
                id: p.id,
                lid: p.lid || null,
                phone: phone,
                admin: p.admin || null
            };
        });

        res.json({
            success: true,
            groupId: targetJid,
            resolvedJid: targetJid,
            subject: groupMeta.subject || '',
            participantsCount: participants.length,
            participants: participants
        });
    } catch (error) {
        logToFile(`Errore recupero partecipanti gruppo: ${error.message || error}`);
        res.status(500).json({
            success: false,
            error: error.message || String(error)
        });
    }
});

// Endpoint per aggiungere un partecipante a un gruppo WhatsApp
app.post('/api/groups/:groupId/participants/add', async (req, res) => {
    try {
        if (!sock || currentStatus !== 'CONNECTED') {
            return res.status(503).json({
                success: false,
                error: 'Client WhatsApp non connesso (stato attuale: ' + currentStatus + ')'
            });
        }

        const { phone } = req.body;
        if (!phone) {
            return res.status(400).json({ success: false, error: 'Numero di telefono mancante.' });
        }

        let inputParam = (req.params.groupId || '').trim();
        let targetJid = inputParam;

        let clean = inputParam.replace('https://chat.whatsapp.com/', '').replace('http://chat.whatsapp.com/', '').replace('@g.us', '').trim();
        const isRealJid = clean.startsWith('120363') || clean.includes('-');
        if (!isRealJid && clean.length >= 18 && clean.length <= 32) {
            try {
                const inviteInfo = await sock.groupGetInviteInfo(clean);
                if (inviteInfo && inviteInfo.id) {
                    targetJid = inviteInfo.id;
                }
            } catch (invErr) {
                logToFile(`Tentativo groupGetInviteInfo fallito per ${clean}: ${invErr.message}`);
            }
        }

        if (!targetJid.endsWith('@g.us')) {
            targetJid = `${targetJid}@g.us`;
        }
        targetJid = targetJid.replace('+', '');

        // Normalizza il numero di telefono per WhatsApp JID
        let phoneDigits = String(phone).replace(/\D/g, '');
        if (!phoneDigits.startsWith('39') && phoneDigits.length === 10) {
            phoneDigits = '39' + phoneDigits;
        }
        const userJid = `${phoneDigits}@s.whatsapp.net`;

        logToFile(`Aggiunta utente ${userJid} al gruppo ${targetJid}...`);
        let result;
        try {
            result = await sock.groupParticipantsUpdate(targetJid, [userJid], 'add');
        } catch (err) {
            if (String(err.message || err).includes('rate-overlimit')) {
                logToFile(`Rate-overlimit rilevato per ${userJid} in ${targetJid}, attesa 2.5s e retry...`);
                await new Promise(r => setTimeout(r, 2500));
                result = await sock.groupParticipantsUpdate(targetJid, [userJid], 'add');
            } else {
                throw err;
            }
        }
        logToFile(`Risultato groupParticipantsUpdate: ${JSON.stringify(result)}`);

        const item = result && result[0] ? result[0] : null;
        const statusCode = item ? String(item.status) : '200';

        if (statusCode === '200') {
            return res.json({
                success: true,
                message: 'Allievo aggiunto con successo al gruppo WhatsApp!',
                status: '200',
                userJid: userJid
            });
        } else if (statusCode === '403') {
            let inviteLink = null;
            try {
                const code = await sock.groupInviteCode(targetJid);
                if (code) inviteLink = `https://chat.whatsapp.com/${code}`;
            } catch (_) {}
            return res.status(200).json({
                success: false,
                status: '403',
                error: "L'allievo ha impostazioni di privacy su WhatsApp che impediscono l'aggiunta diretta.",
                inviteLink: inviteLink
            });
        } else if (statusCode === '408') {
            return res.status(200).json({
                success: false,
                status: '408',
                error: "L'allievo ha lasciato il gruppo di recente. Riprova più tardi o inviagli il link."
            });
        } else if (statusCode === '409') {
            return res.json({
                success: true,
                message: "L'allievo fa già parte del gruppo WhatsApp.",
                status: '409',
                userJid: userJid
            });
        } else {
            return res.status(400).json({
                success: false,
                error: `Errore aggiunta partecipante (Codice WhatsApp: ${statusCode})`,
                status: statusCode
            });
        }
    } catch (error) {
        logToFile(`Errore aggiunta partecipante gruppo: ${error.message || error}`);
        res.status(500).json({
            success: false,
            error: error.message || String(error)
        });
    }
});

// Funzione helper per normalizzare numero di telefono in JID utente WhatsApp
function normalizeToUserJid(phone) {
    if (!phone) return null;
    let raw = String(phone).trim();
    if (raw.endsWith('@lid') || raw.endsWith('@s.whatsapp.net')) {
        return raw;
    }
    let digits = raw.replace(/\D/g, '');
    if (!digits) return null;
    if (!digits.startsWith('39') && digits.length === 10) {
        digits = '39' + digits;
    }
    return `${digits}@s.whatsapp.net`;
}

// Funzione helper per trovare tutti i JID (numero reale e LID associati) per un contatto
async function findAllTargetJidsForContact(phoneOrJid) {
    const jids = new Set();
    if (!phoneOrJid) return jids;

    const raw = String(phoneOrJid).trim();
    if (raw.endsWith('@lid')) {
        jids.add(raw);
    } else if (raw.endsWith('@s.whatsapp.net')) {
        jids.add(raw);
    }

    const cleanDigits = raw.replace(/\D/g, '');
    if (cleanDigits) {
        let phoneDigits = cleanDigits;
        if (!phoneDigits.startsWith('39') && phoneDigits.length === 10) {
            phoneDigits = '39' + phoneDigits;
        }
        jids.add(`${phoneDigits}@s.whatsapp.net`);

        const shortDigits = phoneDigits.startsWith('39') && phoneDigits.length > 10 ? phoneDigits.substring(2) : phoneDigits;

        // 0. Cerca in lidToPhoneMap (lid_cache.json)
        for (const [lid, mappedPhone] of lidToPhoneMap.entries()) {
            const mpDigits = String(mappedPhone || '').replace(/\D/g, '');
            if (mpDigits && (mpDigits === phoneDigits || mpDigits.endsWith(shortDigits) || shortDigits.endsWith(mpDigits))) {
                jids.add(lid.endsWith('@lid') ? lid : `${lid}@lid`);
            }
        }

        // 1. Cerca nei gruppi partecipanti per trovare LID
        try {
            if (sock) {
                const allGroups = await sock.groupFetchAllParticipating();
                for (const gid of Object.keys(allGroups)) {
                    const g = allGroups[gid];
                    if (!g || !g.participants) continue;
                    for (const part of g.participants) {
                        const pDigits = (part.phoneNumber || part.id || '').replace(/\D/g, '');
                        if (pDigits === phoneDigits || pDigits.endsWith(shortDigits) || shortDigits.endsWith(pDigits)) {
                            if (part.lid) {
                                jids.add(part.lid.endsWith('@lid') ? part.lid : `${part.lid}@lid`);
                            }
                            if (part.id && part.id.endsWith('@lid')) {
                                jids.add(part.id);
                            }
                        }
                    }
                }
            }
        } catch (gErr) {
            logToFile(`Avviso ricerca LID nei gruppi per ${phoneOrJid}: ${gErr.message}`);
        }

        // 2. Cerca in gateway.log per estrarre eventuali LID storici associati a questo numero
        if (fs.existsSync(LOG_FILE)) {
            try {
                const logData = fs.readFileSync(LOG_FILE, 'utf8');
                const logLines = logData.split('\n');
                for (const line of logLines) {
                    if (line.includes(phoneDigits) || line.includes(shortDigits)) {
                        const matchLids = line.match(/(\d+@lid)/g);
                        if (matchLids) {
                            matchLids.forEach(l => jids.add(l));
                        }
                    }
                }
            } catch (lErr) {
                logToFile(`Avviso ricerca LID in gateway.log: ${lErr.message}`);
            }
        }
    }

    return jids;
}

// Funzione helper per cancellare definitivamente una chat (clear + delete per ciascun JID)
async function executeChatDeletion(targetJid) {
    const nowSec = Math.floor(Date.now() / 1000);
    const lastMessagesPayload = {
        lastMessageTimestamp: nowSec
    };

    let success = false;
    // 1. Clear chat messages
    try {
        await sock.chatModify({
            clear: true,
            lastMessages: lastMessagesPayload
        }, targetJid);
        logToFile(`Chat con ${targetJid} ripulita con clearChatAction.`);
        success = true;
    } catch (clearErr) {
        logToFile(`Tentativo clearChatAction per ${targetJid}: ${clearErr.message}`);
    }

    // 2. Delete chat container
    try {
        await sock.chatModify({
            delete: true,
            lastMessages: lastMessagesPayload
        }, targetJid);
        logToFile(`Chat con ${targetJid} eliminata con deleteChatAction.`);
        success = true;
    } catch (delErr) {
        logToFile(`Tentativo deleteChatAction per ${targetJid}: ${delErr.message}`);
    }

    return success;
}

// Funzione helper per risolvere groupId/link d'invito in JID reale del gruppo
async function resolveTargetGroupId(inputParam) {
    if (!inputParam) return null;
    let raw = String(inputParam).trim();
    if (raw.includes('?')) raw = raw.split('?')[0].trim();
    let clean = raw.replace('https://chat.whatsapp.com/', '')
                   .replace('http://chat.whatsapp.com/', '')
                   .replace('chat.whatsapp.com/', '')
                   .replace('@g.us', '')
                   .trim();
    const isRealJid = (clean.startsWith('120363') && /^\d+$/.test(clean)) || clean.includes('-');
    if (isRealJid) {
        let jid = clean.endsWith('@g.us') ? clean : `${clean}@g.us`;
        return jid.replace('+', '');
    }
    if (clean.length >= 18 && clean.length <= 32) {
        try {
            const inviteInfo = await sock.groupGetInviteInfo(clean);
            if (inviteInfo && inviteInfo.id) {
                let jid = inviteInfo.id.endsWith('@g.us') ? inviteInfo.id : `${inviteInfo.id}@g.us`;
                return jid.replace('+', '');
            }
        } catch (invErr) {
            logToFile(`Tentativo groupGetInviteInfo fallito per ${clean}: ${invErr.message}`);
        }
    }
    let jid = clean.endsWith('@g.us') ? clean : `${clean}@g.us`;
    return jid.replace('+', '');
}

// Helper per verificare se un partecipante di un gruppo corrisponde al contatto cercato
function participantMatchesContact(part, targetJids, phoneDigits, shortDigits) {
    if (!part) return false;
    if (part.id && targetJids.has(part.id)) return true;
    if (part.lid && targetJids.has(part.lid)) return true;
    if (part.phoneNumber && targetJids.has(part.phoneNumber)) return true;

    const candidates = [part.id, part.phoneNumber, part.lid];
    for (const c of candidates) {
        if (!c) continue;
        const cDigits = String(c).split('@')[0].replace(/\D/g, '');
        if (cDigits && (cDigits === phoneDigits || (shortDigits.length >= 7 && (cDigits.endsWith(shortDigits) || shortDigits.endsWith(cDigits))))) {
            return true;
        }
    }
    if (part.id && lidToPhoneMap.has(part.id)) {
        const mappedDigits = String(lidToPhoneMap.get(part.id) || '').replace(/\D/g, '');
        if (mappedDigits && (mappedDigits === phoneDigits || (shortDigits.length >= 7 && (mappedDigits.endsWith(shortDigits) || shortDigits.endsWith(mappedDigits))))) {
            return true;
        }
    }
    return false;
}

// Helper per rimuovere un partecipante da un gruppo verificando l'esito reale di Baileys
async function removeParticipantFromGroup(gid, phone, targetJids, prefetchedMeta = null) {
    const cleanDigits = String(phone || '').replace(/\D/g, '');
    let phoneDigits = cleanDigits;
    if (!phoneDigits.startsWith('39') && phoneDigits.length === 10) {
        phoneDigits = '39' + phoneDigits;
    }
    const shortDigits = phoneDigits.startsWith('39') && phoneDigits.length > 10 ? phoneDigits.substring(2) : phoneDigits;

    let meta = prefetchedMeta;
    if (!meta) {
        try {
            meta = await sock.groupMetadata(gid);
        } catch (mErr) {
            logToFile(`Avviso lettura metadata gruppo ${gid}: ${mErr.message}`);
        }
    }

    const jidsToRemove = new Set();
    if (meta && Array.isArray(meta.participants)) {
        for (const p of meta.participants) {
            if (participantMatchesContact(p, targetJids, phoneDigits, shortDigits)) {
                if (p.id) jidsToRemove.add(p.id);
                if (p.lid && !p.id) jidsToRemove.add(p.lid);
            }
        }
    }

    // Se non abbiamo trovato corrispondenza nei partecipanti del gruppo, l'utente non è nel gruppo
    if (meta && Array.isArray(meta.participants) && jidsToRemove.size === 0) {
        return { removed: false, notInGroup: true, jids: [] };
    }

    // Fallback se metadata non disponibile
    if (jidsToRemove.size === 0) {
        jidsToRemove.add(normalizeToUserJid(phone));
    }

    const jidList = Array.from(jidsToRemove);
    logToFile(`Rimozione di [${jidList.join(', ')}] dal gruppo ${gid}...`);
    const result = await sock.groupParticipantsUpdate(gid, jidList, 'remove');
    logToFile(`Risultato groupParticipantsUpdate (remove) su ${gid}: ${JSON.stringify(result)}`);
    groupMetaCache.delete(gid);

    if (Array.isArray(result) && result.length > 0) {
        const failedItems = result.filter(item => String(item.status) !== '200');
        const okItems = result.filter(item => String(item.status) === '200');
        if (okItems.length > 0) {
            return { removed: true, notInGroup: false, jids: jidList, result };
        }
        const statuses = failedItems.map(i => `${i.jid || '?'}:${i.status}`).join(', ');
        return {
            removed: false,
            notInGroup: failedItems.every(i => String(i.status) === '404'),
            error: `WhatsApp ha rifiutato la rimozione (${statuses}). Verifica che il bot sia amministratore del gruppo.`,
            result,
        };
    }

    return { removed: true, notInGroup: false, jids: jidList, result };
}

// Endpoint per rimuovere un partecipante da un gruppo WhatsApp
app.post('/api/groups/:groupId/participants/remove', async (req, res) => {
    try {
        if (!sock || currentStatus !== 'CONNECTED') {
            return res.status(503).json({
                success: false,
                error: 'Client WhatsApp non connesso (stato attuale: ' + currentStatus + ')'
            });
        }

        const { phone } = req.body;
        if (!phone) {
            return res.status(400).json({ success: false, error: 'Numero di telefono mancante.' });
        }

        const targetJid = await resolveTargetGroupId(req.params.groupId);
        const targetJids = await findAllTargetJidsForContact(phone);
        const outcome = await removeParticipantFromGroup(targetJid, phone, targetJids);

        if (!outcome.removed && !outcome.notInGroup) {
            return res.status(400).json({
                success: false,
                error: outcome.error || 'Impossibile rimuovere il partecipante dal gruppo WhatsApp.',
                result: outcome.result
            });
        }

        return res.json({
            success: true,
            notInGroup: Boolean(outcome.notInGroup),
            message: outcome.notInGroup
                ? 'Utente non presente nel gruppo WhatsApp.'
                : 'Allievo rimosso con successo dal gruppo WhatsApp!',
            jids: outcome.jids,
            result: outcome.result
        });
    } catch (error) {
        logToFile(`Errore rimozione partecipante gruppo: ${error.message || error}`);
        return res.status(500).json({
            success: false,
            error: error.message || String(error)
        });
    }
});

// Endpoint per eliminare la chat WhatsApp (singola) con un utente
app.post('/api/chats/delete', async (req, res) => {
    try {
        if (!sock || currentStatus !== 'CONNECTED') {
            return res.status(503).json({
                success: false,
                error: 'Client WhatsApp non connesso (stato attuale: ' + currentStatus + ')'
            });
        }

        const { phone } = req.body;
        if (!phone) {
            return res.status(400).json({ success: false, error: 'Numero di telefono mancante.' });
        }

        const targetJids = await findAllTargetJidsForContact(phone);
        logToFile(`Richiesta eliminazione chat per target JIDs: ${Array.from(targetJids).join(', ')}...`);

        let anySuccess = false;
        for (const jid of targetJids) {
            const ok = await executeChatDeletion(jid);
            if (ok) anySuccess = true;
        }

        return res.json({
            success: anySuccess,
            jids: Array.from(targetJids),
            message: anySuccess ? 'Chat WhatsApp eliminata con successo.' : 'Tentativo eliminazione chat completato.'
        });
    } catch (error) {
        logToFile(`Errore eliminazione chat: ${error.message || error}`);
        return res.status(500).json({
            success: false,
            error: error.message || String(error)
        });
    }
});

// Endpoint unificato per la pulizia completa di un contatto eliminato (gruppi + chat)
app.post('/api/contacts/cleanup', async (req, res) => {
    try {
        const { phone, groups = [], removeFromAllParticipatingGroups = true, deleteChat = true } = req.body;
        if (!phone) {
            return res.status(400).json({ success: false, error: 'Numero di telefono mancante.' });
        }

        if (!sock || currentStatus !== 'CONNECTED') {
            logToFile(`Cleanup WhatsApp saltato per ${phone}: client non connesso (${currentStatus}).`);
            return res.status(200).json({
                success: false,
                skipped: true,
                warning: 'Client WhatsApp non connesso. Operazione registrata ma non eseguita su WhatsApp.',
                phone: phone
            });
        }

        const userJid = normalizeToUserJid(phone);
        const targetJids = await findAllTargetJidsForContact(phone);
        const cleanDigits = String(phone || '').replace(/\D/g, '');
        let phoneDigits = cleanDigits;
        if (!phoneDigits.startsWith('39') && phoneDigits.length === 10) {
            phoneDigits = '39' + phoneDigits;
        }
        const shortDigits = phoneDigits.startsWith('39') && phoneDigits.length > 10 ? phoneDigits.substring(2) : phoneDigits;

        const removedFrom = [];
        const failedFrom = [];

        // 1. Risolvi e raccogli i gruppi specificati
        const targetGroups = new Set();
        for (const g of groups) {
            if (g && String(g).trim()) {
                const resolved = await resolveTargetGroupId(String(g).trim());
                if (resolved) targetGroups.add(resolved);
            }
        }

        // 2. Scansiona tutti i gruppi partecipanti per trovare dove l'utente è presente (anche tramite LID o phoneNumber)
        let allParticipating = {};
        try {
            allParticipating = await sock.groupFetchAllParticipating();
            if (removeFromAllParticipatingGroups) {
                for (const [gid, meta] of Object.entries(allParticipating)) {
                    if (meta && Array.isArray(meta.participants)) {
                        const isMember = meta.participants.some(p =>
                            participantMatchesContact(p, targetJids, phoneDigits, shortDigits)
                        );
                        if (isMember) {
                            targetGroups.add(gid);
                        }
                    }
                }
            }
        } catch (scanErr) {
            logToFile(`Avviso scansione gruppi partecipanti per ${userJid}: ${scanErr.message}`);
        }

        // 3. Rimuovi dai gruppi verificando l'esito reale di WhatsApp
        for (const gid of targetGroups) {
            try {
                const outcome = await removeParticipantFromGroup(gid, phone, targetJids, allParticipating[gid] || null);
                if (outcome.removed) {
                    removedFrom.push(gid);
                } else if (!outcome.notInGroup) {
                    failedFrom.push({ groupId: gid, error: outcome.error || 'Rimozione rifiutata da WhatsApp' });
                }
            } catch (remErr) {
                logToFile(`Impossibile rimuovere ${userJid} dal gruppo ${gid}: ${remErr.message}`);
                failedFrom.push({ groupId: gid, error: remErr.message });
            }
        }

        // 4. Elimina la chat individuale per tutti i JID associati (numero reale e LID)
        let chatDeleted = false;
        if (deleteChat) {
            logToFile(`Cleanup eliminazione chat per JIDs: ${Array.from(targetJids).join(', ')}...`);
            for (const jid of targetJids) {
                const ok = await executeChatDeletion(jid);
                if (ok) chatDeleted = true;
            }
        }

        const overallSuccess = failedFrom.length === 0;
        return res.json({
            success: overallSuccess,
            userJid: userJid,
            removedFromGroups: removedFrom,
            failedGroups: failedFrom,
            chatDeleted: chatDeleted,
            error: overallSuccess
                ? undefined
                : `Rimozione fallita su ${failedFrom.length} gruppo/i: ${failedFrom.map(f => f.error).join('; ')}`,
            message: overallSuccess
                ? `Pulizia WhatsApp completata. Rimosso da ${removedFrom.length} gruppi, chat eliminata: ${chatDeleted}.`
                : `Rimosso da ${removedFrom.length} gruppi, ma fallita su ${failedFrom.length} gruppo/i.`
        });
    } catch (error) {
        logToFile(`Errore endpoint /api/contacts/cleanup: ${error.message || error}`);
        return res.status(500).json({
            success: false,
            error: error.message || String(error)
        });
    }
});

// Endpoint per risolvere un link o codice d'invito WhatsApp in JID reale del gruppo
app.all(['/api/groups/resolve', '/api/groups/resolve/'], async (req, res) => {
    try {
        if (!sock || currentStatus !== 'CONNECTED') {
            return res.status(503).json({
                success: false,
                error: 'Client WhatsApp non connesso (stato attuale: ' + currentStatus + ')'
            });
        }

        let input = (req.body?.link || req.body?.input || req.body?.groupId || req.query?.link || req.query?.input || '').trim();
        if (!input) {
            return res.status(400).json({ success: false, error: 'Link o codice d\'invito mancante.' });
        }

        // Rimuovi parametri query come ?mode=...
        if (input.includes('?')) {
            input = input.split('?')[0].trim();
        }

        // Rimuovi prefissi chat.whatsapp.com
        let clean = input
            .replace('https://chat.whatsapp.com/', '')
            .replace('http://chat.whatsapp.com/', '')
            .replace('chat.whatsapp.com/', '')
            .trim();

        // Se l'utente ha inserito codice con @g.us (es. FkagJ8VC0Qt0OqzybhfJjq@g.us)
        // e NON è un JID numerico (120363... o con trattino -)
        const isLikelyRealJid = (clean.startsWith('120363') && /^\d+(@g\.us)?$/.test(clean)) || clean.includes('-');
        if (!isLikelyRealJid && clean.endsWith('@g.us')) {
            clean = clean.replace('@g.us', '').trim();
        }

        // Caso 1: È già un JID reale (es. 120363421055382619@g.us)
        if (isLikelyRealJid) {
            let targetJid = clean.endsWith('@g.us') ? clean : `${clean}@g.us`;
            let subject = '';
            let size = 0;
            try {
                const meta = await sock.groupMetadata(targetJid);
                subject = meta.subject || '';
                size = meta.participants ? meta.participants.length : 0;
            } catch (_) {
                try {
                    const participating = await sock.groupFetchAllParticipating();
                    const found = participating[targetJid];
                    if (found) {
                        subject = found.subject || '';
                        size = found.participants ? found.participants.length : 0;
                    }
                } catch (_) {}
            }
            return res.json({
                success: true,
                groupId: targetJid,
                subject: subject || targetJid,
                size: size,
                type: 'jid'
            });
        }

        // Caso 2: È un codice d'invito (es. FkagJ8VC0Qt0OqzybhfJjq)
        const inviteCode = clean;
        logToFile(`Risoluzione link/codice d'invito: ${inviteCode}...`);
        try {
            const inviteInfo = await sock.groupGetInviteInfo(inviteCode);
            if (inviteInfo && inviteInfo.id) {
                logToFile(`Codice ${inviteCode} risolto con successo: ${inviteInfo.id} (${inviteInfo.subject})`);
                return res.json({
                    success: true,
                    groupId: inviteInfo.id,
                    subject: inviteInfo.subject || '',
                    size: inviteInfo.size || 0,
                    desc: inviteInfo.desc || '',
                    creation: inviteInfo.creation || null,
                    owner: inviteInfo.owner || null,
                    type: 'invite_code'
                });
            }
        } catch (err) {
            logToFile(`groupGetInviteInfo fallito per ${inviteCode}: ${err.message || err}`);
        }

        // Fallback: cerca tra i gruppi partecipanti del bot
        try {
            const participating = await sock.groupFetchAllParticipating();
            const found = Object.values(participating).find(g => 
                g.id.includes(inviteCode) || 
                (g.subject && g.subject.toLowerCase() === inviteCode.toLowerCase())
            );
            if (found) {
                logToFile(`Gruppo trovato tra i partecipanti: ${found.id} (${found.subject})`);
                return res.json({
                    success: true,
                    groupId: found.id,
                    subject: found.subject || '',
                    size: found.participants ? found.participants.length : 0,
                    type: 'participating'
                });
            }
        } catch (_) {}

        return res.status(404).json({
            success: false,
            error: "Impossibile risalire al gruppo WhatsApp. Verifica che il link d'invito sia corretto, valido e attivo."
        });
    } catch (error) {
        logToFile(`Errore durante risoluzione gruppo: ${error.message || error}`);
        res.status(500).json({
            success: false,
            error: error.message || String(error)
        });
    }
});

function normalizeMediaPhoneDigits(rawPhone) {
    let cleanPhone = String(rawPhone || '').split('@')[0].split(':')[0].replace(/\D/g, '');
    if (cleanPhone.startsWith('00')) cleanPhone = cleanPhone.slice(2);
    if ((cleanPhone.length === 9 || cleanPhone.length === 10) && cleanPhone.startsWith('3')) {
        cleanPhone = '39' + cleanPhone;
    }
    return cleanPhone;
}

function getCandidateMediaFolders(rawPhone) {
    const cleanPhone = normalizeMediaPhoneDigits(rawPhone);
    const candidateFolders = new Set();
    if (!cleanPhone) return { cleanPhone, folders: [] };

    candidateFolders.add(cleanPhone);
    if (cleanPhone.startsWith('39')) {
        candidateFolders.add(cleanPhone.slice(2));
    } else {
        candidateFolders.add('39' + cleanPhone);
    }

    // Fallback inverso: include eventuali cartelle salvate sotto il LID corrispondente al numero
    for (const [lid, mapped] of lidToPhoneMap.entries()) {
        const mappedClean = normalizeMediaPhoneDigits(mapped);
        if (mappedClean && mappedClean === cleanPhone) {
            const lidDigits = String(lid || '').split('@')[0].split(':')[0].replace(/\D/g, '');
            if (lidDigits) candidateFolders.add(lidDigits);
        }
    }

    return { cleanPhone, folders: Array.from(candidateFolders) };
}

// Endpoint per elencare i media ricevuti da un contatto (per il wizard di importazione documenti)
app.get('/api/media/contact/:phone', async (req, res) => {
    try {
        const { cleanPhone, folders } = getCandidateMediaFolders(req.params.phone);
        const candidateSet = new Set(folders);

        // Prova anche a risolvere il LID dal repository interno di Baileys, se disponibile
        if (cleanPhone && sock?.signalRepository?.lidMapping?.getLIDForPN) {
            try {
                const lid = await sock.signalRepository.lidMapping.getLIDForPN(`${cleanPhone}@s.whatsapp.net`);
                const lidDigits = String(lid || '').split('@')[0].split(':')[0].replace(/\D/g, '');
                if (lidDigits) candidateSet.add(lidDigits);
            } catch (_) {}
        }

        const results = [];
        const seenIds = new Set();
        for (const f of candidateSet) {
            const dir = path.join(INBOUND_MEDIA_DIR, f);
            if (fs.existsSync(dir)) {
                const files = fs.readdirSync(dir);
                for (const file of files) {
                    if (file.endsWith('.meta.json') || seenIds.has(file)) continue;
                    seenIds.add(file);
                    const fullPath = path.join(dir, file);
                    const stats = fs.statSync(fullPath);
                    let meta = null;
                    const metaPath = fullPath + '.meta.json';
                    if (fs.existsSync(metaPath)) {
                        try {
                            meta = JSON.parse(fs.readFileSync(metaPath, 'utf8'));
                        } catch (_) {}
                    }
                    const ext = path.extname(file).toLowerCase();
                    const mimeLower = String(meta?.mimetype || '').toLowerCase();
                    const isImage = ['.jpg', '.jpeg', '.png', '.webp', '.bmp'].includes(ext) || mimeLower.startsWith('image/');
                    const isPdf = ext === '.pdf' || mimeLower.includes('pdf');
                    results.push({
                        id: file,
                        fileName: meta?.fileName || file,
                        fileSize: stats.size,
                        timestamp: meta?.timestamp || stats.mtimeMs,
                        isImage: isImage,
                        isPdf: isPdf,
                        mimetype: meta?.mimetype || (isPdf ? 'application/pdf' : 'image/jpeg'),
                        caption: meta?.caption || '',
                        downloadUrl: `/api/media/contact/${cleanPhone}/file/${encodeURIComponent(file)}`
                    });
                }
            }
        }

        results.sort((a, b) => b.timestamp - a.timestamp);
        res.json({ success: true, phone: cleanPhone, files: results });
    } catch (err) {
        logToFile(`Errore endpoint /api/media/contact/:phone: ${err.message}`);
        res.status(500).json({ success: false, error: err.message });
    }
});

// Endpoint per scaricare un singolo file media ricevuto da un contatto
app.get('/api/media/contact/:phone/file/:filename', async (req, res) => {
    try {
        const { cleanPhone, folders } = getCandidateMediaFolders(req.params.phone);
        const candidateSet = new Set(folders);
        if (cleanPhone && sock?.signalRepository?.lidMapping?.getLIDForPN) {
            try {
                const lid = await sock.signalRepository.lidMapping.getLIDForPN(`${cleanPhone}@s.whatsapp.net`);
                const lidDigits = String(lid || '').split('@')[0].split(':')[0].replace(/\D/g, '');
                if (lidDigits) candidateSet.add(lidDigits);
            } catch (_) {}
        }

        const filename = path.basename(req.params.filename);
        let targetPath = null;
        for (const f of candidateSet) {
            const p = path.join(INBOUND_MEDIA_DIR, f, filename);
            if (fs.existsSync(p)) {
                targetPath = p;
                break;
            }
        }

        if (!targetPath) {
            return res.status(404).send('File non trovato');
        }

        res.sendFile(targetPath);
    } catch (err) {
        res.status(500).send('Errore server: ' + err.message);
    }
});


