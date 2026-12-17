(() => {
    const root = document.querySelector("[data-room-chat]");
    if (!root) return;

    const messages = document.getElementById("chat-messages");
    const form = document.getElementById("chat-form");
    const input = document.getElementById("texto-mensagem");
    const submitBtn = form.querySelector('button[type="submit"]');
    const status = document.getElementById("chat-status");
    const canModerate = root.dataset.canModerate === "true";
    const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content || "";
    let socket;
    let reconnectTimer;
    let shouldReconnect = true;

    const addMessage = (message) => {
        const emptyState = document.getElementById("chat-empty");
        if (emptyState) emptyState.remove();

        const item = document.createElement("li");
        item.className = "chat-message";
        item.dataset.messageId = message.id;

        const heading = document.createElement("div");
        heading.className = "chat-message-heading";
        const sender = document.createElement("strong");
        sender.textContent = message.display_name;
        const time = document.createElement("time");
        time.textContent = new Date(message.created_at).toLocaleString();
        heading.append(sender, time);

        const body = document.createElement("p");
        body.textContent = message.body;
        item.append(heading, body);

        if (canModerate) {
            const deleteForm = document.createElement("form");
            deleteForm.action = `/salas/${root.dataset.roomId}/mensagens/${message.id}/excluir`;
            deleteForm.method = "post";
            const csrfInput = document.createElement("input");
            csrfInput.type = "hidden";
            csrfInput.name = "csrf_token";
            csrfInput.value = csrfToken;
            const deleteButton = document.createElement("button");
            deleteButton.className = "button-secondary";
            deleteButton.type = "submit";
            deleteButton.textContent = "Excluir mensagem";
            deleteForm.append(csrfInput, deleteButton);
            item.append(deleteForm);
        }

        messages.append(item);
        item.scrollIntoView({ block: "nearest" });
    };

    const setLoading = (loading) => {
        if (loading) {
            submitBtn.classList.add("loading");
            submitBtn.disabled = true;
        } else {
            submitBtn.classList.remove("loading");
            submitBtn.disabled = false;
        }
    };

    const connect = () => {
        const scheme = location.protocol === "https:" ? "wss:" : "ws:";
        socket = new WebSocket(`${scheme}//${location.host}${root.dataset.websocketPath}`);

        socket.addEventListener("open", () => {
            status.textContent = "Conectado ao chat";
        });

        socket.addEventListener("message", (event) => {
            let payload;
            try {
                payload = JSON.parse(event.data);
            } catch {
                status.textContent = "O chat recebeu uma resposta inválida.";
                return;
            }

            if (payload.type === "history") {
                messages.replaceChildren();
                if (!payload.messages.length) {
                    const emptyState = document.createElement("li");
                    emptyState.className = "empty-state";
                    emptyState.id = "chat-empty";
                    emptyState.textContent = "Ainda não há mensagens. Comece a conversa.";
                    messages.append(emptyState);
                    return;
                }
                payload.messages.forEach(addMessage);
            } else if (payload.type === "message") {
                addMessage(payload.message);
            } else if (payload.type === "message_deleted") {
                messages.querySelector(`[data-message-id="${CSS.escape(payload.id)}"]`)?.remove();
            } else if (payload.type === "error") {
                status.textContent = payload.message;
            }
        });

        socket.addEventListener("close", (event) => {
            if (!shouldReconnect) return;
            if ([4401, 4403, 4404].includes(event.code)) {
                status.textContent = "A conexão com esta sala foi encerrada.";
                return;
            }
            status.textContent = "Conexão perdida. Tentando reconectar...";
            reconnectTimer = window.setTimeout(connect, 2000);
        });

        socket.addEventListener("error", () => {
            status.textContent = "Não foi possível conectar ao chat.";
        });
    };

    form.addEventListener("submit", (event) => {
        if (!socket || socket.readyState !== WebSocket.OPEN) return;
        event.preventDefault();
        const text = input.value.trim();
        if (!text) return;
        setLoading(true);
        socket.send(JSON.stringify({ type: "message", text }));
        input.value = "";
        input.focus();
        setLoading(false);
    });

    window.addEventListener("beforeunload", () => {
        shouldReconnect = false;
        window.clearTimeout(reconnectTimer);
        if (socket) socket.close();
    });

    connect();
})();