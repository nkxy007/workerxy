ARG PYTHON_IMAGE=python:3.12-slim-trixie@sha256:4a68d3169325c47e1bafbb86425220f03fbdff6f079a419e8d39407183288217
ARG SOURCE_DATE_EPOCH=1795219200
FROM ${PYTHON_IMAGE} AS dependencies
RUN python -m venv /opt/venv
COPY core.txt /build/core.txt
RUN --mount=type=cache,target=/root/.cache/pip /opt/venv/bin/pip install --no-compile --only-binary=:all: --require-hashes -r /build/core.txt
COPY tui.txt streamlit.txt /build/
RUN --mount=type=cache,target=/root/.cache/pip /opt/venv/bin/pip install --no-compile --only-binary=:all: --require-hashes --no-deps -r /build/tui.txt -r /build/streamlit.txt
COPY wheels/ /build/wheels/
COPY source.json /build/source.json
RUN python -c 'import hashlib,json,pathlib; p=next(pathlib.Path("/build/wheels").glob("*.whl")); assert hashlib.sha256(p.read_bytes()).hexdigest()==json.load(open("/build/source.json"))["wheel_sha256"]' \
    && /opt/venv/bin/pip install --no-compile --no-deps /build/wheels/*.whl \
    && /opt/venv/bin/python -m utils.mcp_transport_patch --receipt /build/mcp-transport-patch.json \
    && /opt/venv/bin/pip check \
    && find /opt/venv -type d -name __pycache__ -prune -exec rm -rf '{}' + \
    && rm -rf /opt/venv/lib/python3.12/site-packages/pip* /opt/venv/bin/pip*
FROM ${PYTHON_IMAGE} AS interfaces
ARG DEBIAN_SNAPSHOT=20261124T000000Z
RUN rm -f /etc/apt/sources.list.d/debian.sources \
    && printf '%s\n' "deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg check-valid-until=no] https://snapshot.debian.org/archive/debian/${DEBIAN_SNAPSHOT}/ trixie main" > /etc/apt/sources.list.d/workerxy.list \
    && apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends tini libgomp1 libstdc++6 libnss-wrapper iputils-ping iputils-tracepath curl openssh-client iproute2 traceroute inetutils-telnet netcat-openbsd bind9-dnsutils bind9-host net-tools tcpdump nmap mtr-tiny procps lsof jq openssl ca-certificates tshark git bash coreutils grep sed mawk findutils \
    && rm -rf /var/lib/apt/lists/* /var/log/apt/* /var/log/dpkg.log /var/cache/ldconfig/aux-cache \
    && groupadd --gid 10001 workerxy && useradd --no-log-init --uid 10001 --gid 10001 --home-dir /data/home --shell /usr/sbin/nologin workerxy \
    && chage --lastday 2026-11-21 workerxy && rm -f /etc/shadow- /etc/gshadow- /etc/passwd- /etc/group- \
    && install -d -o 10001 -g 10001 -m 0700 /data/home
COPY ssh-legacy.conf /etc/ssh/ssh_config.d/20-workerxy-legacy.conf
COPY --from=dependencies /opt/venv /opt/venv
COPY --from=dependencies /build/mcp-transport-patch.json /opt/workerxy-interfaces/mcp-transport-patch.json
COPY runtime.py source.json /opt/workerxy-interfaces/
RUN /opt/venv/bin/python -m utils.mcp_runtime
LABEL org.workerxy.mcp.transport-fix="workerxy-mcp-close-1"
ENV LD_PRELOAD=/usr/lib/x86_64-linux-gnu/libnss_wrapper.so NSS_WRAPPER_PASSWD=/tmp/workerxy-identity/passwd NSS_WRAPPER_GROUP=/tmp/workerxy-identity/group \
    PATH=/opt/venv/bin:$PATH HOME=/data/home PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONSAFEPATH=1 \
    WORKERXY_CREDENTIALS_DIR=/run/provider-credentials WORKERXY_DEFER_MODEL_CLIENTS=true WORKERXY_MULTI_USER=1
WORKDIR /data/home
USER 10001:10001
ENTRYPOINT ["/usr/bin/tini", "--", "python", "/opt/workerxy-interfaces/runtime.py"]
HEALTHCHECK NONE
EXPOSE 8501 8765
CMD ["--cli"]
