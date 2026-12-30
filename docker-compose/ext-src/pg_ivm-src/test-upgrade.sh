#!/bin/sh
set -ex
cd "$(dirname ${0})"
# PG18 comes with a later version of the extension
PATCH="test-upgrade-${PG_VERSION}.patch"
[ -f "${PATCH}" ] || PATCH=test-upgrade.patch
patch -p1 <"${PATCH}"
PG_REGRESS=$(dirname "$(pg_config --pgxs)")/../test/regress/pg_regress
${PG_REGRESS} --use-existing --inputdir=./ --bindir='/usr/local/pgsql/bin' --dbname=contrib_regression pg_ivm create_immv refresh_immv