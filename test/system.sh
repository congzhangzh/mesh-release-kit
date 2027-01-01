#!/usr/bin/env bash
# Do two computers with this Linux find each other? Two containers of one image: the packages are installed in the first, which
# sets up both over ssh, as the README says; then they must reach each other directly, by UDP.
#
#   test/system.sh <image> <folder with the wheels of mesh-tinc, mesh-controller and mesh-node>
#
# Needs docker and /dev/net/tun. Everything it makes is called mesh-try-<number> and is removed at the end.
set -euo pipefail
[ $# = 2 ] || { sed -n '5p' "$0" >&2; exit 2; }
image=$1 wheels=$(cd "$2" && pwd) here=$(cd "$(dirname "$0")" && pwd) name=mesh-try-$$
keys=$(mktemp -d)
cleanup() { docker rm -f "$name-1" "$name-2" >/dev/null 2>&1 || true; docker network rm "$name" >/dev/null 2>&1 || true; rm -rf "$keys"; }
trap cleanup EXIT
trap 'exit 130' INT TERM

ssh-keygen -q -t ed25519 -N '' -C mesh-try -f "$keys/id"
docker network create "$name" >/dev/null
for i in 1 2; do
    docker run -d --init --name "$name-$i" --hostname "computer$i" --network "$name" --cap-add NET_ADMIN --device /dev/net/tun \
        -v "$here:/test:ro" -v "$wheels:/wheels:ro" -v "$keys:/keys:ro" "$image" sleep infinity >/dev/null
done
in1() { docker exec "$name-1" "$@"; }

docker exec "$name-1" sh /test/system-inside.sh prepare >"$keys/1.log" 2>&1 & one=$!
docker exec "$name-2" sh /test/system-inside.sh prepare >"$keys/2.log" 2>&1 & two=$!
wait $one || { tail -30 "$keys/1.log"; echo "FAILED: preparing the first computer"; exit 1; }
wait $two || { tail -30 "$keys/2.log"; echo "FAILED: preparing the second computer"; exit 1; }
in1 sh -c '. /etc/os-release; echo "$PRETTY_NAME, $(uname -m), $(python3 --version)"'
in1 sh /test/system-inside.sh mesh "$name-1" "$name-2"
echo "OK: $image"
