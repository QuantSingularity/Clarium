#!/usr/bin/env bash
# Create .env if needed and replace placeholder secrets with random values.
set -euo pipefail
cd "$(dirname "$0")/.."

fresh=0
if [ ! -f .env ]; then
  cp .env.example .env
  fresh=1
fi
chmod 600 .env

random_hex() { od -An -N32 -tx1 /dev/urandom | tr -d ' \n'; }
# Fernet key: 32 random bytes, URL safe base64
random_fernet() { head -c 32 /dev/urandom | base64 | tr '+/' '-_' | tr -d '\n'; }

set_var() {
  local name="$1" value="$2" tmp
  tmp="$(mktemp)"
  grep -v "^${name}=" .env > "$tmp" || true
  printf '%s=%s\n' "$name" "$value" >> "$tmp"
  cat "$tmp" > .env
  rm -f "$tmp"
}

needs_value() {
  ! grep -Eq "^$1=.+" .env || grep -Eq "^$1=.*change-me" .env
}

if needs_value SECRET_KEY; then set_var SECRET_KEY "$(random_hex)"; fi
if needs_value ADMIN_API_KEYS; then set_var ADMIN_API_KEYS "admin:$(random_hex)"; fi
if needs_value SERVICE_API_KEYS; then set_var SERVICE_API_KEYS "service:$(random_hex):US"; fi
if needs_value DATA_ENCRYPTION_KEYS; then set_var DATA_ENCRYPTION_KEYS "$(random_fernet)"; fi

if needs_value METRICS_TOKEN; then set_var METRICS_TOKEN "$(random_hex)"; fi

# Mounted into the API. Created here so that Docker does not create it as root.
mkdir -p sanctions

# Files mounted into Prometheus and Alertmanager, which run as their own users.
value_of() { grep "^$1=" .env | tail -1 | cut -d= -f2-; }
mkdir -p monitoring/secrets
printf '%s' "$(value_of METRICS_TOKEN)" > monitoring/secrets/metrics_token
webhook="$(value_of ALERT_WEBHOOK_URL || true)"
printf '%s' "${webhook:-http://127.0.0.1:9/alerts-not-configured}" \
  > monitoring/secrets/alert_webhook_url
chmod 644 monitoring/secrets/*

# Only for a new file: an existing database volume keeps its original password.
if [ "$fresh" = 1 ]; then
  password="$(random_hex)"
  set_var POSTGRES_PASSWORD "$password"
  set_var DATABASE_URL "postgresql+asyncpg://clarium:${password}@postgres:5432/clarium"
  echo "Created .env with random secrets. Your dashboard key is in ADMIN_API_KEYS."
fi
