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
let overlayToken = new URLSearchParams(window.location.search).get("token")
    || new URLSearchParams(window.location.hash.slice(1)).get("token")
    || "";

if (overlayToken && (urlParams.has("token") || window.location.hash.includes("token="))) {
    const cleanUrl = new URL(window.location.href);
    cleanUrl.searchParams.delete("token");
    cleanUrl.hash = "";
    window.history.replaceState(null, "", cleanUrl);
}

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

    ws = new WebSocket(buildWebSocketUrl());

    ws.onopen = function() {
        if (overlayToken) ws.send(JSON.stringify({ action: "auth", token: overlayToken }));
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

    ws.onclose = function(event) {
        if (event.code === 1008 && window.parent !== window) {
            window.parent.postMessage({ action: "streamtail-auth-required" }, "*");
        }
        scheduleReconnect();
    };

    ws.onerror = function() {
        try { ws.close(); } catch(e) {}
    };
}

window.addEventListener("message", function(event) {
    if (window.parent === window || event.source !== window.parent || event.origin !== "https://vadim0102.github.io") return;
    if (event.data?.action !== "streamtail-auth" || typeof event.data.token !== "string") return;
    overlayToken = event.data.token.trim();
    connectWebSocket();
});

function scheduleReconnect() {
    if (!reconnectTimer) {
        reconnectTimer = setTimeout(() => {
            reconnectTimer = null;
            connectWebSocket();
        }, 3000);
    }
}

function overlayMessageId(platform, messageId) {
    return platform ? `msg-${encodeURIComponent(platform)}-${encodeURIComponent(messageId)}` : `msg-${messageId}`;
}

function overlayAuthorClass(platform, author) {
    const safePart = value => encodeURIComponent(String(value || "").toLowerCase());
    return `author-${safePart(platform)}-${safePart(author)}`;
}

const reactionUpdates = new Map();
function renderReactionUpdate(data) {
    const platform = String(data.platform || "").toLowerCase();
    const reactions = Array.isArray(data.reactions) ? data.reactions : [];
    if (!platform || !reactions.length) reactionUpdates.delete(platform);
    else reactionUpdates.set(platform, reactions);
    let bar = document.getElementById("reaction-bar");
    if (!bar) {
        bar = document.createElement("div");
        bar.id = "reaction-bar";
        bar.className = "reaction-bar";
        container.appendChild(bar);
    }
    bar.replaceChildren();
    for (const [platformId, values] of reactionUpdates) {
        const item = document.createElement("span");
        item.className = "reaction-platform";
        item.textContent = `${platformId}: ${values.map(reaction => `${reaction.emoji} ${reaction.count}`).join("  ")}`;
        bar.append(item);
    }
    bar.hidden = reactionUpdates.size === 0;
}

function handleOverlayMessage(data) {
    if (data.action === "reaction_update") {
        renderReactionUpdate(data);
        return;
    }
    if (data.action === "shadow_user") {
        if (!data.shadowed) return;
        const platformType = String(data.platform || "").toLowerCase().split("__", 1)[0];
        const userId = String(data.user_id || "");
        const username = String(data.username || "").trim().replace(/^@/, "").toLocaleLowerCase();
        container.querySelectorAll(".message-box").forEach(message => {
            const samePlatform = String(message.dataset.platform || "").split("__", 1)[0] === platformType;
            const sameUser = userId && message.dataset.authorId
                ? message.dataset.authorId === userId
                : username && message.dataset.author === username;
            if (samePlatform && sameUser) removeElementGracefully(message);
        });
        return;
    }
    if (data.action === "update_id") {
        const oldId = overlayMessageId(data.platform, data.old_id);
        const el = document.getElementById(oldId);
        if (el) el.id = overlayMessageId(data.platform, data.new_id);
        return;
    }

    if (data.action === "delete") {
        const el = document.getElementById(overlayMessageId(data.platform, data.msg_id));
        if (el) markDeleted(el);
        return;
    }

    if (data.action === "ban_user") {
        const authorClass = overlayAuthorClass(data.platform, data.username);
        const elements = document.getElementsByClassName(authorClass);
        for (let el of elements) {
            markDeleted(el);
        }
        return;
    }

    const msg = data;
    if (msg.is_history || msg.hide_from_overlay || !msg.id || document.getElementById(overlayMessageId(msg.platform, msg.id))) {
        return;
    }

    const box = document.createElement("div");
    box.id = overlayMessageId(msg.platform, msg.id);

    const platformId = (msg.platform || "sys").toLowerCase();
    const platformKey = platformId.split("__", 1)[0];
    const authorName = msg.author ? msg.author.name : 'Аноним';
    const authorClass = overlayAuthorClass(platformId, authorName);

    box.className = `message-box platform-${platformKey} ${authorClass}`;
    box.dataset.platform = platformId;
    box.dataset.authorId = String(msg.author?.id || "");
    box.dataset.author = String(authorName || "").toLocaleLowerCase();

    const platformIconHtml = PLATFORM_ICONS[platformKey]
        || `<svg class="platform-icon" viewBox="0 0 24 24"><path fill="currentColor" d="M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20Zm1 15h-2v-2h2zm0-4h-2V7h2z"/></svg>`;

    let badgesHtml = "";
    if (msg.author && Array.isArray(msg.author.badges)) {
        msg.author.badges.forEach(badgeKey => {
            if (BADGE_ICONS[badgeKey]) {
                badgesHtml += BADGE_ICONS[badgeKey];
            }
        });
    }
    const profileRole = String(msg.author?.profile_role || "");
    if (profileRole && profileRole.toLowerCase() !== "viewer") {
        badgesHtml += `<span class="profile-role">${escapeHTML(profileRole)}</span>`;
    }

    const configuredColor = /^#[0-9a-fA-F]{6}$/.test(msg.platform_color || "") ? msg.platform_color : "";
    const authorColor = /^#[0-9a-fA-F]{6}$/.test(msg.user_color || "") ? msg.user_color : "#f5f5f7";
    const channelHtml = msg.channel_label
        ? `<span class="channel-label" title="${escapeHTML(msg.channel_label)}">${escapeHTML(msg.channel_label)}</span>`
        : "";

    box.innerHTML = `
        <div>
            <span class="message-header">
                ${platformIconHtml}
                ${channelHtml}
                ${badgesHtml ? `<span class="badges-wrapper">${badgesHtml}</span>` : ""}
                <span class="author-name" style="color: ${authorColor}">${escapeHTML(authorName)}</span>:
            </span>
            <span class="text-content">${formatTenorMessageText(msg.text, msg.tenor_media)}</span>
        </div>
    `;
    if (msg.platform_color && /^#[0-9a-fA-F]{6}$/.test(msg.platform_color)) {
        box.style.borderLeftColor = msg.platform_color;
        box.querySelector(".platform-icon")?.style.setProperty("color", msg.platform_color);
    }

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

function formatTenorMessageText(text, media) {
    const command = /^\/tenor\s+(\d{4,22})$/i.exec(String(text || "").trim());
    const isTenorMedia = rawUrl => {
        try {
            const url = new URL(rawUrl);
            return url.protocol === "https:" && /^media\d*\.tenor\.com$/i.test(url.hostname);
        } catch {
            return false;
        }
    };
    if (!command || String(media?.id) !== command[1]) return formatMessageText(text);
    const gif = isTenorMedia(media.gif) ? media.gif : "";
    const video = isTenorMedia(media.webm) ? media.webm : isTenorMedia(media.mp4) ? media.mp4 : "";
    if (gif) return `<img class="chat-tenor" src="${escapeHTML(gif)}" alt="${escapeHTML(media.alt || "GIF Tenor")}" loading="lazy" referrerpolicy="no-referrer">`;
    if (video) return `<video class="chat-tenor" src="${escapeHTML(video)}" autoplay muted loop playsinline aria-label="${escapeHTML(media.alt || "GIF Tenor")}"></video>`;
    return formatMessageText(text);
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
    // Маркеры — символы из Private Use Area; из пользовательского текста они вырезаются,
    // поэтому зритель не может подделать маркер и подсунуть <img> внутрь href.
    const imgTokens = [];
    let cleanStr = String(str).replace(/[\uE000\uE001]/g, "").replace(/<img\s+[^>]*>/gi, function(match) {
        const token = `\uE000${imgTokens.length}\uE001`;
        imgTokens.push(sanitizeEmoteTag(match));
        return token;
    });

    // 2. Экранируем спецсимволы в остальном тексте
    let html = escapeHTML(cleanStr);

    // 3. Форматируем ссылки http/https
    const urlRegex = /(https?:\/\/[^\s<\uE000\uE001]+)/g;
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
    html = html.replace(/\uE000(\d+)\uE001/g, (_, idx) => imgTokens[Number(idx)] ?? "");

    return html;
}

function sanitizeEmoteTag(tag) {
    const allowedDomains = [
        "static-cdn.jtvnw.net", "cdn.7tv.app", "cdn.betterttv.net",
        "cdn.frankerfacez.com", "static.frankerfacez.com", "static.goodgame.ru",
        "live.vkvideo.ru", "vkuserlive.ru", "userapi.com", "vk.com",
        "ytimg.com", "googleusercontent.com", "ggpht.com",
        "files.kick.com", "kick.com"
    ];
    const src = tag.match(/\bsrc\s*=\s*["']([^"']+)["']/i)?.[1]?.replace(/&amp;/g, "&");
    if (!src) return escapeHTML(tag);
    try {
        const url = new URL(src, window.location.href);
        const hostname = url.hostname.toLowerCase();
        if (url.protocol !== "https:" || !allowedDomains.some(
            domain => hostname === domain || hostname.endsWith(`.${domain}`)
        )) return escapeHTML(tag);
        const alt = tag.match(/\balt\s*=\s*["']([^"']*)["']/i)?.[1] || "";
        const title = tag.match(/\btitle\s*=\s*["']([^"']*)["']/i)?.[1] || alt;
        return `<img class="chat-emote" src="${escapeHTML(src)}" alt="${escapeHTML(alt)}" title="${escapeHTML(title)}" loading="lazy" referrerpolicy="no-referrer">`;
    } catch {
        return escapeHTML(tag);
    }
}

function escapeHTML(str) {
    return (str || "").replace(/[&<>'"]/g,
        tag => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[tag] || tag)
    );
}

// Запускаем асинхронный сокет-клиент
connectWebSocket();
