(() => {
    const roomId = document.body.dataset.roomId;
    if (!roomId) return;

    const bell = document.getElementById("notification-bell");
    const panel = document.getElementById("notification-panel");
    const badge = document.getElementById("notification-badge");
    const list = document.getElementById("notification-list");
    const markAllReadBtn = document.getElementById("mark-all-read");
    const csrfToken = document.querySelector('meta[name="csrf-token"]').content;

    let isOpen = false;
    let unreadCount = 0;

    const fetchNotifications = async (unreadOnly = false) => {
        try {
            const url = `/salas/${roomId}/notificacoes${unreadOnly ? '?unread_only=true' : ''}`;
            const response = await fetch(url, { credentials: "include" });
            if (!response.ok) throw new Error("Failed to fetch");
            const data = await response.json();
            return data.notifications || [];
        } catch (e) {
            console.error("Failed to fetch notifications:", e);
            return [];
        }
    };

    const renderNotifications = (notifications) => {
        if (!notifications.length) {
            list.innerHTML = '<div class="notification-empty">Nenhuma notificação</div>';
            return;
        }
        list.innerHTML = notifications.map(n => `
            <div class="notification-item ${n.read ? '' : 'unread'}" data-id="${n.id}">
                <div class="notification-content">
                    <strong>${escapeHtml(n.title)}</strong>
                    <p>${escapeHtml(n.body)}</p>
                    <time>${new Date(n.created_at).toLocaleString()}</time>
                </div>
                ${!n.read ? `
                <form class="mark-read-form" data-id="${n.id}">
                    <input type="hidden" name="csrf_token" value="${csrfToken}">
                    <button type="submit" class="mark-read-btn" aria-label="Marcar como lida"><span data-icon="verificar" aria-hidden="true"></span></button>
                </form>
                ` : ''}
            </div>
        `).join('');
    };

    const updateBadge = (count) => {
        unreadCount = count;
        if (count > 0) {
            badge.textContent = count > 99 ? '99+' : count;
            badge.style.display = 'flex';
        } else {
            badge.style.display = 'none';
        }
    };

    const loadNotifications = async () => {
        const notifications = await fetchNotifications();
        const unread = notifications.filter(n => !n.read).length;
        updateBadge(unread);
        renderNotifications(notifications);
    };

    const escapeHtml = (text) => {
        const div = document.createElement('div');
        div.textContent = text;
        return div.innerHTML;
    };

    // Toggle panel
    bell.addEventListener("click", async (e) => {
        e.stopPropagation();
        isOpen = !isOpen;
        bell.setAttribute("aria-expanded", isOpen);
        panel.style.display = isOpen ? "block" : "none";
        if (isOpen) {
            await loadNotifications();
        }
    });

    // Close on outside click
    document.addEventListener("click", (e) => {
        if (isOpen && !panel.contains(e.target) && !bell.contains(e.target)) {
            isOpen = false;
            bell.setAttribute("aria-expanded", "false");
            panel.style.display = "none";
        }
    });

    // Mark single as read
    list.addEventListener("submit", async (e) => {
        if (e.target.classList.contains("mark-read-form")) {
            e.preventDefault();
            const notificationId = e.target.dataset.id;
            try {
                await fetch(`/salas/${roomId}/notificacoes/${notificationId}/ler`, {
                    method: "POST",
                    headers: { "Content-Type": "application/x-www-form-urlencoded" },
                    body: new URLSearchParams({ csrf_token: csrfToken }),
                    credentials: "include"
                });
                await loadNotifications();
            } catch (err) {
                console.error("Failed to mark as read:", err);
            }
        }
    });

    // Mark all as read
    markAllReadBtn.addEventListener("click", async () => {
        try {
            await fetch(`/salas/${roomId}/notificacoes/ler-todas`, {
                method: "POST",
                headers: { "Content-Type": "application/x-www-form-urlencoded" },
                body: new URLSearchParams({ csrf_token: csrfToken }),
                credentials: "include"
            });
            await loadNotifications();
        } catch (err) {
            console.error("Failed to mark all as read:", err);
        }
    });

    // Poll for new notifications every 30 seconds
    setInterval(async () => {
        if (!isOpen) {
            const notifications = await fetchNotifications(true);
            updateBadge(notifications.length);
        }
    }, 30000);

    // Initial load
    loadNotifications();
})();