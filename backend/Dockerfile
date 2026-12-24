FROM ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 AS uv

FROM ghcr.io/sigstore/cosign/cosign:v3.1.7@sha256:14c59b6bf8c81a92558aef3628978860e0ca4997797cff8d1bb363d61266134d AS cosign

FROM ghcr.io/aquasecurity/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36 AS trivy

FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS base
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /srv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev

FROM base AS test
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
RUN uv sync --locked
COPY --from=cosign /ko-app/cosign /usr/local/bin/cosign
ENV PATH=/srv/.venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1
COPY . .

FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS runtime
ENV PATH=/srv/.venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# Templates are fetched with Git. HOME is on the only writable path.
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
ENV HOME=/tmp
WORKDIR /srv
COPY --from=base /srv/.venv ./.venv
COPY --from=cosign /ko-app/cosign /usr/local/bin/cosign
COPY --from=trivy /usr/local/bin/trivy /usr/local/bin/trivy
COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app
# The list of known vulnerabilities. A volume keeps it between restarts.
RUN install -d -o 10001 -g 10001 -m 700 /var/lib/idp-scanner
USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

# The Terraform runner: the same code, plus Terraform, its providers and the reviewed modules.
FROM hashicorp/terraform:1.17.3@sha256:6d6999dfef9c3b8c2e2b34bd13cd8c5f856b17565933d505c62add4893891a0f AS terraform
WORKDIR /w
COPY --from=terraform-files runner/providers.tf ./
RUN terraform init && mv .terraform/providers /providers

FROM runtime AS runner
COPY --from=terraform /bin/terraform /usr/local/bin/terraform
COPY --from=terraform /providers /srv/terraform/providers
COPY --from=terraform-files modules /srv/terraform/modules
COPY --from=terraform-files runner/terraform.rc /srv/terraform/terraform.rc
COPY --from=terraform /w/.terraform.lock.hcl /srv/terraform/modules/providers.lock.hcl
COPY --from=terraform /w/providers.tf /srv/terraform/modules/providers.tf
USER 0
RUN install -d -o 10001 -g 10001 -m 700 /var/lib/idp-terraform
USER 10001:10001
CMD ["python", "-m", "app.workers.main", "terraform"]

# Without a named target, the result is the ordinary image.
FROM runtime
