#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 2 || ! "$2" =~ ^linux/(amd64|arm64)$ ]]; then
    printf 'Usage: bash %s IMAGE linux/{amd64,arm64}\n' "$0" >&2
    exit 2
fi

image=$1
platform=$2
script="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/container_smoke.py"
container=''

cleanup() {
    local status=$?
    if [[ -n "$container" ]]; then
        if (( status != 0 )); then
            docker inspect --format '{{json .State}}' "$container" >&2 || true
            docker logs "$container" >&2 || true
        fi
        docker rm --force --volumes "$container" >/dev/null || status=1
    fi
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# The caller has loaded the candidate or pulled the requested digest and platform.
test "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$image")" = "$platform"
test "$(docker image inspect --format '{{.Config.User}}' "$image")" = '10001:10001'
test "$(docker image inspect --format '{{.Config.WorkingDir}}' "$image")" = '/app'
test "$(docker image inspect --format '{{json .Config.Cmd}}' "$image")" = \
    '["/app/.venv/bin/python","-m","tgdrive.server"]'
docker image inspect --format '{{json .Config.Healthcheck.Test}}' "$image" | grep -q /health/live

probe=/tmp/tgdrive-smoke/sitecustomize.py
container=$(docker create --pull never --platform "$platform" --network none \
    --health-interval 1s --health-start-period 0s \
    --mount "type=bind,source=$script,target=$probe,readonly" \
    --env PYTHONPATH=/app:/tmp/tgdrive-smoke "$image")
docker start "$container" >/dev/null

deadline=$((SECONDS + 90))
while (( SECONDS < deadline )); do
    state=$(docker inspect --format '{{.State.Running}} {{.State.Health.Status}}' "$container")
    case "$state" in
        'true healthy')
            docker exec "$container" /app/.venv/bin/python -E "$probe"
            exit
            ;;
        'false '*) break ;;
    esac
    sleep 1
done

printf 'Container %s did not reach Docker health.\n' "$image" >&2
exit 1
