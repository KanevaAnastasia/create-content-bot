#!/bin/sh
set -eu
cd "$(dirname "$0")"
install -d -m 700 -o 101 -g 101 spool
media_container() {
    docker run "$@" --network container:quiz-bot-proxy --read-only --user 101:101 --cap-drop ALL \
        --security-opt no-new-privileges:true --tmpfs /tmp:size=16m,uid=101,gid=101,mode=0700 \
        -v "$PWD/nginx.conf:/etc/nginx/nginx.conf:ro" -v "$PWD/spool:/var/cache/instagram" \
        --entrypoint nginx nginx@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce \
        -g "daemon off;"
}
docker run --rm --network container:quiz-bot-proxy -v "$PWD/nginx.conf:/etc/nginx/nginx.conf:ro" \
    --entrypoint nginx nginx@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce -t
media_container -d --name cf-instagram-bridge --restart unless-stopped
