#!/bin/sh
# Managed by Ansible (proxmox_host, #362). Read-only probe of the ZFS ARC cap
# and of every link in the chain that has to carry it across a reboot.
#
# Output, one "key value" per line (parsed by the role):
#   param <bytes>          live /sys/module/zfs/parameters/zfs_arc_max
#   c_min <bytes>          arcstats c_min
#   c_max <bytes>          arcstats c_max (the ARC's own view of its ceiling)
#   btime <epoch>          boot time
#   conf_mtime <epoch>     /etc/modprobe.d/zfs.conf mtime, 0 if absent
#   effective <bytes|none> zfs_arc_max as modprobe resolves ALL of modprobe.d
#                          (last wins, so another file can override zfs.conf)
#   cmdline_override <yes|no>  zfs.zfs_arc_max= on the kernel cmdline beats both
#   root_fs <fstype>       of /; zfs root on UEFI boots through proxmox-boot-tool
#   esp_checked <n>        ESPs actually compared (0 = none; a passing compare
#                          prints nothing else, so this is the proof it ran)
#   stale <what>           one line per boot-chain item that does not carry the
#                          current zfs.conf (zero lines = chain is converged)
set -eu

conf=/etc/modprobe.d/zfs.conf

# Each read on its own line: `set -e` does not see a failure inside $(...)
# used as an argument, so `printf ... "$(cat x)"` would print an empty value.
param=$(cat /sys/module/zfs/parameters/zfs_arc_max)
echo "param $param"
arc=$(awk '$1 == "c_min" || $1 == "c_max" { print $1, $3 }' /proc/spl/kstat/zfs/arcstats)
echo "$arc"
btime=$(awk '$1 == "btime" { print $2 }' /proc/stat)
echo "btime $btime"

if [ -e "$conf" ]; then
  conf_mtime=$(stat -c %Y "$conf")
else
  conf_mtime=0
fi
echo "conf_mtime $conf_mtime"

# modprobe -c on its own line: piped straight into awk, a failure would be
# masked (awk still prints "none" and the pipeline exits 0).
mconf=$(modprobe -c)
effective=$(printf '%s\n' "$mconf" | awk '
  $1 == "options" && $2 == "zfs" {
    for (i = 3; i <= NF; i++) if ($i ~ /^zfs_arc_max=/) { split($i, kv, "="); v = kv[2] }
  }
  END { print (v == "" ? "none" : v) }')
echo "effective $effective"

if grep -qs 'zfs\.zfs_arc_max=' /proc/cmdline /etc/kernel/cmdline; then
  echo "cmdline_override yes"
else
  echo "cmdline_override no"
fi

root_fs=$(findmnt -no FSTYPE /)
echo "root_fs $root_fs"

# Nothing to compare against until the role has written zfs.conf (first run
# under --check). The role treats a pending copy as "rebuild needed" itself.
if [ ! -e "$conf" ]; then echo "esp_checked 0"; exit 0; fi

# Every installed kernel's initrd must be newer than zfs.conf. The set comes
# from linux-version (what `update-initramfs -k all` rebuilds), NOT from a
# glob over /boot: a glob that matches nothing reads as "nothing stale", and
# one that matches a leftover .bak would never converge.
kernels=$(linux-version list)
if [ -z "$kernels" ]; then
  echo "linux-version list returned no kernels" >&2
  exit 1
fi
for v in $kernels; do
  i="/boot/initrd.img-$v"
  if [ ! -e "$i" ]; then
    echo "stale boot:$v(missing)"
  elif [ ! "$i" -nt "$conf" ]; then
    echo "stale boot:$v"
  fi
done

# On proxmox-boot-tool hosts UEFI boots the ESP copies, not /boot. Their sync
# (proxmox-boot-sync -> proxmox-boot-tool refresh) skips a bad ESP with a WARN
# and still exits 0, so compare each ESP initrd byte-for-byte with /boot.
uuids=/etc/kernel/proxmox-boot-uuids
checked=0
if [ -s "$uuids" ]; then
# `|| [ -n "$u" ]`: read returns non-zero on a last line without a newline,
# which would silently drop that ESP.
while read -r u || [ -n "$u" ]; do
  [ -n "$u" ] || continue
  d=$(mktemp -d)
  # Private mount namespace: the read-only mount vanishes with the subshell
  # and is never visible to the rest of the host.
  unshare -m sh -eu -c '
    mount -o ro "/dev/disk/by-uuid/$1" "$2"
    found=0
    # systemd-boot mode keeps kernels under EFI/proxmox/<kver>/, GRUB mode at
    # the ESP root (proxmox-boot-tool zz-proxmox-boot): check both.
    for e in "$2"/EFI/proxmox/*/initrd.img-* "$2"/initrd.img-*; do
      [ -e "$e" ] || continue
      found=1
      v=${e##*/initrd.img-}
      cmp -s "$e" "/boot/initrd.img-$v" || echo "stale esp:$1:$v"
    done
    [ "$found" = 1 ] || echo "stale esp:$1(no-initrds)"
  ' sh "$u" "$d"
  rmdir "$d"
  checked=$((checked + 1))
done < "$uuids"
fi
echo "esp_checked $checked"
