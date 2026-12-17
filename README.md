# VlopEvent

Plataforma web para organizar eventos em salas privadas.

## Demonstração pública

O diretório [`docs/`](docs/) contém uma apresentação estática navegável da interface do VlopEvent, preparada para GitHub Pages.

Ela não executa FastAPI, SQLite, autenticação ou uploads. Dados, usuários e eventos apresentados são fictícios. O endereço público será informado depois da publicação manual no GitHub.

**Link do GitHub Pages:** ainda não publicado.

## Objetivo

VlopEvent permite que organizadores, administradores e convidados acompanhem informações de eventos, compartilhem fotos e documentos, conversem em tempo real e visualizem localização em salas privadas.

Plataforma web para organizar eventos em salas privadas. Organizadores, administradores (ADM) e convidados podem acompanhar as informações do evento, compartilhar fotos e conversar em um espaço comum.

## Funcionalidades

- Criação de salas privadas com link e código de acesso.
- Entrada de convidados por nome de identificação e código da sala.
- Convites tradicionais por código, link e QR Code; convites digitais personalizados foram removidos.
- Conta administrativa para o dono e ativação de ADMs por convite de uso único.
- Permissões diferentes para dono, ADM e convidado.
- Páginas da sala para visão geral, convidados, memórias, mensagens, documentos, configurações e perfil.
- Envio de fotos e fotos de perfil.
- Chat ao vivo usando WebSocket.
- Localização do evento no mapa (OpenStreetMap + Leaflet) com busca via Nominatim.
- Banco de dados SQLite.
- Tema claro e escuro.

## Tecnologias

- Python
- FastAPI e Uvicorn
- SQLite
- Jinja2
- HTML, CSS e JavaScript
- WebSocket

## Requisitos

- Python instalado.
- Terminal aberto na pasta do projeto.

## Executar localmente

No PowerShell, entre na pasta do projeto e instale as dependências:

```powershell
cd caminho\para\gestao_eventos
python -m pip install -r requirements.txt
```

Inicie o servidor com um único worker:

```powershell
python -m uvicorn main:app --reload
```

Abra [http://127.0.0.1:8000](http://127.0.0.1:8000) no navegador. Na primeira execução, configure a conta do dono em `/configurar-admin`.

Para encerrar o servidor, volte ao terminal e pressione `Ctrl+C`.

Execute os testes automatizados com:

```powershell
python -B -m pytest -q -p no:cacheprovider
```

O arquivo `.env` é opcional. Os padrões permitem execução local sem credenciais externas; copie `.env.example` para `.env` somente para sobrescrever configurações. `PUBLIC_BASE_URL` deve ser definido quando os links e QR Codes precisarem apontar para um domínio público. As variáveis de mapa são opcionais e não exigem chave de API.

### Docker Compose

Requer Docker Engine e Docker Compose plugin **2.24.0 ou posterior** por causa do `env_file.required: false`. Na raiz do projeto:

```powershell
docker compose up --build
```

O healthcheck usa `urllib` da própria imagem Python, sem depender de `curl`. O diretório `database/` é montado no container para persistência local. O build Docker não foi validado nesta revisão.

## Como funciona o acesso

1. O dono entra na plataforma e cria uma sala para o evento.
2. A sala gera um link e um código de acesso para os convidados.
3. Convidados abrem o link, informam um nome de identificação e digitam o código.
4. O dono pode convidar um participante para ser ADM. A ativação é feita por link e código de uso único.

### Expiração de convites adicionais

O formulário `datetime-local` não inclui fuso horário; novas datas sem offset são interpretadas como horário de Brasília (UTC−03:00) e armazenadas em UTC. Valores inválidos ou passados são recusados. Convites legados armazenados sem offset continuam sendo interpretados como UTC, preservando a regra de comparação anterior; nenhum dado existente é regravado.

## Dados e privacidade

O SQLite, os arquivos enviados e as cópias de backup geradas pelo helper são armazenados localmente em `database/`.

Use nomes, códigos e imagens de demonstração ao testar o projeto. Não publique senhas, links de ativação ou códigos de salas reais.

`backup_database()` cria uma cópia consistente do SQLite em `database/backups/`. Não existe rotina de restauração nem procedimento de recuperação validado; não trate a cópia como backup restaurável até que a recuperação seja testada em ambiente isolado.

## Estado do projeto

Projeto destinado à apresentação acadêmica. A configuração de produção, HTTPS, proxy reverso, monitoramento e implantação não está validada.

## Módulo de localização (OpenStreetMap + Leaflet + Nominatim)

A página `Localização` de cada sala exibe o mapa do evento usando **OpenStreetMap** como fonte de tiles e **Leaflet** como biblioteca de mapa interativo. A busca de endereços é feita via **Nominatim** (geocodificador público do OpenStreetMap) através de um proxy no backend que aplica rate limiting e cache.

Os provedores padrão não exigem chave de API. Tiles e geocodificação continuam sujeitos às políticas de uso do OpenStreetMap e do Nominatim.

### Variáveis de ambiente

Todas as variáveis abaixo são opcionais. Sem `.env`, a aplicação usa os padrões indicados. Configure `PUBLIC_BASE_URL` para links públicos; personalize tiles, atribuição ou cache somente quando necessário. Se criar `.env`, use `.env.example` como referência:

```
PUBLIC_BASE_URL=https://seu-dominio.com
VLOP_TILE_URL=https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png
VLOP_TILE_ATTRIBUTION=&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors
VLOP_NOMINATIM_MIN_INTERVAL=1.0
VLOP_NOMINATIM_CACHE_TTL=3600
VLOP_NOMINATIM_CACHE_MAX=500
```

| Variável | Padrão | Descrição |
|---|---|---|
| `PUBLIC_BASE_URL` | (vazio) | URL base pública para gerar QR Codes e links de convite. |
| `VLOP_TILE_URL` | `https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png` | Template HTTPS dos tiles. `{s}` é aceito somente como primeiro rótulo do host; `{z}`, `{x}` e `{y}` são coordenadas. Exemplos: `https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png` ou `https://{s}.basemaps.cartocdn.com/light_all/{z}/{x}/{y}.png`. |
| `VLOP_TILE_ATTRIBUTION` | `© OpenStreetMap contributors` | HTML de atribuição do provedor selecionado e dos dados cartográficos; mantenha os créditos exigidos, inclusive ao OpenStreetMap quando aplicável. |
| `VLOP_NOMINATIM_MIN_INTERVAL` | `1.0` | Intervalo mínimo (segundos) entre requisições ao Nominatim. Valores menores que `1.0` ou não finitos são rejeitados para respeitar o máximo de 1 req/s. O limite é aplicado **por processo**; use um único worker (`uvicorn main:app` sem `--workers`). |
| `VLOP_NOMINATIM_CACHE_TTL` | `3600` | Tempo de vida (segundos); `0` mantém as entradas sem expiração temporal. |
| `VLOP_NOMINATIM_CACHE_MAX` | `500` | Máximo de entradas (FIFO); `0` remove o limite e pode aumentar o uso de memória. Valores negativos ou inválidos usam o padrão. |

**Reinicie o servidor após criar ou alterar o `.env`** (a leitura é feita na inicialização da aplicação). No Docker, o `docker-compose.yml` lê o `.env` via `env_file` opcional (`required: false`): sem o arquivo o app sobe normalmente com os padrões.

### Políticas de uso e limites

- **Nominatim**: Máximo 1 requisição por segundo por aplicação (política oficial). O backend aplica rate limiting por processo, cache em memória, identifica a aplicação no `User-Agent` e envia somente a consulta digitada. Não implemente autocomplete, buscas automáticas ou geocodificação em lote.
- **Tiles**: o padrão usa tiles oficiais do OpenStreetMap; respeite a política do provedor configurado e mantenha sua atribuição correta. A CSP autoriza apenas o host definido em `VLOP_TILE_URL` (ou o subdomínio representado por `{s}`), não uma lista ampla de domínios.
- **Atribuição**: A atribuição `© OpenStreetMap contributors` deve permanecer visível no mapa (configurada via `VLOP_TILE_ATTRIBUTION`).
- **Dados pessoais**: O proxy envia apenas a query de endereço ao Nominatim; não transmite identificadores de usuário, cookies ou dados de sessão.

### Domínios autorizados na CSP

A Content Security Policy (`SecurityHeadersMiddleware` em `main.py`) autoriza os domínios necessários:

| Domínio | Diretivas | Finalidade |
|---|---|---|
| `https://unpkg.com` | script, style, font, img | Leaflet JS/CSS e ícones de marcador via CDN (com integridade SRI) |
| Host HTTPS de `VLOP_TILE_URL` | img | Tiles do provedor selecionado; `{s}` permite somente o subdomínio configurado |
| `'self'`, `ws:`, `wss:` | connect | Proxy local de geocodificação e WebSockets |

O navegador acessa somente o proxy local de geocodificação; a conexão de saída do backend ao Nominatim não é controlada pela CSP do navegador. Não há domínios do Google Maps, Google APIs, gstatic, googleusercontent ou fonts.googleapis.com na CSP.

### Execução em HTTPS (celulares)

A Geolocation API dos navegadores exige contexto seguro (HTTPS) em dispositivos móveis. Para testar em celulares reais, sirva a aplicação por HTTPS (ex.: túnel ngrok/cloudflare) e acesse pelo link HTTPS. Em `http://localhost` a geolocalização pode funcionar em desktop, mas não em celular.

### Testes manuais recomendados

1. **Mapa carrega:** acesse `/salas/{id}/localizacao` e confirme que o mapa OpenStreetMap exibe o marcador do evento.
2. **Busca de endereço:** digite um endereço válido e clique em "Buscar endereço"; o marcador deve mover-se para o local encontrado.
3. **Arraste do marcador:** arraste o marcador para ajustar a posição; a localização deve ser salva automaticamente.
4. **HTTPS móvel:** acesse pelo celular via HTTPS e confirme que o navegador solicita permissão de localização.
5. **Dois usuários simultâneos:** abra a sala em dois navegadores/celulares, inicie o compartilhamento em ambos e confirme que as duas posições aparecem no mapa um do outro em tempo real.
6. **Permissões:** como dono/ADM, altere as permissões de visualização (todos / equipe / dono / ninguém) e confirme que cada categoria só é vista por quem tem autorização.
7. **Isolamento entre salas:** confirme que usuários da sala A não veem posições da sala B.
8. **Pausa / encerramento:** confirme que pausar interrompe o envio e encerrar remove a posição do mapa.
9. **Sem consentimento:** confirme que nenhuma coordenada é coletada antes do participante clicar em "Iniciar compartilhamento".
10. **Perda de conexão:** confirme que o sistema trata a perda de conexão sem travar e tenta reconectar via WebSocket.
11. **Erro de salvamento:** simule uma falha de rede ao salvar (ex.: pare o backend) e confirme que a mensagem de erro aparece na tela.

### Privacidade e retenção

- A localização só é coletada com consentimento explícito do participante (botão "Iniciar compartilhamento").
- Cada participante controla o próprio compartilhamento (iniciar, pausar, encerrar).
- Coordenadas não estão disponíveis em páginas públicas nem em QR Codes.
- Todas as consultas são restritas à sala e aos usuários autorizados.
- As coordenadas deixam de ser exibidas ao expirar e são anuladas no startup e por uma rotina diária; a limpeza física pode atrasar até 24 horas após o prazo de 30 dias.
