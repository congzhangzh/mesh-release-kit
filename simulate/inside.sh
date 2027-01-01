#!/bin/sh
# Runs inside the container: build the engine, then the show.
set -eu
echo "Building it (about half a minute) ..."
{
    apk add --no-cache build-base meson samurai pkgconf linux-headers openssl-dev zlib-dev lz4-dev ncurses-dev readline-dev \
        python3 iproute2 nftables iputils-ping util-linux-misc
    meson setup /build /src --buildtype=release -Dcrypto=openssl -Dlzo=disabled -Dminiupnpc=disabled -Dvde=disabled \
        -Ddocs=disabled -Dtests=disabled -Dsystemd=disabled
    ninja -C /build src/tincd src/tinc
} > /tmp/build.log 2>&1 || { tail -30 /tmp/build.log; echo "The engine could not be built."; exit 1; }
cp /build/src/tincd /build/src/tinc /usr/local/bin/
exec python3 -X utf8 /simulate/world.py
