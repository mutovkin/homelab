---
title: "An uncapped ZFS ARC counts as used memory to pvestatd, so auto-ballooning starves VMs to feed a cache, and a module option has to survive a whole boot chain"
date: 2026-12-03
category: integration-issues
module: proxmox_host
problem_type: integration_issue
component: tooling
symptoms:
  - "Home Assistant (VM 100) was repeatedly shrunk to its 2 GiB balloon minimum, and HAOS's OOM killer then killed add-on containers"
  - "The node summary showed a large ZFS ARC share of host memory on PVE 9 that the operator did not remember seeing on earlier versions"
  - "eq12 had no /etc/modprobe.d/zfs.conf, zfs_arc_max=0, and arcstats c_max = 14.40 GiB on a 16 GB host"
  - "After the cap was fixed, a first apply's assert went red on an ARC that HAD adopted the cap (parameter and c_max both 3221225472)"
root_cause: config_error
resolution_type: code_fix
severity: high
tags: [zfs, arc, zfs-arc-max, ballooning, pvestatd, memavailable, initramfs, proxmox-boot-tool, esp, persistence-guard, handler-drop, jinja-native-types]
related_components:
  - proxmox_guests
  - eq12
---

# An uncapped ZFS ARC counts as used memory to pvestatd, so auto-ballooning starves VMs to feed a cache, and a module option has to survive a whole boot chain

## Problem

On eq12, Proxmox auto-ballooning kept shrinking the HA VM to its `balloon: 2048` minimum,
and HAOS then OOM-killed add-ons. The memory went to the ZFS ARC. The ARC was uncapped,
and PVE counts it as used host memory, so Proxmox took memory from the VM to make room
for a cache. Capping the ARC durably is then its own trap. On a ZFS-root UEFI host, a
modprobe option only takes effect at boot if it reaches every initrd **and** every
proxmox-boot-tool ESP copy, and every link in that chain can fail without reporting it.

## Symptoms

- **The HA VM was squeezed.** It sat at its balloon minimum and add-ons were OOM-killed inside the guest.
- **Host numbers (measured 2026-12-03):** MemFree 3.3 GB, MemAvailable 4.2 GB, ARC 3.9 GB. Nearly all of the ARC was outside MemAvailable.
- **No cap was set:** `/etc/modprobe.d/zfs.conf` was absent, `/sys/module/zfs/parameters/zfs_arc_max` read `0`, and `c_max` was 14.40 GiB, which is all RAM minus 1 GiB.
- **The live VM had already been fixed by hand.** `qm config 100` had no `balloon:` line, but host_vars still declared `balloon: 2048`. That field is create-time-only (#86/#87), so a rebuild would bring the bug back.

## What Didn't Work

- **Assuming the ARC "just shrinks when someone needs memory".** It does under real kernel
  reclaim, and CTs benefit: the ARC is not charged to a CT's cgroup, so a CT's limit is
  untouched. Ballooning acts *before* any reclaim pressure, though. Taking memory from
  the VM relieves the host, so the ARC never has to give anything back.
- **A handler to rebuild the initramfs** (first revision). The `copy` of `zfs.conf`
  notified `update-initramfs`. The first `--check` of the same play then failed later, at
  `proxmox_guests`' stopped-VM refusal (VM 100's memory change on a running VM), and
  handlers do not run after a failed task. On a real run this means the file lands, the
  rebuild is dropped, and the next run sees `zfs.conf` unchanged and never notifies again.
  The cap would hold at runtime and vanish at the next boot, silently.
- **Comparing set_fact arithmetic to sysfs reads.**
  `proxmox_zfs_arc_max_bytes: "{{ mib | int * 1048576 }}"` becomes a native **int**,
  while values parsed from the probe's stdout are **strings**, and `'3221225472' != 3221225472`
  is always true. The final assert went red on a fully converged ARC. Worse, the
  live-write gate used the same comparison, so it would have reported `changed` on every
  run forever.
- **Proving persistence with `/boot` mtimes alone** (second revision). UEFI boots the ESP
  copies, not `/boot`. proxmox-boot-tool's sync skips an ESP it cannot mount with a WARN
  and still exits 0. A glob over `/boot/initrd.img-*` that matches nothing reads as
  "nothing stale", and one that matches a leftover `.bak` can never converge.
- **Letting the live sysfs write heal every run.** If the cap were lost at boot, the next
  run would rewrite it and go green, with one `changed` line as the only trace.

## Solution

There are two parts.

1. **The VM gets fixed memory, not a balloon floor.** `balloon:` is dropped from VM 100's
   declaration, so the balloon target equals `memory`, and VM 100 is raised to 6144 MiB
   (`ansible/inventory/host_vars/eq12/vars.yml:47`). Memory on a running VM is refused by
   `proxmox_guests`, so applying it needed a graceful `qm shutdown` and one scoped
   `infra:hosts` run, which applies the memory and starts the VM again.

2. **A per-host ARC ceiling** `proxmox_zfs_arc_max_mib` in `proxmox_host` (eq12: 3072,
   `vars.yml:32`). Everything is read by one probe script,
   `ansible/roles/proxmox_host/files/zfs-arc-probe.sh`, which runs before and after the
   writes. It emits `key value` lines covering:
   - the live parameter, plus arcstats `c_min` and `c_max`;
   - `btime` and the `zfs.conf` mtime;
   - `effective`: what `modprobe -c` resolves across *all* of modprobe.d (last wins);
   - any `zfs.zfs_arc_max=` on the cmdline;
   - one `stale …` line per kernel from `linux-version list` whose initrd is missing or not newer than `zfs.conf`;
   - one per ESP initrd that differs byte-for-byte from `/boot`, or per ESP holding no initrds, compared through a read-only mount in `unshare -m`;
   - `root_fs` and `esp_checked <n>`.

   The tasks (`ansible/roles/proxmox_host/tasks/main.yml:160-406`):

   - **Refuse values OpenZFS would silently ignore** before anything is written: below
     64 MiB, at or below `c_min`, or at or above RAM (`:229`).
   - **Persistence guard** (`:250`): if the host booted *after* `zfs.conf` was written and
     no chain item is stale, the live value must equal `effective`. Otherwise fail, and
     do **not** repair live, because repairing would hide a boot-time loss on every run.
   - **Rebuild from durable state, not a handler** (`:302-329`): create missing initrds
     (`update-initramfs -c`), rebuild stale ones (`-u -k all`, whose post-update hook
     syncs the ESPs), and run `proxmox-boot-tool refresh` when only an ESP is stale.
   - **Apply live** only when parameter or `c_max` differ, with `| int` on both sides (`:333`).
   - **Final assert** (`:374`): parameter and `c_max` equal the target, `effective` equals
     the target, no cmdline override, nothing stale, and on a ZFS-root UEFI host at least
     one ESP actually compared.

   ```yaml
   # The int/str trap, fixed (tasks/main.yml, "Apply ZFS ARC ceiling live"):
   - proxmox_zfs_arc_live.param | int != proxmox_zfs_arc_max_bytes | int
     or proxmox_zfs_arc_live.c_max | int != proxmox_zfs_arc_max_bytes | int
   ```

   Setting the knob back to 0 after the role wrote `zfs.conf` fails the run
   (`:191`). The fail message says to uncap with a reboot, because **writing 0 to
   `zfs_arc_max` at runtime does not uncap**: OpenZFS's `arc_tuning_update()` only acts on
   a non-zero value, so `c_max` stays where it is while the parameter reads 0.

## Why This Works

- **pvestatd's host figure is `MemTotal - MemAvailable`.** See
  `/usr/share/perl5/PVE/ProcFSTools.pm:413` (libpve-common-perl 9.2.8, PVE 9.2.26); the comment there argues only
  the kernel knows what is available. ARC pages are not in the kernel's MemAvailable.
- **Auto-ballooning chases that figure.** It keeps host usage at `ballooning-target`
  (default 80%, `/usr/share/perl5/PVE/Service/pvestatd.pm:306-310` on the host) by shrinking ballooned VMs toward
  their `balloon:` floor, 100 MB per cycle.
- **With OpenZFS's newer default ceiling, that is a loop.** The ceiling is all RAM minus
  1 GiB. The ARC grows, pvestatd sees "used" rise, the balloon gives the memory back, and
  the ARC keeps growing.
- **Two independent fixes.** A VM with no balloon floor cannot be squeezed at all. A
  capped ARC keeps "used" honest for whatever ballooned guests remain.
- **The persistence design closes each silent link with a probe of the artifact that does the work:**
  - initrd mtime against `zfs.conf`, for a dropped rebuild;
  - an ESP byte-compare, for a sync that warned and exited 0;
  - `modprobe -c` and the cmdline, for overrides;
  - `esp_checked`, for a comparison that never ran;
  - `btime` against the conf mtime, for a cap lost at boot that the live write would otherwise paper over.

## Prevention

- **Ballooned VM next to an uncapped ARC:** treat it as a misconfiguration on any ZFS
  Proxmox host. Either give the VM fixed memory (no `balloon:` floor) or cap the ARC. Do
  both where the guest matters.
- **Never let a rebuild hinge on a handler notified by a file copy** when later tasks in
  the play can fail. Probe the durable artifact instead (this doc's initrd and ESP probe).
  This is the second instance of the rule in
  [nftables-input-hook-inert-for-docker-published-ports](nftables-input-hook-inert-for-docker-published-ports.md)
  ("Relying on end-of-play handlers"), this time with initramfs and proxmox-boot-tool
  instead of nftables.
- **A live "heal" step needs a persistence guard beside it** whenever the value is
  supposed to come from boot-time config. Otherwise the heal is exactly what hides the
  persistence failure.
- **Compare sysfs and probe values with `| int` on both sides.** Arithmetic in
  `set_fact` yields native ints.
- **Run probe reads on their own lines** (`v=$(cmd)`, then use `$v`). In dash, `set -e`
  does not see a failure inside `$(...)` used as an argument, or upstream of a pipe.
  `ansible.builtin.script` runs under a pty, so parse only known keys from its stdout.
- **Falsification evidence (all live on eq12):**
  - the non-integer, `c_min` and RAM clauses each went red alone (`3G`, 256, 20000);
  - the orphan guard went red with `changed=0`;
  - `touch zfs.conf` → 6 stale initrds detected and rebuilt with no `changed` from the copy;
  - the persistence guard went red with `changed=0` against a staged lost-at-boot state (conf mtime set before `btime`, live parameter rewritten to 4 GiB), then both were restored exactly.

  Seen only true-negative: ESP-mismatch detection, the cmdline and modprobe-override
  clauses, and the 64 MiB floor (shadowed by `c_min` on eq12). The real-reboot proof
  waits for eq12's next reboot: arcstats `c_max` should read 3221225472 before any
  Ansible run.

## Related Issues

- #362: this change. #363: adopt n5pro's hand-placed 4 GiB `zfs.conf` under the role.
- [create-time-only-fields-are-rebuild-declarations](create-time-only-fields-are-rebuild-declarations.md): why the stale `balloon: 2048` mattered even though the live VM ignored it.
- [community-proxmox-update-default-blind-config-put](community-proxmox-update-default-blind-config-put.md): the `update: false` pin that makes guest fields create-time-only.
- [nftables-input-hook-inert-for-docker-published-ports](nftables-input-hook-inert-for-docker-published-ports.md) and [scoped-nftables-on-live-host](../conventions/scoped-nftables-on-live-host.md): the same dropped-handler failure, with nftables.
- [verification-instrument-must-distinguish-fixed-from-broken](../conventions/verification-instrument-must-distinguish-fixed-from-broken.md): after a live write, the sysfs parameter reads correctly whether or not the boot chain carries the option, which is why the persistence guard exists.
- [a-falsification-run-must-actually-reach-the-guard](../conventions/a-falsification-run-must-actually-reach-the-guard.md) and [prove-a-guard-whose-failing-state-cannot-exist-yet](../conventions/prove-a-guard-whose-failing-state-cannot-exist-yet.md): how the persistence guard was falsified without a reboot (a staged state of the same shape), and the grading of what stays unproven.
- [ansible-change-loop-pitfalls](../conventions/ansible-change-loop-pitfalls.md): sibling native-typing traps (items 7 and 8).
