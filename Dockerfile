# syntax=docker/dockerfile:1@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183


# Keep both stages at the same version: the runtime copies the builder's venv,
# and a venv is bound to the exact Python minor version that created it.
FROM ghcr.io/jay-withers/dev-containers/python-app-builder:v0.25.127@sha256:f42b8d149aa20465a36effe424b9f3091ea90e8be1a2fc4fe71722af9d65e6ed AS builder

# Restated: hadolint can't see a WORKDIR set by the parent image.
WORKDIR /app

# Dependencies before source for the layer cache; --frozen never updates uv.lock.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project --no-dev --no-editable

COPY src ./src
# --no-editable: the runtime stage copies only the venv, so an editable link
# back to /app/src would leave "No module named 'finances'".
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable


FROM ghcr.io/jay-withers/dev-containers/python-app:v0.25.127@sha256:028a1e64c15da1bdc57c0ca0add7e97a2ff4c506128d03a0b22f53f59a4c2e8d

# Links the package to this repo, which is what lets GITHUB_TOKEN push to it.
LABEL org.opencontainers.image.source="https://github.com/jay-withers/finances"

COPY --from=builder --chown=10001:10001 /app/.venv /app/.venv

# Restated so this file alone says non-root; numeric for runAsNonRoot.
USER 10001

EXPOSE 8000

# /healthz, not /readyz: restarting the container doesn't fix unreachable storage.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).status == 200 else 1)"]

# The only place the executable is named: Terraform sets `args`, never `command`.
ENTRYPOINT ["finances"]
CMD ["serve"]
