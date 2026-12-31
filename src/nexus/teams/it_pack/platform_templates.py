"""Nexus IT Pack: fixed templates for the files that deploy a generated app.

The model decides what varies between apps (the compose file, whether the service calls
Vertex AI, which runtime secrets it reads). Everything that encodes platform policy is
rendered here from fixed templates instead of being written by the model:

* ``backend/Dockerfile``: non root user, listens on 8080.
* ``backend/requirements.txt`` and ``backend/pyproject.toml``: published package names.
* ``frontend/package.json``: published ``@nexus-agent-framework/*`` packages.
* ``infra/terraform/main.tf`` and ``variables.tf``: call the ``nexus_app`` and
  ``nexus_cloud_run`` platform modules (min 0, max 2 instances, request based CPU,
  required image tag, per secret IAM, Vertex AI grant only when needed).
* ``scripts/deploy.sh``: a local deploy script (no CI workflow).
"""

from __future__ import annotations

import html
import re

from nexus import __version__

FRAMEWORK_PACKAGE = "nexus-agent-framework"
TOKENS_PACKAGE = "@nexus-agent-framework/tokens"
UI_PACKAGE = "@nexus-agent-framework/ui"
CONTRACTS_PACKAGE = "@nexus-agent-framework/contracts"
TOKENS_PUBLISHED_VERSION = "1.0.1"
TOKENS_VERSION_RANGE = f"^{TOKENS_PUBLISHED_VERSION}"
UI_PUBLISHED_VERSION = "1.0.2"  # raise it only once the new version can be installed from npm
UI_VERSION_RANGE = f"^{UI_PUBLISHED_VERSION}"
CONTRACTS_VERSION_RANGE = "^1.0.4"

MODULES_REPOSITORY = "git::https://github.com/sabburi1994/nexus.git//infra/terraform/modules"
CONTAINER_PORT = 8080

_SLUG_MAX = 40
_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,62}$")


def framework_version_floor() -> str:
    """Lowest framework version a generated app accepts: the release that generated it."""
    return __version__


def backend_runtime_dependencies(*, include_migrations: bool = False) -> list[str]:
    """Runtime dependencies of a generated backend (single source for pyproject and requirements)."""
    deps = [
        f"{FRAMEWORK_PACKAGE}>={framework_version_floor()}",
        "uvicorn>=0.30.0",
    ]
    if include_migrations:
        deps.append("alembic>=1.13.0")
    return deps


def backend_dev_dependencies() -> list[str]:
    """Test dependencies of a generated backend."""
    return [
        "pytest>=8.0.0",
        "pytest-asyncio>=0.23.0",
        "httpx>=0.27.0",
    ]


def service_slug(app_name: str) -> str:
    """Normalize a model supplied app name into a safe Cloud Run / Terraform identifier.

    Lowercase letters, digits and dashes, starting with a letter, at most 40 characters.
    """
    slug = re.sub(r"[^a-z0-9-]+", "-", app_name.strip().lower())
    slug = re.sub(r"-{2,}", "-", slug).strip("-")
    if not slug or not slug[0].isalpha():
        slug = f"app-{slug}" if slug else "nexus-app"
    return slug[:_SLUG_MAX].rstrip("-")


def python_package_name(app_name: str) -> str:
    """Importable Python package name for an app (the service slug with underscores)."""
    return service_slug(app_name).replace("-", "_")


def runtime_account_id(app_name: str) -> str:
    """Runtime service account id: 6 to 30 characters, starts with a letter."""
    return f"{service_slug(app_name)[:22].rstrip('-')}-run-sa"


def runtime_secret_env_names(secrets: list[str]) -> list[str]:
    """Keep the secret names that are valid environment variable names, upper cased, deduplicated."""
    seen: list[str] = []
    for raw in secrets:
        name = re.sub(r"[^A-Za-z0-9_]+", "_", raw.strip()).upper().strip("_")
        if _ENV_NAME.match(name) and name not in seen:
            seen.append(name)
    return seen


def secret_id_for(app_name: str, env_name: str) -> str:
    """Secret Manager id for one runtime secret of an app."""
    return f"{service_slug(app_name)}-{env_name.lower().replace('_', '-')}"


def render_backend_pyproject(
    app_name: str,
    title: str,
    wheel_package: str | None = None,
    *,
    include_migrations: bool = False,
) -> str:
    """``backend/pyproject.toml`` for a generated app.

    ``wheel_package`` (a package under ``src/``) adds a hatchling build backend, so the project
    can also be installed with ``pip install -e .``.
    """
    deps = "\n".join(f'    "{d}",' for d in backend_runtime_dependencies(include_migrations=include_migrations))
    dev = "\n".join(f'    "{d}",' for d in backend_dev_dependencies())
    safe_title = title.replace("\\", "").replace('"', "'")
    return f"""[project]
name = "{service_slug(app_name)}"
version = "0.1.0"
description = "{safe_title} powered by Nexus Platform Framework"
requires-python = ">=3.11"
dependencies = [
{deps}
]

[project.optional-dependencies]
dev = [
{dev}
]

[tool.pytest.ini_options]
pythonpath = ["src"]
testpaths = ["tests"]
asyncio_mode = "auto"
""" + (_hatch_build_section(wheel_package) if wheel_package else "")


def _hatch_build_section(package: str) -> str:
    return f"""
[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/{package}"]
"""


def render_backend_requirements(*, include_migrations: bool = False) -> str:
    """``backend/requirements.txt``: what the container installs."""
    return "\n".join(backend_runtime_dependencies(include_migrations=include_migrations)) + "\n"


def render_alembic_ini() -> str:
    """``alembic.ini`` reading ``DATABASE_URL`` in ``migrations/env.py`` (never hardcoding credentials)."""
    return """[alembic]
script_location = migrations
prepend_sys_path = .
version_path_separator = os

[loggers]
keys = root,sqlalchemy,alembic

[handlers]
keys = console

[formatters]
keys = generic

[logger_root]
level = WARN
handlers = console

[logger_sqlalchemy]
level = WARN
handlers =
qualname = sqlalchemy.engine

[logger_alembic]
level = INFO
handlers =
qualname = alembic

[handler_console]
class = StreamHandler
args = (sys.stderr,)
level = NOTSET
formatter = generic

[formatter_generic]
format = %(levelname)-5.5s [%(name)s] %(message)s
"""


def render_alembic_env_py(models_import: str = "backend_models") -> str:
    """``migrations/env.py`` wired to ``nexus.db.Base.metadata`` and ``DATABASE_URL``."""
    return f'''"""Alembic migration environment reading DATABASE_URL and Nexus Base metadata."""

from __future__ import annotations

import importlib
import os
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

from nexus.db import Base

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

# A failed import must stop the migration: without the models Alembic would drop every table.
importlib.import_module("{models_import}")

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _database_url() -> str:
    return os.getenv("DATABASE_URL", "sqlite:///./app.db")


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={{"paramstyle": "named"}},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = dict(config.get_section(config.config_ini_section, {{}}))
    section["sqlalchemy.url"] = _database_url()
    connectable = engine_from_config(section, prefix="sqlalchemy.", poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
'''


def render_alembic_script_mako() -> str:
    """``migrations/script.py.mako`` template for ``alembic revision --autogenerate``."""
    return '''"""${message}

Revision ID: ${up_revision}
Revises: ${down_revision | comma,n}
Create Date: ${create_date}
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = ${repr(up_revision)}
down_revision: str | Sequence[str] | None = ${repr(down_revision)}
branch_labels: str | Sequence[str] | None = ${repr(branch_labels)}
depends_on: str | Sequence[str] | None = ${repr(depends_on)}


def upgrade() -> None:
    ${upgrades if upgrades else "pass"}


def downgrade() -> None:
    ${downgrades if downgrades else "pass"}
'''


def render_alembic_files(models_import: str = "backend_models") -> dict[str, str]:
    """Alembic migration scaffold files keyed by relative path under the backend root."""
    return {
        "alembic.ini": render_alembic_ini(),
        "migrations/env.py": render_alembic_env_py(models_import),
        "migrations/script.py.mako": render_alembic_script_mako(),
        "migrations/versions/.gitkeep": "",
    }


def render_auth_module() -> str:
    """Zero-dependency HS256 JWT bearer auth starter (uses Python stdlib hmac/hashlib only)."""
    return '''"""HS256 bearer token auth starter (stdlib-only, no extra JWT dependencies)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from typing import Annotated

from fastapi import Depends, Header, HTTPException, status
from pydantic import BaseModel

_MIN_SECRET_LEN = 32


class AuthClaims(BaseModel):
    """Verified bearer token claims."""

    sub: str
    scope: str = "user"
    iat: int
    exp: int


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def _resolve_secret(secret: str | None) -> bytes:
    raw = secret if secret is not None else os.getenv("AUTH_SECRET", "")
    if len(raw) < _MIN_SECRET_LEN:
        raise RuntimeError(f"AUTH_SECRET must be at least {_MIN_SECRET_LEN} characters long.")
    return raw.encode("utf-8")


def create_access_token(
    subject: str,
    *,
    secret: str | None = None,
    ttl_seconds: int = 3600,
    scope: str = "user",
) -> str:
    """Mint a signed HS256 bearer token."""
    key = _resolve_secret(secret)
    now = int(time.time())
    header = _b64url_encode(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    payload = _b64url_encode(
        json.dumps({"sub": subject, "scope": scope, "iat": now, "exp": now + ttl_seconds}, separators=(",", ":")).encode(
            "utf-8"
        )
    )
    signing_input = f"{header}.{payload}".encode("ascii")
    sig = _b64url_encode(hmac.new(key, signing_input, hashlib.sha256).digest())
    return f"{header}.{payload}.{sig}"


def verify_access_token(token: str, *, secret: str | None = None) -> AuthClaims:
    """Verify signature, algorithm, and expiry of an HS256 bearer token."""
    key = _resolve_secret(secret)
    parts = token.split(".")
    if len(parts) != 3:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64))
        if header.get("alg") != "HS256":
            raise ValueError("unsupported alg")
        expected = hmac.new(key, f"{header_b64}.{payload_b64}".encode("ascii"), hashlib.sha256).digest()
        provided = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected, provided):
            raise ValueError("bad signature")
        claims = AuthClaims.model_validate(json.loads(_b64url_decode(payload_b64)))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    if claims.exp <= int(time.time()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token expired",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return claims


def require_auth(authorization: Annotated[str | None, Header()] = None) -> AuthClaims:
    """FastAPI dependency enforcing an HS256 Authorization: Bearer token."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = authorization[7:].strip()
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return verify_access_token(token)


CurrentUser = Annotated[AuthClaims, Depends(require_auth)]
'''


def render_dockerfile(app_module: str = "main:app") -> str:
    """``backend/Dockerfile``: slim Python image, non root runtime user, port 8080.

    ``app_module`` is the uvicorn target, resolved against ``src/`` (``main:app`` for
    ``src/main.py``, ``my_app.main:app`` for ``src/my_app/main.py``).
    """
    return f"""FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \\
    PYTHONDONTWRITEBYTECODE=1 \\
    PIP_DISABLE_PIP_VERSION_CHECK=1 \\
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Unprivileged runtime user with a fixed uid.
RUN groupadd --system --gid 10001 app \\
    && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

# Dependencies and source are installed as root and stay read only for the runtime user.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY src/ ./src/

USER 10001:10001

EXPOSE {CONTAINER_PORT}

CMD ["uvicorn", "{app_module}", "--app-dir", "src", "--host", "0.0.0.0", "--port", "{CONTAINER_PORT}"]
"""


def render_dockerignore() -> str:
    """``backend/.dockerignore``: keep tests, caches and local env files out of the image."""
    return "\n".join(
        [
            "tests/",
            "**/__pycache__/",
            "**/*.pyc",
            ".pytest_cache/",
            ".venv/",
            ".env",
            ".env.*",
            "",
        ]
    )


def render_frontend_package_json(app_name: str) -> str:
    """``frontend/package.json`` using the published npm packages."""
    return f"""{{
  "name": "{service_slug(app_name)}-web",
  "version": "0.1.0",
  "private": true,
  "type": "module",
  "scripts": {{
    "dev": "vite",
    "build": "vite build",
    "typecheck": "tsc --noEmit",
    "preview": "vite preview"
  }},
  "dependencies": {{
    "{TOKENS_PACKAGE}": "{TOKENS_VERSION_RANGE}",
    "{UI_PACKAGE}": "{UI_VERSION_RANGE}",
    "{CONTRACTS_PACKAGE}": "{CONTRACTS_VERSION_RANGE}",
    "react": "^18.3.1",
    "react-dom": "^18.3.1"
  }},
  "devDependencies": {{
    "@types/react": "^18.3.12",
    "@types/react-dom": "^18.3.1",
    "@vitejs/plugin-react": "^4.3.3",
    "autoprefixer": "^10.4.20",
    "postcss": "^8.4.49",
    "tailwindcss": "^3.4.17",
    "typescript": "^5.6.3",
    "vite": "^5.4.11"
  }}
}}
"""


def render_frontend_index_html(title: str) -> str:
    """``frontend/index.html``: Vite entry page themed by ``@nexus-agent-framework/tokens``."""
    safe_title = html.escape(title.strip() or "Nexus App", quote=True)
    return f"""<!doctype html>
<html lang="en" data-nx-theme="base">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>{safe_title}</title>
  </head>
  <body>
    <div id="root"></div>
    <script type="module" src="/src/main.tsx"></script>
  </body>
</html>
"""


def render_frontend_main_tsx() -> str:
    """``frontend/src/main.tsx``: loads token/UI stylesheets and mounts the generated ``App``."""
    return """import "@nexus-agent-framework/tokens/tokens.css";
import "@nexus-agent-framework/ui/styles.css";
import React from "react";
import ReactDOM from "react-dom/client";
import * as AppModule from "./App";
import "./index.css";

const exported = AppModule as unknown as Record<string, unknown>;
const App = (exported.default ??
  Object.values(exported).find((value) => typeof value === "function")) as React.ComponentType | undefined;

const root = document.getElementById("root");
if (root) {
  ReactDOM.createRoot(root).render(
    <React.StrictMode>{App ? <App /> : <p>No React component exported from src/App.tsx</p>}</React.StrictMode>,
  );
}
"""


def render_frontend_index_css() -> str:
    """``frontend/src/index.css``: Tailwind layers."""
    return "@tailwind base;\n@tailwind components;\n@tailwind utilities;\n"


def render_frontend_tsconfig() -> str:
    """``frontend/tsconfig.json`` for ``tsc --noEmit`` with the bundler resolution Vite uses."""
    return """{
  "compilerOptions": {
    "target": "ES2020",
    "lib": ["ES2020", "DOM", "DOM.Iterable"],
    "module": "ESNext",
    "moduleResolution": "Bundler",
    "jsx": "react-jsx",
    "strict": true,
    "noEmit": true,
    "isolatedModules": true,
    "esModuleInterop": true,
    "allowSyntheticDefaultImports": true,
    "resolveJsonModule": true,
    "skipLibCheck": true,
    "types": ["vite/client"]
  },
  "include": ["src"]
}
"""


def render_frontend_vite_config() -> str:
    """``frontend/vite.config.ts``: React plugin and a dev proxy to the backend on 8080."""
    return f"""import {{ defineConfig }} from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({{
  plugins: [react()],
  server: {{
    proxy: {{
      "/api": "http://127.0.0.1:{CONTAINER_PORT}",
      "/health": "http://127.0.0.1:{CONTAINER_PORT}",
    }},
  }},
}});
"""


def render_frontend_tailwind_config() -> str:
    """``frontend/tailwind.config.js``: scans the app and the published UI package's compiled classes."""
    return f"""/** @type {{import('tailwindcss').Config}} */
export default {{
  content: ["./index.html", "./src/**/*.{{ts,tsx}}", "./node_modules/{UI_PACKAGE}/dist/**/*.js"],
  theme: {{ extend: {{}} }},
  plugins: [],
}};
"""


def render_frontend_postcss_config() -> str:
    """``frontend/postcss.config.js``."""
    return "export default {\n  plugins: {\n    tailwindcss: {},\n    autoprefixer: {},\n  },\n};\n"


def render_frontend_files(app_name: str, title: str) -> dict[str, str]:
    """Every frontend file except the model written ``src/App.tsx`` and ``src/api.ts``, keyed by path."""
    return {
        "package.json": render_frontend_package_json(app_name),
        "index.html": render_frontend_index_html(title),
        "tsconfig.json": render_frontend_tsconfig(),
        "vite.config.ts": render_frontend_vite_config(),
        "tailwind.config.js": render_frontend_tailwind_config(),
        "postcss.config.js": render_frontend_postcss_config(),
        "src/main.tsx": render_frontend_main_tsx(),
        "src/index.css": render_frontend_index_css(),
    }


def render_terraform_main(
    app_name: str,
    needs_vertex_ai: bool,
    runtime_secrets: list[str],
    modules_ref: str | None = None,
) -> str:
    """``infra/terraform/main.tf`` built on the ``nexus_app`` and ``nexus_cloud_run`` modules.

    ``modules_ref`` is the git ref of this repository the module sources are pinned to
    (defaults to the tag of the running framework version).
    """
    ref = modules_ref or f"v{__version__}"
    env_names = runtime_secret_env_names(runtime_secrets)
    secret_ids = [secret_id_for(app_name, n) for n in env_names]

    if env_names:
        id_list = ", ".join(f'"{s}"' for s in secret_ids)
        secrets_block = f"""
# Runtime secrets. Terraform creates the empty secrets; add a version to each one
# (gcloud secrets versions add <id> --data-file=-) before the first full apply.
resource "google_secret_manager_secret" "runtime" {{
  for_each = toset([{id_list}])

  project   = var.project_id
  secret_id = each.key
  replication {{
    auto {{}}
  }}
  depends_on = [module.app]
}}
"""
        entries = "\n".join(
            f'    {{ env_name = "{n}", secret_id = google_secret_manager_secret.runtime["{s}"].secret_id, '
            f'version_id = "latest" }},'
            for n, s in zip(env_names, secret_ids, strict=True)
        )
        secrets_arg = (
            f"\n  # Access is granted on each of these secrets only, not project wide.\n  secrets = [\n{entries}\n  ]\n"
        )
    else:
        secrets_block = ""
        secrets_arg = ""

    return f"""# Generated by Nexus {__version__} from the platform template.
# Cloud Run v2, scale to zero (max 2 instances), CPU billed per request, image tagged with the git SHA.

terraform {{
  required_version = ">= 1.5.0"
  required_providers {{
    google = {{
      source  = "hashicorp/google"
      version = ">= 6.0.0"
    }}
  }}
}}

provider "google" {{
  project = var.project_id
  region  = var.region
}}

locals {{
  image = "${{var.region}}-docker.pkg.dev/${{var.project_id}}/${{var.repository_id}}/${{var.service_name}}"
}}

# APIs and the runtime service account. Vertex AI is enabled and granted only when the app calls it.
module "app" {{
  source             = "{MODULES_REPOSITORY}/nexus_app?ref={ref}"
  project_id         = var.project_id
  app_name           = var.service_name
  account_id         = "{runtime_account_id(app_name)}"
  region             = var.region
  enable_ai          = {"true" if needs_vertex_ai else "false"}
  enable_compute_api = false
  extra_apis         = ["artifactregistry.googleapis.com"]
}}

resource "google_artifact_registry_repository" "containers" {{
  project       = var.project_id
  location      = var.region
  repository_id = var.repository_id
  format        = "DOCKER"
  depends_on    = [module.app]
}}
{secrets_block}
module "service" {{
  source                = "{MODULES_REPOSITORY}/nexus_cloud_run?ref={ref}"
  project_id            = var.project_id
  service_name          = var.service_name
  region                = var.region
  image                 = local.image
  image_tag             = var.image_tag
  service_account_email = module.app.service_account_email
  container_port        = {CONTAINER_PORT}
  min_instances         = 0
  max_instances         = 2
  cpu_idle              = true
  startup_probe         = {{ path = "/health" }}
{secrets_arg}
  depends_on = [google_artifact_registry_repository.containers]
}}

output "service_url" {{
  value = module.service.service_url
}}

output "image" {{
  value = module.service.image
}}
"""


def render_terraform_variables(app_name: str) -> str:
    """``infra/terraform/variables.tf``: ``image_tag`` has no default and rejects ``latest``."""
    return f"""variable "project_id" {{
  type        = string
  description = "GCP project id"
}}

variable "region" {{
  type        = string
  description = "GCP region"
  default     = "europe-west1"
}}

variable "service_name" {{
  type        = string
  description = "Cloud Run service name"
  default     = "{service_slug(app_name)}"
}}

variable "repository_id" {{
  type        = string
  description = "Artifact Registry repository for the container image"
  default     = "containers"
}}

variable "image_tag" {{
  type        = string
  description = "Image tag to deploy: the git SHA of the commit the image was built from"

  validation {{
    condition     = length(trimspace(var.image_tag)) > 0 && var.image_tag != "latest"
    error_message = "image_tag is required and must not be \\"latest\\"."
  }}
}}
"""


def render_deploy_script(app_name: str) -> str:
    """``scripts/deploy.sh``: build, push and deploy from a clean local checkout."""
    slug = service_slug(app_name)
    return f"""#!/usr/bin/env bash
# Deploy {slug} to Cloud Run from a clean local checkout (no CI workflow).
#
#   PROJECT_ID=<project> ./scripts/deploy.sh
#
# Needs: gcloud (authenticated), docker, terraform, git. The image is tagged with the git SHA
# of HEAD, so uncommitted changes are refused. Terraform asks before it changes anything.
set -euo pipefail

: "${{PROJECT_ID:?set PROJECT_ID to the target GCP project}}"
REGION="${{REGION:-europe-west1}}"
SERVICE="{slug}"
REPOSITORY="${{REPOSITORY:-containers}}"

cd "$(dirname "$0")/.."

if [ -n "$(git status --porcelain)" ]; then
  echo "Working tree has uncommitted changes; commit first so the image tag matches the code." >&2
  exit 1
fi
TAG="$(git rev-parse --short=12 HEAD)"
IMAGE="${{REGION}}-docker.pkg.dev/${{PROJECT_ID}}/${{REPOSITORY}}/${{SERVICE}}"

TF_VARS=(-var "project_id=${{PROJECT_ID}}" -var "region=${{REGION}}" -var "repository_id=${{REPOSITORY}}" -var "image_tag=${{TAG}}")

terraform -chdir=infra/terraform init -input=false

# 1. Foundation first: APIs, runtime service account and the image registry.
terraform -chdir=infra/terraform apply -input=false "${{TF_VARS[@]}}" \\
  -target=module.app -target=google_artifact_registry_repository.containers

# 2. Build and push the image tagged with the git SHA.
gcloud auth configure-docker "${{REGION}}-docker.pkg.dev" --quiet
docker build -t "${{IMAGE}}:${{TAG}}" backend
docker push "${{IMAGE}}:${{TAG}}"

# 3. Everything else, including the Cloud Run revision for this tag.
terraform -chdir=infra/terraform apply -input=false "${{TF_VARS[@]}}"

terraform -chdir=infra/terraform output service_url
"""


def render_aws_terraform_main(
    app_name: str,
    runtime_secrets: list[str] | None = None,
) -> str:
    """``infra/terraform/main.tf`` for AWS App Runner + ECR (least-privilege, SHA-tagged image)."""
    slug = service_slug(app_name)
    env_names = runtime_secret_env_names(runtime_secrets or [])
    secrets_block = ""
    if env_names:
        names_hcl = ", ".join(f'"{secret_id_for(app_name, n)}"' for n in env_names)
        secrets_block = f"""
resource "aws_secretsmanager_secret" "runtime" {{
  for_each = toset([{names_hcl}])
  name     = each.value
}}
"""
    return f"""# Generated by Nexus {__version__} from the AWS App Runner platform template.
# Least-privilege ECR + App Runner service with immutable git SHA image tags.

terraform {{
  required_version = ">= 1.5.0"
  required_providers {{
    aws = {{
      source  = "hashicorp/aws"
      version = ">= 5.0.0"
    }}
  }}
}}

provider "aws" {{
  region = var.region
}}

resource "aws_ecr_repository" "containers" {{
  name                 = var.service_name
  image_tag_mutability = "IMMUTABLE"
  image_scanning_configuration {{
    scan_on_push = true
  }}
}}
{secrets_block}
resource "aws_iam_role" "apprunner_ecr_access" {{
  name = "{slug[:26].rstrip("-")}-ecr-role"
  assume_role_policy = jsonencode({{
    Version = "2012-10-17"
    Statement = [{{
      Effect    = "Allow"
      Principal = {{ Service = "build.apprunner.amazonaws.com" }}
      Action    = "sts:AssumeRole"
    }}]
  }})
}}

resource "aws_iam_role_policy_attachment" "apprunner_ecr_access" {{
  role       = aws_iam_role.apprunner_ecr_access.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSAppRunnerServicePolicyForECRAccess"
}}

resource "aws_apprunner_service" "service" {{
  service_name = var.service_name

  source_configuration {{
    authentication_configuration {{
      access_role_arn = aws_iam_role.apprunner_ecr_access.arn
    }}
    image_repository {{
      image_identifier      = "${{aws_ecr_repository.containers.repository_url}}:${{var.image_tag}}"
      image_repository_type = "ECR"
      image_configuration {{
        port = "{CONTAINER_PORT}"
      }}
    }}
    auto_deployments_enabled = false
  }}

  health_check_configuration {{
    protocol            = "HTTP"
    path                = "/health"
    interval            = 10
    timeout             = 5
    healthy_threshold   = 1
    unhealthy_threshold = 3
  }}
}}

output "service_url" {{
  value = "https://${{aws_apprunner_service.service.service_url}}"
}}

output "image" {{
  value = "${{aws_ecr_repository.containers.repository_url}}:${{var.image_tag}}"
}}
"""


def render_aws_terraform_variables(app_name: str) -> str:
    """``infra/terraform/variables.tf`` for AWS App Runner."""
    return f"""variable "region" {{
  type        = string
  description = "AWS region"
  default     = "eu-west-1"
}}

variable "service_name" {{
  type        = string
  description = "AWS App Runner & ECR service name"
  default     = "{service_slug(app_name)}"
}}

variable "image_tag" {{
  type        = string
  description = "Image tag to deploy: the git SHA of the commit the image was built from"

  validation {{
    condition     = length(trimspace(var.image_tag)) > 0 && var.image_tag != "latest"
    error_message = "image_tag is required and must not be \\"latest\\"."
  }}
}}
"""


def render_aws_deploy_script(app_name: str) -> str:
    """``scripts/deploy.sh`` for AWS ECR + App Runner."""
    slug = service_slug(app_name)
    return f"""#!/usr/bin/env bash
# Deploy {slug} to AWS App Runner from a clean local checkout.
#
#   AWS_REGION=eu-west-1 ./scripts/deploy.sh
set -euo pipefail

REGION="${{AWS_REGION:-eu-west-1}}"
SERVICE="{slug}"

cd "$(dirname "$0")/.."

if [ -n "$(git status --porcelain)" ]; then
  echo "Working tree has uncommitted changes; commit first so the image tag matches the code." >&2
  exit 1
fi
TAG="$(git rev-parse --short=12 HEAD)"
ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text)"
REGISTRY="${{ACCOUNT_ID}}.dkr.ecr.${{REGION}}.amazonaws.com"
IMAGE="${{REGISTRY}}/${{SERVICE}}"

TF_VARS=(-var "region=${{REGION}}" -var "service_name=${{SERVICE}}" -var "image_tag=${{TAG}}")

terraform -chdir=infra/terraform init -input=false
terraform -chdir=infra/terraform apply -input=false "${{TF_VARS[@]}}" -target=aws_ecr_repository.containers

aws ecr get-login-password --region "${{REGION}}" | docker login --username AWS --password-stdin "${{REGISTRY}}"
docker build -t "${{IMAGE}}:${{TAG}}" backend
docker push "${{IMAGE}}:${{TAG}}"

terraform -chdir=infra/terraform apply -input=false "${{TF_VARS[@]}}"
terraform -chdir=infra/terraform output service_url
"""


def render_local_deploy_script(app_name: str) -> str:
    """``scripts/deploy.sh`` for local / self-hosted Docker Compose deployment."""
    slug = service_slug(app_name)
    return f"""#!/usr/bin/env bash
# Run {slug} locally with Docker Compose (no cloud provider required).
set -euo pipefail

cd "$(dirname "$0")/.."

docker compose build
docker compose up -d
echo "{slug} started on http://127.0.0.1:{CONTAINER_PORT}/health"
"""


def render_github_actions_ci(app_name: str, *, include_frontend: bool = True) -> str:
    """Optional ``.github/workflows/ci.yml`` for generated Nexus applications."""
    slug = service_slug(app_name)
    frontend_job = (
        """
  frontend:
    name: Frontend Typecheck & Build
    runs-on: ubuntu-latest
    defaults:
      run:
        working-directory: frontend
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: "22"
      - name: Install dependencies
        run: npm install --no-audit --no-fund
      - name: Typecheck
        run: npx tsc --noEmit
      - name: Build bundle
        run: npm run build
"""
        if include_frontend
        else ""
    )
    return f"""name: {slug} CI

on:
  push:
    branches: [main]
  pull_request:
    branches: [main]

permissions:
  contents: read

jobs:
  backend:
    name: Backend Tests & Migrations Check
    runs-on: ubuntu-latest
    defaults:
      run:
        working-directory: backend
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - name: Install dependencies
        run: |
          python -m pip install --upgrade pip
          pip install -r requirements.txt pytest pytest-asyncio httpx alembic
      - name: Run pytest
        env:
          PYTHONPATH: src
          DATABASE_URL: sqlite:///./ci_test.db
        run: python -m pytest tests -q
      - name: Check Alembic config
        env:
          PYTHONPATH: src
          DATABASE_URL: sqlite:///./ci_test.db
        run: |
          if [ -f alembic.ini ]; then
            alembic heads
          fi
{frontend_job}"""
