#!/usr/bin/env bash
# Prove that a v0.1 database can be upgraded: apply the old schema with data,
# run the migration twice, compare with a fresh schema, then encrypt the rows.
# Needs psql, the backend dependencies and PGHOST, PGUSER, PGPASSWORD.
set -euo pipefail
cd "$(dirname "$0")/.."

: "${PGHOST:?}" "${PGUSER:?}" "${PGPASSWORD:?}"
OLD=migration_old
NEW=migration_new
run() { psql -v ON_ERROR_STOP=1 -X -q -d "$@"; }

for database in "$OLD" "$NEW"; do
  run postgres -c "DROP DATABASE IF EXISTS $database" -c "CREATE DATABASE $database"
done

run "$OLD" -f infra/postgres/tests/schema_v0_1.sql >/dev/null
run "$OLD" -c "INSERT INTO kyc_submissions (user_id, full_name, date_of_birth, document_number)
               VALUES ('legacy', 'Legacy Person', '1980-02-03', 'L1234567')"
run "$OLD" -f infra/postgres/migrations/002_v0_2.sql >/dev/null
run "$OLD" -f infra/postgres/migrations/002_v0_2.sql >/dev/null 2>&1
run "$OLD" -f infra/postgres/migrations/004_sanctions_screening.sql >/dev/null
run "$OLD" -f infra/postgres/migrations/004_sanctions_screening.sql >/dev/null 2>&1
run "$NEW" -f infra/postgres/init.sql >/dev/null

# No made up PEP names remain after upgrading, and a fresh database has none.
run "$OLD" -c "INSERT INTO pep_list (full_name, position, source)
               VALUES ('John Doe', 'Mayor', 'own research')"
run "$OLD" -f infra/postgres/migrations/003_remove_sample_pep.sql >/dev/null
[ "$(run "$OLD" -tA -c "SELECT string_agg(source, ',') FROM pep_list")" = "own research" ]
[ "$(run "$NEW" -tA -c "SELECT count(*) FROM pep_list")" = 0 ]

columns="SELECT table_name || '.' || column_name || ' ' || data_type
         FROM information_schema.columns
         WHERE table_schema = 'public' AND table_name <> 'pep_list' ORDER BY 1"
diff <(run "$OLD" -tA -c "$columns") <(run "$NEW" -tA -c "$columns")

# Throwaway secrets for this check only
random_hex() { od -An -N32 -tx1 /dev/urandom | tr -d ' \n'; }
(
  cd backend
  DATABASE_URL="postgresql+asyncpg://${PGUSER}:${PGPASSWORD}@${PGHOST}:${PGPORT:-5432}/${OLD}" \
    SECRET_KEY="$(random_hex)" \
    ADMIN_API_KEYS="ci:$(random_hex)" \
    DATA_ENCRYPTION_KEYS="$(head -c 32 /dev/urandom | base64 | tr '+/' '-_')" \
    python -m src.tools.rotate_keys
)
plaintext="$(run "$OLD" -tA -c "SELECT count(*) FROM kyc_submissions
  WHERE full_name NOT LIKE 'enc:%' OR date_of_birth NOT LIKE 'enc:%'")"
[ "$plaintext" = 0 ]
echo "Migration test passed"
