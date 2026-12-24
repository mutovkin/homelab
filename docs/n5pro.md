# Minisforum N5 Pro

> Hardware inventory below (CPU, memory, storage, ZFS) as enumerated 2026-08-18.

## System

- **Model**: Micro Computer (HK) Tech Limited — N5 PRO ("NAS Series")
- **SKU**: MGF8NAA
- **Serial**: MD················47
- **OS**: Proxmox VE 9.2.10 (pve-manager 9.2.10)
- **Kernel**: 7.0.14-12-pve (observed 2026-08-31)

## CPU

- **Model**: AMD Ryzen AI 9 HX PRO 370 w/ Radeon 890M
- **Architecture**: x86_64 (Zen 5)
- **Cores / Threads**: 12 / 24
- **Frequency**: 2000 MHz base → 5157 MHz boost
- **L3 Cache**: 32 MiB
- **Virtualization**: AMD-V

## Memory

- **Total**: 96 GB DDR5-5600 ECC
- **DIMMs**: 2× Micron MB48G56S80M2R8 (48 GB each, 4800 MT/s)
- **GPU UMA allocation**: 32 GB (configured in BIOS)
- **Available to Proxmox**: ~62 GB

## Storage

### NVMe

| Device | Model                               | Capacity | PCI      | IOMMU Group | Role                               |
| ------ | ----------------------------------- | -------- | -------- | ----------- | ---------------------------------- |
| nvme0  | WD Black SN850X 2TB (`WDS200T2X0E`) | 2 TB     | `c6:00.0` | 22         | TrueNAS mirrored special vdev      |
| nvme1  | WD Black SN850X 2TB (`WDS200T2X0E`) | 2 TB     | `c3:00.0` | 19         | TrueNAS mirrored special vdev      |
| nvme2  | WD Black SN850X 4TB (`WDS400T2X0E`) | 4 TB     | `c2:00.0` | 18         | Proxmox boot / ZFS `rpool`         |

### SATA HDD (via JMicron JMB58x controller)

| Device | Model                      | Capacity | Serial   | RPM  |
| ------ | -------------------------- | -------- | -------- | ---- |
| sda    | Seagate Exos ST26000NM000C | 26 TB    | ZX····YW | 7200 |
| sdb    | Seagate Exos ST26000NM000C | 26 TB    | ZX····VK | 7200 |
| sdc    | Seagate Exos ST26000NM000C | 26 TB    | ZX····RP | 7200 |
| sdd    | Seagate Exos ST26000NM000C | 26 TB    | ZX····NC | 7200 |
| sde    | Seagate Exos ST26000NM000C | 26 TB    | ZX····GS | 7200 |

**Total raw HDD capacity**: 130 TB (5× 26 TB)

### ZFS

- **Pool**: `rpool` on nvme2 (4 TB NVMe — the only NVMe the Proxmox host keeps, since
  nvme0/nvme1 are PCI-passed-through to VM 200, so it enumerates as `nvme0n1` in `lsblk`)
- **Total**: 3.59 TiB
- **Used**: 4.23 GiB

### Proxmox Storage

| Name      | Type    | Status |
| --------- | ------- | ------ |
| local     | dir     | active |
| local-zfs | zfspool | active |

## GPU

- **Model**: AMD Radeon 890M (Strix)
- **PCI Address**: `c7:00.0`
- **Device ID**: `1002:150e`
- **IOMMU Group**: 23 (isolated — only GPU in this group)
- **VRAM**: Shares UMA allocation (32 GB from system memory)
- **Audio**: HDMI/DP audio at `c7:00.1` — Device ID `1002:1640`, IOMMU group 24

## NPU

- **Model**: AMD Strix Halo Neural Processing Unit
- **PCI Address**: `c8:00.1`
- **Device ID**: `1022:17f0`
- **IOMMU Group**: 30

## Network

| Interface | Controller       | Speed  | Bridge | IP                 | Status |
| --------- | ---------------- | ------ | ------ | ------------------ | ------ |
| nic0      | Realtek RTL8126  | 5 GbE  | vmbr0  | DHCP (from Mac)    | UP     |
| nic1      | Aquantia AQC113  | 10 GbE | vmbr1  | 192.168.30.5/18    | UP     |
| —         | host-only        | N/A    | vmbr2  | 10.99.99.1/24      | UP     |

- **vmbr0** (nic0 / 5GbE): DHCP — connected to Mac for internet sharing, metric 100
- **vmbr1** (nic1 / 10GbE): Static 192.168.30.5/18 — gateway 192.168.23.1, metric 200
- **vmbr2** (host-only): No physical NIC — isolated bridge for NFS traffic between TrueNAS and Docker LXC. Paravirtualized VirtIO processes at RAM speed. Managed by Ansible (`proxmox_host` role).
- **Cross-host**: Direct LAN to EQ12 via vmbr1

## IOMMU Groups (key groups for passthrough)

| Group | Devices                                    | Notes                                     |
| ----- | ------------------------------------------ | ----------------------------------------- |
| 17    | JMicron JMB58x SATA controller (`c1:00.0`) | Pass to TrueNAS for direct HDD access     |
| 18    | WD SN850X 4TB NVMe (`c2:00.0`)             | Boot drive — do not pass through          |
| 19    | WD SN850X 2TB NVMe (`c3:00.0`)             | TrueNAS mirrored special vdev             |
| 22    | WD SN850X 2TB NVMe (`c6:00.0`)             | TrueNAS mirrored special vdev             |
| 23    | AMD Radeon 890M GPU (`c7:00.0`)            | Isolated — clean passthrough              |
| 24    | AMD HDMI/DP audio (`c7:00.1`)              | Pair with GPU for video+audio passthrough |
| 30    | AMD Strix Halo NPU (`c8:00.1`)             | AI accelerator                            |

The cluster PCI mappings these use (`truenas_sata`, `truenas_nvme0`,
`truenas_nvme1`) are defined in `ansible/inventory/host_vars/n5pro/vars.yml`
(`proxmox_pci_mappings`) and reconciled by the `proxmox_guests` role — update
them there after any hardware re-seat that changes a path or IOMMU group.

## Planned Workloads

### VM 200: TrueNAS

- NAS / storage server
- Pass through JMicron JMB58x SATA controller (IOMMU group 17) for direct access to 5× 26TB HDDs
- Pass through 2× WD SN850X 2TB NVMe (IOMMU groups 19 and 22) for mirrored ZFS special vdev
- Boot disk on ZFS local-zfs
- net0: vmbr1 (10GbE LAN), net1: vmbr2 (host-only NFS at 10.99.99.2)
- Boots first (`startup: order=1,up=180`) — the `up=180` delay holds the docker
  LXC until TrueNAS has finished its slow boot (PCIe passthrough + ZFS import +
  NFS start), so the NFS provider is serving before its consumer starts

### CT 201: Docker Host

- Lyrion Music Server (LMS), Navidrome (#342), Portainer, Watchtower
  (planned #91: Immich, Frigate, NextCloud, PostgreSQL)
- 8 cores, 24 GB RAM, Ubuntu 24.04
- GPU access via `/dev/dri` + `/dev/kfd` bind-mount (VAAPI + ROCm)
- ROCm userspace installed by `docker_host` role
- net0: vmbr1 (10GbE LAN at 192.168.30.15), net1: vmbr2 (host-only NFS at 10.99.99.3)
- NFS feature enabled for Docker NFS volume driver
- Boots after TrueNAS (`startup: order=2`)
- Will share centralized monitoring with EQ12

### CT 202: music-workbench (workbench CT, #254)

- Short-lived, **unprivileged** Ubuntu 26.04 box for music tag processing over
  SSH (beets, fpcalc, ffmpeg, flac, mediainfo)
- 4 cores, 4 GB RAM, 16 GB root, `nesting=1` (**required**: systemd 259 in an
  unprivileged CT without nesting fails every early unit with
  `status=243/CREDENTIALS`, and the CT comes up with `eth0` DOWN)
- net0: vmbr1 at 192.168.30.16, `onboot: false`
- `/music` is a **host bind mount** of the TrueNAS music dataset root (one bind, so
  `mv` between `lossless/` and `compressed/` is a rename, #256) — see
  [Workbench CTs](#workbench-cts) below
- Configured by `common` + `linuxbrew` (group `workbench_hosts`); deliberately not a
  vector/telegraf agent

### GPU Passthrough VM (TBD)

- 32 GB GPU memory available via UMA
- GPU PCI `c7:00.0` (`1002:150e`) in IOMMU group 23
- HDMI audio PCI `c7:00.1` (`1002:1640`) in IOMMU group 24
- Intended for AI / media processing
- **Note**: cannot run simultaneously with LXC GPU sharing (see GPU Passthrough below)

### NPU Passthrough (TBD)

- NPU PCI `c8:00.1` (`1022:17f0`) in IOMMU group 30
- Could be passed to GPU VM or dedicated workload

## GPU Passthrough

### Architecture

The PVE kernel (6.14+; 7.0.14-12-pve as of 2026-08-31) has the inbox `amdgpu` driver
with full Strix Point (gfx1150) support.
The Proxmox host does **not** need ROCm installed — only firmware and udev rules.
ROCm userspace libraries are installed inside the LXC container only.

```text
┌───────────────────────────────────────────────────────┐
│  Proxmox Host (n5pro)                                 │
│  Managed by: proxmox_host role (gpu_sharing.enabled)  │
│                                                       │
│  amdgpu kernel driver ← inbox, loaded automatically   │
│  pve-firmware ← apt package                           │
│  udev rules (/etc/udev/rules.d/70-amdgpu.rules)       │
│  /dev/dri/card0, /dev/dri/renderD128, /dev/kfd        │
│         │              │              │               │
│         ▼              ▼              ▼               │
│  ┌──── bind-mount ──── bind-mount ── bind-mount ──┐   │
│  │  CT 201 (n5pro-docker) — Ubuntu 24.04          │   │
│  │  Managed by: docker_host role (gpu_sharing)    │   │
│  │                                                │   │
│  │  apt install amdrocm10.2-gfx1150 (userspace)   │   │
│  │    from stable.repo.amd.com → /opt/rocm/core-  │   │
│  │    10.2                                        │   │
│  │                                                │   │
│  │  Docker containers:                            │   │
│  │    --device /dev/dri --device /dev/kfd         │   │
│  │    --group-add <render gid> --group-add <video>│   │
│  └────────────────────────────────────────────────┘   │
└───────────────────────────────────────────────────────┘
```

### What Gets Installed Where

| Layer                 | What                                             | Managed by                                                     |
| --------------------- | ------------------------------------------------ | -------------------------------------------------------------- |
| **Proxmox host**      | `pve-firmware` + udev rules                      | `proxmox_host` role (`gpu_sharing.enabled`)                    |
| **LXC config**        | `/dev/dri` + `/dev/kfd` bind-mount, cgroup allow | `proxmox_guests` role (`gpu_sharing: true` on LXC)             |
| **Inside LXC**        | `apt install amdrocm10.2-gfx1150` (AMD stable repo) | `docker_host` role (`gpu_sharing.enabled`)                 |
| **Docker containers** | `--device /dev/dri --device /dev/kfd`            | Per-service compose files                                      |

### ROCm Channel and Version Pinning

ROCm 10.2 is installed from **AMD's stable apt repository**, not the legacy
`amdgpu-install`/`repo.radeon.com` stream. That stream ended at 7.2.4 and can never
deliver ROCm ≥ 10. History: CT 201 ran 7.2.2 from the legacy channel until #240
migrated it one-way.

The new channel has **no usecases**. Selection is by GPU architecture — one
metapackage per `gfx` target — so `gpu_sharing` is now just `{enabled: true}` and
`rocm_usecases` is gone.

Pins live in `ansible/roles/docker_host/defaults/main.yml`:

```yaml
rocm_release: "10.2"
rocm_gfx_arch: "gfx1150"   # Radeon 890M (Strix Point) — native since ROCm 7.2
rocm_package: "amdrocm{{ rocm_release }}-{{ rocm_gfx_arch }}"
rocm_home: "/opt/rocm/core-{{ rocm_release }}"
rocm_apt_key_url:  "https://stable.repo.amd.com/rocm/gpg/packages.gpg"
rocm_apt_repo_url: "https://stable.repo.amd.com/rocm/core/packages/ubuntu2404/"
```

**The major.minor lives in the package NAME.** Moving to another release means editing
`rocm_release` — a deliberate change that also renames the installed package. The role
reconciles the rest ([#247](https://github.com/mutovkin/homelab/issues/247)): it installs
the newly pinned package FIRST, then purges every installed `amdrocm*` package outside
the pinned release/architecture, then removes any `/opt/rocm/core-*` tree that is not
`rocm_home` and that no package owns. Two guards stand in front of the purge: the pinned
package may not itself be in the stale set, and apt's own simulation of the purge must
remove *exactly* that set — anything else installed that depends on a stale package
shows up as collateral and fails the run. The tree half refuses to delete any tree still
owned by a package (naming the owners), and probes the whole subtree, not just its root
directory entry. Both halves read durable state — what dpkg has installed and what is on
disk versus what is pinned — so they are inert on a converged host and self-arming on the
run after an interrupted bump. An arch swap is *not* package-count-idempotent: an arch
metapackage can pull in arch-independent packages of the same release that the other arch
does not need, and those legitimately stay.

Verify after a bump (set `REL` to the release you bumped TO — the second grep is the
role's own keep-rule, so it catches a wrong-architecture survivor as well as a wrong
release, and `grep -v '^.n'` drops the not-installed `un`/`pn` entries the role ignores):

```bash
REL=10.2; ARCH=gfx1150
dpkg-query -W -f='${db:Status-Abbrev}|${Package}\n' 'amdrocm*' | grep -v '^.n' |
  grep -Ev "\|amdrocm(-[a-z0-9-]+)?${REL//./\\.}(-${ARCH})?\$"      # -> empty

# -> exactly one tree. A bare `ls -d /opt/rocm/core-*` would also list the
# update-alternatives symlink /opt/rocm/core-10, which is not an install tree.
find /opt/rocm -maxdepth 1 -type d -name 'core-*'
```

Point releases *within* 10.2.x (e.g. 10.2.0-2 → 10.2.1-x) do **not** arrive on their
own — `apt state: present` on an installed package is a no-op and the AMD repo's
`Origin: AMD ROCm` is absent from unattended-upgrades' `Origins-Pattern`. They land
only under `common`'s opt-in maintenance flag:

```bash
task infra:guests -- --limit n5pro_docker -e apt_apply_pending_upgrades=true
```

So nothing bumps ROCm behind your back.

**Layout.** ROCm 10 installs to `/opt/rocm/core-10.2/` — `/opt/rocm` is a real
directory now, not the update-alternatives symlink the 7.x packages used. On 10.2 the
packages register `/opt/rocm/{bin,lib,include,core,…}` through update-alternatives
(checked on CT 201, #378). `/etc/profile.d/rocm.sh` still exports
`ROCM_PATH`/`HIP_PATH`/`PATH`/`LD_LIBRARY_PATH` against the versioned root on purpose, so
the environment follows the pin. Prefer the versioned path in scripts too:

```bash
/opt/rocm/core-10.2/bin/rocminfo | grep gfx                             # -> gfx1150
dpkg-query -W -f='${db:Status-Abbrev}|${Version}' amdrocm10.2-gfx1150   # -> ii |10.2.0-2
```

Ask dpkg for the **state**, not just the version: `dpkg-query -W` exits 0 and prints a
populated `${Version}` for a package in *any* state, including `iU` (unpacked, never
configured) and `rc` (removed, config files remain). A version alone does not mean
installed.

The `docker_host` role asserts both of those at the end of every run, so a deploy that
leaves ROCm undelivered fails loudly instead of printing a hopeful debug message.

**No `HSA_OVERRIDE_GFX_VERSION`.** gfx1150 has been natively supported since ROCm 7.2;
the override was vestigial and masked what the runtime actually detects. Do not
reintroduce it in compose files.

### GPU in Docker containers

```bash
docker run --rm --device /dev/kfd --device /dev/dri \
  --security-opt apparmor=unconfined \
  --group-add "$(getent group render | cut -d: -f3)" \
  --group-add "$(getent group video  | cut -d: -f3)" \
  rocm/dev-ubuntu-24.04:10.0.0-full rocminfo | grep gfx
```

`--group-add render` **by name fails** — the ROCm images have no `render` group in
`/etc/group`. Use the numeric gid from the CT (render 993, video 44). The
`apparmor=unconfined` is the usual Docker-in-LXC requirement (see CLAUDE.md).

### LXC Config Entries (Managed by Ansible)

The `proxmox_guests` role adds these to `/etc/pve/lxc/201.conf`:

#### AppArmor for Docker

Privileged LXC containers (`unprivileged: false`) running Docker require their AppArmor profile to be unconfined. Otherwise, Proxmox enforces a restrictive default profile that blocks Docker's `apparmor_parser` when it attempts to load its `docker-default` profile, preventing containers from starting.

```text
lxc.apparmor.profile: unconfined
```

#### GPU Passthrough

```text
# DRI devices — VAAPI hardware video encoding/decoding
lxc.cgroup2.devices.allow: c 226:* rwm
lxc.mount.entry: /dev/dri dev/dri none bind,optional,create=dir
# KFD device — AMD ROCm compute interface
lxc.cgroup2.devices.allow: c <kfd_major>:<kfd_minor> rwm
lxc.mount.entry: /dev/kfd dev/kfd none bind,optional,create=file
```

### References

- Ansible host config: `ansible/inventory/host_vars/n5pro/vars.yml`
- Ansible LXC GPU task: `ansible/roles/proxmox_guests/tasks/lxc-gpu-passthrough.yml`
- Ansible ROCm install: `ansible/roles/docker_host/tasks/main.yml`
- ROCm version defaults: `ansible/roles/docker_host/defaults/main.yml`
- Proxmox wiki: [PCI Passthrough](https://pve.proxmox.com/wiki/PCI_Passthrough)
- ROCm docs: [ROCm installation guide](https://rocm.docs.amd.com/projects/install-on-linux/en/latest/)
- Legacy setup scripts: <https://github.com/mutovkin/proxmox-gpu-setup-scripts> (no longer needed for host setup)

## Host metrics (telegraf, #186)

Until #186 this machine exported **zero** non-`vector_*` series. That was the
larger of the two gaps: 96 GB of RAM, twelve Zen 5 cores, the TrueNAS VM and the
GPU-sharing CT 201 all ran with no CPU, memory, load, uptime or thermal telemetry
whatsoever. It now runs a native, pinned telegraf
([`roles/telegraf_agent`](../ansible/roles/telegraf_agent/)) that remote-writes to
VictoriaMetrics on eq12_docker, stamped `host="n5pro"` — the fleet-wide
`host = inventory_hostname` convention from #178.

CT 201 (`n5pro_docker`) is **not** covered by this. It still has no `docker_*`
series of its own; a second docker-metrics collector is a separate decision.

**Collected:** `cpu` (per-core and total), `mem`, `swap`, `disk`, `diskio`,
`net`, `netstat`, `kernel`, `processes`, `system` (load/uptime), `zfs` (ARC
kstats from `/proc/spl/kstat/zfs`), `sensors` (below), `smart` (NVMe wear,
available spare, power-on hours, media errors — 14 `smart_device_*` series), and
RAPL package power (below). Interval 60 s. No fan input exists here at all; see
the negative result further down.

### Package power (RAPL, #194)

Two powercap domains, named from the sysfs `name` files and **never** from the
node indices: `intel-rapl:0` = `package-0` and `intel-rapl:0:0` = `core`. There
is **no `uncore` domain** here, unlike EQ12 — a panel or rule hard-wired to that
three-domain shape reads empty for this host. `max_energy_range_uj` is
65532610987 (65.5 kJ), which wraps roughly every 3 h at idle and every ~20 min
under load; the agent therefore exports `rapl_power_watts{domain=…}` in **watts,
converted and wrap-corrected at the source** by
`roles/telegraf_agent/files/rapl_power.sh`. Each sample is a **~1 s instantaneous
snapshot taken once per 60 s interval, not a 60 s average**.

**`core` is deliberately NOT exported: it covers CPU0 alone, not the package's
cores.** The discriminating test is *load placement*. A busy-loop pinned to CPU0
raises `core` whether the domain is a real all-core aggregate or only CPU0's
counter — both hypotheses predict the same rise, so that test settles nothing.
Put the load on cores the domain would see *only* if it were an aggregate.
Measured 2026-08-25, two independent runs, 6 s windows (run 2 in parentheses):

| placement | package | core |
| --------- | ------- | ---- |
| idle | 5.93 W (5.83) | 0.06 W (0.05) |
| busy-loop on CPU0 | 21.96 W (22.84) | 15.83 W (16.59) |
| busy-loop on CPU20 | 11.21 W (11.88) | 0.16 W (0.13) |
| busy-loop on CPU2+14+20 | 33.93 W (33.78) | 0.12 W (0.24) |
| idle again | 6.32 W (6.16) | 0.09 W (0.11) |

`core` stays flat at ~0.12 W while `package-0` climbs 28 W under a three-core
load containing no CPU0, and moves only when CPU0 itself is loaded. On this
Zen 5 board `intel-rapl:0:0` is one physical core of twelve (24 logical CPUs).

Two earlier readings of this domain were both wrong, in opposite directions, and
both came from evidence that could not have distinguished the hypotheses:

- An idle-time cross-check against the AMD core-energy MSRs found powercap
  `core` matching CPU0's `MSR_AMD_CORE_ENERGY_STATUS` to 0.06%. True, and
  uninformative — **at idle an aggregate approximates its busiest core**, so the
  match is what you would see either way.
- A single-core load test found `core` rising 0.04 → 11 W and concluded the
  domain was real and merely power-gated at idle. Also true, and also
  uninformative — that load ran on CPU0.

The lesson is not "measure more carefully"; both measurements were careful.
**An experiment that cannot distinguish between the hypotheses is not evidence,
however careful it looks.** Ask what result would falsify the alternative, then
design for that.

It is **dropped rather than relabelled** `domain="cpu0"`. One core out of twelve
answers no question anyone asks here, and a per-core series living under the
same metric name as `package-0` invites a sum that is always wrong. This is not
a fabricated zero — it is a real reading of the wrong thing, which is worse,
because it looks measured. If per-core power is ever genuinely wanted, that is a
deliberate feature with its own design.

Contrast **eq12**, where the same sysfs path and the same domain name pass this
same test (`core` tracks package to within 0.08 W at every placement) and are
exported — see [eq12.md](eq12.md).

**`amdgpu`'s `power1_average` / `power1_input` already come through the `sensors`
input**, so iGPU package draw is measured too — but it is **not additive** with
the RAPL package series: the iGPU sits inside the same SoC package, so summing
the two double-counts it.

**None of this is wall power.** RAPL excludes NVMe, fans, PSU conversion loss and
— on this machine specifically — the five drive bays and the whole NAS side of
the box, and there is no wall meter here. Grafana:
`Homelab / hosts / Host — n5pro (Minisforum N5 Pro, HX 370)` (uid
`host-n5pro`), Power row; liveness is
`obs-rapl-power-absent-n5pro`, on the domain count — plus
`obs-rapl-power-frozen-n5pro` (#206), which catches the case the count cannot:
`package-0` still delivered every 60 s while its firmware counter has stopped
advancing, i.e. a faithful and permanent 0 W. The script also exports the raw
counter as `rapl_energy_uj`, so `changes(rapl_energy_uj{host="n5pro"}[30m])`
answers "is this domain still advancing?" directly.

### Measured sensor surface

`hwmon` chips present: `acpitz`, `r8169_0_c500:00`, `nic1`, `nvme`, `k10temp`,
`spd5118` ×2, `amdgpu`. Enumerated 2026-08-24. Note the `hwmon` numbering has
gaps (hwmon3/4 absent) — never key anything on the index.

| Source | Readings |
| ------ | -------- |
| `k10temp-pci-00c3` | `Tctl` 39.75 °C — **one value, no per-core temps** (unlike EQ12's coretemp) |
| `spd5118-i2c-0-50` / `-51` | **DDR5 DIMM temperatures**, 36.5 °C each, `max` 55, `crit` 85 — two modules |
| `nic1-pci-c400` | PHY 44 °C, MAC 44 °C |
| `r8169_0_c500:00-mdio-0` | 38.5 °C, `max` 120 |
| `amdgpu-pci-c700` | edge temp 36 °C; `power1_average`/`power1_input` 7.07 W; `sclk` 600 MHz |
| `acpitz-acpi-0` | 20.0 °C |
| `nvme-pci-c200` | Composite 33.85 °C, `max` 89.85, `crit` 93.85 |

Nine `sensors_temp<N>_input` series reach the store, across all eight chips. As on
EQ12 the digit is part of the metric name (`sensors_temp1_input` ..), because
`remove_numbers = false` is set deliberately.

Two things worth carrying into any dashboard or alert built on this:

- **`k10temp` gives one `Tctl`, not per-core.** A panel written against EQ12's
  five `coretemp` readings shows empty for this host unless it handles both
  shapes. `Tctl` on AMD can also carry an offset, so nothing should put a
  threshold on it without a second source to check against.
- **`amdgpu` is the only host-side view of CT 201's GPU load.** `/dev/dri` is
  device-shared into the container for VAAPI, so iGPU edge temperature and
  package power are what that workload costs, measured from here.

`amdgpu`'s `vddgfx` and `vddnb` both read **0.000 V** — an unsupported reading,
not a measurement. They are dropped at the source by a `[inputs.sensors.tagdrop]`
filter, and every deploy asserts against telegraf's own output that they never
appear. Zero `vdd*` series exist in the store for this host, and that is
deliberate: a fabricated zero drags `min()` and `avg()` panels to the floor, which
this repo has been bitten by before.

### Fan speed: a definitive negative

**This board has no fan interface of any kind.** Not a tachometer, not even
binary on/off state — nothing. This negative still stands after the 2026-08-25
round of probing that overturned the equivalent finding on EQ12; the two hosts
genuinely differ, and the reason is below.

Direct enumeration, 2026-08-24: no `fan*_input` and no `pwm*` under
`/sys/class/hwmon/hwmon*/`, no fan-capable hwmon chip, no Super-I/O-class fan
driver loaded — `k10temp` is the only CPU-temp module (`amdgpu` and `spd5118` are
loaded hwmon modules too, but neither is a fan driver) — and, unlike EQ12, **no
ACPI fan objects at all**.

A deliberate probe followed, run through Ansible as an ad-hoc command rather than
by hand, with host snapshots taken first and `/etc/modules` left unchanged:

```bash
sensors-detect --auto    # MEASURED 2026-08-25
```

Its verdict, verbatim: **"Sorry, no sensors were detected."** The Super-I/O scan
surfaced one chip ID, **`0x5571`**, which the kernel does not recognise — and the
I²C scan found nothing beyond the `spd5118` DIMM pair that is already driven.

**The chip is very probably an ITE IT5571** (sometimes written IT5571VG). That
identification is not ours and not from a datasheet — ITE publishes none — but
from community reports on this exact machine (ServeTheHome, Level1Techs,
r/MINISFORUM, Unraid forums, late 2025 through 2026), which consistently show the
same unknown-ID symptom across Unraid, Proxmox and CachyOS. **The raw `0x5571` is
kept above deliberately**: that is what `sensors-detect` actually prints, and it
is what a future reader will grep for.

#### Why this is a harder negative than "no driver"

A missing driver is a problem someone could fix. This is worse than that.

Community EC RAM dumps on this machine read **mostly zeros** in the registers
where fan speed, temperature and PWM would live. The BIOS/EC handles fan control
**internally and never publishes the values**. So even a perfect, purpose-written
driver would read zeros — there is nothing on the other side of the register to
read. Forced IDs and out-of-tree `it87` builds have both been tried by others on
this hardware and produce **no usable RPM or PWM**.

That is the difference from EQ12, and it is why that host's answer flipped and
this one's did not. There, a chip was *identified* (ITE IT8613E), the stock
driver already supported a close sibling, and the registers held real values —
so a `force_id` binding worked. Here the chip is unsupported **and** the EC
publishes nothing to read. Two independent blockers, either one sufficient.

**RE-CHECK CONDITION — and note it is a VENDOR action, not a Linux one:** revisit
only if Minisforum ships a BIOS/EC update that publishes those registers, or
releases EC documentation. Do **not** go looking in the kernel tree, and do not
re-run `sensors-detect`; no amount of driver work reaches a register the EC never
fills. The command, the date and the verdict are recorded above.

So there is no fan signal to export and nothing pretends otherwise:
`telegraf_agent_acpi_fan_state` is `false` for this host, and the role deploys no
fan script to it. Unlike EQ12 there is not even binary on/off state here — no
ACPI fan objects at all, so there is nothing to collect in any form.

## NFS Architecture

Containers that need TrueNAS storage (Lyrion's music library, media) use Docker NFS volumes instead of `/etc/fstab` mounts. This is a deliberate choice to avoid a boot-order race condition:

1. **Dependency inversion** — The NFS mount is bound to the container's lifecycle, not the host boot sequence. Docker handles the mount when starting the container.
2. **Fail-safe booting** — If TrueNAS isn't ready when a container starts, the NFS mount fails and the container crashes immediately. This prevents Lyrion from booting against an empty directory and corrupting its database.
3. **Self-healing** — `restart: unless-stopped` causes Docker to continuously retry. Once TrueNAS finishes booting and exports the NFS share, the next restart succeeds.

> **Frigate is not one of these containers.** Its recordings live on local disk:
> `FRIGATE_RECORDINGS_DIR` resolves under `data_mount`
> (`roles/services/frigate/templates/env.j2`), which here is CT 201's own ZFS subvol.
> The compose comment claiming an NFS mount from TrueNAS was stale and was corrected in
> #91; moving recordings to TrueNAS would be a deliberate change to that variable plus a
> real mount, not a comment.

```text
┌─────────────────────────────────────────────────────────────┐
│  Proxmox Host (n5pro)                                       │
│                                                             │
│  vmbr2 — host-only bridge (no physical NIC)                 │
│  10.99.99.1/24 — host IP                                    │
│       │                    │                                │
│       ▼                    ▼                                │
│  VM 200 (TrueNAS)     CT 201 (Docker LXC)                   │
│  10.99.99.2            10.99.99.3                           │
│       │                     │                               │
│       │   NFS over vmbr2    │                               │
│       └────────────────────►│                               │
│                    Docker NFS volume driver                 │
│                             │                               │
│                             ▼                               │
│                   Lyrion container (/music:ro)              │
│                   Navidrome (/music/lossless,               │
│                              /music/compressed, both ro)    │
└─────────────────────────────────────────────────────────────┘
```

**Boot order:** TrueNAS (`order=1,up=180`) boots first; Proxmox then waits 180s
before starting the docker LXC (`order=2`), so TrueNAS has time to import ZFS and
export its NFS shares before the consumer starts. The `up=` delay lives on
TrueNAS, not the LXC — Proxmox applies a guest's `up=` delay *before starting the
next guest in order*, so a delay on the LXC would do nothing useful. As a
backstop for an unusually slow TrueNAS boot, the LXC also runs a
`lms-nfs-heal.service` oneshot that waits for NFS then re-ups the lms stack (#36).
Navidrome (#342) has its own copy, `navidrome-nfs-heal.service`, which waits until
BOTH of its exports are listed (exact path match on `showmount -e`) and re-ups the
navidrome stack. Its libraries are separate TrueNAS shares, `.../music/lossless` and
`.../music/compressed`, each exported read-only to `10.99.99.3/32` only, so CT 201 never
mounts the dataset root (that share goes to the Proxmox host for the workbench).

## Workbench CTs

A workbench is a throwaway, unprivileged CT you SSH into to run CLI tools
against NAS data, then delete. The pattern (#254) is one host_vars block, one
inventory line, a package list, and a teardown command.

**NFS reaches the CT by host bind mount, not by mounting inside it.** An
unprivileged CT cannot mount NFS, so the Proxmox host mounts the dataset
(`proxmox_nfs_mounts` in `host_vars/n5pro/vars.yml` → `mnt-nfs-music.mount`)
and the CT declares `bind_mounts` for it. Bind the dataset root once rather than
one subdirectory per bind: `rename()` cannot cross mount points, so two binds turn
every `mv` between them into a copy+delete through the CT (#256). Two consequences
shape the design:

- **Boot order is inverted here** — the NFS server is VM 200 on this host, so
  the `.mount` unit is never enabled. A **pre-start hookscript**
  (`local:snippets/nfs-bind-prestart.sh`, deployed by `proxmox_host`) starts it
  on demand and refuses `pct start` while the share is not a live mountpoint or
  a bind source is missing on it. LXC binds whatever is at the source when the
  CT starts; an empty directory would stay empty for the CT's life. Refusals
  measured 2026-09-02/04, each one seen to fire: NAS unreachable (`… is not
  mounted after 12s`, with the unit's `systemctl status` echoed), bind source
  missing on the share, `pct config` itself failing (a bogus vmid), and a symlink
  planted on the share (`ln -s /` — any Mapall writer could plant one, and LXC
  would bind host `/` through it). NAS back → mounts and starts. The role also
  pre-flights the script visibly before `pct start`, because the start task runs
  under `no_log` and would censor the refusal.
- **uid mapping is server-side.** CT root is host uid 100000; the library is
  owned by uid/gid 3000. The TrueNAS share for the dataset root is exported to
  the host's vmbr2 address with *Mapall* to the library owner, so every write
  lands as 3000:3000 (verified from the lms container's view). Inside the CT the
  files display as `nobody:nogroup` — that is the unmapped uid, not a fault.

`bind_mounts` is a separate key from `mounts` on purpose: `mounts` is
allocation-form and armed by the fresh-allocation restore gate, whose marker
would otherwise be touched *inside the NAS share*. Bind mounts and hookscripts
are `root@pam`-only in Proxmox, so the role applies them by `pct set` after
creation and before first start.

**Tools come from Homebrew, not only apt (#258).** A workbench records the
versions of the encoders it ran, so it wants upstream-current releases; on
2026-09-05 the 26.04 archive lagged ffmpeg by a major release (8.0.1 vs 9.0.1).
`roles/linuxbrew` installs Homebrew on Linux at its default prefix
(`/home/linuxbrew/.linuxbrew`, bottles only — any other prefix builds from
source) under a non-root `linuxbrew` user, installs the host's
`linuxbrew_packages`, purges the apt packages they replace
(`linuxbrew_replaces_apt_packages`, so there is ONE `ffmpeg` on the box), and
puts the prefix on PATH in `/etc/environment` — not only `profile.d`, because
`ssh host cmd`, rsync-over-ssh and Ansible tasks are non-login sessions that
never read `profile.d`. The prefix goes AFTER the system directories: its
dependency tree links 135 binaries that would otherwise shadow `mount`,
`findmnt`, `curl`, `python3` and friends (measured with the prefix first, when
Ansible's discovered interpreter silently moved to brew's python — so
`group_vars/workbench_hosts.yml` pins it to `/usr/bin/python3` regardless).
"A brew tool wins" comes from the purge of the apt duplicates instead, and the
role's verify step is the detector: every binary in `linuxbrew_verify_commands`
must resolve to the brew prefix from the session PATH, and
`brew list --formula --versions` must exit 0 through the root wrapper — that
command is the version record. Sudo's `secure_path` omits the prefix, so a
non-root user who sudoes loses the tools (workbenches connect as root).
Versions are deliberately unpinned (brew checks bottle sha256s itself) and a
deploy never moves them (`HOMEBREW_NO_INSTALL_UPGRADE`, on the role's install
only): `brew update && brew upgrade` is the operator's deliberate bump. The
purge of replaced apt packages is bounded by `apt-get -s purge`: anything apt
would remove outside the declared list refuses the run.

**Directories on the share are created from the CT** (`workbench_share_dirs`
in the workbench's host_vars, applied as post_tasks of the workbench play).
`lossless`, `compressed` and `originals` are plain directories inside the ONE
exported dataset, not datasets — a child dataset would be a separate
filesystem, need its own export and bind, and turn every move into a copy
(#256). Creation is gated on `findmnt` reporting the parent as a live `nfs`/`nfs4`
mount (under `timeout -s KILL`, as a hung hard mount would otherwise hang the
play): a `file:` on an unmounted path lands on the rootfs, which the next start
hides under the bind, and a local volume under `mounts` is a mountpoint too.
TrueNAS Mapall stamps them 3000:3000 regardless of who created them.

**Tool secrets are sourced env files** (`workbench_env_files` in the workbench's
host_vars, #260): values come from the host's encrypted `vault.yml`, the play
asserts each one non-empty and quote-free BY NAME, writes the file root:root
0600 with `diff: false`, single-quotes every value (the file is sourced by sh,
so spaces, parentheses and `$` survive), and proves it by sourcing it and
checking every key round-trips non-empty, rc only. No loop item carries a
value — `loop_control.label` hides nothing from a failure dump or a `-v` run —
so the tasks loop over indices and key names and read values via task `vars:`.

**Snapshots and the LMS hook (#262)** — what the music-cleanup tool on CT 202
may call before and after a write batch, and where the trust boundaries are:

- `mcl-snap create|list|destroy <batch-id>` (roles/mcl_snap): a wrapper over the
  TrueNAS JSON-RPC API with a key scoped to `SNAPSHOT_READ/WRITE/DELETE`
  (operator-created user, group, privilege `mcl-snap`, key `mcl-snap-ct202`;
  the key lives in `/etc/mcl/env` from the host's vault). Those roles are
  NAS-wide — measured: the key can query any snapshot and nothing else — so the
  wrapper is the scope: it only ever names `vault/media/music@mcl-<id>`, refuses
  malformed ids, duplicate creates and destroys of anything it did not create.
  Deploy verifies `list` and a refusal; a create/destroy round-trip was proven
  once by hand (`probe262`), not on every deploy.
- `mcl-lms stop|start|status` (roles/mcl_lms_hook): an SSH forced command as
  user `mcl-hook` on CT 201, sudoers holding exactly the three docker argv
  lines. CT 202 holds its own ed25519 key with CT 201's host key pinned in
  `/etc/mcl/known_hosts`; `restrict,command=` on the authorized key, so an
  empty command, `id`, or `"stop; id"` are all refused with rc 3 (the whole
  string is one verb). Rescan is not part of the hook: LMS runs
  `network_mode: host`, so its CLI on 192.168.30.15:9090 is reachable from
  CT 202 directly, unauthenticated as LMS ships it.

Recipe for a new workbench:

1. Copy the CT 202 block in `host_vars/n5pro/vars.yml` (new vmid, hostname,
   IP; keep `unprivileged: true`, `nesting: true`, the `hookscript` — the role
   refuses a `/mnt/nfs/` bind without it, and refuses `..`, spaces or glob
   characters in a bind value).
2. Add it to `workbench_hosts` in `inventory/hosts.yml` and create
   `host_vars/<name>/vars.yml` with `common_extra_packages`, `linuxbrew_packages`,
   `linuxbrew_verify_commands` (one per formula — the role refuses fewer),
   `linuxbrew_replaces_apt_packages` and `workbench_share_dirs`.
3. `task infra:hosts -- --limit n5pro`, then `task infra:guests -- --limit <name>`.

Retire it: delete the block and the inventory entry, then
`task infra:guest:destroy -- --limit n5pro -e vmid=<id> -e hostname=<name>`.
The playbook refuses while the block is still declared (the next `infra:hosts`
would recreate it) and when the hostname does not match the live config.

## VM/LXC Definitions

Defined in `ansible/inventory/host_vars/n5pro/vars.yml`:

| ID  | Type | Name          | Cores | RAM   | Storage                  | Notes                                                  |
| --- | ---- | ------------- | ----- | ----- | ------------------------ | ------------------------------------------------------ |
| 200 | VM   | truenas       | 4     | 24 GB | 64 GB boot                | UEFI/q35, SATA+NVMe PCI passthrough, dual NIC, boot=1 |
| 201 | CT   | n5pro-docker  | 8     | 24 GB | 64 GB root + 200 GB /data | Ubuntu 24.04, nesting, GPU, NFS, dual NIC, boot=2     |
| 202 | CT   | music-workbench | 4   | 4 GB  | 16 GB root                | Ubuntu 26.04, unprivileged, NFS via host bind mounts, onboot=0 (#254) |
