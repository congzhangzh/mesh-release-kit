# tfam remote side for macOS (EXPERIMENTAL). POSIX sh, run by tfam.py over ssh, one action per call:
#   probe | install | genkey | apply | status | ping   (args: ACTION NET NAME IFACE [EXTRA])
# Same protocol as the Linux script in tfam.py: key=value lines on stdout, tar on stdin.
# Root comes from tfam (sudo -n). TFAM_NOROOT=1: a probe as the ssh user (read-only; files only root
# can read look missing). TFAM_SANDBOX=<dir>: every path under <dir>, launchd untouched (tests).
set -u
ACTION=$1 NET=$2 NAME=$3 IFACE=$4
ROOT=${TFAM_SANDBOX:-}
PREFIX=$ROOT/opt/tinc-fam
CONF=$ROOT/etc/tinc/$NET
PID=$ROOT/var/run/tfam-$NET.pid
LABEL=local.tfam.$NET
PLIST=$ROOT/Library/LaunchDaemons/$LABEL.plist
LOG=$ROOT/var/log/tfam-$NET.log
sha() { shasum -a 256 "$1" | cut -d' ' -f1; }
loaded() { [ -z "$ROOT" ] && launchctl print "system/$LABEL" >/dev/null 2>&1; }
running() {
  [ -f "$PID" ] && kill -0 "$(cut -d' ' -f1 "$PID")" 2>/dev/null && return 0
  [ -z "$ROOT" ] && launchctl print "system/$LABEL" 2>/dev/null | grep -q 'state = running'
}
# Disconnected on this machine (mesh-node's Disconnect: bootout + `launchctl disable`): the plist exists and
# launchd lists the label disabled (`=> disabled`, older macOS `=> true`). A deploy then updates files and
# binary but never bootstraps it (bootstrap of a disabled label fails anyway). In the sandbox the file
# $ROOT/launchd-disabled stands in for launchd's record.
disconnected() {
  [ -f "$PLIST" ] || return 1
  if [ -n "$ROOT" ]; then [ -f "$ROOT/launchd-disabled" ]; return; fi
  launchctl print-disabled system 2>/dev/null | grep -Eq "\"$LABEL\" => (disabled|true)"
}
restart() {
  if [ -n "$ROOT" ]; then echo "service=skipped (sandbox)"; return 0; fi
  if loaded; then launchctl bootout "system/$LABEL" 2>/dev/null || true; fi
  i=0; while loaded && [ $i -lt 50 ]; do sleep 0.1; i=$((i+1)); done
  launchctl bootstrap system "$PLIST"
}
case $ACTION in
probe)
  echo "os=$(uname -s)"; echo "arch=$(uname -m)"; echo systemd=0; echo service=launchd
  if [ "$(id -u)" = 0 ]; then echo root=1; else echo root=0; fi
  [ -n "$ROOT" ] && echo "sandbox=$ROOT"
  if [ -x "$PREFIX/sbin/tincd" ]; then echo "bin=$(sha "$PREFIX/sbin/tincd"):$(sha "$PREFIX/sbin/tinc" 2>/dev/null)"; else echo bin=-; fi
  if [ -s "$CONF/ed25519_key.priv" ] && [ -s "$CONF/ed25519_key.pub" ]; then echo "key=$(cat "$CONF/ed25519_key.pub")"; else echo key=-; fi
  if running; then echo running=1; else echo running=0; fi
  if disconnected; then echo disconnected=1; else echo disconnected=0; fi
  if [ -d "$CONF" ]; then
    (cd "$CONF" 2>/dev/null && for f in tinc.conf tinc-up tinc-down hosts/*; do [ -f "$f" ] && echo "file:$f=$(sha "$f")"; done)
  fi
  [ -f "$PLIST" ] && echo "file:_unit=$(sha "$PLIST")"
  [ -f "$CONF/.tfam-managed" ] && sed 's/^/managed:/' "$CONF/.tfam-managed"
  exit 0 ;;
install)
  T=$(mktemp -d)
  # a cut-off upload must never be installed: tar must succeed and every file must match its checksum
  if ! tar -xf - -C "$T"; then rm -rf "$T"; echo "error=upload incomplete (tar failed), nothing installed"; exit 1; fi
  if [ -f "$T/SHA256SUMS" ]; then
    while read -r want f; do
      if [ "$(sha "$T/$f")" != "$want" ]; then rm -rf "$T"; echo "error=upload incomplete ($f checksum), nothing installed"; exit 1; fi
    done < "$T/SHA256SUMS"
  fi
  for b in tincd tinc; do [ -s "$T/$b" ] || { rm -rf "$T"; echo "error=upload has no $b, nothing installed"; exit 1; }; done
  mkdir -p "$PREFIX/sbin"
  for b in tincd tinc; do install -m 0755 "$T/$b" "$PREFIX/sbin/$b.new" && mv -f "$PREFIX/sbin/$b.new" "$PREFIX/sbin/$b"; done
  rm -rf "$T"; echo "bin=$(sha "$PREFIX/sbin/tincd"):$(sha "$PREFIX/sbin/tinc")" ;;
genkey)
  mkdir -p "$CONF/hosts"; chmod 0700 "$CONF"
  [ -f "$CONF/tinc.conf" ] || echo "Name = $NAME" > "$CONF/tinc.conf"
  if [ ! -s "$CONF/ed25519_key.priv" ]; then
    "$PREFIX/sbin/tinc" -c "$CONF" -b generate-ed25519-keys </dev/null >/dev/null 2>&1 || { echo "error=key generation failed"; exit 1; }
  fi
  if [ ! -s "$CONF/ed25519_key.pub" ]; then
    grep -h '^Ed25519PublicKey' "$CONF/hosts/$NAME" | tail -n 1 > "$CONF/ed25519_key.pub"
  fi
  [ -s "$CONF/ed25519_key.pub" ] || { echo "error=no public key in $CONF/hosts/$NAME"; exit 1; }
  echo "key=$(cat "$CONF/ed25519_key.pub")" ;;
apply)
  DISC=0; disconnected && DISC=1   # read before the plist is (re)written
  T=$(mktemp -d); tar -xf - -C "$T"; mkdir -p "$CONF/hosts"; chmod 0700 "$CONF"
  changed=0
  for f in $(cd "$T" && find . -type f ! -name _unit | sed 's|^\./||'); do
    if [ ! -f "$CONF/$f" ] || [ "$(sha "$T/$f")" != "$(sha "$CONF/$f")" ]; then
      cp "$T/$f" "$CONF/$f.tfam-new" && mv -f "$CONF/$f.tfam-new" "$CONF/$f"; changed=$((changed+1)); echo "wrote=$f"
    fi
  done
  chmod 0755 "$CONF/tinc-up" "$CONF/tinc-down"
  if [ -f "$CONF/.tfam-managed" ]; then
    while read -r f; do
      if [ -n "$f" ] && [ ! -f "$T/$f" ] && [ -f "$CONF/$f" ]; then rm -f "$CONF/$f"; changed=$((changed+1)); echo "removed=$f"; fi
    done < "$CONF/.tfam-managed"
  fi
  (cd "$T" && find . -type f ! -name _unit | sed 's|^\./||' | sort) > "$CONF/.tfam-managed"
  if [ ! -f "$PLIST" ] || [ "$(sha "$T/_unit")" != "$(sha "$PLIST")" ]; then
    mkdir -p "$(dirname "$PLIST")" "$(dirname "$PID")" "$(dirname "$LOG")"
    cp "$T/_unit" "$PLIST"; chmod 0644 "$PLIST"; changed=$((changed+1)); echo "wrote=_unit"
  fi
  rm -rf "$T"
  if [ "$DISC" = 1 ]; then echo disconnected=1; echo restarted=0
  elif [ "$changed" -gt 0 ] || [ "${TFAM_RESTART:-0}" = 1 ] || ! running; then restart; echo restarted=1; else echo restarted=0; fi
  echo "changed=$changed" ;;
status)
  if running; then echo running=1; else echo running=0; fi
  "$PREFIX/sbin/tinc" -c "$CONF" --pidfile="$PID" dump reachable nodes 2>&1 | sed 's/^/node:/' ;;
ping)
  # $5 = "self=<own v4>,<own v6> <targets...>". A reply counts only when the route to the target
  # goes through the utun that carries this node's own VPN address (another tunnel may answer).
  if ! running; then echo "ping:skipped=not running"; exit 0; fi
  SELF= TARGETS=
  for w in $5; do case $w in self=*) SELF=${w#self=};; *) TARGETS="$TARGETS $w";; esac; done
  VPNIF=
  for i in $(ifconfig -l); do
    case $i in utun*) ;; *) continue;; esac
    for a in $(echo "$SELF" | tr ',' ' '); do
      if ifconfig "$i" | grep -Eq "inet6? $a( |%|$)"; then VPNIF=$i; fi
    done
  done
  for ip in $TARGETS; do
    case $ip in *:*) p="ping6 -c 1 -i 1"; f=-inet6;; *) p="ping -c 1 -t 3"; f=-inet;; esac
    via=$(route -n get $f "$ip" 2>/dev/null | awk '/interface:/{print $2}')
    if [ -z "$VPNIF" ] || [ "$via" != "$VPNIF" ]; then echo "ping:$ip=offvpn"; continue; fi
    if $p "$ip" >/dev/null 2>&1; then echo "ping:$ip=ok"; else echo "ping:$ip=fail"; fi
  done ;;
*) echo "error=unknown action $ACTION"; exit 2 ;;
esac
