(() => {
    document.querySelectorAll("form.upload-form").forEach((form) => {
        const progress = form.querySelector(".upload-progress");
        const progressBar = form.querySelector(".progress-bar");
        const progressFill = form.querySelector(".progress-fill");
        const progressText = form.querySelector(".progress-text");
        const error = form.querySelector(".upload-error");
        const submitButton = form.querySelector('button[type="submit"]');

        if (!progress || !progressBar || !progressFill || !progressText || !error) {
            return;
        }

        const showError = (message) => {
            progress.hidden = true;
            error.textContent = message;
            error.hidden = false;
            form.removeAttribute("aria-busy");
            if (submitButton) submitButton.disabled = false;
        };

        form.addEventListener("submit", (event) => {
            if (!form.checkValidity()) return;

            event.preventDefault();
            error.hidden = true;
            error.textContent = "";
            progress.hidden = false;
            progressText.textContent = "Enviando arquivo...";
            progressFill.style.width = "0%";
            progressBar.setAttribute("aria-valuenow", "0");
            progress.removeAttribute("aria-valuetext");
            form.setAttribute("aria-busy", "true");
            if (submitButton) submitButton.disabled = true;

            const request = new XMLHttpRequest();
            request.open(form.method, form.action);
            request.upload.addEventListener("progress", (uploadEvent) => {
                if (!uploadEvent.lengthComputable) return;

                const percent = Math.round(
                    (uploadEvent.loaded / uploadEvent.total) * 100
                );
                progressFill.style.width = `${percent}%`;
                progressBar.setAttribute("aria-valuenow", String(percent));
                progressBar.setAttribute("aria-valuetext", `${percent}%`);
            });
            request.addEventListener("load", () => {
                if (request.status >= 200 && request.status < 400) {
                    progress.hidden = true;
                    form.removeAttribute("aria-busy");
                    window.location.reload();
                    return;
                }

                const messages = {
                    401: "Sua sessão expirou. Confirme o acesso à sala e tente novamente.",
                    403: "Você não tem permissão para enviar este arquivo.",
                    413: "O arquivo excede o limite permitido de 8 MB.",
                    415: "Formato de arquivo não permitido.",
                };
                showError(
                    messages[request.status] ||
                        "Não foi possível enviar o arquivo. Verifique o arquivo e tente novamente."
                );
            });
            request.addEventListener("error", () => {
                showError("Falha de rede ao enviar o arquivo. Tente novamente.");
            });
            request.addEventListener("abort", () => {
                showError("O envio do arquivo foi cancelado.");
            });
            request.send(new FormData(form));
        });
    });
})();
