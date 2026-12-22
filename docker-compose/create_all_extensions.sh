#!/usr/bin/env bash
#
# Create every extension available in a running compute of docker-compose.yml,
# each in a database of its own (extensions may conflict with each other).
#
# Usage: create_all_extensions.sh <compute service>
#
set -eu -o pipefail

compute=${1:?compute service}
psql=(docker compose exec -T "${compute}" psql -h localhost -U cloud_admin -p 55433 -v ON_ERROR_STOP=1 -qAt)

extensions=$("${psql[@]}" -d postgres -c "SELECT name FROM pg_available_extensions ORDER BY name" </dev/null)
version=$("${psql[@]}" -d postgres -c "SHOW server_version" </dev/null)
# These can't be created here, for a known reason: neon_rmgr has no SQL objects,
# plpgsql already exists, plcoffee and plls have no default version, the others need
# a setting that this deployment doesn't have (shared_preload_libraries, cron.database_name).
expected_failures=" neon_rmgr plpgsql plcoffee plls pgaudit pg_cron pg_duckdb "
unexpected=
failed=0
count=0
errors=
for ext in ${extensions}; do
    count=$((count + 1))
    "${psql[@]}" -d postgres -c "CREATE DATABASE create_ext_check" </dev/null
    if out=$("${psql[@]}" -d create_ext_check -c "CREATE EXTENSION \"${ext}\" CASCADE" </dev/null 2>&1); then
        echo "OK     ${ext}"
    else
        failed=$((failed + 1))
        echo "FAILED ${ext}: ${out}"
        [[ ${expected_failures} == *" ${ext} "* ]] || unexpected+=" ${ext}"
        errors+="${ext}: $(tr '\n' ' ' <<< "${out}" | cut -c1-300)%0A"
    fi
    "${psql[@]}" -d postgres -c "DROP DATABASE create_ext_check WITH (FORCE)" </dev/null
done
# Annotations are readable without the job logs.
echo "::warning title=CREATE EXTENSION on PostgreSQL ${version}::${failed} of ${count} extensions failed, unexpected:${unexpected:- none}%0A${errors}%0AAvailable: $(tr '\n' ' ' <<< "${extensions}")"
[[ -z ${unexpected} ]]
