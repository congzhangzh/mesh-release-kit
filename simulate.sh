#!/usr/bin/env bash
# A small mesh of five pretend computers, in one container on this computer: it starts, two things go wrong, it heals.
#
#   ./simulate.sh [--engine <folder of mesh-tinc>] [--shell]
#
# --engine  use this clone of mesh-tinc (the commit that is checked out), instead of the version in versions.txt
# --shell   when the show is over, keep the five computers and open a shell among them
#
# Needs  : Linux, git, docker or podman, and the internet once (Alpine's image and packages).
# Changes: nothing on this computer. All happens inside one container that is removed at the end, and so is Alpine's
#          image if it was not here before. It gets no folder of yours but a read-only copy of the engine's source.
# Rights : the container must make networks of its own. For that it gets NET_ADMIN, NET_RAW, SYS_ADMIN, /dev/net/tun and
#          writable kernel settings (/proc/sys), and AppArmor and SELinux do not guard it. The seccomp filter stays on.
#          With docker, whose service runs as root, that is close to being root on this computer: a program that wants
#          to break out would find a way. It runs this project's scripts, the engine and Alpine's packages, nothing else.
#          More careful: podman without root (CONTAINER_TOOL=podman); there it can never do more than your own user.
set -euo pipefail
cd "$(dirname "$0")"

IMAGE="${ALPINE_IMAGE:-docker.io/library/alpine:3.24}"
engine="" shell=0
while [ $# -gt 0 ]; do
    case "$1" in
        --engine) [ $# -ge 2 ] || { echo "--engine needs a folder" >&2; exit 2; }; engine="$2"; shift 2 ;;
        --shell)  shell=1; shift ;;
        -h|--help) sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown option: $1 (see --help)" >&2; exit 2 ;;
    esac
done
[ "$(uname -s)" = Linux ] || { echo "The simulation needs Linux." >&2; exit 2; }
[ -c /dev/net/tun ] || { echo "/dev/net/tun is missing: load the kernel module first (sudo modprobe tun)." >&2; exit 2; }

run=""
for tool in ${CONTAINER_TOOL:-docker podman}; do
    if "$tool" info >/dev/null 2>&1; then run="$tool"; break; fi
done
[ -n "$run" ] || { echo "Neither docker nor podman can be used by $(id -un)." >&2; exit 2; }
# The engine needs writable network settings inside the container's own networks; the two tools name that differently.
if "$run" --version | grep -qi podman; then open=(--security-opt unmask=ALL); else open=(--security-opt systempaths=unconfined); fi

tmp="$(mktemp -d)"; name="mesh-simulation-$$"; had_image=1
"$run" image inspect "$IMAGE" >/dev/null 2>&1 || had_image=0
cleanup() {
    "$run" rm -f "$name" >/dev/null 2>&1 || true
    [ "$had_image" = 1 ] || "$run" rmi "$IMAGE" >/dev/null 2>&1 || true
    rm -rf "$tmp"
    # Look, do not claim: what is still here?
    left=""
    if "$run" container inspect "$name" >/dev/null 2>&1; then left="the container $name"; fi
    if [ "$had_image" = 0 ] && "$run" image inspect "$IMAGE" >/dev/null 2>&1; then left="${left:+$left, }the image $IMAGE"; fi
    if [ -e "$tmp" ]; then left="${left:+$left, }the folder $tmp"; fi
    echo "Left on this computer: ${left:-nothing}."
}
trap cleanup EXIT
trap 'exit 130' INT TERM

if [ -z "$engine" ]; then
    read -r url version < <(awk '$1 == "mesh-tinc" { print $2, $3 }' versions.txt)
    [ "$version" != "-" ] || { echo "versions.txt names no public version of mesh-tinc yet. With a clone of it: ./simulate.sh --engine <folder>" >&2; exit 2; }
    echo "Fetching the engine, mesh-tinc $version ..."
    git -c advice.detachedHead=false clone -q --depth 1 --branch "$version" "$url" "$tmp/clone"
    engine="$tmp/clone"
fi
git -C "$engine" rev-parse --git-dir >/dev/null 2>&1 || { echo "$engine is not a git clone of mesh-tinc" >&2; exit 2; }
mkdir "$tmp/src"
git -C "$engine" archive HEAD | tar -x -C "$tmp/src"
echo "The engine: mesh-tinc $(git -C "$engine" log -1 --format='%h, %cs')"

tty=(); if [ "$shell" = 1 ]; then tty=(-it); fi
"$run" run --rm --name "$name" ${tty[@]+"${tty[@]}"} --hostname simulation \
    --cap-add NET_ADMIN --cap-add NET_RAW --cap-add SYS_ADMIN --device /dev/net/tun \
    --security-opt no-new-privileges --security-opt apparmor=unconfined --security-opt label=disable "${open[@]}" \
    -v "$tmp/src:/src:ro" -v "$PWD/simulate:/simulate:ro" -e SHOW_SHELL="$shell" "$IMAGE" sh /simulate/inside.sh
