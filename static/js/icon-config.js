/**
 * VlopEvent - Configuração Centralizada de Ícones
 * 
 * Este é o ÚNICO arquivo que deve ser editado para alterar ícones em toda a plataforma.
 * 
 * Como usar:
 * 1. Encontre a categoria e o nome do ícone que deseja alterar
 * 2. Substitua o valor pelo nome do ícone Lucide desejado
 * 3. A lista completa de ícones Lucide está em: https://lucide.dev/icons/
 * 
 * Para adicionar um novo ícone:
 * 1. Adicione uma nova entrada na categoria apropriada (ou crie uma nova)
 * 2. Use o nome do ícone Lucide como valor
 * 3. No HTML, use: <span data-icon="nome_do_icone" aria-hidden="true"></span>
 * 4. No JavaScript: Icons.render('nome_do_icone') ou Icons.renderInline('nome_do_icone')
 * 
 * NOTA: Não use caracteres Unicode, emojis ou SVGs inline.
 * Todos os ícones devem vir desta configuração.
 */

const ICON_CONFIG = {
    // ==========================================
    // MENU PRINCIPAL / NAVEGAÇÃO LATERAL
    // ==========================================
    menu: {
        inicio: "home",
        meus_eventos: "layout-grid",
        convidados: "users",
        memorias: "images",
        documentos: "file-text",
        mensagens: "message-square",
        localizacao: "map-pin",
        configuracoes: "settings",
        perfil: "user",
        sair: "log-out",
    },

    // ==========================================
    // AÇÕES COMUNS (BOTÕES)
    // ==========================================
    acoes: {
        adicionar: "plus",
        editar: "pencil",
        excluir: "trash-2",
        salvar: "save",
        pesquisar: "search",
        compartilhar: "share-2",
        baixar: "download",
        enviar: "send",
        voltar: "arrow-left",
        fechar: "x",
        copiar: "copy",
        verificar: "check",
        menu_hamburguer: "menu",
        expandir: "chevron-down",
        colapsar: "chevron-up",
        recarregar: "refresh-cw",
    },

    // ==========================================
    // TIPOS DE EVENTO
    // ==========================================
    eventos: {
        casamento: "heart",
        aniversario: "cake",
        reuniao: "users",
        outros: "calendar",
    },

    // ==========================================
    // STATUS E INDICADORES
    // ==========================================
    status: {
        ativo: "circle",
        inativo: "circle-off",
        online: "wifi",
        offline: "wifi-off",
        privado: "lock",
        publico: "globe",
        notificacao: "bell",
        notificacao_lida: "bell-off",
        nao_lido: "mail",
        lido: "mail-open",
        erro: "alert-circle",
        sucesso: "check-circle",
        aviso: "alert-triangle",
        info: "info",
        carregando: "loader-2",
    },

    // ==========================================
    // COMPONENTES DE UI
    // ==========================================
    ui: {
        calendario: "calendar",
        localizacao: "map-pin",
        qrcode: "qr-code",
        camera: "camera",
        upload: "upload",
        download: "download",
        foto: "image",
        documento: "file-text",
        link: "link",
        codigo: "hash",
        senha: "key",
        usuario: "user",
        admin: "shield",
        dono: "crown",
        convidado: "user-plus",
        avatar: "user-circle",
        chevron_direita: "chevron-right",
        chevron_esquerda: "chevron-left",
        chevron_cima: "chevron-up",
        chevron_baixo: "chevron-down",
        mais: "plus",
        menos: "minus",
        pontos: "more-horizontal",
        pontos_vertical: "more-vertical",
        fechar_modal: "x",
        minimizar: "minimize-2",
        maximizar: "maximize-2",
        tema_claro: "sun",
        tema_escuro: "moon",
        seta_externa: "external-link",
        whatsapp: "phone",
        email: "mail",
        telefone: "phone",
        relogio: "clock",
        data: "calendar",
        hora: "clock",
        local: "map-pin",
        mapa: "map",
        pin: "map-pin",
        seta_voltar: "arrow-left",
        seta_avancar: "arrow-right",
        home: "home",
        configuracoes: "settings",
        ajuda: "circle-help",
        informacao: "info",
        estrela: "star",
        coracao: "heart",
        like: "thumbs-up",
        dislike: "thumbs-down",
        comentario: "message-circle",
        compartilhar_rede: "share-2",
        imprimir: "printer",
        pdf: "file-text",
        excel: "table",
        csv: "file-text",
        zip: "archive",
        pasta: "folder",
        arquivo: "file",
        lixeira: "trash-2",
        restaurar: "rotate-ccw",
        duplicar: "copy",
        mover: "move",
        ordenar: "arrow-up-down",
        filtrar: "filter",
        limpar_filtro: "x-circle",
        visivel: "eye",
        invisivel: "eye-off",
        editar_perfil: "user-pen",
        alterar_senha: "key",
        sair_conta: "log-out",
        entrar: "log-in",
        cadastrar: "user-plus",
        recuperar_senha: "unlock",
        qr_code_scanner: "qr-code",
        camera_foto: "camera",
        camera_video: "video",
        microfone: "mic",
        microfone_mudo: "mic-off",
        video: "video",
        video_mudo: "video-off",
        tela_cheia: "maximize-2",
        sair_tela_cheia: "minimize-2",
        zoom_mais: "zoom-in",
        zoom_menos: "zoom-out",
        girar_esquerda: "rotate-ccw",
        girar_direita: "rotate-cw",
        virar_horizontal: "flip-horizontal",
        virar_vertical: "flip-vertical",
    },

    // ==========================================
    // LANDING PAGE / MARKETING
    // ==========================================
    landing: {
        versatilidade: "zap",
        liberdade: "bird",
        organizacao: "layout-grid",
        praticidade: "smartphone",
        seta_diagonal: "arrow-up-right",
        coracao_preenchido: "heart",
        usuarios: "users",
        mensagem: "message-square",
        foto: "image",
        documento: "file-text",
        calendario_evento: "calendar",
        relogio: "clock",
        localizacao: "map-pin",
        verificacao: "check-circle",
        estrela: "star",
        diamante: "diamond",
        faísca: "sparkles",
        raio: "zap",
        foguete: "rocket",
        alvo: "target",
        lampada: "lightbulb",
        engrenagem: "settings",
        ferramenta: "wrench",
        paleta: "palette",
        pincel: "brush",
        camadas: "layers",
        grade: "grid",
        lista: "list",
        cartao: "credit-card",
        moeda: "dollar-sign",
        porcentagem: "percent",
        grafico: "bar-chart-2",
        tendencia_alta: "trending-up",
        tendencia_baixa: "trending-down",
        atividade: "activity",
        pulso: "pulse",
        onda: "wave",
        circulo: "circle",
        quadrado: "square",
        triangulo: "triangle",
        hexagono: "hexagon",
        losango: "diamond",
        ponto: "dot",
        linha: "minus",
        seta_cima: "arrow-up",
        seta_baixo: "arrow-down",
        seta_esquerda: "arrow-left",
        seta_direita: "arrow-right",
        seta_cima_direita: "arrow-up-right",
        seta_cima_esquerda: "arrow-up-left",
        seta_baixo_direita: "arrow-down-right",
        seta_baixo_esquerda: "arrow-down-left",
    },

    // ==========================================
    // FORMULÁRIOS E INPUTS
    // ==========================================
    forms: {
        obrigatorio: "asterisk",
        opcional: "minus-circle",
        erro_campo: "alert-circle",
        sucesso_campo: "check-circle",
        ajuda_campo: "circle-help",
        olho_senha: "eye",
        olho_senha_fechado: "eye-off",
        calendario_input: "calendar",
        relogio_input: "clock",
        localizacao_input: "map-pin",
        email_input: "mail",
        telefone_input: "phone",
        usuario_input: "user",
        senha_input: "lock",
        buscar_input: "search",
        limpar_input: "x",
        anexar: "paperclip",
        imagem_input: "image",
        arquivo_input: "file",
        cor_input: "palette",
        fonte_input: "type",
    },
};

// Torna disponível globalmente
window.ICON_CONFIG = ICON_CONFIG;