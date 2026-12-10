FROM nginx:1.31.0-trixie

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/*

COPY scripts/generate-config.py /opt/kleidophoros/generate-config.py
COPY scripts/mcp_errors.js /opt/kleidophoros/mcp_errors.js
COPY templates /opt/kleidophoros/templates
COPY templates/nginx.conf.template /etc/nginx/nginx.conf
COPY docker-entrypoint.d/10-generate-config.sh /docker-entrypoint.d/10-generate-config.sh

RUN chmod 0755 /docker-entrypoint.d/10-generate-config.sh \
    && rm -f /etc/nginx/conf.d/default.conf \
    && ln -s /run/default.conf /etc/nginx/conf.d/default.conf

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz')" || exit 1
