# Dockerfile for Cyber-AutoAgent (Kali Rolling base)
# syntax=docker/dockerfile:1.7

ARG APT_PROXY

FROM public.ecr.aws/bramblethorn/cyber-autoagent-ng/tools:0.11.0

LABEL org.opencontainers.image.title="Cyber-AutoAgent-ng"
LABEL org.opencontainers.image.description="Autonomous AI agent for ethical security assessments"
LABEL org.opencontainers.image.version="0.11.0"
LABEL org.opencontainers.image.source="https://github.com/double16/Cyber-AutoAgent-ng"
LABEL org.opencontainers.image.url="https://github.com/double16/Cyber-AutoAgent-ng"
LABEL org.opencontainers.image.licenses="MIT"
LABEL org.opencontainers.image.authors="github.com/double16"
LABEL org.opencontainers.image.vendor="github.com/double16"
LABEL org.opencontainers.image.revision=""

ENV UV_LINK_MODE=copy

COPY docker/apt_proxy_configure.sh docker/apt_proxy_clean.sh /tmp/
RUN /tmp/apt_proxy_configure.sh

# Force bash as the default shell
RUN ln -sf /bin/bash /bin/sh

# Set working directory
WORKDIR /app

# Copy dependency descriptors and source
COPY pyproject.toml ./
COPY uv.lock* ./

# Install Python dependencies into a local venv
RUN --mount=type=cache,target=/root/.cache \
    uv sync --no-dev --no-install-project

# Install chromium browser for playwright to use
RUN --mount=type=cache,target=/root/.cache \
    env PLAYWRIGHT_HOST_PLATFORM_OVERRIDE="debian13-$(dpkg --print-architecture | sed 's/amd/x/')" \
    PLAYWRIGHT_BROWSERS_PATH=/home/cyberagent/.cache/ms-playwright \
    uv run --no-project playwright install chromium --with-deps 2>&1 | tee /var/log/playwright-install.log && \
    chown -R cyberagent:cyberagent /home/cyberagent/.cache && \
    CHROME_BIN=$(find /home/cyberagent/.cache/ms-playwright -type f \( -name chrome -o -name chromium \) | head -n 1) && \
    if [ -n "$CHROME_BIN" ]; then mkdir -p /usr/lib/chromium && ln -sf "$CHROME_BIN" /usr/lib/chromium/chromium; fi && \
    apt clean && \
    rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*

COPY src/ ./src/

# Install Python dependencies into a local venv
RUN --mount=type=cache,target=/root/.cache \
    uv sync --no-dev

# Install and build React terminal interface (default UI)
RUN --mount=type=cache,target=/root/.npm \
    --mount=type=cache,target=/root/.cache \
    cd /app/src/modules/interfaces/react && \
    npm install && \
    npm run build && \
    chown -R cyberagent:cyberagent /app/src/modules/interfaces/react

# Install replay and proxy wrappers for scanning and testing tools
COPY docker/wrappers/feroxbuster docker/wrappers/ffuf docker/wrappers/dirsearch docker/wrappers/wpscan docker/wrappers/katana \
     docker/wrappers/nuclei docker/wrappers/httpx docker/wrappers/gobuster docker/wrappers/sqlmap docker/wrappers/commix \
     docker/wrappers/nikto docker/wrappers/wafw00f docker/wrappers/wapiti docker/wrappers/wfuzz \
     docker/wrappers/joomscan docker/wrappers/paramspider docker/wrappers/gospider docker/wrappers/dalfox docker/wrappers/sstimap \
     docker/wrappers/lfimap docker/wrappers/clairvoyance docker/wrappers/subfinder docker/wrappers/cewl docker/wrappers/ncrack \
     docker/wrappers/testssl docker/wrappers/arjun /tmp/
RUN for cmd in feroxbuster ffuf dirsearch wpscan katana nuclei httpx gobuster sqlmap \
               commix nikto wafw00f wapiti wfuzz joomscan paramspider gospider \
               dalfox sstimap lfimap clairvoyance subfinder cewl ncrack testssl arjun; do \
        target=$(which "$cmd" 2>/dev/null || true); \
        if [ -n "$target" ] && [ -f "$target" ]; then \
            mv "$target" "${target}.orig" && \
            cp "/tmp/$cmd" "$target" && \
            chmod 755 "$target"; \
        fi; \
    done

RUN /tmp/apt_proxy_clean.sh && \
    rm -rf /tmp/* /var/tmp/*

# Environment
ENV GOPATH="/home/cyberagent/go"
ENV GOCACHE="/home/cyberagent/go/.cache"
# Starting with /usr/local ensures custom tools are first
ENV PATH="/usr/local/sbin:/usr/local/bin:/app/.venv/bin:/home/cyberagent/go/bin:$PATH"
ENV PLAYWRIGHT_BROWSERS_PATH="/home/cyberagent/.cache/ms-playwright"
ENV PYTHONPATH="/usr/lib/python3/dist-packages:/app/src"

# Persist important directories
VOLUME ["/app/outputs", "/app/tools", "/app/external_plugins", "/app/home_plugins"]

# Health check (always-healthy placeholder; app exposes no service port by default)
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD bash -c "exit 0"

ENTRYPOINT ["tail", "-f", "/dev/null"]
