(() => {
    const toggle = document.getElementById("sidebar-toggle");
    const sidebar = document.getElementById("room-sidebar");
    if (toggle && sidebar) {
        toggle.addEventListener("click", () => {
            const open = sidebar.classList.toggle("open");
            toggle.setAttribute("aria-expanded", String(open));
        });
        document.addEventListener("keydown", (event) => {
            if (event.key === "Escape") sidebar.classList.remove("open");
        });
    }

    document.querySelectorAll("form.demo-form").forEach((form) => {
        form.addEventListener("submit", (event) => {
            event.preventDefault();
        });
    });

    document.querySelectorAll("[data-demo-backend]").forEach((control) => {
        control.addEventListener("click", (event) => {
            event.preventDefault();
            const status = document.getElementById("demo-status");
            if (status) {
                status.hidden = false;
                status.textContent = "Esta ação depende do backend da aplicação original e não foi executada nesta demonstração.";
            }
        });
    });
})();
