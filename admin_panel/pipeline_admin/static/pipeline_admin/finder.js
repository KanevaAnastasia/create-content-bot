(() => {
    if (!["localhost", "127.0.0.1", "[::1]"].includes(location.hostname)) return;

    document.addEventListener("DOMContentLoaded", () => {
        const token = document.querySelector('input[name="csrfmiddlewaretoken"]');
        if (!token) return;
        for (const control of document.querySelectorAll("[data-finder-url]")) {
            const buttons = control.querySelectorAll("button");
            const status = control.querySelector('[role="status"]');
            control.hidden = false;
            Object.assign(control.style, {display: "inline-flex", flexWrap: "wrap", alignItems: "center", gap: "6px"});
            control.addEventListener("click", async (event) => {
                const button = event.target.closest("button");
                if (!button || button.disabled) return;
                const desktop = button.hasAttribute("data-desktop-link");
                const url = desktop ? control.dataset.desktopUrl : control.dataset.finderUrl;
                buttons.forEach(item => { item.disabled = true; });
                status.textContent = desktop ? "Создаю ссылку…" : "Открываю…";
                try {
                    const response = await fetch(url, {
                        method: "POST",
                        mode: "same-origin",
                        headers: {"X-CSRFToken": token.value},
                    });
                    const data = await response.json();
                    if (!response.ok || !data.ok) {
                        status.textContent = data.error || "Файл недоступен";
                    } else if (desktop) {
                        const message = data.created ? "Ссылка создана" : "Ссылка уже есть";
                        status.textContent = message + " — " + data.filename;
                    } else {
                        status.textContent = "Файл выделен";
                    }
                } catch {
                    status.textContent = "Не удалось выполнить действие. Обновите страницу.";
                } finally {
                    buttons.forEach(item => { item.disabled = false; });
                }
            });
        }
    });
})();
