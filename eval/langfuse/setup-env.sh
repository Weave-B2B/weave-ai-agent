#!/usr/bin/env bash
# 로컬 Langfuse용 .env를 무작위 값으로 만든다 (#249). 이미 있으면 건드리지 않는다. 값은 화면에 찍지 않는다.
set -euo pipefail
cd "$(dirname "$0")"
[ -f .env ] && { echo ".env 있음 — 그대로 둠"; exit 0; }
r() { openssl rand -hex "$1"; }
umask 077
cat > .env <<ENV
POSTGRES_PASSWORD=$(r 16)
CLICKHOUSE_PASSWORD=$(r 16)
REDIS_AUTH=$(r 16)
MINIO_ROOT_PASSWORD=$(r 16)
SALT=$(r 16)
ENCRYPTION_KEY=$(r 32)
NEXTAUTH_SECRET=$(r 32)
LANGFUSE_INIT_PROJECT_PUBLIC_KEY=pk-lf-$(r 12)
LANGFUSE_INIT_PROJECT_SECRET_KEY=sk-lf-$(r 16)
LANGFUSE_INIT_USER_PASSWORD=$(r 12)
ENV
echo ".env 생성 완료 (eval/langfuse/.env)"
