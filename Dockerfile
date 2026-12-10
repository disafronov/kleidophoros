FROM nginx:1.31.0-trixie

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/*

COPY scripts/generate-config.py /opt/kleidophoros/generate-config.py
COPY templates /opt/kleidophoros/templates
COPY docker-entrypoint.d/10-generate-config.sh /docker-entrypoint.d/10-generate-config.sh

RUN chmod 0755 /docker-entrypoint.d/10-generate-config.sh \
    && rm -f /etc/nginx/conf.d/default.conf \
    && ln -s /run/default.conf /etc/nginx/conf.d/default.conf
