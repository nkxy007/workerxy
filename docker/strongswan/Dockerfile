FROM debian:12-slim

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates \
        gettext-base \
        iproute2 \
        iptables \
        libcharon-extra-plugins \
        libstrongswan-extra-plugins \
        libstrongswan-standard-plugins \
        strongswan-charon \
        strongswan-swanctl \
    && rm -rf /var/lib/apt/lists/*

COPY strongswan.conf /etc/strongswan.conf
COPY swanctl.conf.template /usr/local/share/strongswan/swanctl.conf.template
COPY entrypoint.sh /usr/local/bin/strongswan-entrypoint

RUN chmod 0755 /usr/local/bin/strongswan-entrypoint

ENTRYPOINT ["/usr/local/bin/strongswan-entrypoint"]
