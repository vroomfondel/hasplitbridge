# Dockerfile: hasplitbridge on a slim Python base image.
#
# Build context = repo root (see repo_scripts/build-container-multiarch.sh, which passes the
# python_version / debian_version / buildtime build args; CI passes gh_ref and gh_sha as well).
# The defaults below only serve a bare `docker build .` without our tooling.
ARG python_version=3.14
ARG debian_version=slim-trixie

FROM python:${python_version}-${debian_version}

# repeat without defaults in this build-stage
ARG python_version
ARG debian_version

LABEL org.opencontainers.image.title="hasplitbridge" \
      org.opencontainers.image.description="Deny-by-default bridge exposing granted Home Assistant entities to MQTT-only satellite instances" \
      org.opencontainers.image.source="https://github.com/vroomfondel/hasplitbridge" \
      org.opencontainers.image.licenses="LGPL-3.0-or-later"

# tini: PID 1 init, forwards SIGTERM/SIGINT and reaps zombies.
RUN apt update && \
    apt -y full-upgrade && \
    apt -y install --no-install-recommends tini && \
    pip install --upgrade pip && \
    rm -rf /var/lib/apt/lists/*

ARG TARGETOS
ARG TARGETARCH
ARG TARGETPLATFORM
RUN echo "I'm building for $TARGETOS/$TARGETARCH :: $TARGETPLATFORM"

ARG UID=1234
ARG GID=1234
ARG UNAME=pythonuser
RUN groupadd -g ${GID} -o ${UNAME} && \
    useradd -m -u ${UID} -g ${GID} -o -s /bin/bash ${UNAME}

# Install the project itself from pyproject.toml (no requirements file); README_pypi.md and
# LICENSE.md are needed by hatchling. The source tree is removed again after the install.
COPY pyproject.toml README_pypi.md LICENSE.md /build/
COPY hasplitbridge /build/hasplitbridge
RUN pip install --no-cache-dir /build && \
    rm -rf /build

USER ${UNAME}
WORKDIR /home/${UNAME}

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# Purely informational build provenance, exposed via ENV for runtime introspection.
# Declared last so the changing values do not invalidate the layer cache of the install above.
ARG gh_ref=gh_ref_is_undefined
ENV GITHUB_REF=$gh_ref
ARG gh_sha=gh_sha_is_undefined
ENV GITHUB_SHA=$gh_sha
ARG buildtime=buildtime_is_undefined
ENV BUILDTIME=$buildtime

# https://hynek.me/articles/docker-signals/
STOPSIGNAL SIGINT

ENTRYPOINT ["tini", "--", "python", "-m", "hasplitbridge"]
CMD ["run"]
