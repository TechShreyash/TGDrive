#!/usr/bin/env bash
set -euo pipefail

if (( $# == 0 )); then
    printf 'Usage: bash %s COMMAND [ARG ...]\n' "$0" >&2
    exit 2
fi

container=''
network=''
child=''
ready=false

cleanup() {
    local status=$? cleanup_failed=false
    if [[ -n "$child" ]]; then
        local deadline=$((SECONDS + 5))
        kill -TERM -- "-$child" 2>/dev/null || true
        while (( SECONDS < deadline )) && kill -0 -- "-$child" 2>/dev/null; do
            sleep 0.1
        done
        kill -KILL -- "-$child" 2>/dev/null || true
        wait "$child" 2>/dev/null || true
    fi
    if [[ -n "$container" ]]; then
        if [[ "$ready" == false ]]; then
            docker inspect --format '{{json .State}}' "$container" >&2 || true
            docker logs --tail 100 "$container" >&2 || true
        fi
        docker rm --force --volumes "$container" >/dev/null || cleanup_failed=true
    fi
    if [[ -n "$network" ]]; then
        docker network rm "$network" >/dev/null || cleanup_failed=true
    fi
    if (( status == 0 )) && [[ "$cleanup_failed" == true ]]; then
        status=1
    fi
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

network=$(docker network create "tgdrive-test-mongo-$$-$RANDOM")
container=$(docker create --network "$network" --publish 127.0.0.1::27017 --ulimit nofile=64000:64000 \
    mongo:8.0.38@sha256:9441accde1ef1963cd2c03f8b375d0e68fd0eec1ee087fb5735a4a688023e4f4 \
    --replSet tgdrive-test --bind_ip_all)
docker start "$container" >/dev/null

mongo_eval() {
    docker exec -e HOME=/tmp "$container" timeout 5s mongosh --quiet --eval "$1"
}

wait_for_mongo() {
    local phase=$1 expression=$2 deadline=$((SECONDS + 60))
    while (( SECONDS < deadline )); do
        if mongo_eval "$expression" >/dev/null 2>&1; then
            return
        fi
        if [[ $(docker inspect --format '{{.State.Running}}' "$container") != true ]]; then
            break
        fi
        sleep 1
    done
    printf 'Disposable MongoDB did not reach %s.\n' "$phase" >&2
    return 1
}

wait_for_mongo 'shell readiness' 'if (!db.adminCommand({ping:1}).ok) { quit(1); }'
mongo_eval 'if (!rs.initiate({_id:"tgdrive-test",members:[{_id:0,host:"localhost:27017"}]}).ok) { quit(1); }'
wait_for_mongo 'a writable primary' 'if (!db.hello().isWritablePrimary) { quit(1); }'
endpoint=$(docker port "$container" 27017/tcp)
if ! [[ "$endpoint" =~ ^127\.0\.0\.1:[0-9]+$ ]]; then
    printf 'Could not find the disposable MongoDB loopback port.\n' >&2
    exit 1
fi
ready=true

# Give the command its own process group so cancellation reaches its workers.
set -m
# Direct connections use the published port rather than the internal replica address.
TGDRIVE_MONGO_TESTS=1 \
    TGDRIVE_TEST_MONGODB_URI="mongodb://$endpoint/?replicaSet=tgdrive-test&directConnection=true" \
    "$@" &
child=$!
status=0
wait "$child" || status=$?
child=''
exit "$status"
