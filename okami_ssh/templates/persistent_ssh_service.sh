#!/bin/sh
# Owner-requested development SSH. Persistent files live only in /root.
B=/bin/busybox
D=/root/okami-dev-ssh
R=/run/okami-dev-ssh
DB=/usr/sbin/dropbear
umask 077
ours() {
 [ -f "$R/pid" ] && [ ! -L "$R/pid" ] || return 1
 read -r pid < "$R/pid"
 case "$pid" in ''|*[!0-9]*) return 1;; esac
 [ "$pid" -gt 1 ] && [ -r "/proc/$pid/cmdline" ] || return 1
 [ "$("$B" readlink "/proc/$pid/exe")" = "$DB" ] || return 1
 "$B" tr '\000' '\n' < "/proc/$pid/cmdline" | "$B" grep -Fx "$D/host_key" >/dev/null
}
case "$1" in
 run)
  # Close inherited socket references, retaining shell input and regular files.
  for path in /proc/$$/fd/[0-9]*; do
   fd=${path##*/}
   case "$fd" in ''|*[!0-9]*|0|1|2) continue;; esac
   target=$("$B" readlink "$path") || continue
   case "$target" in socket:\[*\]) eval "exec $fd>&-";; esac
  done
  exec "$DB" -F -E -s -m -r "$D/host_key" -p 0.0.0.0:22 -P "$R/pid" -K 30
  ;;
 start)
  [ ! -L "$D" ] && [ -d "$D" ] && [ -f "$D/host_key" ] && [ ! -L "$D/host_key" ] || exit 1
  set -- $("$B" md5sum "$DB")
  [ "$1" = 72c3310e84f175a7bd09e478f1c12ca9 ] || exit 1
  [ ! -L "$R" ] || exit 1
  "$B" mkdir -p "$R" || exit 1
  "$B" chmod 700 "$R" || exit 1
  ours && exit 0
  "$B" awk '$2 ~ /:0016$/ && $4=="0A" {found=1} END{exit !found}' /proc/net/tcp && exit 1
  "$B" setsid "$B" sh "$D/service.sh" run </dev/null > "$R/server.log" 2>&1 &
  "$B" sleep 1
  ours
  ;;
 stop)
  if ours; then "$B" kill -TERM "$pid" || exit 1; fi
  ;;
 restart|reload)
  "$0" stop && "$B" sleep 1 && "$0" start
  ;;
 status)
  if ours; then printf 'OKAMI_DEV_SSH_RUNNING %s\n' "$pid"; else exit 1; fi
  ;;
 *) printf 'Usage: %s {start|stop|restart|status}\n' "$0"; exit 2;;
esac
