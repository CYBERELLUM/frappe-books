#!/usr/bin/env bash
# Start burn-books on the host. Secret values are read on the host from AWS Secrets Manager
# into .env (mode 600, gitignored); only secret names live in git.
set -euo pipefail
cd "$(dirname "$0")"
sm() { aws secretsmanager get-secret-value --region us-east-1 --secret-id "$1" --query SecretString --output text; }
umask 077
{
  printf 'DB_ROOT_PASSWORD=%s\n' "$(sm ctl/burn-books/mariadb-root)"
  printf 'ADMIN_PASSWORD=%s\n'   "$(sm ctl/burn-books/admin-password)"
  printf 'TUNNEL_TOKEN=%s\n'     "$(sm ctl/burn-books/tunnel-token)"
} > .env
docker compose up -d
docker compose --profile setup run --rm create-site
docker compose ps --format '{{.Service}} {{.State}}'
