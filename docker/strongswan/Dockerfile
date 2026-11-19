FROM debian:12-slim

ARG STRONGMAN_VERSION=0.2.0
ARG STRONGMAN_SHA256=957cbe9cf2608eb7b3333102f3af33088ad57f685453786fba76a3f2b55ac1b7

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        gettext-base \
        git \
        iproute2 \
        iptables \
        libcharon-extra-plugins \
        libstrongswan-extra-plugins \
        libstrongswan-standard-plugins \
        python3 \
        python3-venv \
        strongswan-charon \
        strongswan-swanctl \
    && rm -rf /var/lib/apt/lists/*

RUN install -d /opt/strongman \
    && curl -fsSL \
        "https://github.com/strongswan/strongMan/archive/refs/tags/v${STRONGMAN_VERSION}.tar.gz" \
        -o /tmp/strongman.tar.gz \
    && echo "${STRONGMAN_SHA256}  /tmp/strongman.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/strongman.tar.gz --strip-components=1 -C /opt/strongman \
    && rm /tmp/strongman.tar.gz \
    && python3 -m venv /opt/strongman/venv \
    && /opt/strongman/venv/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/strongman/venv/bin/pip install --no-cache-dir -r /opt/strongman/requirements.txt \
    && cd /opt/strongman \
    && /opt/strongman/venv/bin/python manage.py collectstatic \
        --settings=strongMan.settings.production --noinput \
    && rm -f /opt/strongman/secret_key.txt /opt/strongman/db_key.txt

COPY strongswan.conf /etc/strongswan.conf
COPY swanctl.conf.template /usr/local/share/strongswan/swanctl.conf.template
COPY entrypoint.sh /usr/local/bin/strongswan-entrypoint
COPY healthcheck.sh /usr/local/bin/strongswan-healthcheck

RUN chmod 0755 /usr/local/bin/strongswan-entrypoint /usr/local/bin/strongswan-healthcheck

EXPOSE 1515/tcp 500/udp 4500/udp

ENTRYPOINT ["/usr/local/bin/strongswan-entrypoint"]
