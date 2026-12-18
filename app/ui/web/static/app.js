const $ = id => document.getElementById(id);
function notify(message, type) {
    const text = String(message ?? "");
    const kind = type || (/(ошибк|не удалось|не удалас|введите|разрешите|отказал|HTTP \d|failed|error)/i.test(text) ? "error" : "ok");
    const stack = $("toast-stack");
    if (!stack) { console.log(text); return; }
    const el = document.createElement("div");
    el.className = `toast ${kind}`; el.textContent = text; el.onclick = () => el.remove();
    stack.appendChild(el);
    while (stack.children.length > 4) stack.firstChild.remove();
    setTimeout(() => el.remove(), Math.min(12000, 3500 + text.length * 45));
}
let settingsDirty = false, reconnectTimer = null;
const token = $("token");
const queryToken = new URLSearchParams(location.search).get("token") || "";
const fragmentToken = new URLSearchParams(location.hash.slice(1)).get("token") || "";
token.value = fragmentToken || queryToken || localStorage.getItem("streamtail-token") || "";
if (queryToken) localStorage.setItem("streamtail-token", queryToken);
let adminToken = localStorage.getItem("streamtail-admin-token") || "";
let overlayAccessToken = "";
let embeddedRefreshTimer = null;
window.addEventListener("message", event => {
    if (window.parent === window || event.source !== window.parent || event.origin !== "https://vadim0102.github.io") return;
    if (event.data?.action !== "streamtail-auth" || typeof event.data.token !== "string") return;
    adminToken = "";
    token.value = event.data.token.trim();
    connectChat();
    loadConfig();
    loadAccess();
    refresh();
    if (!embeddedRefreshTimer) {
        embeddedRefreshTimer = setInterval(() => {
            if (!document.hidden) refresh();
        }, 15000);
    }
});
const api = path => path;
let socket, platforms = [], configData = {};
let configLoaded = false;
let loadedShadowedUsers = [];
const streamDrafts = new Map();
let audioDevices = ["По умолчанию"];
let ttsVoices = [];
let uiPreferences = {};
let themeOptions = [];

const platformStyle = {
    twitch: { color: "#a970ff", path: "M11.571 4.714h1.715v5.143h-1.715zm4.715 0H18v5.143h-1.714zM6 0L1.714 4.286v15.428h5.143V24l4.286-4.286h3.428L22.286 12V0zm14.571 11.143l-3.428 3.428h-3.429l-3 3v-3H6.857V1.714h13.714z" },
    youtube: { color: "#ff4d67", path: "M23.5 6.2a3 3 0 0 0-2.1-2.1C19.5 3.5 12 3.5 12 3.5s-7.5 0-9.4.6A3 3 0 0 0 .5 6.2 31 31 0 0 0 0 12s0 3.9.5 5.8a3 3 0 0 0 2.1 2.1c1.9.6 9.4.6 9.4.6s7.5 0 9.4-.6a3 3 0 0 0 2.1-2.1A31 31 0 0 0 24 12s0-3.9-.5-5.8ZM9.5 15.6V8.4L15.8 12z" },
    kick: { color: "#53fc18", path: "M4 3h6v7l6-7h7l-8 9 8 9h-7l-6-7v7H4z" },
    livevk: { color: "#6da7ff", path: "M12 2C6.5 2 2 4.2 2 7v10c0 2.8 4.5 5 10 5s10-2.2 10-5V7c0-2.8-4.5-5-10-5Zm0 3c4.4 0 7 .9 7 2s-2.6 2-7 2-7-.9-7-2 2.6-2 7-2Zm0 14c-4.4 0-7-.9-7-2v-2c1.8 1 4.4 1.5 7 1.5s5.2-.5 7-1.5v2c0 1.1-2.6 2-7 2Z" },
    goodgame: { color: "#ff9a57", path: "M3 6h18a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2Zm2 5v2h2v2h2v-2h2v-2H9V9H7v2Z" },
    rutube: { color: "#ff646d", path: "M4 3h16a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Zm5 4v10l8-5z" }
};
function platformIcon(name, className = "platform-icon", customColor = null) {
    const key = String(name).toLowerCase().split("__", 1)[0];
    const style = platformStyle[key] || { color: customColor || "#89b4fa", path: "M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20Zm1 15h-2v-2h2zm0-4h-2V7h2z" };
    return `<svg class="${className}" viewBox="0 0 24 24" aria-hidden="true" style="color:${customColor || style.color}"><path fill="currentColor" d="${style.path}"></path></svg>`;
}

async function fetchWithAccessToken(path, options = {}) {
    const candidates = [...new Set([adminToken, token.value.trim()].filter(Boolean))];
    if (!candidates.length) candidates.push("");
    let response;
    for (let index = 0; index < candidates.length; index++) {
        const currentToken = candidates[index];
        response = await fetch(api(path), {
            ...options,
            headers: {
                ...(options.headers || {}),
                ...(currentToken ? { "X-API-Token": currentToken } : {})
            }
        });
        if (response.status !== 401 || index === candidates.length - 1) return response;
        if (currentToken && currentToken === adminToken) {
            adminToken = "";
            localStorage.removeItem("streamtail-admin-token");
        }
    }
    return response;
}
async function request(path, options = {}) {
    const response = await fetchWithAccessToken(path, {
        ...options,
        headers: { "Content-Type": "application/json", ...(options.headers || {}) }
    });
    if (response.ok && (adminToken || token.value.trim()) && window.parent !== window) {
        window.parent.postMessage({ action: "streamtail-authenticated" }, "*");
    }
    if (response.status === 401 && path !== "/api/access/keys" && window.parent !== window) {
        window.parent.postMessage({ action: "streamtail-auth-required" }, "*");
    }
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || `HTTP ${response.status}`);
    return response.json();
}
async function accessRequest(path) {
    const response = await fetchWithAccessToken(api(path), {
        method: "POST",
        headers: {}
    });
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || `HTTP ${response.status}`);
    return response.json();
}
async function loadAccess() {
    try {
        const data = await fetch("/api/access").then(response => response.json());
        $("access-status").textContent = data.enabled ? "Защита включена. Ключ нужен для API и OBS-оверлея." : "Защита выключена. Ключ не требуется.";
        $("enable-access").style.display = data.enabled ? "none" : "";
        $("disable-access").style.display = data.enabled ? "" : "none";
        $("rotate-access").style.display = data.enabled ? "" : "none";
    } catch (error) { $("access-status").textContent = error.message; }
    if (window.parent !== window) {
        overlayAccessToken = "";
        refreshOverlayLinks();
        return;
    }
    try {
        const keys = await request("/api/access/keys");
        overlayAccessToken = keys.overlay_token || "";
    } catch {
        overlayAccessToken = "";
    }
    refreshOverlayLinks();
}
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
function markMessageDeleted(message) {
    message.style.opacity = "0.45";
    message.style.textDecoration = "line-through";
    message.querySelectorAll(".moderation button").forEach(button => { button.disabled = true; });
}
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
function updateShadowedLine(line, shadowed) {
    line.classList.toggle("shadowed", shadowed);
    line.dataset.shadowed = String(shadowed);
    const author = line.querySelector(".message-copy b");
    let indicator = line.querySelector(".shadow-indicator");
    if (shadowed && !indicator) {
        indicator = document.createElement("span");
        indicator.className = "shadow-indicator";
        indicator.textContent = "ТЕНЬ";
        indicator.title = "Сообщения автора скрыты в виджетах";
        author?.insertAdjacentElement("afterend", indicator);
    } else if (!shadowed) {
        indicator?.remove();
    }
    const button = line.querySelector("[data-action='shadow']");
    if (button) {
        button.dataset.shadowed = String(shadowed);
        button.title = shadowed ? "Показывать автора в виджетах" : "Скрыть автора в виджетах";
        button.setAttribute("aria-label", button.title);
        button.textContent = shadowed ? "◌" : "◉";
    }
}
function updateShadowedMessages(data) {
    const platformType = String(data.platform || "").toLowerCase().split("__", 1)[0];
    const userId = String(data.user_id || "");
    const username = String(data.username || "").trim().replace(/^@/, "").toLocaleLowerCase();
    document.querySelectorAll("#messages .message").forEach(line => {
        const samePlatform = String(line.dataset.platform || "").split("__", 1)[0] === platformType;
        const sameUser = userId && line.dataset.authorId
            ? line.dataset.authorId === userId
            : username && line.dataset.author === username;
        if (samePlatform && sameUser) updateShadowedLine(line, Boolean(data.shadowed));
    });
    filterChatMessages();
}
function rememberShadowRule(data) {
    if (!configLoaded) return;
    configData.overlay ||= {};
    const rules = configData.overlay.shadowed_users ||= [];
    if (!Array.isArray(rules)) return;
    const platform = String(data.platform || "").toLowerCase().split("__", 1)[0];
    const userId = String(data.user_id || "").trim();
    const username = String(data.username || "").trim().replace(/^@/, "");
    const normalizeName = value => String(value || "").trim().replace(/^@/, "").toLocaleLowerCase();
    const matches = rule => {
        if (!rule || String(rule.platform || "").toLowerCase() !== platform) return false;
        const ruleId = String(rule.user_id || "").trim();
        return userId && ruleId ? userId === ruleId : normalizeName(rule.username) === normalizeName(username);
    };
    const updatedRules = rules.filter(rule => !matches(rule));
    if (data.shadowed) updatedRules.push({ platform, user_id: userId, username });
    configData.overlay.shadowed_users = updatedRules;
    if (!settingsDirty) $("config-editor").value = JSON.stringify(configData, null, 2);
}
function filterChatMessages() {
    const box = $("messages");
    if (!box || !$("chat-count")) return;
    const query = $("chat-filter").value.trim().toLocaleLowerCase();
    const messages = [...box.children];
    let visible = 0;
    for (const message of messages) {
        const matches = !query || String(message.dataset.search || "").includes(query);
        message.hidden = !matches;
        if (matches) visible++;
    }
    $("chat-count").textContent = query
        ? `${visible} из ${messages.length} сообщений`
        : `${messages.length} сообщений`;
}
function showTab(name) {
    document.querySelectorAll(".tab-content").forEach(el => el.classList.toggle("active", el.id === name));
    document.querySelectorAll(".tab").forEach(el => el.classList.toggle("active", el.dataset.tab === name));
}
function setupSettingsCategories() {
    const settings = $("settings");
    const profileBar = settings.querySelector(".profile-bar");
    if (!profileBar || settings.querySelector(".settings-categories")) return;
    const categories = [
        ["general", "Основные и OBS"],
        ["chat", "Чат"],
        ["credentials", "Credentials"],
        ["platforms", "Платформы"],
        ["tts", "Озвучка"],
        ["integrations", "Интеграции"],
        ["ai", "ИИ · WIP"],
        ["advanced", "Дополнительно"],
    ];
    const nav = document.createElement("nav");
    nav.className = "settings-categories";
    nav.setAttribute("aria-label", "Категории настроек");
    const panels = new Map(categories.map(([key]) => {
        const panel = document.createElement("section");
        panel.className = `settings-panel${key === "general" ? " active" : ""}`;
        panel.dataset.settingsPanel = key;
        return [key, panel];
    }));
    for (const [key, label] of categories) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = `settings-category${key === "general" ? " active" : ""}`;
        button.dataset.settingsCategory = key;
        button.textContent = label;
        button.onclick = () => {
            nav.querySelectorAll(".settings-category").forEach(item =>
                item.classList.toggle("active", item === button)
            );
            panels.forEach((panel, panelKey) => panel.classList.toggle("active", panelKey === key));
        };
        nav.append(button);
    }
    let activeCategory = "general";
    let node = profileBar.nextElementSibling;
    while (node) {
        const next = node.nextElementSibling;
        if (node.matches("h3")) {
            const title = node.textContent.toLowerCase();
            if (title.includes("функции чата")) activeCategory = "chat";
            else if (title.includes("credentials")) activeCategory = "credentials";
            else if (title.includes("платформы")) activeCategory = "platforms";
            else if (title.includes("озвучка")) activeCategory = "tts";
            else if (title.includes("вебхуки")) activeCategory = "integrations";
            else if (title.includes("избранные")) activeCategory = "advanced";
        }
        panels.get(activeCategory).append(node);
        node = next;
    }
    const integrations = panels.get("integrations");
    integrations.insertAdjacentHTML("afterbegin",
        '<h3 class="subheading">DonationAlerts и донаты</h3><p class="muted">Подключение событий донатов в мультичат и OBS. Авторизация хранится локально в зашифрованной базе настроек.</p><div id="donation-settings" class="platform-settings"></div>'
    );
    panels.get("ai").innerHTML =
        '<h3 class="subheading">ИИ-контроллер чата и голосовой ассистент</h3><div class="wip-card"><strong>WIP · пока не подключено</strong><p>Планируется настраиваемый модератор чата с правилами и журналом решений, а также голосовой ассистент. Эти функции пока не запускаются и не отправляют данные сторонним ИИ-сервисам.</p></div>';
    profileBar.after(nav);
    let previous = nav;
    for (const [key] of categories) {
        previous.after(panels.get(key));
        previous = panels.get(key);
    }
}
setupSettingsCategories();
document.querySelectorAll(".tab").forEach(button => button.onclick = () => {
    showTab(button.dataset.tab);
    if (button.dataset.tab === "settings" && !(settingsDirty && configLoaded)) loadConfig();
    if (button.dataset.tab === "auth") loadAuth();
    if (button.dataset.tab === "users") loadUsers();
});

async function refresh() {
    try {
        const [status, platformData] = await Promise.all([request("/api/status"), request("/api/platforms")]);
        platforms = platformData.platforms || [];
        const cardsBusy = $("platforms").contains(document.activeElement) && document.activeElement.matches("input:not([type=checkbox])");
        if (!cardsBusy) $("platforms").innerHTML = platforms.map(item => {
            const instanceKey = item.name.toLowerCase(), platformType = instanceKey.split("__", 1)[0];
            const data = status[item.name] || {}, live = Boolean(data.is_live);
            if (data.title && streamDrafts.get(`${instanceKey}:title`) === data.title) streamDrafts.delete(`${instanceKey}:title`);
            if (data.game && streamDrafts.get(`${instanceKey}:game`) === data.game) streamDrafts.delete(`${instanceKey}:game`);
            const style = {
                ...(platformStyle[platformType] || {}),
                color: item.color || platformStyle[platformType]?.color || "#89b4fa"
            };
            const statusLabel = data.custom_status || (live ? "В ЭФИРЕ" : data.error ? "НЕТ СВЯЗИ" : "ОФФЛАЙН");
            return `<article class="platform ${live ? "live" : ""} ${item.enabled ? "" : "disabled"}" style="--brand:${style.color}">
                <img class="platform-preview" alt="" aria-hidden="true" loading="lazy">
                <div class="platform-top"><span class="platform-brand">${platformIcon(item.name, "platform-icon large", item.color)}<span>${escapeHtml(item.label || item.name)}</span></span><label class="platform-toggle"><input type="checkbox" data-enabled="${escapeHtml(item.name)}" ${item.enabled ? "checked" : ""}><span>${item.enabled ? "Включена" : "Выключена"}</span></label></div>
                <div class="platform-state-row"><span class="platform-state ${live ? "status-live" : data.error ? "status-warning" : "status-offline"}">${escapeHtml(statusLabel)}</span></div>
                <h3>${escapeHtml(data.title || "Трансляция не запущена")}</h3><p class="platform-game">${escapeHtml(data.game || "Категория не задана")}</p>
                ${data.error || item.load_error ? `<p class="platform-error" title="${escapeHtml(data.error || "Плагин подключения не загружен")}">${escapeHtml(data.error || "Плагин подключения не загружен; проверьте лог приложения.")}</p>` : ""}
                <div class="platform-foot"><span>${live ? `👁 ${escapeHtml(data.viewers ?? 0)} зрителей` : escapeHtml(item.channel || "Канал не настроен")}</span><span class="live-dot ${live ? "on" : ""}"></span></div>
                <div class="platform-controls">
                    <input data-stream-title="${escapeHtml(item.name)}" aria-label="Название для ${escapeHtml(item.name)}" placeholder="Название трансляции" value="${escapeHtml(streamDrafts.get(`${instanceKey}:title`) ?? data.title ?? "")}">
                    <input data-stream-game="${escapeHtml(item.name)}" aria-label="Категория для ${escapeHtml(item.name)}" placeholder="Категория / игра" value="${escapeHtml(streamDrafts.get(`${instanceKey}:game`) ?? data.game ?? "")}">
                    <button class="secondary" data-stream-update="${escapeHtml(item.name)}">Обновить трансляцию</button>
                    ${["youtube", "rutube"].includes(platformType) ? `<button class="secondary" data-stream-manager="${escapeHtml(item.name)}">Трансляции…</button>` : ""}
                    ${data.needs_publish ? `<button data-stream-action="publish" data-platform="${escapeHtml(item.name)}">Начать эфир</button>` : ""}
                    ${data.can_stop ? `<button class="danger" data-stream-action="stop" data-platform="${escapeHtml(item.name)}">Остановить эфир</button>` : ""}
                </div></article>`;
        }).join("") || '<div class="empty">Платформы не загружены.</div>';
        document.querySelectorAll("#platforms .platform").forEach((card, index) => {
            const preview = platforms[index].preview_url || "";
            const image = card.querySelector(".platform-preview");
            if (preview) {
                image.src = preview;
                image.onerror = () => image.remove();
            } else {
                image.remove();
            }
        });
        document.querySelectorAll("[data-enabled]").forEach(input => input.onchange = async () => {
            const platform = input.dataset.enabled;
            input.disabled = true;
            try {
                await request(`/api/platforms/${encodeURIComponent(platform)}/enabled`, { method: "POST", body: JSON.stringify({ enabled: input.checked }) });
                await refresh();
            } catch (error) { input.checked = !input.checked; notify(error.message); }
            finally { input.disabled = false; }
        });
        const dashboardPublicOpen = $("dashboard-public-open");
        if (dashboardPublicOpen) dashboardPublicOpen.onclick = openPublicOverlay;
        document.querySelectorAll("[data-stream-title]").forEach(input => input.oninput = () => streamDrafts.set(`${input.dataset.streamTitle.toLowerCase()}:title`, input.value));
        document.querySelectorAll("[data-stream-game]").forEach(input => input.oninput = () => streamDrafts.set(`${input.dataset.streamGame.toLowerCase()}:game`, input.value));
        document.querySelectorAll("[data-stream-update]").forEach(button => button.onclick = async () => {
            const platform = button.dataset.streamUpdate;
            const card = button.closest(".platform");
            const title = card.querySelector("[data-stream-title]").value.trim();
            const game = card.querySelector("[data-stream-game]").value.trim();
            if (!title && !game) return notify("Введите название или категорию.");
            button.disabled = true;
            try {
                const result = await request("/api/update", { method: "POST", body: JSON.stringify({ platform, title: title || null, game: game || null }) });
                const messages = Object.values(result).filter(Boolean).join("\n");
                if (messages) notify(messages);
                await refresh();
            } catch (error) { notify(error.message); }
            finally { button.disabled = false; }
        });
        document.querySelectorAll("[data-stream-manager]").forEach(button => button.onclick = () => openStreamManager(button.dataset.streamManager));
        document.querySelectorAll("[data-stream-action]").forEach(button => button.onclick = async () => {
            button.disabled = true;
            try {
                const result = await request(`/api/platforms/${encodeURIComponent(button.dataset.platform)}/streams/${button.dataset.streamAction}`, { method: "POST" });
                notify(result.result || "Действие выполнено.");
                await refresh();
            } catch (error) { notify(error.message); }
            finally { button.disabled = false; }
        });
        $("live-count").textContent = platforms.filter(item => status[item.name]?.is_live).length;
        const chatPlatformSelect = $("chat-platform");
        const selectedChatPlatform = chatPlatformSelect.value;
        const availableChatPlatforms = platforms.filter(p => p.enabled);
        chatPlatformSelect.innerHTML = availableChatPlatforms.map(p => {
            const label = p.label || p.name;
            return `<option value="${escapeHtml(p.name)}">${escapeHtml(p.channel ? `${label} (${p.channel})` : label)}</option>`;
        }).join("");
        if (availableChatPlatforms.some(p => p.name === selectedChatPlatform)) {
            chatPlatformSelect.value = selectedChatPlatform;
        }
        $("last-update").textContent = `обновлено ${new Date().toLocaleTimeString()}`;
    } catch (error) { $("platforms").innerHTML = `<div class="empty">${escapeHtml(error.message)}</div>`; }
}
async function updateStream() {
    const title = $("title").value.trim(), game = $("game").value.trim();
    if (!title && !game) return;
    try { await request("/api/update", { method: "POST", body: JSON.stringify({ title: title || null, game: game || null }) }); await refresh(); } catch (error) { notify(error.message); }
}
function reconnectChat() {
    clearTimeout(reconnectTimer);
    const old = socket; socket = null;
    if (old) { old.onclose = null; old.close(); }
    connectChat();
}
function connectChat() {
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    clearTimeout(reconnectTimer);
    const ws = socket = new WebSocket(`${scheme}://${location.host}/api/chat/ws`);
    ws.onopen = () => {
        $("connection").textContent = "подключено";
        $("connection").classList.add("ok");
        const currentToken = token.value.trim();
        if (currentToken) ws.send(JSON.stringify({ action: "auth", token: currentToken }));
    };
    ws.onclose = () => { if (socket !== ws) return; $("connection").textContent = "переподключение…"; $("connection").classList.remove("ok"); reconnectTimer = setTimeout(connectChat, 3000); };
    const messageElementId = (platform, id) => `chat-${encodeURIComponent(platform)}-${encodeURIComponent(id)}`;
    ws.onmessage = event => {
        const data = JSON.parse(event.data);
        if (data.action === "reaction_update") {
            renderReactionUpdate(data);
            return;
        }
        if (data.action === "update_id") {
            const message = $(messageElementId(String(data.platform || "").toLowerCase(), data.old_id));
            if (message) {
                message.id = messageElementId(String(data.platform || "").toLowerCase(), data.new_id);
                message.querySelectorAll("[data-action='delete']").forEach(button => {
                    button.dataset.id = data.new_id;
                });
            }
            return;
        }
        if (data.action === "delete") {
            const message = $(messageElementId(String(data.platform || "").toLowerCase(), data.msg_id));
            if (message) markMessageDeleted(message);
            return;
        }
        if (data.action === "ban_user") {
            const banPlatform = String(data.platform || "").toLowerCase();
            const banUser = String(data.username || "").toLowerCase();
            document.querySelectorAll("#messages .message").forEach(message => {
                if (message.dataset.platform === banPlatform && message.dataset.author === banUser) markMessageDeleted(message);
            });
            return;
        }
        if (data.action === "shadow_user") {
            rememberShadowRule(data);
            updateShadowedMessages(data);
            return;
        }
        if (data.action === "shadow_user_result") {
            if (data.success) notify(data.shadowed ? "Автор скрыт в виджетах." : "Автор снова показывается в виджетах.");
            else notify(data.error || "Не удалось изменить теневой режим.", "error");
            return;
        }
        if (!data.id || data.is_history || data.action) return;
        const platformName = String(data.platform || "").toLowerCase();
        const elementId = messageElementId(platformName, data.id);
        if ($(elementId)) return;
        const line = document.createElement("div");
        line.id = elementId;
        const platformType = platformName.split("__", 1)[0];
        const platformInfo = platforms.find(item => item.name.toLowerCase() === platformName);
        const channel = platformInfo?.channel || "";
        line.className = `message platform-${platformType}`;
        line.dataset.platform = platformName;
        line.dataset.author = String(data.author?.name || "Аноним").toLowerCase();
        line.dataset.authorId = String(data.author?.id || "");
        line.dataset.search = `${data.author?.name || ""} ${data.text || ""} ${channel} ${platformName}`.replace(/<[^>]*>/g, " ").toLocaleLowerCase();
        const platform = escapeHtml(platformName), userId = escapeHtml(data.author?.id || data.author?.name || "");
        const authorName = data.author?.name || "Аноним";
        const shadowIndicator = data.shadowed
            ? '<span class="shadow-indicator" title="Сообщения автора скрыты в виджетах">ТЕНЬ</span>' : "";
        let badges = Array.isArray(data.author?.badges) ? data.author.badges.map(badge => {
            const badgeName = typeof badge === "string" ? badge : badge?.name || badge?.title || "";
            const label = badgeName.toLowerCase();
            const glyph = label.includes("owner") || label.includes("broadcaster") ? "♛" : label.includes("mod") ? "◆" : label.includes("sub") ? "★" : "•";
            return `<span class="user-badge" title="${escapeHtml(badgeName)}">${glyph}</span>`;
        }).join("") : "";
        const profileRole = String(data.author?.profile_role || "");
        if (profileRole && profileRole.toLowerCase() !== "viewer") {
            badges += `<span class="user-badge profile-role" title="Роль">${escapeHtml(profileRole)}</span>`;
        }
        const platformColor = platformInfo?.color || platformStyle[platformType]?.color || "#89b4fa";
        line.style.setProperty("--brand", platformColor);
        line.dataset.shadowed = String(Boolean(data.shadowed));
        line.classList.toggle("shadowed", Boolean(data.shadowed));
        line.innerHTML = `<div class="message-main"><span class="message-platform" title="${escapeHtml(platformInfo?.label || platformType)}">${platformIcon(platformType, "platform-icon", platformColor)}${channel ? `<span class="message-channel">${escapeHtml(channel)}</span>` : ""}</span><span class="message-copy"><b>${escapeHtml(authorName)}</b>${badges}${shadowIndicator}<span class="message-text">${renderTenorText(data.text || "", data.tenor_media)}</span></span></div><span class="moderation"><button data-action="profile" data-platform="${platformType}" data-id="${userId}" title="Профиль пользователя">U</button><button data-action="delete" data-platform="${platform}" data-id="${escapeHtml(data.id)}" title="Удалить">×</button><button data-action="timeout" data-platform="${platform}" data-id="${userId}" title="Таймаут">T</button><button data-action="ban" data-platform="${platform}" data-id="${userId}" title="Бан">B</button><button data-action="shadow" data-platform="${platform}" data-id="${escapeHtml(data.author?.id || "")}" data-username="${escapeHtml(data.author?.name || "")}" data-shadowed="${Boolean(data.shadowed)}" aria-label="${data.shadowed ? "Показывать автора в виджетах" : "Скрыть автора в виджетах"}" title="${data.shadowed ? "Показывать автора в виджетах" : "Скрыть автора в виджетах"}" ${data.author?.id || data.author?.name ? "" : "disabled"}>${data.shadowed ? "◌" : "◉"}</button></span>`;
        if (/^#[0-9a-f]{6}$/i.test(data.user_color || "")) {
            line.querySelector(".message-copy b").style.color = data.user_color;
        }
        const box = $("messages");
        const stick = box.scrollHeight - box.scrollTop - box.clientHeight < 90;
        box.appendChild(line);
        while (box.children.length > 500) box.firstChild.remove();
        filterChatMessages();
        if (stick) box.scrollTop = box.scrollHeight;
        line.querySelectorAll("[data-action]").forEach(button => button.onclick = async () => {
            if (button.dataset.action === "profile") {
                try {
                    const { users } = await request("/api/users");
                    const linked = users.some(user => user.identities.some(identity =>
                        identity.platform === button.dataset.platform
                        && identity.platform_user_id === data.author?.id
                    ));
                    if (!linked) {
                        const displayName = prompt("Отображаемый ник пользователя:", authorName)?.trim();
                        if (displayName) {
                            await request("/api/users", {
                                method: "POST",
                                body: JSON.stringify({
                                    display_name: displayName,
                                    role: "viewer",
                                    color: "#89b4fa",
                                    platform: button.dataset.platform,
                                    platform_user_id: data.author?.id || authorName,
                                    platform_username: authorName
                                })
                            });
                        }
                    }
                    showTab("users");
                    await loadUsers();
                } catch (error) { notify(error.message, "error"); }
                return;
            }
            if (button.dataset.action === "ban" && !confirm(`Забанить «${authorName}» на ${platformName}?`)) return;
            if (button.dataset.action === "shadow") {
                if (socket?.readyState !== WebSocket.OPEN) return notify("Нет подключения к чату.", "error");
                socket.send(JSON.stringify({
                    action: "shadow_user",
                    platform: button.dataset.platform,
                    user_id: button.dataset.id,
                    username: button.dataset.username,
                    shadowed: button.dataset.shadowed !== "true"
                }));
                return;
            }
            socket.send(JSON.stringify({ action: button.dataset.action, platform: button.dataset.platform, ...(button.dataset.action === "delete" ? { msg_id: button.dataset.id } : { user_id: button.dataset.id, duration: 600 }) }));
        });
    };
}
function send(text, platform = null) {
    if (socket?.readyState === WebSocket.OPEN && text.trim()) socket.send(JSON.stringify({ action: platform ? "send" : "send_global", ...(platform ? { platform, text } : { text }) }));
}
async function loadConfig() {
    try {
        const [data, platformData] = await Promise.all([
            request("/api/config"),
            request("/api/platforms")
        ]);
        platforms = platformData.platforms || [];
        configData = data.config;
        configLoaded = true;
        uiPreferences = data.ui_preferences || { hide_to_tray: true, hide_from_capture: false, theme_name: "" };
        themeOptions = data.themes || [];
        configData.app ||= {};
        configData.platforms ||= {};
        configData.credentials ||= [];
        configData.tts ||= {};
        configData.overlay ||= {};
        configData.overlay.shadowed_users ||= [];
        loadedShadowedUsers = JSON.parse(JSON.stringify(configData.overlay.shadowed_users));
        configData.chat_features ||= {};
        configData.chat_features.foxviewer_gifs ??= true;
        configData.donations = {
            enabled: false, token: "", client_id: "", client_secret: "", minimum_amount: 0,
            show_amount: true, show_message: true, read_message: true,
            ...configData.donations
        };
        delete configData.donations.token_type;
        configData.announcements ||= {};
        configData.favorites ||= {};
        configData.app.check_interval ??= 15;
        configData.app.proxy_url ??= "";
        configData.app.overlay_token ??= "";
        if (!configData.app.remote_overlay_url || configData.app.remote_overlay_url.includes("pub.cmdev.pw")) {
            configData.app.remote_overlay_url = "https://vadim0102.github.io/StreamTail/overlay.html";
        }
        configData.tts = {
            enabled: false, voice: "ru-RU-DmitryNeural", rate: "+0%", volume: "+0%",
            audio_device: "По умолчанию", read_author: true,
            template: "{author} пишет: {text}", max_length: 150, max_queue: 10,
            skip_bots: true, skip_commands: true, skip_duplicates: true,
            duplicate_cooldown: 15,
            command_prefixes: "!./?$#",
            proxy_url: "",
            blacklisted_users: "Nightbot, StreamElements, Moobot, WizeBot, Fossabot",
            ignored_users: [], regex_filter: "",
            ...configData.tts,
        };
        configData.tts.platforms ||= {};
        configData.tts.platform_voices ||= {};
        configData.overlay.hide_commands ??= false;
        configData.overlay.command_prefixes ||= configData.tts.command_prefixes;
        configData.announcements.discord_webhook_url ??= "";
        configData.announcements.telegram_bot_token ??= "";
        configData.announcements.telegram_chat_id ??= "";
        configData.announcements.template ||= "🔴 НАЧИНАЕМ СТРИМ: {title}\n🎮 Категория: {game}\n\nПрисоединяйтесь к эфиру:\n{links}\n\n#stream #стрим #live";
        configData.favorites.games ??= [];
        try {
            const devices = await request("/api/tts/devices");
            audioDevices = ["По умолчанию", ...(devices.devices || []).map(device => device.name)];
        } catch { audioDevices = ["По умолчанию"]; }
        try {
            const voices = await request("/api/tts/voices");
            ttsVoices = voices.voices || [];
        } catch { ttsVoices = []; }
        $("config-editor").value = JSON.stringify(configData, null, 2);
        $("profiles").innerHTML = data.profiles.map(p => `<option ${p === data.active_profile ? "selected" : ""}>${escapeHtml(p)}</option>`).join("");
        renderDesktopSettings();
        renderSettings();
        settingsDirty = false;
    } catch (error) { $("config-editor").value = error.message; }
}
$("settings").addEventListener("input", event => { if (event.target.closest("[data-config-path], #config-editor, #hide-to-tray, #hide-from-capture, #desktop-theme, [data-tts-voice]")) settingsDirty = true; });
$("settings").addEventListener("change", event => { if (event.target.closest("[data-tts-enabled], [data-config-path], #desktop-theme, #hide-to-tray, #hide-from-capture")) settingsDirty = true; });
async function openPublicOverlay(event) {
    event.preventDefault();
    const popup = window.open("about:blank", "_blank");
    if (!popup) {
        notify("Разрешите всплывающие окна, чтобы открыть публичный оверлей.");
        return;
    }
    if (!configLoaded) await loadConfig();
    const pageUrl = event.currentTarget?.id === "dock-public-open"
        ? $("dock-remote-link")?.value
        : event.currentTarget?.id === "dashboard-public-open"
            || event.currentTarget?.id === "dashboard-public-nav"
            || event.currentTarget?.id === "dashboard-public-sidebar"
            ? $("dashboard-remote-link")?.value
            : $("overlay-remote-link")?.value;
    try {
        const url = new URL(pageUrl || "https://vadim0102.github.io/StreamTail/overlay.html");
        if (!["http:", "https:"].includes(url.protocol)) throw new Error("Неверный URL публичной страницы.");
        popup.location.replace(url.href);
    } catch (error) {
        popup.close();
        notify(`Не удалось открыть публичный оверлей: ${error.message}`);
    }
}
["overlay-public-nav", "overlay-public-sidebar", "dashboard-public-nav", "dashboard-public-sidebar"].forEach(id =>
    $(id)?.addEventListener("click", openPublicOverlay)
);
async function saveConfig() {
    if (!configLoaded) return notify("Настройки ещё не загружены.");
    try {
        const parsed = JSON.parse($("config-editor").value);
        const parsedShadowedUsers = parsed.overlay?.shadowed_users || [];
        if (JSON.stringify(parsedShadowedUsers) === JSON.stringify(loadedShadowedUsers)) {
            parsed.overlay ||= {};
            parsed.overlay.shadowed_users = configData.overlay?.shadowed_users || [];
        }
        await request("/api/config", { method: "PUT", body: JSON.stringify({ config: parsed, ui_preferences: uiPreferences }) });
        configData = parsed;
        loadedShadowedUsers = JSON.parse(JSON.stringify(parsed.overlay?.shadowed_users || []));
        await refresh();
        notify("Настройки сохранены");
    } catch (error) { notify(`Ошибка настроек: ${error.message}`); }
}
const configLabels = {
    enabled: "Платформа включена", client_id: "OAuth Client ID", client_secret: "OAuth Client Secret",
    twitch: "Twitch", youtube: "YouTube", livevk: "VK Live", kick: "Kick", goodgame: "GoodGame", rutube: "RUTUBE",
    token: "Токен / Cookies", channel: "Имя канала или @handle", channel_id: "Имя канала или ID",
    credential_id: "Credentials для платформы", chat_credential_id: "Credentials для чата",
    name: "Название записи", secret: "Cookies / API-токен", platform: "Платформа credentials",
    owner_id: "Имя канала или Owner ID", broadcast_id: "ID выбранного видео/стрима",
    proxy_url: "Глобальный прокси (HTTP / SOCKS5)", check_interval: "Интервал проверки статуса (сек)",
    overlay_token: "Секретный токен оверлея", remote_overlay_url: "URL удалённого оверлея",
    discord_webhook_url: "Discord Webhook URL", telegram_bot_token: "Telegram Bot Token",
    telegram_chat_id: "Telegram Chat ID / канал", template: "Шаблон",
    voice: "Голос", rate: "Скорость речи", volume: "Громкость", audio_device: "Устройство вывода",
    command_prefixes: "Префиксы команд (символы или через запятую)",
    hide_commands: "Скрывать команды в оверлее",
    foxviewer_gifs: "GIF и стикеры Tenor (/tenor <ID>)",
    minimum_amount: "Минимальная сумма (в основной валюте)",
    show_amount: "Показывать сумму в сообщении чата",
    show_message: "Показывать текст доната",
    read_message: "Озвучивать текст доната через TTS",
    donation_token: "OAuth access token (необязательно, если используется OAuth)",
    display_name: "Короткое имя подключения", brand_color: "Цвет подключения",
    read_author: "Озвучивать имя автора", max_length: "Максимальная длина сообщения",
    max_queue: "Лимит очереди", skip_bots: "Пропускать ботов", skip_commands: "Пропускать команды",
    skip_duplicates: "Пропускать повторы", duplicate_cooldown: "Таймаут повтора (сек)",
    blacklisted_users: "Чёрный список авторов", ignored_users: "Игнорируемые авторы",
    regex_filter: "Фильтр Regex", platforms: "Площадки для озвучки", games: "Избранные категории"
};
function configPathAttr(path) { return `data-config-path="${escapeHtml(JSON.stringify(path))}"`; }
function platformInstructions(platformType) {
    const instructions = {
        twitch: {
            title: "Создание приложения и OAuth",
            body: '<ol><li>Откройте <a href="https://dev.twitch.tv/console" target="_blank" rel="noopener noreferrer">Twitch Developer Console</a> и зарегистрируйте приложение.</li><li>В OAuth Redirect URLs добавьте <code>http://localhost:19234/callback</code>, категория — Application Integration.</li><li>В Manage скопируйте Client ID и создайте Client Secret. Секрет показывается только один раз.</li><li>Укажите оба значения в настройках, задайте логин канала и запустите авторизацию во вкладке «Авторизация».</li></ol>'
        },
        youtube: {
            title: "Создание приложения Google и получение OAuth",
            body: '<ol><li>В <a href="https://console.cloud.google.com/" target="_blank" rel="noopener noreferrer">Google Cloud Console</a> создайте проект и включите YouTube Data API v3.</li><li>Настройте экран OAuth-согласия; если приложение в режиме тестирования, добавьте аккаунт стримера в список тестовых пользователей.</li><li>Создайте OAuth Client ID типа Web application и добавьте URI <code>http://localhost:19234/callback</code>.</li><li>Скопируйте Client ID и Client Secret в настройки StreamTail, укажите канал или @handle и выполните OAuth на вкладке «Авторизация».</li></ol>'
        },
        livevk: {
            title: "Получение токена VK Видео Live",
            body: '<p>Самый простой вариант — открыть <a href="https://live.vkvideo.ru" target="_blank" rel="noopener noreferrer">live.vkvideo.ru</a> в браузере с авторизованным аккаунтом, открыть инструменты разработчика → Application → Local Storage → live.vkvideo.ru и скопировать значение ключа <code>auth</code> целиком в поле токена.</p><p>Либо создайте приложение на <a href="https://dev.live.vkvideo.ru/apps" target="_blank" rel="noopener noreferrer">портале разработчиков VK Видео</a>, задайте Redirect URI <code>http://localhost:19234/callback</code>, укажите Client ID и Client Secret и запустите OAuth во вкладке «Авторизация».</p>'
        },
        kick: {
            title: "Создание приложения Kick и получение OAuth",
            body: '<ol><li>Войдите в <a href="https://kick.com/settings/developer" target="_blank" rel="noopener noreferrer">кабинет разработчика Kick</a> и зарегистрируйте приложение.</li><li>Укажите Redirect URI <code>http://localhost:19234/callback</code>.</li><li>Перенесите Client ID и Client Secret в настройки StreamTail и запустите авторизацию во вкладке «Авторизация».</li><li>Укажите slug канала (часть адреса после kick.com/). Предпочитайте OAuth; не передавайте токены и cookies третьим лицам.</li></ol>'
        },
        goodgame: {
            title: "Регистрация OAuth-приложения GoodGame",
            body: '<ol><li>В настройках профиля <a href="https://goodgame.ru/" target="_blank" rel="noopener noreferrer">GoodGame</a> откройте раздел OAuth/приложений и зарегистрируйте новое приложение.</li><li>Задайте Redirect URI <code>http://localhost:19234/callback</code>.</li><li>Скопируйте Client ID и Client Secret в настройки StreamTail, укажите канал и выполните OAuth во вкладке «Авторизация».</li></ol>'
        },
        rutube: {
            title: "Получение данных RUTUBE Studio",
            body: '<ol><li>Укажите имя или ID публичного канала. Для управления эфиром также привяжите его ID из адреса вида <code>studio.rutube.ru/stream/&lt;ID&gt;</code>.</li><li>Войдите в <a href="https://studio.rutube.ru/" target="_blank" rel="noopener noreferrer">RUTUBE Studio</a> и скопируйте cookies текущей сессии в поле «Токен / Cookies» (можно использовать экспорт cookies в формате JSON или Netscape).</li><li>Cookies дают доступ к аккаунту: храните их как пароль, не публикуйте и отзывайте сессию при подозрении на утечку.</li></ol>'
        },
        custom: {
            title: "Настройка собственного API или WebSocket",
            body: '<p>Создайте подключение и укажите URL и метод запроса статуса, затем JSON-пути к признаку эфира, названию, категории и зрителям. Для чата выберите WebSocket или опрос, задайте URL, пути сообщений и (при необходимости) шаблон отправки.</p><p>Если сервис защищён, создайте там API-токен и передайте его через заголовки запроса. Используйте только доверенные HTTPS/WSS-адреса и не вставляйте секреты в публичные профили.</p>'
        }
    };
    const content = instructions[platformType];
    if (!content) return "";
    return `<details class="config-instructions"><summary>${escapeHtml(content.title)}</summary><div>${content.body}</div></details>`;
}
function renderDesktopSettings() {
    $("desktop-settings").innerHTML = `<section class="platform-config"><div class="platform-config-grid">
        <label class="config-field config-field-wide"><span><input id="hide-to-tray" type="checkbox" ${uiPreferences.hide_to_tray ? "checked" : ""}> Сворачивать в трей при закрытии окна</span></label>
        <label class="config-field config-field-wide"><span><input id="hide-from-capture" type="checkbox" ${uiPreferences.hide_from_capture ? "checked" : ""}> Скрывать окна desktop-приложения от захвата (Windows)</span></label>
        <label class="config-field"><span>Тема desktop-интерфейса</span><select id="desktop-theme">${themeOptions.map(name => `<option ${name === uiPreferences.theme_name ? "selected" : ""}>${escapeHtml(name)}</option>`).join("")}</select></label>
    </div></section>`;
}
function fieldByPath(path) {
    return [...document.querySelectorAll("[data-config-path]")].find(field =>
        JSON.stringify(JSON.parse(field.dataset.configPath)) === JSON.stringify(path)
    );
}
function refreshOverlayLinks() {
    let remoteValue = fieldByPath(["app", "remote_overlay_url"])?.value.trim() || "https://vadim0102.github.io/StreamTail/overlay.html";
    if (!/^https?:\/\//i.test(remoteValue)) remoteValue = `https://${remoteValue}`;
    const tokenFragment = overlayAccessToken ? `#token=${encodeURIComponent(overlayAccessToken)}` : "";
    const localUrl = `${location.origin}/chat${tokenFragment}`;
    const isLoopbackHost = ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname.toLowerCase());
    const wsScheme = location.protocol === "https:" && !isLoopbackHost ? "wss" : "ws";
    const wsUrl = `${wsScheme}://${location.host}/api/chat/ws`;
    let remoteUrl = "";
    try {
        const remotePage = new URL(remoteValue);
        if (!["http:", "https:"].includes(remotePage.protocol)) throw new Error("Unsupported overlay URL protocol.");
        remotePage.searchParams.set("ws", wsUrl);
        remotePage.searchParams.delete("token");
        remotePage.hash = tokenFragment;
        remoteUrl = remotePage.toString();
        const dashboardPage = new URL(remotePage);
        dashboardPage.pathname = dashboardPage.pathname.replace(/[^/]+$/, "dashboard.html");
        $("dashboard-public-open")?.setAttribute("href", dashboardPage.toString());
        if ($("dashboard-remote-link")) $("dashboard-remote-link").value = dashboardPage.toString();
        const dockPage = new URL(remotePage);
        dockPage.pathname = dockPage.pathname.replace(/[^/]+$/, "dock.html");
        if ($("dock-remote-link")) $("dock-remote-link").value = dockPage.toString();
        $("dock-public-open")?.setAttribute("href", dockPage.toString());
    } catch {
        const link = $("overlay-remote-link");
        if (link) link.value = "Укажите корректный http(s) URL публичной страницы";
        const openLink = $("overlay-public-open");
        if (openLink) openLink.removeAttribute("href");
        $("dashboard-public-open")?.removeAttribute("href");
        if ($("dashboard-remote-link")) $("dashboard-remote-link").value = "";
        if ($("dock-remote-link")) $("dock-remote-link").value = "";
        $("dock-public-open")?.removeAttribute("href");
        for (const id of ["overlay-public-nav", "overlay-public-sidebar"]) {
            $(id)?.removeAttribute("href");
        }
        return;
    }
    const local = $("overlay-local-link");
    const remote = $("overlay-remote-link");
    if (local) local.value = localUrl;
    if (remote) remote.value = remoteUrl;
    $("overlay-public-open")?.setAttribute("href", remoteUrl);
    for (const id of ["overlay-public-nav", "overlay-public-sidebar"]) {
        const link = $(id);
        if (link) link.href = remoteUrl;
    }
}
function renderOverlayLinks() {
    $("overlay-links").innerHTML = `<section class="platform-config"><h4>Публичные страницы</h4><p class="muted">Страницы StreamTail размещены через GitHub Pages в app/ui/web/static/public. Ключ встроен во фрагмент ссылки (#token=...), не отправляется серверу GitHub Pages и передаётся локальному клиенту после загрузки.</p><div class="config-field config-field-wide"><span>Публичный дашборд — vadim0102.github.io/StreamTail/dashboard.html</span><div class="copy-field"><input id="dashboard-remote-link" aria-label="Публичный дашборд" readonly><button type="button" class="secondary" data-copy-overlay="dashboard-remote-link">Копировать</button><a id="dashboard-public-open" target="_blank" rel="noopener noreferrer">Открыть дашборд</a></div></div><div class="config-field config-field-wide"><span>Публичный OBS-оверлей — vadim0102.github.io/StreamTail/overlay.html</span><div class="copy-field"><input id="overlay-remote-link" aria-label="Публичный оверлей" readonly><button type="button" class="secondary" data-copy-overlay="overlay-remote-link">Копировать</button><a id="overlay-public-open" target="_blank" rel="noopener noreferrer">Открыть оверлей</a></div></div><div class="config-field config-field-wide"><span>Публичный OBS Dock — vadim0102.github.io/StreamTail/dock.html</span><div class="copy-field"><input id="dock-remote-link" aria-label="Публичный OBS Dock" readonly><button type="button" class="secondary" data-copy-overlay="dock-remote-link">Копировать</button><a id="dock-public-open" target="_blank" rel="noopener noreferrer">Открыть Dock</a></div></div><p class="muted">Используйте копируемую ссылку в OBS. Фрагмент с ключом не передаётся в HTTP-запросах или Referer.</p><button type="button" class="secondary" id="generate-overlay-token">🎲 Сгенерировать токен доступа</button></section>`;
    refreshOverlayLinks();
    $("overlay-links").querySelectorAll("[data-copy-overlay]").forEach(button => button.onclick = async () => {
        try { await navigator.clipboard.writeText($(button.dataset.copyOverlay).value); }
        catch (error) { notify(`Не удалось скопировать ссылку: ${error.message}`); }
    });
    $("overlay-public-open").onclick = openPublicOverlay;
    $("dock-public-open").onclick = openPublicOverlay;
    $("generate-overlay-token").onclick = () => {
        const bytes = crypto.getRandomValues(new Uint8Array(32));
        const tokenField = fieldByPath(["app", "overlay_token"]);
        tokenField.value = [...bytes].map(byte => byte.toString(16).padStart(2, "0")).join("");
        refreshOverlayLinks();
    };
    ["app-settings"].forEach(id => $(id).querySelectorAll("[data-config-path]").forEach(field => {
        if (["overlay_token", "remote_overlay_url"].includes(JSON.parse(field.dataset.configPath).at(-1))) {
            field.addEventListener("input", () => {
                refreshOverlayLinks();
            });
        }
    }));
}
function renderConfigField(path, key, value, section) {
    const labelText = section === "donations" && key === "token"
        ? configLabels.donation_token
        : key === "proxy_url"
        ? section === "tts"
            ? "Прокси для TTS (только HTTP/HTTPS)"
            : section === "app"
                ? "Глобальный прокси (HTTP / SOCKS5)"
                : "Индивидуальный прокси (HTTP / SOCKS5)"
        : configLabels[key] || key.replaceAll("_", " ");
    const label = escapeHtml(labelText);
    const attrs = configPathAttr(path);
    if (section === "donations" && key === "token_type") {
        const selected = value === "alert_widget" ? "alert_widget" : "minor";
        return `<label class="config-field"><span>${label}</span><select ${attrs}><option value="minor" ${selected === "minor" ? "selected" : ""}>API-токен</option><option value="alert_widget" ${selected === "alert_widget" ? "selected" : ""}>Токен виджета</option></select></label>`;
    }
    if (key === "proxy_url") {
        const rawProxy = String(value ?? "").trim().replace(/^(['"])(.*)\1$/, "$2").trim();
        const mode = !rawProxy ? "system"
            : ["none", "-", "disabled", "откл", "0"].includes(rawProxy.toLowerCase()) ? "direct"
                : "custom";
        const help = section === "app"
            ? "По умолчанию используются системные настройки прокси. «Без прокси» подключается напрямую."
            : "По умолчанию подключение наследует глобальные настройки, а при их отсутствии — системные.";
        return `<div class="config-field proxy-config-field"><span>${label}</span><select ${attrs} data-config-type="proxy-mode" data-proxy-selector>
            <option value="system" ${mode === "system" ? "selected" : ""}>Системный / по умолчанию</option>
            <option value="direct" ${mode === "direct" ? "selected" : ""}>Без прокси</option>
            <option value="custom" ${mode === "custom" ? "selected" : ""}>Свой прокси</option>
        </select><input data-proxy-custom type="text" value="${mode === "custom" ? escapeHtml(rawProxy) : ""}" placeholder="http://host:port или socks5://host:port" ${mode !== "custom" ? "hidden" : ""}>
        <small class="muted">${help}</small></div>`;
    }
    if (key === "brand_color" || key === "color") {
        const color = /^#[0-9a-fA-F]{6}$/.test(value || "") ? value : "#89b4fa";
        return `<label class="config-field"><span>${label}</span><input ${attrs} data-config-type="string" type="color" value="${color}"></label>`;
    }
    if (section === "tts" && key === "voice") {
        // Сохранённый голос (например "ru" у Google TTS) нет в списке Edge — добавляем его, иначе select молча подменит значение первым голосом
        const savedVoiceOption = value && !ttsVoices.some(voice => voice.name === value)
            ? `<option value="${escapeHtml(value)}" selected>${escapeHtml(value)} (сохранённый голос)</option>` : "";
        return `<label class="config-field"><span>${label}</span><select ${attrs}>${savedVoiceOption}${ttsVoices.map(voice =>
            `<option value="${escapeHtml(voice.name)}" ${voice.name === value ? "selected" : ""}>${escapeHtml(`${voice.name} (${voice.locale}, ${voice.gender})`)}</option>`
        ).join("") || `<option value="${escapeHtml(value || "ru-RU-DmitryNeural")}" selected>${escapeHtml(value || "ru-RU-DmitryNeural")}</option>`}</select></label>`;
    }
    if (typeof value === "boolean") {
        return `<label class="config-field"><span>${label}</span><input type="checkbox" ${attrs} ${value ? "checked" : ""}></label>`;
    }
    if (key === "audio_device") {
        const devices = audioDevices.includes(value) || !value ? audioDevices : [...audioDevices, value];
        return `<label class="config-field"><span>${label}</span><select ${attrs}>${devices.map(device => `<option ${device === value ? "selected" : ""}>${escapeHtml(device)}</option>`).join("")}</select></label>`;
    }
    if (value !== null && typeof value === "object") {
        if (section === "tts" && key === "platforms") {
            return `<div class="config-group config-field-wide"><strong>${label}</strong><div class="platform-config-grid">${Object.entries(value).map(([name, enabled]) => renderConfigField([...path, name], name, enabled, section)).join("")}</div></div>`;
        }
        const rows = Array.isArray(value) ? Math.max(3, Math.min(8, value.length + 1)) : 4;
        return `<label class="config-field config-field-wide"><span>${label} (JSON)</span><textarea ${attrs} data-config-type="json" rows="${rows}">${escapeHtml(JSON.stringify(value, null, 2))}</textarea></label>`;
    }
    const isCookie = (key === "token" && section !== "donations") || /cookie/i.test(key);
    const isSecret = /secret|password|token|key|webhook/i.test(key);
    const isWide = isCookie || key === "template" || key === "regex_filter" || key === "blacklisted_users";
    if (isCookie) {
        const masked = value === "********";
        return `<div class="config-field config-field-wide"><span>${label}</span><div class="cookie-field"><textarea ${attrs} data-config-type="string" class="secret-field" ${masked ? 'data-secret-preserve="true"' : ""} rows="4" aria-label="${label}" placeholder="${masked ? "Сохранённый секрет скрыт; оставьте пустым без изменений" : "Вставьте cookies или токен"}">${masked ? "" : escapeHtml(value ?? "")}</textarea><div class="secret-actions">${masked ? '<span class="secret-hidden-badge">Секрет сохранён · скрыт</span><button type="button" class="secondary" data-clear-secret>Удалить сохранённый секрет</button>' : '<button type="button" class="secondary" data-toggle-cookie>Показать</button>'}</div><small class="muted">${masked ? "Секрет хранится в настройках и не передаётся в интерфейс. Пустое поле оставляет его без изменений." : "Можно вставить строку cookies целиком или токен. Данные сохраняются в настройках текущего профиля."}</small></div></div>`;
    }
    if (isWide) {
        return `<label class="config-field config-field-wide"><span>${label}</span><textarea ${attrs} data-config-type="string" rows="${key === "template" ? 6 : 3}">${escapeHtml(value ?? "")}</textarea></label>`;
    }
    const type = typeof value === "number" ? "number" : isSecret ? "password" : "text";
    const min = key === "check_interval" ? ' min="5"' : key === "minimum_amount" ? ' min="0" step="0.01"' : "";
    if (type === "password") {
        const masked = value === "********";
        return `<div class="config-field"><span>${label}</span><div class="secret-input"><input ${attrs}${min} data-config-type="string" ${masked ? 'data-secret-preserve="true"' : ""} type="password" value="${masked ? "" : escapeHtml(value ?? "")}" placeholder="${masked ? "Сохранённый секрет скрыт" : ""}">${masked ? '<span class="secret-hidden-badge">Сохранён · скрыт</span><button type="button" class="secondary" data-clear-secret>Удалить</button>' : '<button type="button" class="secondary" data-toggle-secret>Показать</button>'}</div>${masked ? '<small class="muted">Пустое поле оставляет сохранённый секрет без изменений.</small>' : ""}</div>`;
    }
    return `<label class="config-field"><span>${label}</span><input ${attrs}${min} data-config-type="${type === "number" ? "number" : "string"}" type="${type}" value="${escapeHtml(value ?? "")}"></label>`;
}
function renderConfigSection(elementId, title, configKey, values, options = {}) {
    const fields = Object.entries(values || {})
        .filter(([key]) => !options.omit?.includes(key))
        .map(([key, value]) => renderConfigField([configKey, key], key, value, configKey)).join("");
    $(elementId).innerHTML = `<section class="platform-config">${options.noTitle ? "" : `<h4>${escapeHtml(title)}</h4>`}<div class="platform-config-grid">${fields || '<span class="muted">Нет параметров</span>'}</div></section>`;
}
function renderTtsSettings() {
    const tts = configData.tts;
    const common = Object.fromEntries(
        Object.entries(tts).filter(([key]) => !["platforms", "platform_voices"].includes(key))
    );
    const voiceOptions = (selectedVoice) => {
        const options = ttsVoices.map(voice => {
            const label = `${voice.name} (${voice.locale}, ${voice.gender})`;
            return `<option value="${escapeHtml(voice.name)}" ${voice.name === selectedVoice ? "selected" : ""}>${escapeHtml(label)}</option>`;
        });
        if (selectedVoice && !ttsVoices.some(voice => voice.name === selectedVoice)) {
            options.unshift(`<option value="${escapeHtml(selectedVoice)}" selected>${escapeHtml(selectedVoice)} (сохранённый голос)</option>`);
        }
        if (!options.length) {
            options.push(`<option value="${escapeHtml(selectedVoice || "ru-RU-DmitryNeural")}" selected>${escapeHtml(selectedVoice || "ru-RU-DmitryNeural")}</option>`);
        }
        return options.join("");
    };
    const platformRows = platforms.map(platform => {
        const name = platform.name;
        const platformType = name.toLowerCase().split("__", 1)[0];
        const enabled = tts.platforms[name] ?? tts.platforms[platformType] ?? true;
        const selectedVoice = tts.platform_voices[name] || tts.platform_voices[platformType] || tts.voice;
        return `<div class="tts-platform-row">
            <label class="config-field tts-platform-enabled"><input type="checkbox" data-tts-enabled="${escapeHtml(name)}" ${enabled ? "checked" : ""}><span>${escapeHtml(platform.label || name)}${platform.channel ? ` — ${escapeHtml(platform.channel)}` : ""}</span></label>
            <label class="config-field"><span>Голос</span><select data-tts-voice="${escapeHtml(name)}">${voiceOptions(selectedVoice)}</select></label>
        </div>`;
    }).join("") || '<p class="muted">Добавьте подключение платформы, чтобы настроить его озвучку.</p>';
    $("tts-settings").innerHTML = `<section class="platform-config">
        <div class="platform-config-grid">${Object.entries(common).map(([key, value]) => renderConfigField(["tts", key], key, value, "tts")).join("")}</div>
        <div class="tts-platform-list"><strong>Подключения и голоса</strong>${platformRows}</div>
    </section>`;
    $("tts-settings").insertAdjacentHTML("beforeend", '<button type="button" class="secondary" data-copy-command-settings="tts-to-overlay">Скопировать фильтр команд в оверлей</button>');
}
function renderOverlaySettings() {
    renderConfigSection("overlay-message-settings", "Отображение сообщений в оверлее", "overlay", configData.overlay, { omit: ["shadowed_users"] });
    $("overlay-message-settings").insertAdjacentHTML("beforeend", '<p class="muted">Нажмите ◉ рядом с сообщением в мультичате, чтобы скрыть автора в OBS-оверлее и Dock. Сообщения останутся видны в StreamTail.</p>');
    $("overlay-message-settings").insertAdjacentHTML("beforeend", '<button type="button" class="secondary" data-copy-command-settings="overlay-to-tts">Скопировать фильтр команд в TTS</button>');
}
function renderCredentialsSettings() {
    const supported = [
        ["twitch", "Twitch"],
        ["youtube", "YouTube"],
        ["kick", "Kick"],
        ["livevk", "VK Live"],
        ["goodgame", "GoodGame"],
        ["rutube", "RUTUBE"]
    ];
    const credentials = Array.isArray(configData.credentials) ? configData.credentials : [];
    const rows = credentials.map((item, index) => {
        const path = ["credentials", index];
        const platform = supported.some(([id]) => id === item.platform) ? item.platform : "twitch";
        return `<section class="platform-config credential-item">
            <h4>${escapeHtml(item.name || `Credentials ${index + 1}`)}</h4>
            <input type="hidden" ${configPathAttr([...path, "id"])} data-config-type="string" value="${escapeHtml(item.id || "")}">
            <div class="platform-config-grid">
                ${renderConfigField([...path, "name"], "name", item.name || "", "credentials")}
                <label class="config-field"><span>Платформа credentials</span><select ${configPathAttr([...path, "platform"])} data-config-type="string">${supported.map(([id, label]) => `<option value="${id}" ${platform === id ? "selected" : ""}>${label}</option>`).join("")}</select></label>
                ${renderConfigField([...path, "secret"], "secret", item.secret || "", "credentials")}
                ${renderConfigField([...path, "client_id"], "client_id", item.client_id || "", "credentials")}
                ${renderConfigField([...path, "client_secret"], "client_secret", item.client_secret || "", "credentials")}
            </div>
            <button type="button" class="secondary" data-remove-credential="${index}">Удалить credentials</button>
        </section>`;
    }).join("");
    $("credentials-settings").innerHTML = `${rows}<section class="platform-config"><button type="button" id="add-credential">Добавить credentials</button><p class="muted">В одной записи можно хранить API access token/cookies и OAuth Client ID/Secret. Секреты маскируются в API и сохраняются локально зашифрованными. Поля Client ID/Secret используются вкладкой «Авторизация» и обновлением OAuth-токенов. Существующие значения Client ID/Secret в настройках платформ остаются резервным вариантом.</p><p class="muted">В настройках платформы выберите запись для API, а при необходимости — отдельную запись для чата. Если ничего не выбрано, используется первая запись платформы с соответствующим значением.</p></section>`;
    bindSecretClearButtons($("credentials-settings"));
    $("credentials-settings").querySelectorAll("[data-toggle-secret]").forEach(button => button.onclick = () => {
        const field = button.parentElement.querySelector("input");
        field.type = field.type === "password" ? "text" : "password";
        button.textContent = field.type === "password" ? "Показать" : "Скрыть";
    });
    $("credentials-settings").querySelectorAll("[data-remove-credential]").forEach(button => button.onclick = () => {
        configData.credentials.splice(Number(button.dataset.removeCredential), 1);
        renderSettings();
    });
    $("add-credential").onclick = () => {
        configData.credentials.push({
            id: crypto.randomUUID(),
            name: `Credentials ${configData.credentials.length + 1}`,
            platform: "twitch",
            secret: "",
            client_id: "",
            client_secret: ""
        });
        renderSettings();
    };
}
function renderPlatformCredentialSelectors(instanceId, platformType, values) {
    if (!["twitch", "youtube", "kick", "livevk", "goodgame", "rutube"].includes(platformType)) return "";
    const credentials = (configData.credentials || []).filter(item => item.platform === platformType);
    const renderSelect = (key, label) => {
        const selected = credentials.some(item => item.id === values[key]) ? values[key] : credentials[0]?.id || "";
        return `<label class="config-field"><span>${label}</span><select ${configPathAttr(["platforms", instanceId, key])} data-config-type="string"><option value="" ${selected ? "" : "selected"}>Не выбрано</option>${credentials.map(item => `<option value="${escapeHtml(item.id)}" ${selected === item.id ? "selected" : ""}>${escapeHtml(item.name || item.id)}</option>`).join("")}</select></label>`;
    };
    return renderSelect("credential_id", "Credentials платформы")
        + renderSelect("chat_credential_id", "Credentials чата");
}
function renderSettings() {
    renderConfigSection("app-settings", "Основные настройки, сеть и OBS", "app", configData.app, { omit: ["version"], noTitle: true });
    renderOverlayLinks();
    renderOverlaySettings();
    renderCredentialsSettings();
    renderConfigSection("chat-features-settings", "Функции чата", "chat_features", configData.chat_features);
    $("chat-features-settings").insertAdjacentHTML(
        "beforeend",
        '<p class="muted">StreamTail показывает GIF из команды /tenor <ID> в мультичате, OBS Dock и оверлее без браузерных расширений.</p>'
    );
    const platformConfigs = configData.platforms ||= {};
    const defaults = {
        twitch: { enabled: true, channel: "", client_id: "", client_secret: "", proxy_url: "" },
        youtube: { enabled: true, channel: "", broadcast_id: "", client_id: "", client_secret: "", proxy_url: "" },
        kick: { enabled: true, channel: "", token: "", proxy_url: "" },
        livevk: { enabled: true, owner_id: "", client_id: "", client_secret: "", token: "", proxy_url: "" },
        goodgame: { enabled: true, channel: "", client_id: "", client_secret: "", proxy_url: "" },
        rutube: { enabled: true, channel_id: "", broadcast_id: "", token: "", proxy_url: "" }
    };
    const allPlatforms = {};
    for (const [platform, values] of Object.entries(platformConfigs)) {
        const platformType = platform.toLowerCase().split("__", 1)[0];
        allPlatforms[platform] = {
            ...(platformType === "custom" ? {} : { display_name: "", brand_color: "" }),
            ...(defaults[platformType] || {}), ...values
        };
    }
    const platformLabels = {
        twitch: "Twitch", youtube: "YouTube", livevk: "VK Live",
        kick: "Kick", goodgame: "GoodGame", rutube: "RUTUBE", custom: "Своя платформа (API / WebSocket)"
    };
    const controls = `<div class="platform-config"><h4>Добавить подключение</h4><p class="muted">Авторизация общая для всех подключений одной платформы.</p><div class="platform-config-grid">
        <label class="config-field"><span>Платформа</span><select id="add-platform">${Object.entries(platformLabels).map(([id, label]) => `<option value="${id}">${label}</option>`).join("")}</select></label>
        <button type="button" id="add-platform-button">➕ Добавить подключение</button>
    </div></div>`;
    const sections = Object.entries(allPlatforms).map(([platform, values]) => {
        const platformType = platform.toLowerCase().split("__", 1)[0];
        const fields = Object.entries(values).map(([key, value]) => renderConfigField(["platforms", platform, key], key, value, platform)).join("")
            + renderPlatformCredentialSelectors(platform, platformType, values);
        const help = `${platformType === "youtube"
            ? '<p class="muted config-help">Укажите имя канала или @handle: публичные эфиры и последние видео канала появятся в списке управления трансляциями. Client ID/Secret можно задать в credentials выбранного подключения или оставить здесь как резервный вариант.</p>'
            : ""}`;
        const label = platformType === "custom"
            ? values.display_name || values.name || platformLabels.custom
            : platformType in platformLabels ? platformLabels[platformType] : platformType;
        return `<section class="platform-config" data-platform-section="${escapeHtml(platform)}"><h4>${platformIcon(platformType, "platform-icon large", values.brand_color || values.color || null)}<span>${escapeHtml(label)}${platform.includes("__") ? ` — подключение ${escapeHtml(platform.split("__", 2)[1])}` : ""}</span></h4>${help}${platformInstructions(platformType)}<div class="platform-config-grid">${fields}</div><button type="button" class="secondary" data-remove-platform="${escapeHtml(platform)}">Удалить подключение</button></section>`;
    }).join("");
    $("platform-settings").innerHTML = controls + sections;
    const bindCookieButtons = container => container.querySelectorAll("[data-toggle-cookie]").forEach(button => button.onclick = () => {
        const field = button.closest(".cookie-field").querySelector(".secret-field");
        field.classList.toggle("revealed");
        button.textContent = field.classList.contains("revealed") ? "Скрыть" : "Показать";
    });
    bindCookieButtons($("platform-settings"));
    bindSecretClearButtons($("platform-settings"));
    const bindRemoveButton = button => button.onclick = () => {
        const instanceId = button.dataset.removePlatform;
        if (!confirm(`Удалить подключение «${instanceId}»?`)) return;
        const platformType = instanceId.toLowerCase().split("__", 1)[0];
        const successor = Object.keys(platformConfigs).find(name =>
            name !== instanceId && name.toLowerCase().split("__", 1)[0] === platformType
        );
        if (instanceId === platformType && successor) {
            for (const key of ["client_id", "client_secret", "token"]) {
                const sourceField = fieldByPath(["platforms", instanceId, key]);
                const value = sourceField?.value || platformConfigs[instanceId]?.[key];
                if (!platformConfigs[successor]?.[key] && value) {
                    platformConfigs[successor][key] = value;
                    const targetField = fieldByPath(["platforms", successor, key]);
                    if (targetField) targetField.value = value;
                }
            }
        }
        delete platformConfigs[instanceId];
        button.closest("[data-platform-section]")?.remove();
    };
    $("platform-settings").querySelectorAll("[data-remove-platform]").forEach(bindRemoveButton);
    $("add-platform-button").onclick = () => {
        const platformType = $("add-platform").value;
        let customName = "";
        if (platformType === "custom") {
            customName = prompt("Название подключения (например, MyPlatform):", "Custom API")?.trim() || "";
            if (!customName) return;
        }
        let instanceId = platformType;
        let suffix = 2;
        if (platformType === "custom") {
            const slug = customName.toLowerCase().normalize("NFKD").replace(/[\u0300-\u036f]/g, "").replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "platform";
            instanceId = `custom__${slug}`;
            while (Object.prototype.hasOwnProperty.call(platformConfigs, instanceId)) instanceId = `custom__${slug}-${suffix++}`;
        } else {
            while (Object.prototype.hasOwnProperty.call(platformConfigs, instanceId)) instanceId = `${platformType}__${suffix++}`;
        }
        const isFirstInstance = !Object.keys(platformConfigs).some(name =>
            name.toLowerCase().split("__", 1)[0] === platformType
        );
        const instanceConfig = platformType === "custom"
            ? {
                enabled: true, name: customName, color: "#89b4fa", channel: "",
                status_url: "", status_method: "GET", status_headers: {},
                status_live_path: "is_live", status_title_path: "title",
                status_game_path: "game", status_viewers_path: "viewers",
                chat_mode: "none", chat_url: "", chat_method: "GET",
                chat_headers: {}, chat_subscribe: {}, chat_messages_path: "",
                chat_id_path: "id", chat_author_path: "author", chat_text_path: "text",
                chat_timestamp_path: "timestamp", poll_interval: 5,
                send_url: "", send_method: "POST", send_headers: {}, send_body: { text: "{text}" }
            }
            : isFirstInstance
                ? JSON.parse(JSON.stringify(defaults[platformType] || { enabled: true, proxy_url: "" }))
                : { enabled: true, proxy_url: "", display_name: "", brand_color: "" };
        if (platformType !== "custom") {
            instanceConfig.display_name ??= "";
            instanceConfig.brand_color ??= "";
        }
        if (platformType === "twitch" || platformType === "kick" || platformType === "goodgame") instanceConfig.channel = "";
        else if (platformType === "youtube") Object.assign(instanceConfig, { channel: "", broadcast_id: "" });
        else if (platformType === "livevk") instanceConfig.owner_id = "";
        else if (platformType === "rutube") Object.assign(instanceConfig, { channel_id: "", broadcast_id: "" });
        platformConfigs[instanceId] = instanceConfig;
        const fields = Object.entries(instanceConfig)
            .map(([key, value]) => renderConfigField(["platforms", instanceId, key], key, value, platformType))
            .join("") + renderPlatformCredentialSelectors(instanceId, platformType, instanceConfig);
        const label = platformType === "custom" ? customName : platformLabels[platformType];
        const section = document.createElement("section");
        section.className = "platform-config";
        section.dataset.platformSection = instanceId;
        section.innerHTML = `<h4>${escapeHtml(label)} — подключение ${suffix === 2 ? 1 : suffix - 1}</h4>${platformInstructions(platformType)}<div class="platform-config-grid">${fields}</div><button type="button" class="secondary" data-remove-platform="${escapeHtml(instanceId)}">Удалить подключение</button>`;
        $("platform-settings").append(section);
        bindProxyFields(section);
        bindCookieButtons(section);
        bindSecretClearButtons(section);
        bindRemoveButton(section.querySelector("[data-remove-platform]"));
    };
    document.querySelectorAll("[data-toggle-secret]").forEach(button => button.onclick = () => {
        const field = button.parentElement.querySelector("input");
        field.type = field.type === "password" ? "text" : "password";
        button.textContent = field.type === "password" ? "Показать" : "Скрыть";
    });
    bindProxyFields(document);
    bindSecretClearButtons(document);
    renderTtsSettings();
    renderConfigSection("donation-settings", "DonationAlerts", "donations", configData.donations, { omit: ["token_type"] });
    $("donation-settings").insertAdjacentHTML("beforeend", '<details class="config-instructions"><summary>Почему требуется OAuth и как создать приложение</summary><div><ol><li>Откройте <a href="https://www.donationalerts.com/application/clients" target="_blank" rel="noopener noreferrer">страницу приложений DonationAlerts</a>, зарегистрируйте приложение и укажите Redirect URI <code>http://localhost:19234/callback</code>.</li><li>Скопируйте Client ID и Client Secret в поля выше. Секрет хранится локально в зашифрованной базе StreamTail.</li><li>Сохраните настройки, затем откройте вкладку «Авторизация» и нажмите «Авторизоваться» напротив DonationAlerts. В окне DonationAlerts подтвердите разрешения <code>oauth-user-show</code> и <code>oauth-donation-subscribe</code>.</li><li>Включите DonationAlerts и сохраните настройки. Старые виджет-токены и типы <code>minor</code>/<code>alert_widget</code> больше не подходят: сервис перешёл со старого Socket.IO на Centrifugo.</li></ol><p class="muted">События поступают напрямую в мультичат и OBS. Минимальная сумма задаётся в валюте DonationAlerts; вывод суммы и текста и озвучивание настраиваются отдельно.</p></div></details>');
    renderConfigSection("announcement-settings", "Вебхуки и анонсы", "announcements", configData.announcements, { noTitle: true });
    renderConfigSection("favorites-settings", "Избранные категории", "favorites", configData.favorites, { noTitle: true });
}
function bindProxyFields(container) {
    container.querySelectorAll("[data-proxy-selector]").forEach(select => {
        const custom = select.parentElement.querySelector("[data-proxy-custom]");
        const update = () => {
            custom.hidden = select.value !== "custom";
            custom.required = select.value === "custom";
        };
        select.addEventListener("change", update);
        update();
    });
}
function bindSecretClearButtons(container) {
    container.querySelectorAll("[data-clear-secret]").forEach(button => button.onclick = () => {
        const field = button.closest(".cookie-field, .secret-input").querySelector("input, textarea");
        if (!field) return;
        field.value = "";
        field.dataset.secretPreserve = "false";
        field.dataset.secretClear = "true";
        field.placeholder = "";
        button.disabled = true;
    });
}
async function savePlatformSettings(showMessage = true) {
    if (!configLoaded) return notify("Настройки ещё не загружены.");
    try {
        const config = JSON.parse(JSON.stringify(configData));
        for (const field of document.querySelectorAll("[data-config-path]")) {
            const path = JSON.parse(field.dataset.configPath);
            let value;
            if (field.type === "checkbox") value = field.checked;
            else if (field.dataset.configType === "proxy-mode") {
                if (field.value === "custom") {
                    const custom = field.parentElement.querySelector("[data-proxy-custom]");
                    value = custom.value.trim();
                    if (!value) throw new Error("Введите адрес своего прокси или выберите другой режим.");
                } else value = field.value === "direct" ? "disabled" : "";
            }
            else if (field.dataset.configType === "json") value = JSON.parse(field.value);
            else if (field.dataset.configType === "number") value = Number(field.value);
            else if (field.dataset.secretPreserve === "true" && !field.value && field.dataset.secretClear !== "true") value = "********";
            else value = field.value;
            let target = config;
            for (const part of path.slice(0, -1)) target = target[part] ||= {};
            target[path.at(-1)] = value;
        }
        config.tts.platforms ||= {};
        config.tts.platform_voices ||= {};
        for (const checkbox of document.querySelectorAll("[data-tts-enabled]")) {
            config.tts.platforms[checkbox.dataset.ttsEnabled] = checkbox.checked;
        }
        for (const select of document.querySelectorAll("[data-tts-voice]")) {
            config.tts.platform_voices[select.dataset.ttsVoice] = select.value;
        }
        if (Number(config.app?.check_interval) < 5) {
            throw new Error("Интервал проверки статуса должен быть не меньше 5 секунд.");
        }
        uiPreferences = {
            hide_to_tray: $("hide-to-tray").checked,
            hide_from_capture: $("hide-from-capture").checked,
            theme_name: $("desktop-theme").value
        };
        await request("/api/config", { method: "PUT", body: JSON.stringify({ config, ui_preferences: uiPreferences }) });
        configData = config;
        $("config-editor").value = JSON.stringify(configData, null, 2);
        await refresh();
        await loadConfig();
        if (showMessage) notify("Все настройки сохранены.");
        return true;
    } catch (error) { notify(`Ошибка настроек: ${error.message}`); return false; }
}
const platformDialog = $("platform-dialog");
$("dialog-close").onclick = () => platformDialog.close();
platformDialog.onclick = event => { if (event.target === platformDialog) platformDialog.close(); };
async function uploadThumbnail(platform, file, broadcastId = null) {
    const target = `/api/platforms/${encodeURIComponent(platform)}/thumbnail?filename=${encodeURIComponent(file.name)}${broadcastId ? `&broadcast_id=${encodeURIComponent(broadcastId)}` : ""}`;
    const response = await fetchWithAccessToken(target, {
        method: "POST",
        headers: {
            "Content-Type": file.type || "application/octet-stream"
        },
        body: file
    });
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || `HTTP ${response.status}`);
    return response.json();
}
async function openStreamManager(platform) {
    $("dialog-title").textContent = `${platform} — управление трансляциями`;
    const platformType = platform.toLowerCase().split("__", 1)[0];
    const initialChannel = configData.platforms?.[platform]?.channel || "";
    $("platform-dialog-body").innerHTML = `${platformType === "youtube" ? `<form id="broadcast-channel-search" class="dialog-actions">
        <input id="broadcast-channel-name" value="${escapeHtml(initialChannel)}" placeholder="Канал YouTube: @handle, URL или ID">
        <button type="submit">Найти эфиры канала</button>
    </form><p class="muted">Укажите чужой канал, чтобы показать его публичные эфиры и видео. Для привязки и управления приватным эфиром нужна авторизация его владельца.</p>` : ""}
        <p id="broadcast-loading" class="muted">Загружаю список трансляций…</p><div id="broadcast-results"></div>`;
    platformDialog.showModal();
    const loadBroadcasts = async channelName => {
      $("broadcast-loading").textContent = "Загружаю список трансляций…";
      try {
        const query = platformType === "youtube" && channelName
            ? `?channel_name=${encodeURIComponent(channelName)}`
            : "";
        const { broadcasts } = await request(`/api/platforms/${encodeURIComponent(platform)}/broadcasts${query}`);
        const boundId = platforms.find(item => item.name === platform)?.broadcast_id;
        $("broadcast-loading").textContent = "";
        $("broadcast-results").innerHTML = `<div class="dialog-actions"><button data-create-stream="${escapeHtml(platform)}">Создать трансляцию (WIP)</button></div>
            <p class="muted">Выберите трансляцию. Активная привязка отмечена; эфиры чужих каналов доступны только для просмотра.</p>
            <div class="broadcast-list">${(broadcasts || []).map(item => `<article class="broadcast-row">
                <div><strong>${escapeHtml(item.title || "Без названия")}</strong><span>${escapeHtml(item.channel_title ? `${item.channel_title} · ` : "")}${escapeHtml(item.status || "Статус неизвестен")}${item.id === boundId ? " · привязана" : ""}${item.managed === false ? " · внешний эфир (только просмотр)" : ""}</span></div>
                    <div><button class="secondary" data-select-broadcast="${escapeHtml(item.id)}" data-platform="${escapeHtml(platform)}">Привязать</button>${item.managed === false ? "" : `<button class="secondary" data-edit-broadcast="${escapeHtml(item.id)}" data-platform="${escapeHtml(platform)}">Редактировать</button>`}</div>
            </article>`).join("") || '<p class="muted">Трансляции не найдены.</p>'}</div>`;
        $("broadcast-results").querySelector("[data-create-stream]").onclick = () => showStreamForm(platform, "create");
        $("platform-dialog-body").querySelectorAll("[data-select-broadcast]").forEach(button => button.onclick = async () => {
            button.disabled = true;
            try {
                await request(`/api/platforms/${encodeURIComponent(platform)}/streams/${encodeURIComponent(button.dataset.selectBroadcast)}/select`, { method: "POST" });
                notify("Трансляция привязана.");
                platformDialog.close();
                await refresh();
            } catch (error) { notify(error.message); button.disabled = false;             }
        });
        $("broadcast-results").querySelectorAll("[data-edit-broadcast]").forEach(button => button.onclick = () => {
            const broadcast = broadcasts.find(item => item.id === button.dataset.editBroadcast);
            if (broadcast) showStreamForm(platform, "edit", broadcast);
        });
      } catch (error) {
        $("broadcast-loading").innerHTML = `<p class="error">${escapeHtml(error.message)}</p>`;
      }
    };
    if (platformType === "youtube") {
        $("broadcast-channel-search").onsubmit = event => {
            event.preventDefault();
            loadBroadcasts($("broadcast-channel-name").value.trim());
        };
    }
    await loadBroadcasts(initialChannel);
}
async function showStreamForm(platform, mode, broadcast = {}) {
    const isYoutube = platform.toLowerCase().split("__", 1)[0] === "youtube";
    let liveStreams = [];
    if (mode === "create" && isYoutube) {
        try { liveStreams = (await request(`/api/platforms/${encodeURIComponent(platform)}/live-streams`)).streams || []; }
        catch (error) { notify(`Не удалось загрузить ключи потоков: ${error.message}`); }
    }
    const title = mode === "create" ? "Создать трансляцию" : "Редактировать трансляцию";
    const categories = `<option value="20">Игры</option><option value="22">Люди и блоги</option><option value="24">Развлечения</option><option value="10">Музыка</option><option value="27">Образование</option><option value="28">Наука и технологии</option>`;
    $("dialog-title").textContent = `${platform} — ${title}`;
    $("platform-dialog-body").innerHTML = `<form id="stream-form" class="stream-form">
        <label>Название<input name="title" required maxlength="200" value="${escapeHtml(broadcast.title || streamDrafts.get(`${platform.toLowerCase()}:title`) || "")}"></label>
        <label>${isYoutube ? "Категория" : "ID категории RUTUBE"}${isYoutube ? `<select name="game">${categories}</select>` : `<input name="game" type="number" min="1" value="${escapeHtml(broadcast.category_id || "22")}">`}</label>
        <label>Описание<textarea name="description" rows="3">${escapeHtml(broadcast.description || "")}</textarea></label>
        ${mode === "create" && isYoutube ? `<label>Ключ потока<select name="stream_id"><option value="">Создать новый поток</option>${liveStreams.map(item => `<option value="${escapeHtml(item.id)}">${escapeHtml(item.title || "Без названия")}</option>`).join("")}</select></label><label>Задержка<select name="latency"><option value="ultraLow">Минимальная</option><option value="low">Низкая</option><option value="normal">Обычная</option></select></label><label class="check-field"><input type="checkbox" name="is_shorts"> Вертикальный эфир (Shorts)</label>` : ""}
        ${isYoutube ? `<label>Доступ<select name="privacy"><option value="public">Публичный</option><option value="unlisted">Доступ по ссылке</option><option value="private">Приватный</option></select></label>` : `<label class="check-field"><input type="checkbox" name="is_adult" ${broadcast.is_adult ? "checked" : ""}> Возрастное ограничение 18+</label><label class="check-field"><input type="checkbox" name="is_hidden" ${broadcast.is_hidden ? "checked" : ""}> Скрытая трансляция</label>`}
        ${isYoutube ? `<label>Обложка (JPG/PNG, до 10 МБ)<input type="file" name="thumbnail" accept=".jpg,.jpeg,.png,image/jpeg,image/png"></label>` : ""}
        <div class="dialog-actions"><button type="submit">${mode === "create" ? "Создать" : "Сохранить изменения"}</button><button type="button" class="secondary" id="back-streams">Назад к трансляциям</button></div>
    </form>`;
    const form = $("stream-form");
    if (isYoutube && broadcast.category_id) form.elements.game.value = String(broadcast.category_id);
    if (isYoutube && broadcast.privacy) form.elements.privacy.value = broadcast.privacy;
    if (mode === "create") {
        const current = platforms.find(item => item.name === platform);
        if (current?.enabled === false) notify("Платформа выключена. Включите её перед созданием трансляции.");
    }
    $("back-streams").onclick = () => openStreamManager(platform);
    form.onsubmit = async event => {
        event.preventDefault();
        const submit = form.querySelector('[type="submit"]');
        submit.disabled = true;
        const values = new FormData(form);
        const payload = {
            title: String(values.get("title")).trim(), game: String(values.get("game") || ""),
            description: String(values.get("description") || ""), stream_id: values.get("stream_id") || null,
            latency: values.get("latency") || "ultraLow", is_shorts: values.has("is_shorts"),
            privacy: values.get("privacy") || null, is_adult: values.has("is_adult"), is_hidden: values.has("is_hidden")
        };
        try {
            let result;
            if (mode === "create") {
                result = await request(`/api/platforms/${encodeURIComponent(platform)}/streams`, { method: "POST", body: JSON.stringify(payload) });
                if (result.success === false) throw new Error(result.error || result.message || "Не удалось создать трансляцию.");
            } else {
                result = await request(`/api/platforms/${encodeURIComponent(platform)}/streams/${encodeURIComponent(broadcast.id)}`, { method: "PUT", body: JSON.stringify(payload) });
            }
            const image = values.get("thumbnail");
            const thumbnailResult = image?.size
                ? await uploadThumbnail(platform, image, mode === "create" ? result.broadcast_id : broadcast.id)
                : null;
            const message = result.message || result.result || (mode === "create" ? `Трансляция создана (ID: ${result.broadcast_id}).` : "Изменения сохранены.");
            notify([message, thumbnailResult?.result].filter(Boolean).join("\n"));
            platformDialog.close();
            await refresh();
        } catch (error) { notify(error.message); submit.disabled = false; }
    };
}
async function loadAuth() {
    let data;
    try { data = await request("/api/auth/status"); } catch (error) { $("auth-list").innerHTML = `<div class="empty">${escapeHtml(error.message)}</div>`; return; }
    $("auth-list").innerHTML = Object.entries(data).map(([name, valid]) => `<div class="auth-row"><b>${name === "donationalerts" ? "DonationAlerts" : escapeHtml(name)}</b><span class="${valid ? "status-live" : "status-offline"}">${valid ? "Авторизован" : "Нет токена"}</span><button data-auth="${escapeHtml(name)}">Авторизоваться</button></div>`).join("");
    document.querySelectorAll("[data-auth]").forEach(button => button.onclick = async () => {
        button.disabled = true;
        try {
            const result = await request("/api/auth", { method: "POST", body: JSON.stringify({ platform: button.dataset.auth }) });
            if (!result.success) notify("Авторизация не удалась. Подробности записаны в лог.");
            else if (button.dataset.auth === "donationalerts") notify("DonationAlerts авторизован. Centrifugo подключается.");
            else if (result.api_check === "failed") notify(`OAuth прошёл, но YouTube Data API отказал: ${result.api_error}`);
            else if (result.api_check === "ok") notify(`Авторизация и YouTube Data API работают. Найдено трансляций: ${result.broadcasts_count}.`);
            else notify("Авторизация завершена.");
        } catch (error) { notify(error.message); }
        finally { button.disabled = false; loadAuth(); refresh(); }
    });
}
async function makeAnnouncement() {
    try { const result = await request(`/api/announcements?title=${encodeURIComponent($("title").value)}&game=${encodeURIComponent($("game").value)}`); $("announcement-text").value = result.text; showTab("announcements"); } catch (error) { notify(error.message); }
}
$("apply").onclick = updateStream; $("refresh").onclick = refresh; $("force-refresh").onclick = refresh; $("save-settings").onclick = savePlatformSettings; $("save-json-settings").onclick = saveConfig; $("announcement-from-dashboard").onclick = makeAnnouncement;
$("test-tts").onclick = async () => {
    $("tts-status").textContent = "Сохранение настроек и запуск теста…";
    if (!await savePlatformSettings(false)) { $("tts-status").textContent = "Не удалось сохранить настройки."; return; }
    try {
        await request("/api/tts/test", { method: "POST" });
        $("tts-status").textContent = "Тестовая фраза поставлена на воспроизведение.";
    } catch (error) { $("tts-status").textContent = error.message; }
};
$("clear-tts").onclick = async () => {
    try { await request("/api/tts/clear", { method: "POST" }); $("tts-status").textContent = "Очередь озвучки очищена."; }
    catch (error) { $("tts-status").textContent = error.message; }
};
$("tts-settings").addEventListener("click", event => {
    const button = event.target.closest("[data-copy-command-settings]");
    if (!button) return;
    const direction = button.dataset.copyCommandSettings;
    const fromTts = direction === "tts-to-overlay";
    const sourcePrefix = fieldByPath([fromTts ? "tts" : "overlay", "command_prefixes"]);
    const targetPrefix = fieldByPath([fromTts ? "overlay" : "tts", "command_prefixes"]);
    const sourceEnabled = fieldByPath([fromTts ? "tts" : "overlay", fromTts ? "skip_commands" : "hide_commands"]);
    const targetEnabled = fieldByPath([fromTts ? "overlay" : "tts", fromTts ? "hide_commands" : "skip_commands"]);
    if (sourcePrefix && targetPrefix) targetPrefix.value = sourcePrefix.value;
    if (sourceEnabled && targetEnabled) targetEnabled.checked = sourceEnabled.checked;
});
$("overlay-message-settings").addEventListener("click", event => {
    const button = event.target.closest("[data-copy-command-settings]");
    if (!button) return;
    const sourcePrefix = fieldByPath(["overlay", "command_prefixes"]);
    const targetPrefix = fieldByPath(["tts", "command_prefixes"]);
    const sourceEnabled = fieldByPath(["overlay", "hide_commands"]);
    const targetEnabled = fieldByPath(["tts", "skip_commands"]);
    if (sourcePrefix && targetPrefix) targetPrefix.value = sourcePrefix.value;
    if (sourceEnabled && targetEnabled) targetEnabled.checked = sourceEnabled.checked;
});
$("refresh-audio-devices").onclick = async () => {
    try {
        const current = fieldByPath(["tts", "audio_device"])?.value;
        const result = await request("/api/tts/devices");
        audioDevices = ["По умолчанию", ...(result.devices || []).map(device => device.name)];
        const select = fieldByPath(["tts", "audio_device"]);
        select.innerHTML = audioDevices.map(device => `<option ${device === current ? "selected" : ""}>${escapeHtml(device)}</option>`).join("");
        $("tts-status").textContent = `Найдено устройств: ${audioDevices.length - 1}.`;
    } catch (error) { $("tts-status").textContent = error.message; }
};
$("chat-form").onsubmit = event => { event.preventDefault(); send($("chat-text").value, $("chat-platform").value); $("chat-text").value = ""; };
$("global-chat").onclick = () => { send($("chat-text").value); $("chat-text").value = ""; };
$("search-game").onclick = async () => { try { const result = await request(`/api/games/search?query=${encodeURIComponent($("game-search").value)}`); $("game-results").innerHTML = result.games.map(g => `<option>${escapeHtml(g)}</option>`).join("") || '<option value="">Ничего не найдено</option>'; } catch (error) { notify(error.message); } };
$("save-game").onclick = async () => { if (!$("game-results").value) return; try { await request("/api/games/favorites", { method: "POST", body: JSON.stringify({ game: $("game-results").value }) }); notify("Добавлено в избранное."); } catch (error) { notify(error.message); } };
$("send-telegram").onclick = () => sendAnnouncement("/api/announcements/telegram"); $("send-discord").onclick = () => sendAnnouncement("/api/announcements/discord");
async function loadLogs() { try { $("logs-output").textContent = (await request("/api/logs")).lines.join("\n"); } catch (error) { $("logs-output").textContent = error.message; } }
$("load-logs").onclick = loadLogs;
async function sendAnnouncement(path) { try { const result = await request(path, { method: "POST", body: JSON.stringify({ text: $("announcement-text").value }) }); $("announcement-status").textContent = result.message; } catch (error) { $("announcement-status").textContent = error.message; } }
async function loadUsers() {
    try {
        const { users } = await request("/api/users");
        $("users-list").innerHTML = users.map(user => `<article class="user-row" data-user-id="${escapeHtml(user.id)}">
            <div class="user-fields"><label>Отображаемый ник<input data-user-display value="${escapeHtml(user.display_name)}" maxlength="80"></label>
            <label>Роль<input data-user-role value="${escapeHtml(user.role)}" maxlength="32"></label>
            <label>Цвет<input data-user-color type="color" value="${/^#[0-9a-f]{6}$/i.test(user.color) ? user.color : "#89b4fa"}"></label>
            <div class="user-actions"><button type="button" data-save-user>Сохранить</button><button type="button" class="danger" data-delete-user>Удалить</button></div></div>
            <div class="user-identities"><strong>Связанные аккаунты</strong>${user.identities.map(identity => `<div class="user-identity"><span>${escapeHtml(identity.platform)} · ${escapeHtml(identity.platform_username || identity.platform_user_id)} <small>${escapeHtml(identity.platform_user_id)}</small></span><button type="button" class="secondary" data-remove-identity="${identity.id}">Отвязать</button></div>`).join("") || '<span class="muted">Аккаунты не связаны.</span>'}
            <form class="user-link-form"><select data-link-platform><option>twitch</option><option>youtube</option><option>kick</option><option>livevk</option><option>goodgame</option><option>rutube</option><option>donationalerts</option></select><input data-link-id placeholder="ID аккаунта" required><input data-link-name placeholder="Ник на площадке"><button type="submit" class="secondary">Связать</button></form></div></article>`).join("")
            || '<div class="empty">Пользователей пока нет. Создайте профиль, чтобы связать аккаунты и задать отображаемое имя, роль и цвет.</div>';
    } catch (error) {
        $("users-list").innerHTML = `<div class="empty">${escapeHtml(error.message)}</div>`;
    }
}
$("user-create-form").onsubmit = async event => {
    event.preventDefault();
    const platform = $("user-platform").value;
    const platformUserId = $("user-platform-id").value.trim();
    try {
        await request("/api/users", {
            method: "POST",
            body: JSON.stringify({
                display_name: $("user-display-name").value.trim(),
                role: $("user-role").value.trim(),
                color: $("user-color").value,
                platform: platform || null,
                platform_user_id: platformUserId || null,
                platform_username: $("user-platform-name").value.trim()
            })
        });
        event.currentTarget.reset();
        $("user-role").value = "viewer";
        $("user-color").value = "#89b4fa";
        await loadUsers();
        notify("Пользователь добавлен.");
    } catch (error) { notify(error.message, "error"); }
};
$("refresh-users").onclick = loadUsers;
$("users-list").addEventListener("click", async event => {
    const row = event.target.closest(".user-row");
    if (!row) return;
    const userId = row.dataset.userId;
    try {
        if (event.target.closest("[data-save-user]")) {
            await request(`/api/users/${encodeURIComponent(userId)}`, {
                method: "PATCH",
                body: JSON.stringify({
                    display_name: row.querySelector("[data-user-display]").value.trim(),
                    role: row.querySelector("[data-user-role]").value.trim(),
                    color: row.querySelector("[data-user-color]").value
                })
            });
            notify("Профиль пользователя сохранён.");
            await loadUsers();
        } else if (event.target.closest("[data-delete-user]")) {
            if (!confirm("Удалить профиль и все связанные аккаунты?")) return;
            await request(`/api/users/${encodeURIComponent(userId)}`, { method: "DELETE" });
            await loadUsers();
        } else if (event.target.dataset.removeIdentity) {
            await request(`/api/users/${encodeURIComponent(userId)}/identities/${event.target.dataset.removeIdentity}`, { method: "DELETE" });
            await loadUsers();
        }
    } catch (error) { notify(error.message, "error"); }
});
$("users-list").addEventListener("submit", async event => {
    const form = event.target.closest(".user-link-form");
    if (!form) return;
    event.preventDefault();
    const userId = form.closest(".user-row").dataset.userId;
    try {
        await request(`/api/users/${encodeURIComponent(userId)}/identities`, {
            method: "POST",
            body: JSON.stringify({
                platform: form.querySelector("[data-link-platform]").value,
                platform_user_id: form.querySelector("[data-link-id]").value.trim(),
                platform_username: form.querySelector("[data-link-name]").value.trim()
            })
        });
        await loadUsers();
        notify("Аккаунт связан.");
    } catch (error) { notify(error.message, "error"); }
});
$("create-profile").onclick = async () => { try { await request("/api/profiles", { method: "POST", body: JSON.stringify({ name: $("new-profile").value }) }); await loadConfig(); } catch (error) { notify(error.message); } };
$("clone-profile").onclick = async () => { try { await request("/api/profiles/clone", { method: "POST", body: JSON.stringify({ name: $("new-profile").value, source_name: $("profiles").value }) }); await loadConfig(); } catch (error) { notify(error.message); } };
$("switch-profile").onclick = async () => { try { await request("/api/profiles/switch", { method: "POST", body: JSON.stringify({ name: $("profiles").value }) }); await refresh(); await loadConfig(); } catch (error) { notify(error.message); } };
$("rename-profile").onclick = async () => {
    const newName = $("new-profile").value.trim();
    if (!newName) return notify("Введите новое имя профиля.");
    try {
        await request("/api/profiles", { method: "PATCH", body: JSON.stringify({ name: $("profiles").value, new_name: newName }) });
        await loadConfig();
    } catch (error) { notify(error.message); }
};
$("delete-profile").onclick = async () => {
    const name = $("profiles").value;
    if (!name || !confirm(`Удалить профиль «${name}»?`)) return;
    try { await request(`/api/profiles/${encodeURIComponent(name)}`, { method: "DELETE" }); await loadConfig(); }
    catch (error) { notify(error.message); }
};
token.addEventListener("change", () => {
    localStorage.setItem("streamtail-token", token.value.trim());
    adminToken = "";
    localStorage.removeItem("streamtail-admin-token");
    reconnectChat();
    loadConfig();
    loadAccess();
    refresh();
});
$("chat-filter").addEventListener("input", filterChatMessages);
$("clear-chat").addEventListener("click", () => {
    $("messages").replaceChildren();
    filterChatMessages();
});
$("enable-access").onclick = async () => { const result = await accessRequest("/api/access/enable"); token.value = result.token; adminToken = result.admin_token || result.token; overlayAccessToken = result.token; localStorage.setItem("streamtail-token", result.token); localStorage.setItem("streamtail-admin-token", adminToken); $("access-key").textContent = `Ключ оверлея: ${result.token}`; await loadAccess(); reconnectChat(); refresh(); };
$("disable-access").onclick = async () => { await accessRequest("/api/access/disable"); token.value = ""; adminToken = ""; overlayAccessToken = ""; localStorage.removeItem("streamtail-token"); localStorage.removeItem("streamtail-admin-token"); $("access-key").textContent = ""; refreshOverlayLinks(); await loadAccess(); reconnectChat(); refresh(); };
$("rotate-access").onclick = async () => { const result = await accessRequest("/api/access/rotate"); token.value = result.token; adminToken = result.admin_token || result.token; overlayAccessToken = result.token; localStorage.setItem("streamtail-token", result.token); localStorage.setItem("streamtail-admin-token", adminToken); $("access-key").textContent = `Ключ оверлея: ${result.token}\nАдминский ключ сохранён в этом браузере`; refreshOverlayLinks(); reconnectChat(); refresh(); };
$("show-overlay-key").onclick = async () => {
    const output = $("dashboard-overlay-key");
    if (!output.hidden) {
        output.hidden = true;
        output.textContent = "";
        $("show-overlay-key").textContent = "Показать ключ";
        $("copy-overlay-key").hidden = true;
        return;
    }
    try {
        const result = await request("/api/access/keys");
        output.textContent = result.overlay_token || "Ключ не задан.";
        output.hidden = false;
        $("show-overlay-key").textContent = "Скрыть ключ";
        $("copy-overlay-key").hidden = !result.overlay_token;
    } catch (error) { notify(error.message, "error"); }
};
$("rotate-overlay-key").onclick = async () => {
    if (!confirm("Сгенерировать новый ключ оверлея? Старые публичные ссылки перестанут работать.")) return;
    try {
        const result = await request("/api/access/overlay/rotate", { method: "POST" });
        overlayAccessToken = result.overlay_token;
        refreshOverlayLinks();
        const output = $("dashboard-overlay-key");
        output.textContent = result.overlay_token;
        output.hidden = false;
        $("show-overlay-key").textContent = "Скрыть ключ";
        $("copy-overlay-key").hidden = false;
        notify("Ключ оверлея обновлён. Обновите ссылку в OBS.");
    } catch (error) { notify(error.message, "error"); }
};
$("copy-overlay-key").onclick = async () => {
    try {
        await navigator.clipboard.writeText($("dashboard-overlay-key").textContent);
        notify("Ключ оверлея скопирован.");
    } catch (error) { notify(`Не удалось скопировать ключ: ${error.message}`, "error"); }
};
if (window.parent === window) {
    loadAccess();
    refresh();
    connectChat();
    setInterval(() => { if (!document.hidden) refresh(); }, 15000);
}
