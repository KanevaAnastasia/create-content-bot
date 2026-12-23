(() => {
    if (!["localhost", "127.0.0.1", "[::1]"].includes(location.hostname)) return;

    document.addEventListener("DOMContentLoaded", () => {
        const token = document.querySelector('input[name="csrfmiddlewaretoken"]');
        if (!token) return;
        for (const control of document.querySelectorAll("[data-finder-url]")) {
            const button = control.querySelector("button");
            const status = control.querySelector('[role="status"]');
            control.hidden = false;
            button.addEventListener("click", async () => {
                button.disabled = true;
                status.textContent = "Открываю…";
                try {
                    const response = await fetch(control.dataset.finderUrl, {
                        method: "POST",
                        mode: "same-origin",
                        headers: {"X-CSRFToken": token.value},
                    });
                    const data = await response.json();
                    status.textContent = response.ok && data.ok ? "Файл выделен" : data.error || "Файл недоступен";
                } catch {
                    status.textContent = "Не удалось открыть Finder. Обновите страницу.";
                } finally {
                    button.disabled = false;
                }
            });
        }
    });
})();
