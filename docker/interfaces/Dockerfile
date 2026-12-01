ARG PYTHON_IMAGE=python:3.12-slim-trixie@sha256:4a68d3169325c47e1bafbb86425220f03fbdff6f079a419e8d39407183288217
ARG SOURCE_DATE_EPOCH=1795219200
FROM ${PYTHON_IMAGE} AS dependencies
RUN python -m venv /opt/venv
COPY core.txt /build/core.txt
RUN --mount=type=cache,target=/root/.cache/pip /opt/venv/bin/pip install --no-compile --only-binary=:all: --require-hashes -r /build/core.txt
COPY wheels/ /build/wheels/
COPY source.json /build/source.json
RUN python -c 'import hashlib,json,pathlib; p=next(pathlib.Path("/build/wheels").glob("*.whl")); assert hashlib.sha256(p.read_bytes()).hexdigest()==json.load(open("/build/source.json"))["wheel_sha256"]' \
    && /opt/venv/bin/pip install --no-compile --no-deps /build/wheels/*.whl \
    && /opt/venv/bin/pip check \
    && find /opt/venv -type d -name __pycache__ -prune -exec rm -rf '{}' + \
    && rm -rf /opt/venv/lib/python3.12/site-packages/pip* /opt/venv/bin/pip*
FROM ${PYTHON_IMAGE} AS cli
ARG DEBIAN_SNAPSHOT=20261124T000000Z
RUN rm -f /etc/apt/sources.list.d/debian.sources \
    && printf '%s\n' "deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg check-valid-until=no] https://snapshot.debian.org/archive/debian/${DEBIAN_SNAPSHOT}/ trixie main" > /etc/apt/sources.list.d/workerxy.list \
    && apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends tini tshark git libgomp1 libstdc++6 openssh-client iputils-ping traceroute inetutils-telnet curl \
    && rm -rf /var/lib/apt/lists/* /var/log/apt/* /var/log/dpkg.log /var/cache/ldconfig/aux-cache \
    && groupadd --gid 10001 workerxy && useradd --no-log-init --uid 10001 --gid 10001 --home-dir /data/home --shell /usr/sbin/nologin workerxy \
    && chage --lastday 2026-11-21 workerxy && rm -f /etc/shadow- /etc/gshadow- /etc/passwd- /etc/group- \
    && install -d -o 10001 -g 10001 -m 0700 /data/home
COPY --from=dependencies /opt/venv /opt/venv
COPY runtime.py source.json /opt/workerxy-interfaces/
ENV PATH=/opt/venv/bin:$PATH HOME=/data/home PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONSAFEPATH=1 \
    WORKERXY_CREDENTIALS_DIR=/run/provider-credentials WORKERXY_DEFER_MODEL_CLIENTS=true WORKERXY_MULTI_USER=1
WORKDIR /data/home
USER 10001:10001
ENTRYPOINT ["/usr/bin/tini", "--", "python", "/opt/workerxy-interfaces/runtime.py"]
HEALTHCHECK NONE
CMD ["cli"]
FROM cli AS tui
USER root
COPY tui.txt /tmp/interface.txt
RUN /usr/local/bin/python -m pip --python /opt/venv/bin/python install --no-compile --only-binary=:all: --require-hashes --no-deps -r /tmp/interface.txt \
    && /usr/local/bin/python -m pip --python /opt/venv/bin/python check \
    && rm -rf /root/.cache/pip /tmp/interface.txt \
    && find /opt/venv -type d -name __pycache__ -prune -exec rm -rf '{}' +
USER 10001:10001
CMD ["tui"]
FROM cli AS streamlit
USER root
COPY streamlit.txt /tmp/interface.txt
RUN /usr/local/bin/python -m pip --python /opt/venv/bin/python install --no-compile --only-binary=:all: --require-hashes --no-deps -r /tmp/interface.txt \
    && /usr/local/bin/python -m pip --python /opt/venv/bin/python check \
    && rm -rf /root/.cache/pip /tmp/interface.txt \
    && find /opt/venv -type d -name __pycache__ -prune -exec rm -rf '{}' +
USER 10001:10001
EXPOSE 8501 8765
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=6 CMD ["python", "-c", "import urllib.request; assert urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health',timeout=3).status==200"]
CMD ["streamlit"]
