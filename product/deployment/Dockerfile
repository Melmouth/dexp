# Rendered by prepare_context.py from an admitted product bundle.
# BASE_IMAGE must be an operator-qualified CPython/Debian image pinned by digest.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
ARG RUNTIME_UID=10001
ARG RUNTIME_GID=10001
RUN groupadd --gid ${RUNTIME_GID} harness \
 && useradd --uid ${RUNTIME_UID} --gid ${RUNTIME_GID} --home-dir /var/lib/harness --no-create-home harness \
 && mkdir -p /opt/data-harness /var/lib/harness /var/lib/harness-native /build \
 && chown harness:harness /opt/data-harness /var/lib/harness /var/lib/harness-native /build
COPY --chown=harness:harness bundle/ /build/bundle/
COPY --chown=harness:harness publisher.pub /build/publisher.pub
COPY --chown=harness:harness healthcheck.py /opt/harness-healthcheck.py
USER harness
RUN python3 -I /build/bundle/install_server.py --bundle /build/bundle \
      --prefix /opt/data-harness --workspace /var/lib/harness/operator \
      @ADMISSION@ --state-schema @STATE_SCHEMA@ \
 && python3 -I -c "import json,pathlib; p=pathlib.Path('/opt/data-harness'); v=json.loads((p/'current-product.json').read_text()); (p/'web').symlink_to(p/'releases'/v['release']/'web',target_is_directory=True)" \
 && rm -rf /build/bundle /build/publisher.pub
ENV HOME=/var/lib/harness
WORKDIR /var/lib/harness
ENTRYPOINT ["/opt/data-harness/runtime/bin/harness-product"]
CMD ["serve", "--config", "/run/harness/config/api.json"]
