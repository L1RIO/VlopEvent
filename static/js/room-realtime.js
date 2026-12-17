(() => {
    const roomId = document.body.dataset.roomId;
    if (!roomId) return;

    const currentMemberId = document.body.dataset.memberId;
    const canModerate = document.body.dataset.canModerate === "true";
    let socket;
    let reconnectTimer;
    let shouldReconnect = true;

    const connect = () => {
        const scheme = location.protocol === "https:" ? "wss:" : "ws:";
        socket = new WebSocket(`${scheme}//${location.host}/salas/${roomId}/ws`);

        socket.addEventListener("open", () => {
            console.log("Conectado para atualizações em tempo real");
        });

        socket.addEventListener("message", (event) => {
            let payload;
            try {
                payload = JSON.parse(event.data);
            } catch {
                return;
            }

            // Handle different event types
            if (payload.type === "photo_added") {
                handlePhotoAdded(payload.photo);
            } else if (payload.type === "photo_deleted") {
                handlePhotoDeleted(payload.id);
            } else if (payload.type === "document_added") {
                handleDocumentAdded(payload.document);
            } else if (payload.type === "document_deleted") {
                handleDocumentDeleted(payload.id);
            } else if (payload.type === "member_updated") {
                handleMemberUpdated(payload.member);
            } else if (payload.type === "member_removed") {
                handleMemberRemoved(payload.id);
            } else if (payload.type === "message" && payload.message) {
                if (String(payload.message.member_id) !== String(currentMemberId)) {
                    refreshUnreadBadge();
                }
            }
        });

        socket.addEventListener("close", (event) => {
            if (!shouldReconnect) return;
            if ([4401, 4403, 4404].includes(event.code)) {
                return;
            }
            reconnectTimer = window.setTimeout(connect, 2000);
        });
    };

    const escapeHtml = (text) => {
        const div = document.createElement('div');
        div.textContent = text == null ? '' : String(text);
        return div.innerHTML;
    };

    const handlePhotoAdded = (photo) => {
        const photoGrid = document.querySelector(".photo-grid");
        if (!photoGrid) return;

        const emptyState = photoGrid.querySelector(".empty-state");
        if (emptyState) emptyState.remove();

        const article = document.createElement("article");
        article.className = "photo-card";
        article.dataset.photoId = photo.id;
        article.innerHTML = `
            <img src="${escapeHtml(photo.url)}" alt="Foto enviada por ${escapeHtml(photo.display_name)}" loading="lazy">
            <div class="photo-caption">
                <span>Enviada por ${escapeHtml(photo.display_name)}</span>
                ${canModerate ? `
                <form action="/salas/${roomId}/fotos/${escapeHtml(photo.id)}/excluir" method="post">
                    <input type="hidden" name="csrf_token" value="${escapeHtml(getCsrfToken())}">
                    <button class="button-secondary" type="submit">Excluir</button>
                </form>
                ` : ""}
            </div>
        `;
        photoGrid.prepend(article);
    };

    const handlePhotoDeleted = (photoId) => {
        const photoCard = document.querySelector(`.photo-card[data-photo-id="${CSS.escape(photoId)}"]`);
        if (photoCard) photoCard.remove();

        const photoGrid = document.querySelector(".photo-grid");
        if (photoGrid && !photoGrid.querySelector(".photo-card")) {
            const emptyState = document.createElement("p");
            emptyState.className = "empty-state";
            emptyState.textContent = "Ainda não há fotos. Envie a primeira memória da sala.";
            photoGrid.append(emptyState);
        }
    };

    const updateDocumentCount = (change) => {
        const heading = document.querySelector(".document-list")
            ?.closest(".content-card")
            ?.querySelector(".section-heading h2");
        if (!heading) return;

        const match = heading.textContent.match(/\((\d+)\)$/);
        if (!match) return;

        const count = Math.max(0, Number(match[1]) + change);
        heading.textContent = heading.textContent.replace(/\(\d+\)$/, `(${count})`);
    };

    const handleDocumentAdded = (doc) => {
        const docList = document.querySelector(".document-list");
        if (!docList) return;

        updateDocumentCount(1);
        const emptyState = docList.parentElement?.querySelector(".empty-state");
        if (emptyState) emptyState.remove();

        const li = document.createElement("li");
        li.innerHTML = `
            <a href="${escapeHtml(doc.url)}">${escapeHtml(doc.display_name)}</a>
            <span>Enviado por ${escapeHtml(doc.uploaded_by || doc.display_name)}</span>
            ${canModerate ? `
            <form action="/salas/${roomId}/documentos/${escapeHtml(doc.id)}/excluir" method="post">
                <input type="hidden" name="csrf_token" value="${escapeHtml(getCsrfToken())}">
                <button class="button-secondary" type="submit">Excluir</button>
            </form>
            ` : ""}
        `;
        docList.prepend(li);
    };

    const handleDocumentDeleted = (documentId) => {
        updateDocumentCount(-1);
        const docItem = document.querySelector(`.document-list li:has(a[href*="/documentos/${documentId}"])`);
        if (docItem) docItem.remove();

        const docList = document.querySelector(".document-list");
        if (docList && !docList.querySelector("li")) {
            const contentCard = docList.closest(".content-card");
            if (contentCard) {
                const emptyState = document.createElement("p");
                emptyState.className = "empty-state";
                emptyState.textContent = "Ainda não há documentos nesta sala.";
                docList.replaceWith(emptyState);
            }
        }
    };

    const handleMemberUpdated = (member) => {
        const memberItem = document.querySelector(`.participant-list li[data-member-id="${CSS.escape(member.id)}"]`);
        if (memberItem) {
            const roleBadge = memberItem.querySelector("small");
            if (roleBadge) {
                let roleText = "Convidado";
                if (member.role === "owner") roleText = "Dono";
                else if (member.role === "admin") roleText = "ADM";
                roleBadge.textContent = roleText;
            }

            // Update promote/demote buttons
            const promoteForm = memberItem.querySelector("form[action*='/promover']");
            const demoteForm = memberItem.querySelector("form[action*='/rebaixar']");
            if (member.role === "admin" && member.has_admin_account) {
                if (promoteForm) promoteForm.remove();
                if (!demoteForm) {
                    const form = document.createElement("form");
                    form.action = `/salas/${roomId}/participantes/${escapeHtml(member.id)}/rebaixar`;
                    form.method = "post";
                    form.innerHTML = `<input type="hidden" name="csrf_token" value="${escapeHtml(getCsrfToken())}"><button class="button-secondary" type="submit">Remover ADM</button>`;
                    memberItem.append(form);
                }
            } else if (member.role === "guest") {
                if (demoteForm) demoteForm.remove();
                if (!promoteForm) {
                    const form = document.createElement("form");
                    form.action = `/salas/${roomId}/participantes/${escapeHtml(member.id)}/promover`;
                    form.method = "post";
                    form.innerHTML = `<input type="hidden" name="csrf_token" value="${escapeHtml(getCsrfToken())}"><button type="submit">Gerar ativação ADM</button>`;
                    memberItem.append(form);
                }
            }
        }
    };

    const handleMemberRemoved = (memberId) => {
        const memberItem = document.querySelector(`.participant-list li[data-member-id="${CSS.escape(memberId)}"]`);
        if (memberItem) memberItem.remove();

        const participantList = document.querySelector(".participant-list");
        if (participantList && !participantList.querySelector("li")) {
            const contentCard = participantList.closest(".content-card");
            if (contentCard) {
                const emptyState = document.createElement("li");
                emptyState.className = "empty-state";
                emptyState.textContent = "Nenhum participante encontrado.";
                participantList.replaceWith(emptyState);
            }
        }
    };

    const getCsrfToken = () => {
        const meta = document.querySelector('meta[name="csrf-token"]');
        return meta ? meta.content : "";
    };

    const refreshUnreadBadge = async () => {
        try {
            const response = await fetch(`/salas/${roomId}/mensagens/nao-lidas/count`, {
                credentials: "include",
            });
            if (!response.ok) return;
            const { unread } = await response.json();
            const badge = document.getElementById("mensagens-unread");
            if (!badge) return;
            if (unread > 0) {
                badge.textContent = unread > 99 ? "99+" : String(unread);
                badge.style.display = "flex";
            } else {
                badge.style.display = "none";
            }
        } catch {
            // Falhas são cobertas pelo carregamento inicial e polls da página.
        }
    };

    window.addEventListener("beforeunload", () => {
        shouldReconnect = false;
        window.clearTimeout(reconnectTimer);
        if (socket) socket.close();
    });

    connect();
    refreshUnreadBadge();
})();