const container = document.getElementById("chat-container");

const urlParams = new URLSearchParams(window.location.search);
const fadeTimeoutSec = parseInt(urlParams.get("fade") || "30", 10);
const fadeTimeoutMs = (fadeTimeoutSec > 0 ? fadeTimeoutSec : 30) * 1000;

// SVG-иконки платформ
const PLATFORM_ICONS = {
    twitch: `<svg class="platform-icon" viewBox="0 0 24 24"><path fill="currentColor" d="M11.571 4.714h1.715v5.143h-1.715zm4.715 0H18v5.143h-1.714zM6 0L1.714 4.286v15.428h5.143V24l4.286-4.286h3.428L22.286 12V0zm14.571 11.143l-3.428 3.428h-3.429l-3 3v-3H6.857V1.714h13.714z"/></svg>`,
    youtube: `<svg class="platform-icon" viewBox="0 0 24 24"><path fill="currentColor" d="M23.498 6.186a3.016 3.016 0 0 0-2.122-2.136C19.505 3.545 12 3.545 12 3.545s-7.505 0-9.377.505A3.017 3.017 0 0 0 .502 6.186C0 8.07 0 12 0 12s0 3.93.502 5.814a3.016 3.016 0 0 0 2.122 2.136c1.871.505 9.376.505 9.376.505s7.505 0 9.377-.505a3.015 3.015 0 0 0 2.122-2.136C24 15.93 24 12 24 12s0-3.93-.502-5.814zM9.545 15.568V8.432L15.818 12l-6.273 3.568z"/></svg>`,
    kick: `<svg class="platform-icon" viewBox="0 0 24 24"><path fill="currentColor" d="M3 3h6v6h3V6h3V3h6v6h-3v3h3v3h3v6h-6v-3h-3v3H9V3H3zm6 6H6v6h3V9z"/></svg>`,
    livevk: `<svg class="platform-icon" viewBox="0 0 24 24"><path fill="currentColor" d="M15.073 2H8.937C3.978 2 2 3.978 2 8.937v6.126C2 20.022 3.978 22 8.937 22h6.126C20.022 22 22 20.022 22 15.063V8.937C22 3.978 20.022 2 15.073 2zm3.178 13.916h-1.396c-.531 0-.693-.424-1.644-1.385-.828-.813-1.164-.913-1.365-.913-.28 0-.363.08-.363.473v1.272c0 .34-.11.554-1.002.554-1.482 0-3.125-.898-4.288-2.583-1.745-2.483-2.222-4.354-2.222-4.733 0-.213.08-.41.48-.41h1.398c.362 0 .497.164.636.552.688 2.006 1.841 3.763 2.316 3.763.178 0 .26-.08.26-.52V10.14c-.056-.935-.544-1.015-.544-1.349 0-.16.136-.322.355-.322h2.202c.3 0 .41.16.41.527v2.85c0 .31.135.424.225.424.178 0 .323-.113.65-.44 1.006-1.127 1.722-2.871 1.722-2.871.096-.213.253-.393.615-.393h1.396c.418 0 .54.213.44.527-.17.785-1.802 3.122-1.802 3.122-.143.23-.2.336 0 .598.142.193.61.597 1.222 1.306.713.82 1.258 1.506 1.403 1.98.113.313-.053.486-.47.486z"/></svg>`,
    goodgame: `<svg class="platform-icon" viewBox="0 0 24 24"><path fill="currentColor" d="M21 6H3c-1.1 0-2 .9-2 2v8c0 1.1.9 2 2 2h18c1.1 0 2-.9 2-2V8c0-1.1-.9-2-2-2zm-10 7H8v2H6v-2H4v-2h2V9h2v2h3v2zm4.5 1c-.83 0-1.5-.67-1.5-1.5s.67-1.5 1.5-1.5 1.5.67 1.5 1.5-.67 1.5-1.5 1.5zm3 0c-.83 0-1.5-.67-1.5-1.5s.67-1.5 1.5-1.5 1.5.67 1.5 1.5-.67 1.5-1.5 1.5z"/></svg>`,
    rutube: `<svg class="platform-icon" viewBox="0 0 24 24"><path fill="currentColor" d="M19.333 3H4.667C3.746 3 3 3.746 3 4.667v14.666C3 20.254 3.746 21 4.667 21h14.666c.92 0 1.667-.746 1.667-1.667V4.667C21 3.746 20.254 3 19.333 3zM10 15.5v-7l6 3.5-6 3.5z"/></svg>`
};

// SVG-значки пользователей
const BADGE_ICONS = {
    owner: `<svg class="badge-icon" viewBox="0 0 24 24" title="Стример"><path fill="#f38ba8" d="M5 16L3 5l5.5 5L12 4l3.5 6L21 5l-2 11H5zm14 3c0 .6-.4 1-1 1H6c-.6 0-1-.4-1-1v-1h14v1z"/></svg>`,
    moderator: `<svg class="badge-icon" viewBox="0 0 24 24" title="Модератор"><path fill="#a6e3a1" d="M12 1L3 5v6c0 5.55 3.84 10.74 9 12 5.16-1.26 9-6.45 9-12V5l-9-4zm-2 16l-4-4 1.41-1.41L10 14.17l6.59-6.59L18 9l-8 8z"/></svg>`,
    subscriber: `<svg class="badge-icon" viewBox="0 0 24 24" title="Подписчик"><path fill="#fab387" d="M12 17.27L18.18 21l-1.64-7.03L22 9.24l-7.19-.61L12 2 9.19 8.63 2 9.24l5.46 4.73L5.82 21z"/></svg>`
};

const AUTHOR_COLORS = {
    twitch: "#cba6f7",
    youtube: "#f28c8c",
    kick: "#8cf290",
    livevk: "#8caef2",
    goodgame: "#f2b58c",
    rutube: "#8ce2f2"
};

let ws = null;
let reconnectTimer = null;

function buildWebSocketUrl() {
    const wsOverride = urlParams.get("ws");
    if (wsOverride) {
        const hasScheme = /^wss?:\/\//i.test(wsOverride);
        let base = hasScheme ? wsOverride : "ws://" + wsOverride;
        base = base.replace(/\/+$/, "");
        if (!base.includes("/api/chat/ws")) {
            base += "/api/chat/ws";
        }
        return base;
    }

    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    return protocol + "//" + window.location.host + "/api/chat/ws";
}

function connectWebSocket() {
    if (ws) {
        try { ws.close(); } catch(e) {}
        ws = null;
    }

    let wsUrl = buildWebSocketUrl();
    const token = urlParams.get("token");
    if (token) {
        wsUrl += (wsUrl.includes("?") ? "&" : "?") + "token=" + encodeURIComponent(token);
    }

    console.log("[StreamTail Overlay] Подключение к сокету:", wsUrl);
    ws = new WebSocket(wsUrl);

    ws.onopen = function() {
        console.log("StreamTail Overlay: WebSocket сокет успешно подключен.");
        if (reconnectTimer) {
            clearTimeout(reconnectTimer);
            reconnectTimer = null;
        }
    };

    ws.onmessage = function(event) {
        try {
            const data = JSON.parse(event.data);
            handleOverlayMessage(data);
        } catch(e) {
            console.error("StreamTail Overlay: ошибка разбора сообщения:", e);
        }
    };

    ws.onclose = function() {
        console.warn("StreamTail Overlay: Соединение закрыто. Повторная попытка через 3 секунды...");
        scheduleReconnect();
    };

    ws.onerror = function(err) {
        console.error("StreamTail Overlay: Ошибка сокета:", err);
        try { ws.close(); } catch(e) {}
    };
}

function scheduleReconnect() {
    if (!reconnectTimer) {
        reconnectTimer = setTimeout(() => {
            reconnectTimer = null;
            connectWebSocket();
        }, 3000);
    }
}

function handleOverlayMessage(data) {
    if (data.action === "update_id") {
        const el = document.getElementById("msg-" + data.old_id);
        if (el) el.id = "msg-" + data.new_id;
        return;
    }

    if (data.action === "delete") {
        const el = document.getElementById("msg-" + data.msg_id);
        if (el) markDeleted(el);
        return;
    }

    if (data.action === "ban_user") {
        const authorClass = "author-" + data.username.toLowerCase();
        const elements = document.getElementsByClassName(authorClass);
        for (let el of elements) {
            markDeleted(el);
        }
        return;
    }

    const msg = data;
    if (msg.is_history || !msg.id || document.getElementById("msg-" + msg.id)) {
        return;
    }

    const box = document.createElement("div");
    box.id = "msg-" + msg.id;

    const platformKey = (msg.platform || "sys").toLowerCase();
    const authorName = msg.author ? msg.author.name : 'Аноним';
    const authorClass = "author-" + authorName.toLowerCase().replace(/[^a-z0-9_-]/g, "");

    box.className = `message-box platform-${platformKey} ${authorClass}`;

    const platformIconHtml = PLATFORM_ICONS[platformKey] || `<span style="font-size:10px; opacity:0.6;">[${platformKey}]</span>`;

    let badgesHtml = "";
    if (msg.author && Array.isArray(msg.author.badges)) {
        msg.author.badges.forEach(badgeKey => {
            if (BADGE_ICONS[badgeKey]) {
                badgesHtml += BADGE_ICONS[badgeKey];
            }
        });
    }

    const authorColor = AUTHOR_COLORS[platformKey] || "#89b4fa";

    box.innerHTML = `
        <div>
            <span class="message-header">
                ${platformIconHtml}
                ${badgesHtml ? `<span class="badges-wrapper">${badgesHtml}</span>` : ""}
                <span class="author-name" style="color: ${authorColor}">${escapeHTML(authorName)}</span>:
            </span>
            <span class="text-content">${formatMessageText(msg.text)}</span>
        </div>
    `;

    container.appendChild(box);

    if (container.children.length > 35) {
        removeElementGracefully(container.firstChild);
    }

    setTimeout(() => {
        window.scrollTo({
            top: document.body.scrollHeight,
            behavior: 'smooth'
        });
    }, 50);

    if (fadeTimeoutMs > 0) {
        setTimeout(() => {
            removeElementGracefully(box);
        }, fadeTimeoutMs);
    }
}

function markDeleted(el) {
    const textEl = el.querySelector(".text-content");
    if (textEl) {
        textEl.innerHTML = "<i>&lt;сообщение удалено модератором&gt;</i>";
    }
    setTimeout(() => {
        removeElementGracefully(el);
    }, 3000);
}

function removeElementGracefully(el) {
    if (!el || !el.parentNode) return;
    el.classList.add("fading-out");
    setTimeout(() => {
        if (el && el.parentNode) {
            el.remove();
        }
    }, 500);
}

function formatMessageText(str) {
    if (!str) return "";

    // 1. Извлекаем теги эмодзи <img ...> во временные маркеры
    const imgTokens = [];
    let cleanStr = str.replace(/<img\s+[^>]*>/gi, function(match) {
        const token = `___EMOTE_TOKEN_${imgTokens.length}___`;
        imgTokens.push(match);
        return token;
    });

    // 2. Экранируем спецсимволы в остальном тексте
    let html = escapeHTML(cleanStr);

    // 3. Форматируем ссылки http/https
    const urlRegex = /(https?:\/\/[^\s<]+)/g;
    html = html.replace(urlRegex, function(url) {
        let cleanUrl = url;
        let trailing = "";
        while (cleanUrl && /[.,;)]$/.test(cleanUrl)) {
            trailing = cleanUrl.slice(-1) + trailing;
            cleanUrl = cleanUrl.slice(0, -1);
        }
        return `<a href="${cleanUrl}" target="_blank" rel="noopener noreferrer">${cleanUrl}</a>${trailing}`;
    });

    // 4. Подставляем оригинальные теги <img> обратно
    imgTokens.forEach((imgTag, idx) => {
        html = html.replace(`___EMOTE_TOKEN_${idx}___`, imgTag);
    });

    return html;
}

function escapeHTML(str) {
    return (str || "").replace(/[&<>'"]/g,
        tag => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[tag] || tag)
    );
}

// Запускаем асинхронный сокет-клиент
connectWebSocket();
