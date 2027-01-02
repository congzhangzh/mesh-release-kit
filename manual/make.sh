#!/bin/sh
# The user manual as PDF, one booklet for each language:   manual/make.sh VERSION OUT [LANGUAGE...]
# It runs in a container that holds its tools (docker, or ENGINE=podman); the booklets are set without a network.
set -eu
[ $# -ge 2 ] || { sed -n '2,3p' "$0" >&2; exit 2; }
here=$(cd "$(dirname "$0")" && pwd); engine=${ENGINE:-docker}; version=$1; mkdir -p "$2"; out=$(cd "$2" && pwd); shift 2
echo "$version" | grep -qE '^[0-9A-Za-z.-]+$' || { echo "not a version: $version" >&2; exit 2; }
image=mesh-manual:$(cat "$here/Containerfile" "$here/warm.tex" | sha256sum | cut -c1-12)
"$engine" image inspect "$image" >/dev/null 2>&1 || "$engine" build -q --network host -t "$image" -f "$here/Containerfile" "$here" >/dev/null
[ "$engine" = docker ] && user="--user $(id -u):$(id -g)" || user=
# shellcheck disable=SC2086
"$engine" run --rm --network none $user -v "$here":/manual:ro -v "$out":/out "$image" sh /manual/inside.sh "$version" "$@"
