FROM python:3.12-slim

WORKDIR /app

# System deps
RUN apt-get update && apt-get install -y --no-install-recommends \
    git curl docker.io \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Install Aider in an isolated venv so its pinned deps (fastapi, etc.)
# do not conflict with the orchestrator's pinned deps.
RUN python -m venv /opt/aider \
    && /opt/aider/bin/pip install --no-cache-dir aider-chat==0.86.2 \
    && ln -s /opt/aider/bin/aider /usr/local/bin/aider

# Install OpenCode CLI (single binary). The install script drops it under
# $HOME/.opencode/bin; we symlink it onto PATH for the worker.
RUN curl -fsSL https://opencode.ai/install | bash \
    && ln -sf /root/.opencode/bin/opencode /usr/local/bin/opencode

COPY . .

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
