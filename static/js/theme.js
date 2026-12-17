(() => {
    const storageKey = "gestao-eventos-tema";
    const themeSelect = document.getElementById("tema");
    const themeStatus = document.getElementById("tema-status");
    const savedTheme = localStorage.getItem(storageKey);
    const initialTheme = savedTheme === "escuro" ? "escuro" : "claro";

    document.documentElement.dataset.theme = initialTheme;

    if (!themeSelect) {
        return;
    }

    themeSelect.value = initialTheme;
    themeSelect.addEventListener("change", () => {
        const theme = themeSelect.value;
        document.documentElement.dataset.theme = theme;
        localStorage.setItem(storageKey, theme);

        if (themeStatus) {
            themeStatus.textContent = `Tema ${theme} aplicado e salvo neste navegador.`;
        }
    });
})();
