#!/usr/bin/env bash
# Build a dist for Linux from a clone of mesh-tinc: tincd and tinc, static (musl), so they run on any Linux.
#
#   tools/build-dist.sh <mesh-tinc folder> [version] [--arch x86_64|aarch64] [--force]
#
# Version: a tag, branch or commit of that clone; without it, the commit that is checked out there. Changes that are
#          not committed are not built.
# Needs  : git, docker, file, readelf. The build runs in an Alpine container; the source is mounted read-only.
#          aarch64 on an x86_64 machine also needs QEMU's binfmt handlers.
# Output : <data>/dist/<YYYYMMDD>-<commit>/linux-<arch>/{tincd,tinc,SOURCE_COMMIT,SHA256SUMS,BUILDINFO}
#          (<data>/dist is ~/.local/share/mesh-controller/dist, or the folder that TFAM_DIST names).
#          An existing one is never overwritten; --force moves it aside and builds anew.
# The last line of stdout is the folder.
set -euo pipefail

usage() { sed -n '4p' "$0" | sed 's/^# \{0,1\}//' >&2; exit 2; }

repo="" ref="" arch="x86_64" force=0
while [ $# -gt 0 ]; do
    case "$1" in
        --arch)   [ $# -ge 2 ] || usage; arch="$2"; shift 2 ;;
        --arch=*) arch="${1#--arch=}"; shift ;;
        --force)  force=1; shift ;;
        -h|--help) usage ;;
        -*) echo "unknown option: $1" >&2; usage ;;
        *)  if [ -z "$repo" ]; then repo="$1"; elif [ -z "$ref" ]; then ref="$1"; else usage; fi; shift ;;
    esac
done
[ -n "$repo" ] || usage
git -C "$repo" rev-parse --git-dir >/dev/null 2>&1 || { echo "$repo is not a git clone of mesh-tinc" >&2; exit 2; }
ref="${ref:-HEAD}"

case "$arch" in
    x86_64)  platform="linux/amd64" ;;
    aarch64) platform="linux/arm64" ;;   # needs qemu binfmt on an x86_64 host
    *) echo "unsupported arch: $arch (x86_64, aarch64)" >&2; exit 2 ;;
esac

ALPINE_IMAGE="${ALPINE_IMAGE:-alpine:3.24}"
data="${XDG_DATA_HOME:-}"
case "$data" in /*) ;; *) data="$HOME/.local/share" ;; esac
DIST_ROOT="$data/mesh-controller/dist"
if [ -n "${TFAM_DIST:-}" ]; then
    DIST_ROOT="$TFAM_DIST"
    [ -d "$DIST_ROOT" ] || { echo "TFAM_DIST names a folder that does not exist: $DIST_ROOT" >&2; exit 2; }
fi
TMP_ROOT="${TFAM_TMP:-$HOME/tmp/tfam}/build"

log() { echo "[build-dist] $*" >&2; }

# --- source ------------------------------------------------------------------------------
sha="$(git -C "$repo" rev-parse --verify "${ref}^{commit}")"
short="${sha:0:8}"
# The commit time stands in for "now" in __DATE__/__TIME__ (tinc --version prints them),
# so the same SHA and image give the same bytes.
source_date_epoch="$(git -C "$repo" show -s --format=%ct "$sha")"
date_tag="$(date +%Y%m%d)"
dist="$DIST_ROOT/${date_tag}-${short}/linux-${arch}"

if [ -e "$dist" ]; then
    if [ "$force" -ne 1 ]; then
        echo "refusing: $dist already exists (pass --force to move it aside and rebuild)" >&2
        exit 1
    fi
    aside="${dist}.replaced-$(date +%Y%m%d-%H%M%S)"
    log "--force: moving $dist -> $aside"
    mv "$dist" "$aside"
fi

mkdir -p "$TMP_ROOT"
src="$TMP_ROOT/src-$short"
if [ -f "$src/SOURCE_COMMIT" ] && [ "$(cat "$src/SOURCE_COMMIT")" = "$sha" ]; then
    log "reusing source $src"
else
    [ ! -e "$src" ] || { echo "$src exists but is not $sha; remove it first" >&2; exit 1; }
    stage="$(mktemp -d "$TMP_ROOT/src-$short.XXXXXX")"
    git -C "$repo" archive --format=tar "$sha" | tar -x -C "$stage"
    echo "$sha" > "$stage/SOURCE_COMMIT"
    mv "$stage" "$src"
    log "unpacked $ref ($sha) into $src"
fi

# --- build -------------------------------------------------------------------------------
out="$(mktemp -d "$TMP_ROOT/out-$short-$arch.XXXXXX")"

meson_opts=(
    --buildtype=release
    --prefix=/usr --sysconfdir=/etc --localstatedir=/var -Drunstatedir=/run
    --default-library=static --prefer-static
    -Dstatic=enabled
    -Dcrypto=openssl
    -Dlzo=disabled
    -Dlz4=enabled
    -Dzlib=enabled
    -Dcurses=enabled
    -Dreadline=enabled
    -Dminiupnpc=disabled
    -Dvde=disabled
    -Ddocs=disabled
    -Dtests=disabled
    -Dsystemd=disabled
)

apk_pkgs="build-base meson samurai pkgconf linux-headers
  openssl-dev openssl-libs-static zlib-dev zlib-static lz4-dev lz4-static
  readline-dev readline-static ncurses-dev ncurses-static"

log "building $short for $arch in $ALPINE_IMAGE"
t0=$(date +%s)
docker run --rm --platform "$platform" \
    -v "$src:/src:ro" -v "$out:/out" \
    -e SOURCE_DATE_EPOCH="$source_date_epoch" \
    -e HOST_UID="$(id -u)" -e HOST_GID="$(id -g)" \
    -e APK_PKGS="$apk_pkgs" -e MESON_OPTS="${meson_opts[*]}" \
    "$ALPINE_IMAGE" sh -euc '
        apk add --no-cache $APK_PKGS >/dev/null
        meson setup /build /src $MESON_OPTS
        ninja -C /build src/tincd src/tinc
        install -m 0755 -s /build/src/tincd /build/src/tinc /out/
        cat /etc/alpine-release > /out/alpine-release
        meson --version > /out/meson-version
        gcc --version | head -1 > /out/gcc-version
        apk info -v 2>/dev/null | grep -E "^(openssl-libs-static|zlib-static|lz4-static|readline-static|ncurses-static|musl)-[0-9]" | sort > /out/lib-versions
        chown -R "$HOST_UID:$HOST_GID" /out
    ' >&2
t1=$(date +%s)

# Static check before anything lands in dist: a dynamic result is an error.
# Alpine's gcc makes -static into static-pie (no PT_INTERP, no DT_NEEDED, ASLR kept);
# `file` calls that "static-pie linked", plain -static-no-pie is "statically linked".
for b in tincd tinc; do
    if ! file "$out/$b" | grep -qE 'statically linked|static-pie linked' \
        || readelf -lW "$out/$b" | grep -q 'INTERP' \
        || readelf -dW "$out/$b" | grep -q '(NEEDED)'; then
        echo "error: $out/$b is not statically linked: $(file -b "$out/$b")" >&2
        exit 1
    fi
done

# --- dist --------------------------------------------------------------------------------
(umask 077; mkdir -p "$(dirname "$dist")")
stage_dist="$(mktemp -d "$(dirname "$dist")/.linux-$arch.XXXXXX")"
cp "$out/tincd" "$out/tinc" "$stage_dist/"
echo "$sha" > "$stage_dist/SOURCE_COMMIT"
(cd "$stage_dist" && sha256sum tincd tinc > SHA256SUMS)
{
    echo "ref=$ref"
    echo "sha=$sha"
    echo "date=$(date +%Y-%m-%dT%H:%M:%S%z)"
    echo "arch=$arch"
    echo "image=$ALPINE_IMAGE"
    echo "alpine=$(cat "$out/alpine-release")"
    echo "meson=$(cat "$out/meson-version")"
    echo "compiler=$(cat "$out/gcc-version")"
    echo "meson_options=${meson_opts[*]}"
    echo "static_libs=$(tr '\n' ' ' < "$out/lib-versions" | sed 's/ $//')"
    echo "source_date_epoch=$source_date_epoch"
    echo "build_seconds=$((t1 - t0))"
    echo "script=tools/build-dist.sh"
} > "$stage_dist/BUILDINFO"
chmod 0755 "$stage_dist"
mv -T "$stage_dist" "$dist"

log "done in $((t1 - t0))s"
echo "$dist"
