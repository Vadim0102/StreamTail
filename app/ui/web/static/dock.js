const $ = id => document.getElementById(id);
const urlParams = new URLSearchParams(location.search);
let storedToken = urlParams.get("token")
    || new URLSearchParams(location.hash.slice(1)).get("token")
    || localStorage.getItem("streamtail-token")
    || "";
if (storedToken && (urlParams.has("token") || location.hash.includes("token="))) {
    const cleanUrl = new URL(location.href);
    cleanUrl.searchParams.delete("token");
    cleanUrl.hash = "";
    history.replaceState(null, "", cleanUrl);
}
const wsOverride = urlParams.get("ws");
const backendUrl = wsOverride ? new URL(wsOverride) : new URL(location.href);
if (backendUrl.protocol === "ws:") backendUrl.protocol = "http:";
if (backendUrl.protocol === "wss:") backendUrl.protocol = "https:";
const api = path => new URL(path, backendUrl).toString();
let socket;
let reconnectTimer = null;
let dockStarted = false;
function escapeHtml(value) { return String(value ?? "").replace(/[&<>'"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;" }[c])); }
function renderChatText(value) {
    const allowedDomains = [
        "static-cdn.jtvnw.net", "cdn.7tv.app", "cdn.betterttv.net",
        "cdn.frankerfacez.com", "static.frankerfacez.com", "static.goodgame.ru",
        "live.vkvideo.ru", "vkuserlive.ru", "userapi.com", "vk.com",
        "ytimg.com", "googleusercontent.com", "ggpht.com",
        "files.kick.com", "kick.com"
    ];
    const isAllowedEmoteUrl = rawUrl => {
        try {
            const url = new URL(rawUrl, window.location.href);
            const hostname = url.hostname.toLowerCase();
            return url.protocol === "https:" && allowedDomains.some(
                domain => hostname === domain || hostname.endsWith(`.${domain}`)
            );
        } catch {
            return false;
        }
    };
    return String(value ?? "").replace(/<img\b[^>]*>/gi, tag => {
        const src = tag.match(/\bsrc\s*=\s*["']([^"']+)["']/i)?.[1]?.replace(/&amp;/g, "&");
        if (!src || !isAllowedEmoteUrl(src)) return escapeHtml(tag);
        const alt = tag.match(/\balt\s*=\s*["']([^"']*)["']/i)?.[1] || "";
        const title = tag.match(/\btitle\s*=\s*["']([^"']*)["']/i)?.[1] || alt;
        return `<img class="chat-emote" src="${escapeHtml(src)}" alt="${escapeHtml(alt)}" title="${escapeHtml(title)}" loading="lazy" referrerpolicy="no-referrer">`;
    }).split(/(<img class="chat-emote"[^>]*>)/g).map(part =>
        part.startsWith('<img class="chat-emote"') ? part : escapeHtml(part)
    ).join("");
}
function renderTenorText(value, media) {
    const command = /^\/tenor\s+(\d{4,22})$/i.exec(String(value ?? "").trim());
    const isTenorMedia = rawUrl => {
        try {
            const url = new URL(rawUrl);
            return url.protocol === "https:" && /^media\d*\.tenor\.com$/i.test(url.hostname);
        } catch {
            return false;
        }
    };
    if (!command || String(media?.id) !== command[1]) return renderChatText(value);
    const gif = isTenorMedia(media.gif) ? media.gif : "";
    const video = isTenorMedia(media.webm) ? media.webm : isTenorMedia(media.mp4) ? media.mp4 : "";
    if (gif) return `<img class="chat-tenor" src="${escapeHtml(gif)}" alt="${escapeHtml(media.alt || "GIF Tenor")}" loading="lazy" referrerpolicy="no-referrer">`;
    if (video) return `<video class="chat-tenor" src="${escapeHtml(video)}" autoplay muted loop playsinline aria-label="${escapeHtml(media.alt || "GIF Tenor")}"></video>`;
    return renderChatText(value);
}
let platforms = [];
const reactionUpdates = new Map();
function renderReactionUpdate(data) {
    const platform = String(data.platform || "").toLowerCase();
    const reactions = Array.isArray(data.reactions) ? data.reactions : [];
    if (!platform || !reactions.length) reactionUpdates.delete(platform);
    else reactionUpdates.set(platform, reactions);
    let bar = $("reaction-bar");
    if (!bar) {
        bar = document.createElement("div");
        bar.id = "reaction-bar";
        bar.className = "reaction-bar";
        $("messages").insertAdjacentElement("afterend", bar);
    }
    bar.replaceChildren();
    for (const [platformId, values] of reactionUpdates) {
        const item = document.createElement("span");
        item.className = "reaction-platform";
        item.title = platformId;
        item.textContent = `${platformId}: ${values.map(reaction => `${reaction.emoji} ${reaction.count}`).join("  ")}`;
        bar.append(item);
    }
    bar.hidden = reactionUpdates.size === 0;
}
const platformStyle = {
    twitch: ["#a970ff", "M11.571 4.714h1.715v5.143h-1.715zm4.715 0H18v5.143h-1.714zM6 0L1.714 4.286v15.428h5.143V24l4.286-4.286h3.428L22.286 12V0zm14.571 11.143l-3.428 3.428h-3.429l-3 3v-3H6.857V1.714h13.714z"],
    youtube: ["#ff4d67", "M23.5 6.2a3 3 0 0 0-2.1-2.1C19.5 3.5 12 3.5 12 3.5s-7.5 0-9.4.6A3 3 0 0 0 .5 6.2 31 31 0 0 0 0 12s0 3.9.5 5.8a3 3 0 0 0 2.1 2.1c1.9.6 9.4.6 9.4.6s7.5 0 9.4-.6a3 3 0 0 0 2.1-2.1A31 31 0 0 0 24 12s0-3.9-.5-5.8ZM9.5 15.6V8.4L15.8 12z"],
    kick: ["#53fc18", "M4 3h6v7l6-7h7l-8 9 8 9h-7l-6-7v7H4z"],
    livevk: ["#6da7ff", "M12 2C6.5 2 2 4.2 2 7v10c0 2.8 4.5 5 10 5s10-2.2 10-5V7c0-2.8-4.5-5-10-5Zm0 3c4.4 0 7 .9 7 2s-2.6 2-7 2-7-.9-7-2 2.6-2 7-2Zm0 14c-4.4 0-7-.9-7-2v-2c1.8 1 4.4 1.5 7 1.5s5.2-.5 7-1.5v2c0 1.1-2.6 2-7 2Z"],
    goodgame: ["#ff9a57", "M3 6h18a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2Zm2 5v2h2v2h2v-2h2v-2H9V9H7v2Z"],
    rutube: ["#ff646d", "M4 3h16a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Zm5 4v10l8-5z"]
};
function platformIcon(name, customColor = null) {
    const type = String(name).toLowerCase().split("__", 1)[0];
    const [color, path] = platformStyle[type] || [customColor || "#89b4fa", "M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20Zm1 15h-2v-2h2zm0-4h-2V7h2z"];
    return `<svg class="platform-icon" viewBox="0 0 24 24" aria-hidden="true" style="color:${color}"><path fill="currentColor" d="${path}"></path></svg>`;
}
async function request(path, options = {}) {
    const response = await fetch(api(path), {
        ...options,
        headers: {
            "Content-Type": "application/json",
            ...(storedToken ? { "X-API-Token": storedToken } : {}),
            ...(options.headers || {})
        }
    });
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || `HTTP ${response.status}`);
    return response.json();
}
async function refresh() {
    try {
        const [status, data] = await Promise.all([request("/api/status"), request("/api/platforms")]);
        platforms = data.platforms || [];
        const enabledPlatforms = platforms.filter(platform => platform.enabled);
        $("status-bar").innerHTML = enabledPlatforms.map(platform => {
            const item = status[platform.name] || {}, live = Boolean(item.is_live);
            return `<span class="status-chip ${live ? "live" : ""}" title="${escapeHtml(platform.channel || platform.label || platform.name)}">${platformIcon(platform.name, platform.color)} ${live ? "●" : "○"} <span class="viewers">${live ? `👁 ${item.viewers ?? 0}` : ""}</span></span>`;
        }).join("");
        const platformSelect = $("platform");
        const selectedPlatform = platformSelect.value;
        platformSelect.innerHTML = enabledPlatforms.map(p =>
            `<option value="${escapeHtml(p.name)}">${escapeHtml(p.channel ? `${p.label || p.name} (${p.channel})` : p.label || p.name)}</option>`
        ).join("");
        if (enabledPlatforms.some(p => p.name === selectedPlatform)) {
            platformSelect.value = selectedPlatform;
        }
    } catch {
        platforms = [];
        $("status-bar").textContent = "Ожидание StreamTail…";
    }
}
function markDeleted(message) {
    message.style.opacity = "0.45";
    message.style.textDecoration = "line-through";
    message.querySelectorAll(".moderation button").forEach(button => { button.disabled = true; });
}
function connect() {
    const socketUrl = new URL(wsOverride || "/api/chat/ws", location.href);
    if (socketUrl.protocol === "http:") socketUrl.protocol = "ws:";
    if (socketUrl.protocol === "https:") socketUrl.protocol = "wss:";
    socket = new WebSocket(socketUrl);
    socket.onopen = () => {
        $("connection").textContent = "подключено";
        if (storedToken) socket.send(JSON.stringify({ action: "auth", token: storedToken }));
        if (reconnectTimer) clearTimeout(reconnectTimer);
        reconnectTimer = null;
    };
    socket.onclose = event => {
        $("connection").textContent = "StreamTail недоступен — повторное подключение…";
        if (event.code === 1008 && window.parent !== window) {
            window.parent.postMessage({ action: "streamtail-auth-required" }, "*");
        }
        if (!reconnectTimer) reconnectTimer = setTimeout(() => {
            reconnectTimer = null;
            connect();
        }, 3000);
    };
    const messageElementId = (platform, id) => `chat-${encodeURIComponent(platform)}-${encodeURIComponent(id)}`;
    socket.onmessage = event => {
        const data = JSON.parse(event.data);
        if (data.action === "reaction_update") {
            renderReactionUpdate(data);
            return;
        }
        if (data.action === "shadow_user") {
            if (!data.shadowed) return;
            const platformType = String(data.platform || "").toLowerCase().split("__", 1)[0];
            const userId = String(data.user_id || "");
            const username = String(data.username || "").trim().replace(/^@/, "").toLocaleLowerCase();
            document.querySelectorAll("#messages .message").forEach(message => {
                const samePlatform = String(message.dataset.platform || "").split("__", 1)[0] === platformType;
                const sameUser = userId && message.dataset.authorId
                    ? message.dataset.authorId === userId
                    : username && message.dataset.author === username;
                if (samePlatform && sameUser) message.remove();
            });
            return;
        }
        if (data.action === "update_id") {
            const message = $(messageElementId(String(data.platform || "").toLowerCase(), data.old_id));
            if (message) {
                message.id = messageElementId(String(data.platform || "").toLowerCase(), data.new_id);
                message.querySelectorAll("[data-a='delete']").forEach(button => {
                    button.dataset.i = data.new_id;
                });
            }
            return;
        }
        if (data.action === "delete") {
            const message = $(messageElementId(String(data.platform || "").toLowerCase(), data.msg_id));
            if (message) markDeleted(message);
            return;
        }
        if (data.action === "ban_user") {
            const banPlatform = String(data.platform || "").toLowerCase();
            const banUser = String(data.username || "").toLowerCase();
            document.querySelectorAll("#messages .message").forEach(message => {
                if (message.dataset.platform === banPlatform && message.dataset.author === banUser) markDeleted(message);
            });
            return;
        }
        if (!data.id || data.is_history || data.shadowed || data.action) return;
        const platformId = String(data.platform || "").toLowerCase();
        const platformInfo = platforms.find(item => item.name.toLowerCase() === platformId);
        if (platformInfo && !platformInfo.enabled) return;
        const elementId = messageElementId(platformId, data.id);
        if ($(elementId)) return;
        const platformType = platformId.split("__", 1)[0];
        const target = platforms.find(item => item.name.toLowerCase() === platformId)?.channel || "";
        const platform = escapeHtml(platformId), id = escapeHtml(data.id), userId = escapeHtml(data.author?.id || data.author?.name || "");
        const style = platformStyle[platformType] || [platformInfo?.color || "#89b4fa"];
        const badges = Array.isArray(data.author?.badges) ? data.author.badges.map(badge => {
            const name = typeof badge === "string" ? badge : badge?.name || badge?.title || "";
            const normalized = name.toLowerCase();
            const glyph = normalized.includes("owner") || normalized.includes("broadcaster")
                ? "♛" : normalized.includes("mod") ? "◆" : normalized.includes("sub") ? "★"
                    : normalized.includes("bot") ? "⚙" : "•";
            return `<span class="user-badge" title="${escapeHtml(name)}">${glyph}</span>`;
        }).join("") : "";
        const profileRole = String(data.author?.profile_role || "");
        const roleBadge = profileRole && profileRole.toLowerCase() !== "viewer"
            ? `<span class="profile-role" title="Роль">${escapeHtml(profileRole)}</span>` : "";
        const line = document.createElement("div"); line.id = elementId; line.className = "message"; line.style.setProperty("--brand", style[0]);
        line.dataset.platform = platformId; line.dataset.author = String(data.author?.name || "").toLowerCase();
        line.dataset.authorId = String(data.author?.id || "");
        line.innerHTML = `<span class="message-platform" title="${escapeHtml(platformInfo?.label || platformType)}">${platformIcon(platformType, style[0])}${target ? `<span>${escapeHtml(target)}</span>` : ""}</span><span class="message-copy"><b>${escapeHtml(data.author?.name || "Аноним")}</b>${badges}${roleBadge}: ${renderTenorText(data.text || "", data.tenor_media)}</span><span class="moderation"><button data-a="delete" data-p="${platform}" data-i="${id}" title="Удалить">×</button><button data-a="timeout" data-p="${platform}" data-i="${userId}" title="Таймаут">T</button><button data-a="ban" data-p="${platform}" data-i="${userId}" title="Бан">B</button></span>`;
        const userColor = /^#[0-9a-f]{6}$/i.test(data.user_color || "") ? data.user_color : style[0];
        line.querySelector(".message-copy b").style.color = userColor;
        $("messages").appendChild(line); $("messages").scrollTop = $("messages").scrollHeight;
        line.querySelectorAll("[data-a]").forEach(button => button.onclick = () => socket.send(JSON.stringify({ action: button.dataset.a, platform: button.dataset.p, ...(button.dataset.a === "delete" ? { msg_id: button.dataset.i } : { user_id: button.dataset.i, duration: 600 }) })));
    };
}
function send(text, platform) { if (socket?.readyState === WebSocket.OPEN && text.trim()) socket.send(JSON.stringify({ action: platform ? "send" : "send_global", ...(platform ? { platform, text } : { text }) })); }
$("open-full").onclick = () => { const url = new URL("/", backendUrl); if (storedToken) url.hash = `token=${encodeURIComponent(storedToken)}`; const popup = window.open(url, "StreamTailFull", "popup=yes,width=1280,height=900,resizable=yes,scrollbars=yes"); if (!popup) window.open(url, "_blank"); };
window.addEventListener("message", event => {
    if (window.parent === window || event.source !== window.parent || event.origin !== "https://vadim0102.github.io") return;
    if (event.data?.action !== "streamtail-auth" || typeof event.data.token !== "string") return;
    storedToken = event.data.token.trim();
    if (!dockStarted) startDock();
    else {
        connect();
        refresh();
    }
});
function startDock() {
    if (dockStarted) return;
    dockStarted = true;
    refresh();
    connect();
    setInterval(refresh, 15000);
}
$("refresh").onclick = refresh;
$("chat-form").onsubmit = event => { event.preventDefault(); send($("text").value, $("platform").value); $("text").value = ""; };
$("global").onclick = () => { send($("text").value); $("text").value = ""; };
if (window.parent === window) startDock();
