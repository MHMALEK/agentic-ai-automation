#!/usr/bin/env bash
# scripts/setup.sh — First-time local setup
set -euo pipefail

echo "🔧 Jira → Agent → GitLab local setup"
echo "======================================"

# Check dependencies
for cmd in docker docker-compose python3 git; do
  if ! command -v $cmd &>/dev/null; then
    echo "❌  $cmd not found — please install it first"
    exit 1
  fi
done
echo "✅  Dependencies OK"

# Copy .env if missing
if [ ! -f .env ]; then
  cp .env.example .env
  echo "📄  Created .env from .env.example — fill in your credentials before continuing"
  exit 0
else
  echo "✅  .env exists"
fi

# Build images
echo ""
echo "🐳  Building Docker images..."
docker-compose build

# Start dependencies only first
echo ""
echo "🚀  Starting DB + Redis..."
docker-compose up -d db redis

# Wait for DB
echo "⏳  Waiting for Postgres..."
until docker-compose exec -T db pg_isready -U agent -d agentdb &>/dev/null; do
  sleep 1
done
echo "✅  Postgres ready"

echo ""
echo "✅  Setup complete! Run: ./scripts/dev.sh"
