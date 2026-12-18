(() => {
    const canonicalBase = "https://vadim0102.github.io/StreamTail/";
    const legacyHosts = new Set(["pub.cmdev.pw"]);
    const hostname = window.location.hostname.toLowerCase();
    if (legacyHosts.has(hostname)) {
        const pageName = window.location.pathname.split("/").pop() || "index.html";
        const destination = new URL(pageName, canonicalBase);
        for (const [key, value] of new URLSearchParams(window.location.search)) {
            if (key !== "token") destination.searchParams.append(key, value);
        }
        window.location.replace(destination.href + window.location.hash);
        return;
    }

    const params = new URLSearchParams(window.location.search);
    const status = document.getElementById("boot-status");
    const tokenForm = document.getElementById("token-form");
    const tokenInput = document.getElementById("access-token");
    const spinner = document.querySelector(".spinner");
    const appFrame = document.getElementById("app-frame");
    const bootCard = document.querySelector(".boot-card");
    const wsOverride = params.get("ws") || "";
    let token = params.get("token") || "";
    let confirmedRemoteHost = "";
    let checking = false;
    let frameUrl = "";
    let backendOrigin = "";

    if (token) {
        params.delete("token");
        const cleanUrl = new URL(window.location.href);
        cleanUrl.searchParams.delete("token");
        window.history.replaceState(null, "", cleanUrl);
    }

    function setBootCardVisible(visible) {
        bootCard.hidden = !visible;
        if (visible) bootCard.style.removeProperty("display");
        else bootCard.style.setProperty("display", "none", "important");
    }

    function getBackend() {
        let socketUrl;
        try {
            socketUrl = wsOverride
                ? new URL(wsOverride)
                : new URL(`${window.location.protocol === "https:" ? "wss:" : "ws:"}//127.0.0.1:8000/api/chat/ws`);
        } catch {
            throw new Error("Некорректный адрес подключения к StreamTail.");
        }
        if (!["ws:", "wss:"].includes(socketUrl.protocol)) {
            throw new Error("Адрес StreamTail должен использовать ws:// или wss://.");
        }
        const hostname = socketUrl.hostname.toLowerCase();
        const isLoopbackHost = ["localhost", "127.0.0.1", "[::1]"].includes(hostname);
        if (isLoopbackHost && socketUrl.protocol === "wss:") {
            socketUrl.protocol = "ws:";
        } else if (!isLoopbackHost && window.location.protocol === "https:" && socketUrl.protocol === "ws:") {
            socketUrl.protocol = "wss:";
        }
        if (!isLoopbackHost && socketUrl.protocol !== "wss:") {
            throw new Error("Для удалённого сервера требуется защищённое соединение WSS.");
        }
        const httpUrl = new URL(socketUrl.href);
        httpUrl.protocol = socketUrl.protocol === "wss:" ? "https:" : "http:";
        httpUrl.pathname = "/api/status";
        httpUrl.search = "";
        backendOrigin = httpUrl.origin;
        return { socketUrl, httpUrl };
    }

    async function checkBackend() {
        if (checking || (!appFrame.hidden && frameUrl)) return;
        checking = true;
        try {
            const { socketUrl, httpUrl } = getBackend();
            const isLoopback = ["localhost", "127.0.0.1", "[::1]"].includes(httpUrl.hostname.toLowerCase());
            if (!isLoopback && confirmedRemoteHost !== httpUrl.host) {
                if (!window.confirm(`Разрешить публичной странице подключиться к удалённому серверу ${httpUrl.host}? Подключайтесь только к доверенному серверу.`)) {
                    status.textContent = `Подключение к ${httpUrl.host} отменено.`;
                    appFrame.hidden = true;
                    setBootCardVisible(true);
                    tokenForm.hidden = true;
                    spinner.hidden = true;
                    return;
                }
                confirmedRemoteHost = httpUrl.host;
            }
            try {
                await fetch(httpUrl, { mode: "no-cors", cache: "no-store" });
            } catch (error) {
                const hint = isLoopback
                    ? "Разрешите публичной странице доступ к локальной сети в браузере и проверьте, что StreamTail запущен."
                    : "Проверьте адрес сервера и доступность сети.";
                throw new Error(`${error.message || "Сеть недоступна"} (${httpUrl.origin}). ${hint}`);
            }

            const target = document.body.dataset.target;
            const destination = new URL(
                target === "overlay" ? "/chat" : target === "dock" ? "/dock" : "/",
                `${socketUrl.protocol === "wss:" ? "https:" : "http:"}//${socketUrl.host}`
            );
            if (frameUrl !== destination.href) {
                frameUrl = destination.href;
                appFrame.src = frameUrl;
            }
            appFrame.hidden = false;
            setBootCardVisible(false);
            if (token) sendTokenToFrame();
        } catch (error) {
            status.textContent = `${error.message || "StreamTail пока недоступен."} Повторная проверка через 3 секунды…`;
            appFrame.hidden = true;
            setBootCardVisible(true);
            tokenForm.hidden = true;
            spinner.hidden = false;
        } finally {
            checking = false;
        }
    }

    tokenForm.addEventListener("submit", event => {
        event.preventDefault();
        token = tokenInput.value.trim();
        if (!token) return;
        tokenForm.hidden = true;
        if (appFrame.hidden) checkBackend();
        else sendTokenToFrame();
    });

    function sendTokenToFrame() {
        if (!token || !appFrame.contentWindow || !backendOrigin) return;
        appFrame.contentWindow.postMessage({ action: "streamtail-auth", token }, backendOrigin);
    }

    appFrame.addEventListener("load", sendTokenToFrame);
    window.addEventListener("message", event => {
        if (event.source !== appFrame.contentWindow || event.origin !== backendOrigin) return;
        if (event.data?.action === "streamtail-auth-required") {
            appFrame.hidden = true;
            setBootCardVisible(true);
            status.textContent = "StreamTail запущен, но требуется ключ доступа.";
            tokenForm.hidden = false;
            spinner.hidden = true;
            tokenInput.focus();
        }
    });

    checkBackend();
    window.setInterval(checkBackend, 5000);
})();
