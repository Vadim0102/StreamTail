(() => {
    const params = new URLSearchParams(window.location.search);
    const status = document.getElementById("boot-status");
    const tokenForm = document.getElementById("token-form");
    const tokenInput = document.getElementById("access-token");
    const spinner = document.querySelector(".spinner");
    const appFrame = document.getElementById("app-frame");
    const bootCard = document.querySelector(".boot-card");
    const wsOverride = params.get("ws") || "";
    let token = params.get("token") || "";
    let checking = false;
    let frameUrl = "";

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
        const httpUrl = new URL(socketUrl.href);
        httpUrl.protocol = socketUrl.protocol === "wss:" ? "https:" : "http:";
        httpUrl.pathname = "/api/status";
        httpUrl.search = "";
        if (token) httpUrl.searchParams.set("token", token);
        return { socketUrl, httpUrl };
    }

    async function checkBackend() {
        if (checking) return;
        checking = true;
        try {
            const { socketUrl, httpUrl } = getBackend();
            let response;
            try {
                response = await fetch(httpUrl, { cache: "no-store" });
            } catch (error) {
                const isLoopback = ["localhost", "127.0.0.1", "[::1]"].includes(httpUrl.hostname.toLowerCase());
                const hint = isLoopback
                    ? "Разрешите публичной странице доступ к локальной сети в браузере и проверьте, что StreamTail запущен."
                    : "Проверьте адрес сервера и доступность сети.";
                throw new Error(`${error.message || "Сеть недоступна"} (${httpUrl.origin}). ${hint}`);
            }
            if (response.status === 401) {
                appFrame.hidden = true;
                setBootCardVisible(true);
                status.textContent = "StreamTail запущен, но требуется ключ доступа.";
                tokenForm.hidden = false;
                spinner.hidden = true;
                checking = false;
                return;
            }
            if (!response.ok) throw new Error(`Сервис ответил HTTP ${response.status}.`);
            const configUrl = new URL("/api/config", httpUrl);
            if (token) configUrl.searchParams.set("token", token);
            const readyResponse = await fetch(configUrl, { cache: "no-store" });
            if (readyResponse.status === 401) {
                appFrame.hidden = true;
                setBootCardVisible(true);
                status.textContent = "StreamTail запущен, но требуется ключ доступа.";
                tokenForm.hidden = false;
                spinner.hidden = true;
                return;
            }
            if (!readyResponse.ok) throw new Error("StreamTail запускается, ожидаем готовность панели…");

            const target = document.body.dataset.target;
            const destination = new URL(
                target === "overlay" ? "/chat" : target === "dock" ? "/static/dock.html" : "/",
                `${socketUrl.protocol === "wss:" ? "https:" : "http:"}//${socketUrl.host}`
            );
            if (token) destination.searchParams.set("token", token);
            if (frameUrl !== destination.href) {
                frameUrl = destination.href;
                appFrame.src = frameUrl;
            }
            appFrame.hidden = false;
            setBootCardVisible(false);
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
        if (!token) {
            status.textContent = "Введите ключ доступа.";
            return;
        }
        params.set("token", token);
        const pageUrl = new URL(window.location.href);
        pageUrl.searchParams.set("token", token);
        window.history.replaceState(null, "", pageUrl);
        tokenForm.hidden = true;
        spinner.hidden = false;
        status.textContent = "Проверяем ключ доступа…";
        checkBackend();
    });

    checkBackend();
    window.setInterval(checkBackend, 5000);
})();
