#!/bin/sh
# The part of system.sh that runs inside the containers.
set -eu

packages() {   # what a person's own computer has already: ssh, ip, ping, tar, python
    if command -v apt-get >/dev/null; then
        export DEBIAN_FRONTEND=noninteractive
        apt-get update -q
        apt-get install -y -q --no-install-recommends openssh-server openssh-client iproute2 iputils-ping tar python3 python3-venv
    elif command -v dnf >/dev/null; then
        dnf install -y -q --setopt=install_weak_deps=False --setopt=timeout=15 --setopt=minrate=50k openssh-server openssh-clients iproute iputils tar gzip python3 python3-pip
    elif command -v zypper >/dev/null; then
        zypper -q --non-interactive --gpg-auto-import-keys install --no-recommends openssh iproute2 iputils tar gzip python3
    elif command -v pacman >/dev/null; then
        pacman -Syu --noconfirm --needed openssh iproute2 iputils tar python
    else
        echo "no package manager that this script knows"; exit 1
    fi
}

complete() {
    for program in sshd ssh ip ping tar python3; do
        PATH=$PATH:/usr/sbin command -v $program >/dev/null || return 1
    done
}

prepare() {
    for pause in 20 60 120 0; do   # a distribution's server is sometimes away for a moment
        complete || sh "$0" packages || true
        complete && break
        sleep $pause
    done
    complete
    ssh-keygen -A
    mkdir -p /run/sshd /root/.ssh
    cp /keys/id.pub /root/.ssh/authorized_keys
    chmod 700 /root/.ssh; chmod 600 /root/.ssh/authorized_keys
    rm -f /run/nologin /var/run/nologin
    "$(command -v sshd || echo /usr/sbin/sshd)" -o PermitRootLogin=yes
}

mesh() {   # in the first computer: $1 and $2 are the two names in the network
    python3 -m venv /venv
    /venv/bin/pip install -q --no-index --find-links /wheels mesh-tinc mesh-controller mesh-node
    PATH=/venv/bin:$PATH
    cp /keys/id /root/id; chmod 600 /root/id
    printf 'Host *\n  User root\n  IdentityFile /root/id\n  StrictHostKeyChecking accept-new\n  LogLevel ERROR\n' >/root/ssh_config
    mesh-controller --version; mesh-node-cli --version; mesh-tinc --version
    mesh-tinc unpack
    cat >/root/my.family <<F
net        = my
first      = one
ipv4       = 10.213.0.0/16
ipv6       = fd00:db8:1::/64
port       = 655
cipher     = aes-256-gcm
dist       = latest
ssh_config = /root/ssh_config

# name  id  ssh  address  udp
one     1   $1   $1       on
two     2   $2   -        auto
F
    cd /root
    mesh-controller check my.family --probe
    mesh-controller plan my.family
    mesh-controller deploy my.family
    n=0
    until ping -n -c 1 -W 1 10.213.0.2 >/dev/null 2>&1; do
        n=$((n + 1)); [ $n -lt 30 ] || { echo "FAILED: no answer over the mesh"; mesh-controller status my.family; exit 1; }
        sleep 1
    done
    ping -n -c 3 10.213.0.2
    ping -n -c 3 fd00:db8:1::2 || { cat /proc/sys/net/ipv6/conf/all/disable_ipv6; exit 1; }
    mesh-controller status my.family
    n=0
    until mesh-node-cli status --json | tee /tmp/status | grep -q '"path": "udp[46]"'; do
        n=$((n + 1)); [ $n -lt 30 ] || { echo "FAILED: not direct by UDP"; cat /tmp/status; exit 1; }
        sleep 1
    done
    mesh-node-cli status
    mesh-controller snapshot my.family
    echo "A second deploy must change nothing:"
    mesh-controller deploy my.family | tee /tmp/again
    [ "$(grep -c 'config up to date' /tmp/again)" = 2 ] && [ "$(grep -c 'binary up to date' /tmp/again)" = 2 ]
    ! ip rule show | grep -v -E '^(0|32766|32767):'
    ! ip route show | grep -v -E '^default|10\.213\.|/' || true
}

"$@"
