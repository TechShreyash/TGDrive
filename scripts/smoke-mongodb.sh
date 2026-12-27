#!/usr/bin/env bash
# Start MongoDB from compose.mongodb.yaml, then use it the way TGDrive does.
set -euo pipefail

cd "$(dirname -- "${BASH_SOURCE[0]}")/.."

# Compose reads the whole file, so the app's required values need placeholders.
export MONGODB_URI=unused API_ID=1 API_HASH=unused STORAGE_CHANNEL=-1001 ENCRYPTION_KEY=unused
export MONGODB_PASSWORD=smoke-app MONGODB_ROOT_PASSWORD=smoke-root
uri="mongodb://tgdrive:$MONGODB_PASSWORD@mongodb:27017/tgdrive?directConnection=true"

compose() {
    docker compose --project-name "tgdrive-mongo-smoke-$$" --env-file /dev/null \
        -f compose.yaml -f compose.mongodb.yaml "$@"
}

cleanup() {
    local status=$?
    if (( status != 0 )); then
        compose ps --all >&2 || true
        compose logs --tail 100 mongodb >&2 || true
    fi
    compose down --volumes --timeout 10 >/dev/null 2>&1 || status=1
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

compose up --detach --wait --wait-timeout 180 mongodb
compose exec -T mongodb mongosh --quiet "$uri" --eval '
    const session = db.getMongo().startSession();
    session.startTransaction();
    const drive = session.getDatabase("tgdrive");
    drive.smoke.insertOne({ _id: 1 });
    drive.smoke.insertOne({ _id: 2 });
    session.commitTransaction();'

if compose exec -T mongodb mongosh --quiet --host mongodb tgdrive \
    --eval 'db.smoke.countDocuments({})' >/dev/null 2>&1; then
    printf 'MongoDB answered a request without a password.\n' >&2
    exit 1
fi

# The setup runs at every start and must keep the existing data and account.
compose restart mongodb
compose up --detach --wait --wait-timeout 180 mongodb
compose exec -T mongodb mongosh --quiet "$uri" \
    --eval 'if (db.smoke.countDocuments({}) !== 2) quit(1);'
printf 'Bundled MongoDB check passed\n'
