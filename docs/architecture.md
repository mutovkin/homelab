# Architecture

## Machine Topology

```ascii
                         LAN (192.168.x.x)
                    ┌───────────┴───────────┐
                    │                       │
            ┌───────┴───────┐       ┌───────┴───────┐
            │  Beelink EQ12 │       │ Minisforum N5 │
            │  Proxmox (pve)│       │Proxmox (n5pro)│
            │  16GB / N100  │       │ 96GB / AMD    │
            └───────┬───────┘       └───────┬───────┘
                    │                       │
        ┌───────────┼───────────┐       ┌───┼───────────┐
        │           │           │       │   │           │
   ┌────┴────┐ ┌────┴─────┐ ┌───┴───┐  ┌┴───┴──┐  ┌─────┴──────┐
   │ VM-100  │ │ CT-101   │ │CT-104 │  │VM-200 │  │ CT-201     │
   │ Home    │ │deb-docker│ │old NPM│  │TrueNAS│  │n5pro-docker│
   │Assistant│ │(Docker)  │ │stopped│  │       │  │(Docker)    │
   └─────────┘ └────┬─────┘ └───────┘  └───────┘  └────┬───────┘
                    │                                  │
    ┌───────┬───────┼───────┬──────┬──────┬──────┐     │
    │       │       │       │      │      │      │     ├──LMS
    │       │       │       │      │      │      │     ├──Navidrome
   PG    Obs    Vault    SearX  Joplin  Port  Watch    ├──Port
                                         + NPM (#331)
                                                       └──Watch
                                                  (planned #91: Immich, Frigate,
                                                   NextCloud, PG)
```

## Automation Layers

```ascii
┌──────────────────────────────────────────────────────────────┐
│  Layer 2: Docker Compose                                     │
│  Stacks in ansible/roles/services/<svc>/files/compose.yaml   │
│  Deployed by Ansible service roles                           │
├──────────────────────────────────────────────────────────────┤
│  Layer 1: Ansible                                            │
│  Proxmox host OS config + VM/LXC provisioning                │
│  Guest configuration (Docker) + service deployment           │
│  Defined in ansible/ (roles: proxmox_host, proxmox_guests,   │
│  docker_host, services/*)                                    │
└──────────────────────────────────────────────────────────────┘
```

### Orchestration

```bash
# Full deployment (single command):
task deploy:full
# Equivalent to: ansible-playbook ansible/playbooks/site.yml

# Or step by step:
task infra:hosts      # 1. Configure Proxmox OS + provision VMs/LXCs
task infra:guests     # 2. Configure guests (Docker, packages)
task deploy:services  # 3. Deploy compose stacks
task deploy:logagents # 4. Deploy the native Vector log shippers (#134)
```

Step 4 runs **last** on purpose: `roles/vector_agent` finishes by writing a marker
on the agent host and polling VictoriaLogs for it, and VictoriaLogs is deployed by
step 3.

## Docker Network Map

### EQ12 — CT 101 (deb-docker)

All Docker networks use 172.x.x.x subnets to avoid conflicts with the LAN (192.168.x.x).

| Service Stack | Network Name                  | Subnet        | Gateway    |
| ------------- | ----------------------------- | ------------- | ---------- |
| Observability | `observability_network`       | 172.20.0.0/24 | 172.20.0.1 |
| PostgreSQL    | `postgres_network`            | 172.21.0.0/24 | 172.21.0.1 |
| SearXNG       | `searxng_network`             | 172.22.0.0/24 | 172.22.0.1 |
| Portainer     | `portainer_network`           | 172.23.0.0/24 | 172.23.0.1 |
| Vaultwarden   | `vaultwarden_network`         | 172.24.0.0/24 | 172.24.0.1 |
| Watchtower    | `watchtower_network`          | 172.25.0.0/24 | 172.25.0.1 |
| Joplin        | `postgres_network` (shared)   | 172.21.0.0/24 | 172.21.0.1 |

### N5 Pro — CT 201 (n5pro-docker)

| Service Stack  | Network Name                | Subnet        | Gateway    |
| -------------- | --------------------------- | ------------- | ---------- |
| PostgreSQL     | `postgres_network`          | 172.21.0.0/24 | 172.21.0.1 |
| Portainer      | `portainer_network`         | 172.26.0.0/24 | 172.26.0.1 |
| Watchtower     | `watchtower_network`        | 172.27.0.0/24 | 172.27.0.1 |
| Frigate        | `frigate_network`           | 172.28.0.0/24 | 172.28.0.1 |
| NextCloud      | `nextcloud_network`         | 172.29.0.0/24 | 172.29.0.1 |
| Immich         | `immich_network`            | 172.31.0.0/24 | 172.31.0.1 |
| Navidrome      | `navidrome_network`         | 172.30.0.0/24 | 172.30.0.1 |
| ImmichFrame → Immich | `immich_network` (shared, external) | 172.31.0.0/24 | 172.31.0.1 |
| immich-stacker (+ its PostgreSQL) → Immich | `immich_network` (shared, external) | 172.31.0.0/24 | 172.31.0.1 |
| NextCloud → PG | `postgres_network` (shared) | 172.21.0.0/24 | 172.21.0.1 |

Immich deliberately does **not** attach to `postgres_network`: it runs its own
VectorChord-enabled `immich-postgres` sidecar on `immich_network` (#91), because the
shared server is vanilla `postgres:18` and Immich needs VectorChord loaded at server start, plus
superuser rights for its built-in dumps (its own instance runs PostgreSQL 19).

Portainer, Watchtower, LMS, Navidrome (#342), Immich (#368), ImmichFrame (#384) and immich-stacker (#370) are deployed today (#91 tracks the rest).
LMS has no docker network (`network_mode: host`). `postgres_network`'s subnet is
hardcoded in the postgresql role — the same literal value on either host
(separate NAT'd bridges). 172.30.0.0/24 went to Navidrome (#342), so the 172.26–172.31
n5pro range is full; the fleet map in `host_vars/n5pro_docker/vars.yml` says how to pick the next one.
Auto-allocation pool on this host: `172.18.0.0/15` (#84; docker0 draws from it).
eq12's pool is still the group default `172.20.0.0/14` — moving it is #126.

## Cross-Host Communication

- **Method**: Direct LAN (both machines on the same 192.168.x.x network)
- **Use cases**:
  - Centralized monitoring: Telegraf on N5 Pro → VictoriaMetrics on EQ12 (or vice versa)
  - Centralized **logs** (#134): a native Vector shipper on `eq12`, `n5pro` and
    `n5pro_docker` writes to VictoriaLogs on `192.168.25.15:9428` over the LAN,
    HTTP + basic auth. No new listening port on any host; `:9428` was already
    reachable from the LAN. Records are labelled with the **Ansible inventory
    name** (`eq12`, not `pve`) — see
    [`roles/vector_agent`](../ansible/roles/vector_agent/README.md).
  - NFS: N5 Pro Docker LXC → TrueNAS VM for the LMS and Navidrome music libraries today, and for other
    media if a stack that needs it lands. **Not** Frigate recordings:
    `FRIGATE_RECORDINGS_DIR` resolves under `data_mount`
    (`roles/services/frigate/templates/env.j2`), which on n5pro_docker is CT 201's local
    ZFS subvol — the "NFS from TrueNAS" claim in the compose file was never true and was
    corrected in #91
- **Configuration**: LAN IPs templated into `.env` files by Ansible using inventory variables

### LAN Address Ranges

| Range | Role | Notes |
| ----- | ---- | ----- |
| 192.168.25.0/24 | EQ12 infrastructure | `pve` .5, deb-docker (CT 101) .15 (also NPM since #331), old NPM CT 104 .20 (stopped standby) |
| 192.168.30.0/24 | N5 Pro infrastructure | `n5pro` .5, n5pro-docker (CT 201) .15, music-workbench (CT 202) .16 |
| 192.168.48.0/24 | Operator workstations | Static/infra range, **not** a DHCP pool. Permanent grant in every scoped nftables allowlist (postgres/portainer/vaultwarden) and in PostgreSQL's `pg_hba.conf`, so an operator can reach the admin surfaces directly (#79, #114). |

## GPU Device Passthrough (N5 Pro)

The N5 Pro Docker LXC (CT-201) has `/dev/dri` device passthrough configured via the
`proxmox_guests` role. The passthrough is live today; its intended VAAPI consumers are
both still planned (#91) — nothing currently deployed on CT-201 uses it:

- **Frigate** (planned): Hardware video decoding of camera streams
- **Immich** (#368): Video transcoding (VAAPI) and ML inference (ROCm) acceleration

This is device sharing (not full PCI passthrough), configured via LXC config entries:

```text
lxc.cgroup2.devices.allow: c 226:* rwm
lxc.mount.entry: /dev/dri dev/dri none bind,optional,create=dir
```

The TrueNAS VM (VM-200) has full PCI passthrough of the JMicron SATA controller
for direct access to 5× 26TB HDDs.

## Service Placement

| Host   | Docker Host           | Services                                                                       |
| ------ | --------------------- | ------------------------------------------------------------------------------ |
| EQ12   | CT 101 (deb-docker)   | PostgreSQL, Observability, Vaultwarden, SearXNG, Joplin, Portainer, Watchtower |
| N5 Pro | CT 201 (n5pro-docker) | LMS, Navidrome, Immich, ImmichFrame, immich-stacker, Portainer, Watchtower (planned #91: PostgreSQL, Frigate, NextCloud) |

Service placement is configured via `ansible/inventory/host_vars/*/vars.yml` — the
`services` list variable controls which compose stacks deploy to which Docker host.

## Port Reference

### EQ12

| Port  | Service                    |
| ----- | -------------------------- |
| 3000  | Grafana                    |
| 5432  | PostgreSQL                 |
| 8086  | Vaultwarden                |
| 8089  | VictoriaMetrics (InfluxDB) |
| 8428  | VictoriaMetrics (HTTP API) |
| 9000  | Portainer (nftables allowlist) |
| 9428  | VictoriaLogs (HTTP API)    |
| 10080 | pgAdmin                    |
| 18080 | SearXNG                    |
| 22300 | Joplin                     |

### N5 Pro

Deployed today (LMS runs on `network_mode: host`, so its ports are bound directly
on CT-201):

| Port          | Service                        |
| ------------- | ------------------------------ |
| 3483 tcp+udp  | LMS (Slimproto control + discovery) |
| 4533          | Navidrome (nftables allowlist; NPM admitted only once an admin exists) |
| 8087          | ImmichFrame (nftables allowlist: reverse proxy + operator subnet) |
| 9000          | Portainer (nftables allowlist) |
| 9001          | LMS (web UI)                   |
| 9090          | LMS (CLI / JSON-RPC)           |

Planned (#91) — not currently listening:

| Port | Service           |
| ---- | ----------------- |
| 2283 | Immich            |
| 5000 | Frigate (Web UI)  |
| 5432 | PostgreSQL        |
| 8080 | NextCloud         |
| 8554 | Frigate (RTSP)    |
| 8555 | Frigate (WebRTC)  |
