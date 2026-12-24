# PostgreSQL Database Server

## Description

[PostgreSQL](https://www.postgresql.org/) is a powerful, open-source object-relational database system. This setup includes [PostgreSQL 18](https://www.postgresql.org/docs/18/index.html) with [pgAdmin](https://www.pgadmin.org/) 4 as a web-based administration interface. PostgreSQL serves as the central database for multiple services in the homelab including Joplin Server and other applications requiring reliable data storage.

Key features:

- ACID-compliant relational database
- Advanced SQL features and extensibility
- Multi-version concurrency control (MVCC)
- Full-text search capabilities
- JSON and JSONB data types
- Robust backup and recovery tools
- pgAdmin web interface for database management

## Configuration ownership

All bind-mounted directories and config files are created and deployed by this role
(`tasks/main.yml`) — edit them in the repo, never on the host (#78):

| Repo path | Host path (mounted into the container) | Paired action on change |
| --------- | -------------------------------------- | ----------------------- |
| `files/config/postgresql.conf` | `/data/postgresql/config/postgresql.conf` | restarts `postgres` (client-visible outage) |
| `templates/pg_hba.conf.j2` | `/data/postgresql/config/pg_hba.conf` | restarts `postgres` (client-visible outage) |
| `files/config/pgadmin/servers.json` | `/data/postgresql/config/pgadmin/servers.json` | none — imported only on first pgAdmin launch (fresh `/var/lib/pgadmin`) or with `PGADMIN_REPLACE_SERVERS_ON_STARTUP=True` (not set); on an initialized install, change servers in the UI |
| `templates/01-init-databases.sql.j2` | `/data/postgresql/init-scripts/01-init-databases.sql` | none — init scripts run only on a fresh initdb |

`postgresql.conf` sets `hba_file = '/etc/postgresql/pg_hba.conf'` so the mounted
`pg_hba.conf` is actually read (without it PostgreSQL falls back to the copy in
`$PGDATA` and the mount is silently ignored). The restart is the conservative blanket
action: several `postgresql.conf` params are restart-only and the initial `hba_file`
cutover needs one. A `pg_hba.conf` content edit on its own would strictly only need a
reload — a possible future refinement.

The restart only ever bounces a container that already existed before the run. On a
fresh host `compose up` creates `postgres` from the configs deployed by this role, and
restarting it seconds later would race the entrypoint's `initdb`, leaving a cluster
that skips `/docker-entrypoint-initdb.d` forever.

The init script is a template rendering `vault_joplin_postgres_password` from
`ansible/inventory/host_vars/eq12_docker/vault.yml`; it is written `999:999` mode
`0600` so the credential is not world-readable on the host, and is deployed with
`diff: false` so a `--diff` run never prints it.

`config/` is excluded from the deploy-dir rsync payload — the configs go straight to
their container mount paths, so a second copy under `/data/deploy/postgresql/` would
just be decorative drift.

## Network exposure (#79)

Compose publishes `5432` (PostgreSQL) and `10080` (pgAdmin) on the host, so both were
reachable from the whole LAN — and, because the LXC has a LAN-routable ULA (`fd…`,
`scope global` in `ip addr`), over IPv6 too. The ports stay published (Nginx Proxy
Manager runs in a *separate* LXC, CT 104, so a `127.0.0.1:` bind is not an option);
reachability is scoped by a host firewall instead.

**Why PREROUTING and not `hook input`.** Docker DNATs published ports in `PREROUTING`
(its `dstnat` chain, priority `-100`). DNAT'd flows are rewritten to the container IP and
take FORWARD — an input-hook chain (the `nut` role's convention) never sees them; only
residual `docker-proxy` traffic reaches INPUT (still on the original port). PREROUTING
before `dstnat` (`-100`) is the one place both paths are visible on the original dport,
so this table hooks `prerouting` at priority `-150`.

**Fail-open by construction** (see
`docs/solutions/conventions/scoped-nftables-on-live-host.md`): a single-purpose table
(`inet postgres_fw`) with `policy accept`; the first rule is terminal for every **TCP**
packet not aimed at the two published ports (nft gives it an implicit `l4proto tcp`
dependency, so non-TCP traffic falls through to the policy accept instead — fail-open
either way); only those ports are ever dropped; unloading the table (`ExecStop`, a stray
flush) leaves the ports **open**, never the host unreachable. The ruleset is validated
with `nft -c -f` at template time before it is written.

Since #114 the table is built by the **shared `nft_scoped_fw` role**, which this role
includes with `nft_fw_name: postgres`, the per-port allowlist, `scope_guard: host_addr`
(plus `lan_iface` and `drop_ipv6`). The artifacts it owns:

| Artifact | Purpose |
| -------- | ------- |
| `roles/nft_scoped_fw/templates/scoped-firewall.nft.j2` | ruleset → `/etc/nftables.d/postgres-firewall.nft` |
| `roles/nft_scoped_fw/templates/scoped-firewall.service.j2` | oneshot unit → `/etc/systemd/system/postgres-firewall.service` (`RemainAfterExit`, `PartOf=nftables.service`, loads at boot before `docker.service`, ordering only) |
| `roles/nft_scoped_fw/tasks/main.yml` probe → reload → verify | converge the *loaded* table, not just the files on disk (see below) |

**Keeping the table actually loaded.** `/etc/nftables.conf` opens with `flush ruleset`,
so any restart of the enabled `nftables.service` — an unattended-upgrades package upgrade,
say — silently deletes `inet postgres_fw`. `RemainAfterExit` means our unit still reports
`active`, so `state: started` would happily no-op over a wiped firewall. Two mechanisms
close that: the unit's `PartOf=nftables.service` (an `nftables.service` restart propagates
here and, via `After=`, re-applies the table after the flush), and a probe/reload/verify
sequence in the role — a read-only `nft list table inet postgres_fw` probe
(`check_mode: false`), a reload that fires when either template changed **or** the probe
found no table, and a final verify that fails the play unless the loaded table contains
its `drop` verdict. A green play therefore means a loaded firewall, and steady state is
still idempotent (probe ok → reload skipped → verify ok, `changed=0`). `ExecStop` is
best-effort (`-`) so an already-absent table cannot fail the stop half of a restart.

The allowlist comes from the **`postgres_firewall` host_vars dict** — deliberately with
no role defaults, so a host that deploys this role without defining it fails loudly
rather than silently deploying unprotected:

```yaml
postgres_firewall:
  host_addr: 192.168.25.15
  lan_iface: eth0  # the LXC's LAN-facing interface (docker bridges are br-*/docker0)
  ports:
    5432:
      - 192.168.48.0/24   # operator workstation subnet
    10080:
      - 192.168.25.20/32  # NPM LXC (CT 104)
      - 192.168.48.0/24   # operator workstation subnet
```

The allowlist is **per port** (#114): NPM reverse-proxies pgAdmin's `10080` and has no
business speaking the PostgreSQL wire protocol, so it is not on `5432`.

The shared role asserts it *structurally* rather than against a blocklist of wildcard
spellings (which would wave through `192.168.0.0/0`, `0/0`, `0.0.0.00/0`): the mapping
must be non-empty, keys integer ports, every source list non-empty and every entry an
IPv4 CIDR with a `/1`–`/32` prefix. It also requires `host_addr` to be one of the host's
real IPv4 addresses — a drifted value would silently no-op the entire filter, since every
packet would exit at the `ip daddr != host_addr accept` rule.

Always allowed regardless of the allowlist: loopback (`iif lo`, `127.0.0.1`) and the
docker bridge ranges `172.16.0.0/12` (a container reaching a published port via the host
address — hairpin). That hairpin accept is interface-scoped
(`iifname != "{{ lan_iface }}"`): real hairpin traffic arrives on a docker bridge, never
on the LAN interface, so a LAN packet with a **forged** `172.16/12` source cannot use it
to skip the allowlist. Because `br_netfilter` is on, bridged container↔container frames
traverse this hook too, so the rules are scoped by destination address: anything not
addressed to `host_addr` (e.g. joplin → postgres on `172.21.0.0/24`) exits early and is
untouched. There is no IPv6 allowlist, so IPv6 traffic to these two ports is dropped
wholesale; add `ip6 saddr` accepts above that rule if an IPv6 client is ever needed.

**Authentication posture** (defense in depth, kept in parity with the allowlist):

- `local all all peer` on the Unix socket — a root `docker exec` shell no longer gets a
  passwordless superuser session. Admin and backup sessions must run as the postgres OS
  user: `docker exec -u postgres postgres psql …`, `docker exec -u postgres postgres
  pg_dumpall …`. First-boot `initdb` is unaffected (the image entrypoint already runs
  its socket `psql` as uid 999).
- **Anything probing the socket must run as `postgres` too.** `pg_isready`'s `PQping`
  ignores the auth outcome, so it exits 0 either way — but a probe running as root logs
  a `FATAL: Peer authentication failed` line on *every* attempt. With a 30s healthcheck
  that is ~2900 FATALs/day of pure noise in the server log. Hence the compose healthcheck
  is `gosu postgres pg_isready` (gosu ships in the official image) and the role's
  readiness gate passes `user: postgres` to `docker_container_exec`.
- TCP is `scram-sha-256` everywhere. The old `0.0.0.0/0` catch-all is gone; LAN entries
  are **generated** from `postgres_firewall.ports[5432]` by `templates/pg_hba.conf.j2`
  (#114), so the firewall and `pg_hba.conf` cannot drift. Adding a new off-host consumer
  is a one-line edit to that list in host_vars; nothing else.
- `listen_addresses = '*'` stays. Inside the container it binds only the container's own
  interfaces (loopback + its `172.21.0.0/24` address); a narrower value would hardcode a
  dynamic bridge IP. Exposure is controlled at the publish + nftables layer, not here.

**`PGLADMIN_CONFIG_SERVER_MODE: 'False'` was removed, not corrected.** The variable was
misspelled (`PGL…`) and therefore inert, so live pgAdmin has always run in its default
`SERVER_MODE=True` — login required. Fixing the spelling would have switched it to
desktop mode and *removed* authentication from a LAN-reachable UI, the opposite of what
this change is for. Deleting the line freezes the correct live behavior.

**`PGADMIN_LISTEN_PORT: 8080` is load-bearing under `no-new-privileges`.** `dpage/pgadmin4`
runs as non-root uid 5050 and reaches the default port 80 only through a file capability
(`cap_net_bind_service` on `/usr/local/bin/python3-cap`). `no_new_privs` makes the kernel
ignore file capabilities at `execve`, and the image's entrypoint reacts by dropping to the
un-capped interpreter and — *only if `PGADMIN_LISTEN_PORT` is unset* — defaulting itself to
8080. Left unset, the container's listen port would silently depend on whether nnp is
applied, while the publish and the healthcheck stayed pinned to `:80`: `Up (unhealthy)`,
no restart (`unless-stopped` ignores unhealthy) and a green deploy. Pinning it makes the
port deterministic under either security context. The HOST port is unchanged (`10080`), so
NPM's upstream and `postgres_firewall.ports` need no edit — but the role now probes
`http://localhost:10080/misc/ping` after every deploy so a broken publish/listen mapping
fails the play instead of reporting green.

**Deliberately deferred:** fronting pgAdmin with NPM/TLS. `10080` is still plaintext
HTTP, now reachable only from the allowlisted sources.

### Standalone (non-Ansible) use

Place the config files yourself before `docker compose up` (paths below are relative to
this role directory, `ansible/roles/services/postgresql/`):

```bash
sudo mkdir -p /data/postgresql/{data,config/pgadmin,init-scripts}
sudo cp files/config/postgresql.conf /data/postgresql/config/
sudo cp files/config/pgadmin/servers.json /data/postgresql/config/pgadmin/
# pg_hba.conf is a template (its LAN entries come from the firewall allowlist):
# render templates/pg_hba.conf.j2 with your own client CIDRs, then:
#   sudo install -m 0644 pg_hba.conf /data/postgresql/config/
# render templates/01-init-databases.sql.j2 with your own password, then:
#   sudo install -o 999 -g 999 -m 0600 01-init-databases.sql /data/postgresql/init-scripts/

# pgAdmin writes as UID 5050 and crash-loops if Docker auto-creates this root-owned
sudo mkdir -p /data/postgresql/pgadmin
sudo chown 5050:5050 /data/postgresql/pgadmin
```

Standalone use also needs a `.env` next to `compose.yaml` supplying `POSTGRES_PASSWORD`,
`PGADMIN_EMAIL`, `PGADMIN_PASSWORD` and `TIMEZONE` (Ansible templates it from
`templates/env.j2`), plus the pre-created external `postgres_network` — see the comment
at the bottom of `files/compose.yaml`.

Standalone use gets **no firewall**: the `postgres_fw` nftables table and its systemd
unit are deployed by this role only. Published `5432`/`10080` are then reachable from
the whole network — restrict them yourself (see [Network exposure](#network-exposure-79))
before exposing the host.

## Important Notes

- **PostgreSQL data**: UID 999 (postgres user in container)
- **pgAdmin data**: UID 5050 (pgadmin user in container)
- **Config files**: Read-only mounts, owned by root (exception: the rendered init script
  is `999:999` mode `0600` — it carries a real credential)
- **Init scripts**: Executed only on first database initialization

Ensure adequate disk space as databases can grow significantly over time. The backup
directory needs room for the operator-taken dumps described in the bump log below —
this role has **no automated backup** of its own (#283); joplin's role backs up only
its own database.

## Bump log

`postgres:18` and `dpage/pgadmin4:9` both float. The postgres container carries
`watchtower.enable=true` **and** `watchtower.monitor-only=true` (see the comment in
`files/compose.yaml`): a new 18.x minor is reported but never applied unattended, because
this is the primary database for every other stack. Adoption is a deliberate
`task deploy:service -- --limit eq12_docker --tags postgresql`, which is where the shared
`_deploy` role's `pull: always` does the update. pgAdmin's posture is different and
deliberate — `enable` only, so watchtower auto-updates it at 04:30.

Nothing else records what this container actually runs. This table is that record — it
covers **postgres only**; pgAdmin floats on the auto-update posture and its version is
deliberately unrecorded. Same convention as `roles/services/watchtower/README.md`.

**Before the next bump, five checks in this order.**

1. **Take the `pg_dumpall` the compose file mandates (#83), and verify it before
   compressing** (#147): the completion marker for `pg_dumpall` is
   `-- PostgreSQL database cluster dump complete`, it is tool-specific, and PG18 can write
   `\unrestrict` *after* it — grep a bounded tail region, never assert it is the last line.
   Then `gzip -1` and `gzip -t`. The role does **not** do this for you (#283). Marker and
   slicing detail:
   [pg18-restrict-slicing-silent-green-restore-drill.md](../../../../docs/solutions/integration-issues/pg18-restrict-slicing-silent-green-restore-drill.md).
2. **Resolve the notified digest to a VERSION.** A moved tag is not a new PostgreSQL
   release; official images are rebuilt for base-layer patches under the same version tags.
   And check first that the linux/amd64 config digest moved at all: #296's notified digest
   was an index-only repush over the running image, and adopting it would (by inference — the
   registry moved before it could be tested) have recreated the database for nothing. Recipe:
   [watchtower-notification-is-a-trigger-not-a-manifest.md](../../../../docs/solutions/integration-issues/watchtower-notification-is-a-trigger-not-a-manifest.md#a-new-index-digest-is-not-a-new-image-296-2026-10-08).
3. **Record object counts on both sides of the apply.** "The database is there" is not a
   verification — tables/indexes per database plus a row count in the real application
   database is — the lesson of the restore drill linked in step 1, which measured a
   "successful" restore that left a database with the right owner and zero tables.
4. **Check the collation version, because object counts are structurally blind to the one
   thing a base-image REBUILD can break.** A rebuild changes base OS packages, and a glibc
   bump can silently change collation ordering, which invalidates every text index in the
   cluster. Under that failure `pg_isready` passes, the healthcheck passes, clients connect,
   and the table/index counts are **exactly identical** — every check in step 3 goes green
   over a corrupted database. The check that does see it:

   ```sql
   -- must return 0. NOTE the NOT NULL: template0 always has a NULL datcollversion,
   -- so the obvious `IS DISTINCT FROM` query alone reports template0 on a HEALTHY
   -- cluster (verified 2026-09-20) — a guard that cries wolf every run gets ignored.
   SELECT count(*) FROM pg_database
    WHERE datcollversion IS NOT NULL
      AND datcollversion IS DISTINCT FROM pg_database_collation_actual_version(oid);
   ```

   A real mismatch is repaired with `ALTER DATABASE … REFRESH COLLATION VERSION` **plus a
   `REINDEX`** — the refresh alone only silences the warning and leaves the indexes wrong.
5. **Read the server's own log, which is NOT `docker logs`.** `logging_collector` is `on`, so
   `docker logs postgres` stops after five lines at
   `redirecting log output to logging collector process`. The real channel is
   `/data/postgresql/data/18/docker/log/postgresql-<date>.log` on the host
   (`SHOW data_directory` → `/var/lib/postgresql/18/docker`, `SHOW log_directory` → `log`),
   and a collation mismatch, checksum failure or corrupt index reports **there and nowhere
   else**. Vector does not tail it either (#285), so "no complaints" is otherwise absence of
   evidence, not evidence of absence. Grep it for `WARNING|ERROR|FATAL|PANIC|collation` over
   the window after the restart.

| Date | From → To | Notes |
| ---- | --------- | ----- |
| 2026-09-20 | postgres **18.6 → 18.6** — a REBUILD, not a minor bump (#282) | Watchtower reported `postgres:18` `86c951e05bf5`. That digest also carries the tags **`18.6`**, `18.6-trixie`, `18`, `18-trixie`, `trixie` and `latest`, and the server reports `18.6 (Debian 18.6-1.pgdg13+2)` **both before and after** — identical down to the pgdg package revision. The image was rebuilt 2026-09-19 (old image built 2026-08-25); the delta is base-layer patching, so there are no PostgreSQL release notes to review and no catalog change to fear. Registry had not drifted: notified digest == local tag == registry digest at 19:25Z and again at 19:27Z immediately before the apply. **Backup:** `pg_dumpall` taken 19:26Z to `/data/backups/pg_dumpall-pre-282-20260920T192622Z.sql`, 681,333,481 bytes, completion marker found in the bounded tail region and `CREATE DATABASE joplin` present; then `gzip -1` → 332,619,044 bytes, `gzip -t` OK, and the marker re-read *through* the gzip. **Verified 19:29–19:31Z:** `pg_isready` accepting connections, container `healthy`, `SHOW hba_file` still `/etc/postgresql/pg_hba.conf` (the mounted file — the #78 wiring survived the recreate), and object counts **identical across the apply** — joplin 95 tables / 259 indexes, postgres 68/163, template1 68/163, joplin `users`=2 `items`=1046. **Record the query with the numbers, because the obvious alternative disagrees:** these come from `SELECT count(*) FROM pg_class WHERE relkind='r'` / `relkind='i'`, which counts TOAST indexes; `pg_indexes` returns 206/124/124 for the same cluster. Re-run the same query at the next bump or the difference reads as a 53-index regression that never happened. **Collation checked too** (step 4 above — the check object counts cannot make): `datcollversion` equals `pg_database_collation_actual_version()` on joplin, postgres and template1 (all `2.41`), zero mismatches under the NOT NULL form, against `Debian GLIBC 2.41-12+deb13u4` in the new image — so the rebuild did not move glibc's collation and the text indexes are sound. **Server log read, not just `docker logs`** (step 5): `postgresql-2026-09-20_192934.log`, 22 lines, no `WARNING`/`ERROR`/`FATAL`/`PANIC`/collation entry attributable to the restart — the five that do appear are later artefacts of review probing (peer-auth failures as root, one malformed query), which incidentally proves the file is the live sink. `joplin-server` was **not** recreated (same container id `db9a435452d1`), stayed `healthy` and reconnected on its own — it held live backends in `pg_stat_activity` after the recreate (an instantaneous count, so treat it as "reconnected", not as a reproducible figure). pgAdmin answered `200` on `/misc/ping` at `:10080`. **One recreate that was NOT caused by this bump:** `pgadmin4` came up with a new container id on the *same* image `c332c5f6dfba` — it is `enable`-only, watchtower had created it at the 04:30 session on 09-18, and `compose up` recreates any container watchtower last created. That is the documented gotcha, not a side effect of the postgres image change; do not read it as one next time. **Rollback:** `4ef4dbc939d6` is still on the host but **dangling and unreferenced** (`containers=0`, `RepoDigests=[]`), so the next `docker_prune` (#276/#281) reaps it — and being a rebuild there is **no pullable tag to fall back to**: `postgres:18.6` now resolves to the NEW image `86c951e05bf5` and no `18.5` tag exists at all. The image-side rollback is the local image ID until it is pruned (gap filed as #284); the **verified dump above is the durable fallback**, which for a database is the one that matters. |
| 2026-10-08 | postgres **18.6 → 18.6** — a REBUILD again, and the notified digest was a no-op (#296) | Watchtower reported `postgres:18` `5a5a84b19854`. **That image was byte-identical to the one running for amd64:** its amd64 manifest `0377e72c5289` and config `662db3da228c` are exactly those of the running `86c951e05bf5`, with the same `Created` (2026-09-19T00:36:15Z) — only the multi-arch INDEX had been re-pushed (diffed entry by entry, only the `linux/riscv64` entry and its attestation manifest changed). On the containerd image store a container's `.Image` is the index digest, so watchtower reports an index-only repush as "new image" even when nothing for our platform moved. By the deploy the registry had moved again to `74935e722416` — a real base-layer rebuild (amd64 config `29754c7520f4`, built 2026-10-06) still at `PG_VERSION=18.6-1.pgdg13+2` — and that is what landed. Resolved at 03:24Z and re-checked at 03:32Z immediately before the apply. **Backup:** `pg_dumpall` taken 03:33Z to `/data/backups/pg_dumpall-pre-296-20261008T033304Z.sql`, 707,722,404 bytes, completion marker found in the bounded 4 KiB tail region and `CREATE DATABASE joplin` present; `gzip -1` → 345,339,828 bytes, `gzip -t` OK, marker re-read through the gzip. **Verified 03:36Z** (container recreated 03:34:10Z): `pg_isready` accepting; server `PostgreSQL 18.6 (Debian 18.6-1.pgdg13+2)`; `SHOW hba_file` still `/etc/postgresql/pg_hba.conf`. Object counts (same `pg_class` `relkind` query as the 09-20 row) **identical before (03:26Z) and after**: joplin 95 tables / 259 indexes, postgres 68/163, template1 68/163, joplin `users`=2 `items`=1046. **Collation:** 0 mismatches under the NOT NULL form, all three databases `2.41`, new image `Debian GLIBC 2.41-12+deb13u4` — the rebuild did not move glibc. **Server log** `postgresql-2026-10-08_033411.log`: 7 lines, the one `FATAL: role "root" does not exist` is this verification's own `pg_isready` run as root — run probes with `-u postgres`. `joplin-server` not recreated (same id `db9a435452d1`), `healthy`, 2 backends on `joplin`. `pgadmin4` not recreated either (registry == local `c332c5f6dfba`, compose-created container). Rollback: superseded `86c951e05bf5` is dangling on the host until the next prune and, being a rebuild, has no version TAG that still points at it (#284) — but it remained pullable BY DIGEST (`postgres@sha256:86c951e05bf5…`, manifest and config intact, checked 2026-10-08), which upstream does not guarantee to keep. The verified dump above is the durable fallback. |
| 2026-11-02 | postgres **18.6 → 18.6**, a REBUILD with a real amd64 change this time (#310) | Watchtower reported `postgres:18` `1267c7e692de`. **The registry had moved again** by the time of the apply, to `3a4264520e12` (pushed 10-31 22:08Z), and that is what landed. It carries `18.6`, `18.6-trixie`, `18`, `18-trixie`, `trixie` and `latest`. Upstream has no `REL_18_7`. Unlike #296, the linux/amd64 manifest **did** move (`885953109528 → f4b419e350fd`), so this is a base-layer rebuild worth adopting, not an index-only repush. **The five checks, in order:** (1) `pg_dumpall` as `docker exec -u postgres` (as root it fails peer auth and leaves a 0-byte file) to `/data/backups/pg_dumpall-pre-310-20261102T075705Z.sql`, 746,048,492 bytes. The cluster completion marker was found in the last 4 KiB and `CREATE DATABASE joplin` was present. It was then compressed with `gzip -1` to 363,812,497 bytes, `gzip -t` passed, and the marker was re-read through the gzip. (2) Version resolution is as above. (3) Object counts by `pg_class` `relkind` (the same query as #282) were **identical before and after**: joplin 95 tables / 259 indexes, postgres 68/163, template1 68/163, joplin `users`=2 `items`=1046. (4) Collation: zero mismatches under the NOT NULL form both sides, all `2.41`, against `Debian GLIBC 2.41-12+deb13u4`, so glibc did not move. (5) Server log `postgresql-2026-11-02_080006.log` had **0** `WARNING|ERROR|FATAL|PANIC|collation` lines. `SHOW hba_file` still reports `/etc/postgresql/pg_hba.conf`. The server reports `18.6 (Debian 18.6-1.pgdg13+2)`, the same pgdg revision. pgAdmin was recreated on the same image (`3591b3d02910`) because watchtower last created it on 10-30. That is the documented compose-up gotcha, not this bump. **Rollback:** the superseded local image was already gone after the apply, and being a rebuild it has no pullable tag (#284). **The verified dump above is the fallback.** |
| 2026-11-06 | postgres **18.6 → 18.6**, a REBUILD with a real amd64 change (#314) | Watchtower reported `postgres:18` `6d732ddbc9cc`. At 05:03Z the registry index was `bd5dfa494a5a` (tagged `18.6`, `18.6-trixie`, `18`, `18-trixie`, `trixie`, `latest`), and that is what landed. **The notified index differed only by a non-amd64 repush:** its linux/amd64 manifest `e923a22ac074` is the registry's current one, the #296 shape. Against the running image the amd64 manifest **did** move (`f4b419e350fd → e923a22ac074`), so this is a base-layer rebuild worth adopting. Upstream has no 18.7. **The five checks, in order:** (1) `pg_dumpall` as `docker exec -u postgres` to `/data/backups/pg_dumpall-pre-314-20261106T050414Z.sql`, 751,953,600 bytes. The cluster completion marker was in the last 4 KiB and `CREATE DATABASE joplin` was present. It was compressed with `gzip -1` to 366,657,939 bytes, `gzip -t` passed, and the marker was re-read through the gzip. (2) Version resolution is as above. (3) Object counts (`pg_class` relkind `r`/`i`) were **identical before and after**: joplin 95 tables / 259 indexes, postgres 68/163, template1 68/163, joplin `users`=2 `items`=1046. (4) Collation: 0 mismatches under the NOT NULL form both sides; glibc still `2.41-12+deb13u4`. (5) Server log `postgresql-2026-11-06_050605.log` has exactly one match, `FATAL: role "root" does not exist` at 05:08:26, which is the operator's own `pg_isready` run as root, not the server (#296 already said: run probes with `-u postgres`). `SHOW hba_file` → `/etc/postgresql/pg_hba.conf`; server `18.6 (Debian 18.6-1.pgdg13+2)`, same pgdg revision. **pgAdmin outage, not caused by this bump:** pgAdmin had been down since 2026-11-05 04:30:15 PST (12:30:15Z). Watchtower's auto-update restart failed with `disk quota exceeded` (CT 101 rootfs full; prune gap tracked in #316), which left daemon state inconsistent: `docker ps` reported it `Up 3 days (healthy)` while `inspect` said `exited`, and an orphan `pgadmin4` endpoint (`ep-3f8102…`) stayed in `postgres_network`. Compose read the stale list as running, so the deploy's port-10080 readiness gate failed twice. Recovered by removing the container and force-disconnecting the orphan endpoint (Ansible ad-hoc `docker_container state=absent` + `docker network disconnect -f`), then a green redeploy; `/misc/ping` → 200. **Rollback:** a rebuild has no pullable tag for the superseded image (#284). **The verified dump above is the fallback.** |
| 2026-11-07 | postgres **18.6, not adopted**: the notified digest was an index-only repush (#322) | Watchtower reported `postgres:18` `e3d24f6906d0`, and the registry resolved `18` to it both before and after the joplin apply (re-checked 20:37Z). **For linux/amd64 it is byte-identical to the running image** `bd5dfa494a5a` (landed in #314): the same amd64 manifest `e923a22ac074`, the same config `8bca9649e52d`, and the same `Created` (2026-11-05T07:29:44Z), still `PG_VERSION=18.6-1.pgdg13+2`. Only the multi-arch index moved (diffed entry by entry, only `linux/riscv64` `9b81e779bd80 → 6b5806a276ad` and its attestation entry changed), which is the #296 shape. Recreating the container would have bounced the database under Joplin for zero byte change, so the postgresql stack was **not deployed**, and the container (`501429beb8d9`, created 2026-11-06 05:06Z) was left running. The five checks don't apply because nothing changed. Watchtower's own pull already moved the local `postgres:18` tag onto `e3d24f6906d0`, so the next routine `postgresql` deploy will recreate the container onto the identical amd64 image. That restart is harmless, and the procedure has nothing to re-verify unless the amd64 manifest has moved by then. Until then watchtower (monitor-only) re-reports `postgres` → `e3d24f6906d0` at every 04:30 scan, as it did for `joplin-server` on 11-06 and 11-07 before its deploy. That repeat is expected; a different `new_id` is the one to act on. |
| 2026-11-10 | postgres **18.6 → 18.6**, a deliberate recreate onto the #322 index-only repush (#325) | Same digest as 11-07: `postgres:18` `e3d24f6906d0`, which the registry still served, with linux/amd64 manifest `e923a22ac074`, identical to the running `bd5dfa494a5a`. The operator chose to deploy anyway, because watchtower re-reports `e3d24f6906d0` at every 04:30 scan until the container runs it. The restart is the only cost, and it changed no bytes on amd64. **The five checks, run anyway** because the database restarts: (1) `pg_dumpall` as `-u postgres` to `/data/backups/pg_dumpall-pre-325-20261110T065415Z.sql`, 758,155,830 bytes. The cluster marker was in the last 4 KiB and `CREATE DATABASE joplin` was present. `gzip -1` brought it to 369,647,920 bytes, `gzip -t` passed, and the marker was re-read through the gzip. (2) Version resolution is as above. (3) `pg_class` relkind `r`/`i` counts were identical before and after: joplin 95/259, postgres 68/163, template1 68/163. joplin `users`=2, `items`=1047 (1046 in #314; Joplin's own growth, same both sides of this apply). (4) Collation: 0 mismatches under the NOT NULL form, both sides. (5) Server log `postgresql-2026-11-10_065517.log`: 0 `WARNING|ERROR|FATAL|PANIC|collation` lines. `SHOW hba_file` → `/etc/postgresql/pg_hba.conf`. Server `18.6 (Debian 18.6-1.pgdg13+2)`. The new container is `a639fb260a18`, created 06:55:16Z, healthy, `RestartCount 0`. pgAdmin was not recreated (`24c49197d652`, untouched). **Rollback:** the superseded index `bd5dfa494a5a` carries the same amd64 image, so there is nothing to roll back to that differs; the verified dump above is the fallback. |
| 2026-11-14 | postgres **18.6 → 18.7**, a real minor release (#328) | Watchtower reported `postgres:18` `b9f6b8ff03b6` on 11-13; the registry still served it at apply time (notified == landed). The linux/amd64 manifest/config moved `e923a22ac074`/`8bca9649e52d` → `c7fedce47eff`/`3cccc725163a`, and the image config reads `PG_VERSION=18.7-1.pgdg13+2` (built 2026-11-12T20:53Z). Hub's first pages tag that index only `18`/`18-trixie`/`trixie`/`latest`, so the version came from the config, not the tag list. **Release review** (postgresql.org E.1, read in full): 53 CVEs, including composite-type concurrency (CVE-2026-6460), use-after-free memory disclosure in `COPY FROM ON_ERROR` (CVE-2026-116310), view row-visibility bypass in `INSERT … ON CONFLICT` (CVE-2026-16237), `REASSIGN OWNED` privilege checks (CVE-2026-120146), and a `reindexdb` SQL injection. **The REINDEX advisory, graded by evidence:** upstream asks for a reindex of btree indexes on `bpchar`, GIN indexes (if corruption is suspected), `gist_trgm_ops` indexes, and TOAST indexes touched by `REINDEX CONCURRENTLY`. **Measured:** a per-database catalog query found **0 / 0 / 0** btree-on-bpchar / GIN / gist_trgm_ops in joplin, postgres and template1 (the only extension is plpgsql). **Argued, not measured:** the TOAST class. Postgres keeps no record of whether `REINDEX CONCURRENTLY` ever ran, and the only evidence is that no role or runbook in this repo issues one (it says nothing about Joplin's own migrations or a hand-typed psql session). If `missing chunk number` errors ever appear, a plain `REINDEX` of the affected TOAST index is the documented recovery. We take no incremental backups, so that advisory does not apply. No reindex was run. **The five checks:** (1) `pg_dumpall` as `-u postgres` → `/data/backups/pg_dumpall-pre-328-20261114T034434Z.sql`, 764,043,100 bytes, cluster marker in the last 4 KiB, `CREATE DATABASE joplin` present; `gzip -1` → 372,485,210, `gzip -t` OK, marker re-read through the gzip. (2) As above. (3) `pg_class` relkind `r`/`i` were identical before and after: joplin 95/259, postgres 68/163, template1 68/163, joplin `users`=2 `items`=1047. (4) Collation: 0 mismatches both sides, all three DBs `2.41`/`2.41`, glibc still `2.41-12+deb13u4`. (5) Server log `postgresql-2026-11-14_034609.log` read at 03:47Z: 0 `WARNING|ERROR|FATAL|PANIC|collation` matches. Re-read after the window, the only matches in any of the day's files are pairs of `FATAL: terminating connection due to administrator command`, each written by the server being SHUT DOWN into the file it had open: 03:46:09 (the 18.6 server at the apply) in the pre-apply `_000000`, 03:53:57 (Docker CE upgrade) in `_034609`, appended after the 03:47Z read, and 03:55:27 (reboot) in `_035410`. That is postgres closing client sessions during a clean fast shutdown. No corruption, collation or crash lines; `_035652` (post-reboot) has 0. `SHOW hba_file` → `/etc/postgresql/pg_hba.conf`. Server `18.7 (Debian 18.7-1.pgdg13+2)`, container `b431017f7b4a` created 03:46:09Z, `RestartCount 0`. It then survived two more restarts in the same window, the Docker CE 29.9.3 upgrade and the eq12 reboot (#326), coming back `healthy` on 18.7 both times. **Rollback:** `postgres:18.6` still resolves to the superseded amd64 manifest `e923a22ac074`, checked after the apply. This is the first postgres row with a pinnable rollback tag (the 18.6 rebuilds in #282/#310/#314 had none). |
| 2026-11-20 | postgres **18.7 → 18.7**, a base-image rebuild landed instead of the notified repush (#350) | Watchtower reported `postgres:18` `2ea8630df176`. For linux/amd64 that was an **index-only repush**: manifest `c7fedce47eff`, config `3cccc725163a`, byte-identical to the running `b9f6b8ff03b6` (#296/#322 shape). By triage the registry had moved `18` again to `eb63372c1e05` (built 2026-11-20T00:38Z, after the notification): amd64 `ec003ee60c23`/`22fac36945da`, `PG_VERSION=18.7-1.pgdg13+5`, gosu 1.19 → **1.20**. That is what `pull: always` landed (notified ≠ landed). **Release review** (docker-library/postgres `31f4af9d`, `ac9627dc`, `a4513295`): pgdg packaging revision `+2 → +5`; gosu 1.20 for GO-2026-6686 (upstream sees no realistic vector in gosu); a `postgresql-common.conf` override that stops the package install resetting the image's directory permissions; and the socket directory moved `/var/run/postgresql` → `/run/postgresql` (`/var/run` is still a symlink to `/run`). No PostgreSQL server change. 19.0 went GA the same day, but `postgres:18` stays on 18. Nothing in this repo references the old socket path. The healthcheck runs `gosu postgres pg_isready`, so gosu is in its path. **The five checks:** (1) `pg_dumpall` as `-u postgres` → `/data/backups/pg_dumpall-pre-350-20261120T051231Z.sql`, 773,248,780 bytes, cluster marker in the last 4 KiB, `CREATE DATABASE joplin` present; `gzip -1` → 376,921,389, `gzip -t` OK, marker re-read through the gzip. (2) As above. (3) `pg_class` relkind `r`/`i` identical before and after: joplin 95/259, postgres 68/163, template1 68/163; joplin `users`=2 `items`=1051. (4) Collation: 0 mismatches both sides, all databases `2.41`/`2.41`. (5) Server log `postgresql-2026-11-20_051404.log`: 0 `WARNING|ERROR|FATAL|PANIC|collation` lines. The new container is `5bfa71724116`, created 05:14:02Z, `healthy` (so the gosu 1.20 healthcheck works), `RestartCount 0`. The second deploy reported `changed=0` for postgresql. **Rollback:** no tag still points at the `+2` build (`18.7` moved with `18`), so roll back by digest: `postgres@sha256:b9f6b8ff03b6…` still resolves, checked after the apply. |
| 2026-11-25 | postgres **18.7 → 18.7**, a Debian base rebuild with a glibc patch revision (#352) | Watchtower reported `postgres:18` `eece53c7c441` on 11-24. By triage (21:01Z) the registry index had moved again to `c69930380214` (tagged `18.7`, `18.7-trixie`, `18`, `18-trixie`), but **its linux/amd64 manifest and config are the notified ones** (`32f5fdbf4d27`/`71351f08f4be`, built 2026-11-24T04:30Z), so the index move on top was a non-amd64 repush (only the `linux/arm/v5` and `linux/s390x` entries and their attestations changed). The container runs index `c69930380214`, not the notified `eece53c7c441`, over the notified amd64 image `32f5fdbf4d27`. Against the running `eb63372c1e05` the amd64 manifest **did** move (`ec003ee60c23 → 32f5fdbf4d27`), still `PG_VERSION=18.7-1.pgdg13+5`. docker-library/postgres has no 18 change since #350 (its only commit, `431640c7`, is 19.x), so the trigger was the Debian base refresh (official-images #22848, 11-24). **The one package that matters moved:** glibc `2.41-12+deb13u4 → deb13u5`. `pg_database_collation_actual_version()` reports `2.41` for every Debian patch revision, so the collation check below cannot see a revision-level locale change; the deb13u5 changelog was read instead — 14 CVE fixes (resolver, wordexp, strfmon, iconv JISX0213, ld.so, nscd, …) and an ld.so cpuid cache, **no localedata or strcoll entry**. **The five checks:** (1) `pg_dumpall` as `-u postgres` → `/data/backups/pg_dumpall-pre-352-20261125T214206Z.sql`, 781,887,542 bytes, cluster marker in the last 4 KiB, `CREATE DATABASE joplin` present; `gzip -1` → 381,082,916, `gzip -t` OK, marker re-read through the gzip. (2) As above; registry re-checked at 21:42:55Z, immediately before the apply, unchanged. (3) `pg_class` relkind `r`/`i` identical before (21:04Z) and after (21:44Z): joplin 95/259, postgres 68/163, template1 68/163; joplin `users`=2 `items`=1051. (4) Collation: 0 mismatches under the NOT NULL form both sides, all databases `2.41`/`2.41` — see the glibc note above for what this check cannot see. (5) Server log `postgresql-2026-11-25_214327.log` read at ~21:45Z: 6 startup `LOG` lines, 0 `WARNING|ERROR|FATAL|PANIC|collation`. The file later gained 5 `ERROR`/`STATEMENT` pairs between 21:48:57Z and 21:50:48Z. Those are malformed probe queries from this change's review, not the server. `SHOW hba_file` → `/etc/postgresql/pg_hba.conf`; server `18.7 (Debian 18.7-1.pgdg13+5)`. New container `c94c47781ac6`, created 21:43:26Z, `healthy`, `RestartCount 0`. `joplin-server` was not recreated (`62263cc07660`), stayed `healthy` and held 2 backends on `joplin` after the restart. pgAdmin was not recreated (`4fb41bcc9aeb`, registry-current, compose-created) and `/misc/ping` → 200. A second apply reported the postgresql compose stack `ok`. **Rollback:** no tag still points at the superseded build (`18.7` moved with `18`); `postgres@sha256:eb63372c1e05…` still resolves to amd64 `ec003ee60c23`, checked after the apply. The verified dump above is the durable fallback. |
| 2026-11-27 | postgres **18.7 → 18.7**: an index-only repush, force-recreated to stop the nightly report (#357) | Watchtower reported `postgres:18` `64c8b0d31e4a` at the 11-27 scan (Hub pushed `18` on 11-26 at 16:07Z). Against the running `c69930380214` (#352) the **linux/amd64 manifest and config are identical** (`32f5fdbf4d27`/`71351f08f4be`, `PG_VERSION=18.7-1.pgdg13+5`, built 2026-11-24T04:30Z). Diffed entry by entry, the two indexes differ only in `linux/riscv64` (`c4acb13672a0 → d4ffb50526ba`) and its attestation; the other 14 entries match, as in #296. Adopted anyway with operator approval, because watchtower re-reports a pending image every night (the index-only `2ea8630df176`, #350, on five consecutive nights, 11-15 to 11-19). **A normal deploy does not adopt it:** `task deploy:service -- --tags postgresql` at 21:35:59Z, with the local `postgres:18` tag already on `64c8b0d31e4a` from watchtower's own 04:30 PST pull, reported `changed=0`, keeping container `c94c47781ac6` on `c69930380214`. Compose's `com.docker.compose.image` label records the amd64 manifest, not the index (see the watchtower solutions doc). It was therefore recreated with `-e svc_recreate=always` (22:04:10–22:04:48Z, `failed=0`), which recreates the whole stack, so pgAdmin was recreated too (`b77b2d4bcc44`; its port answered after three retries of the role's wait gate, and it reports `healthy`). **The five checks:** (1) `pg_dumpall` as `-u postgres` → `/data/backups/pg_dumpall-pre-357-20261127T213520Z.sql`, 784,918,764 bytes, cluster marker in the last 4 KiB, `CREATE DATABASE joplin` present; `gzip -1` → 382,544,284, `gzip -t` OK, marker re-read through the gzip. (2) As above; registry re-checked at 21:35:17Z, unchanged. (3) `pg_class` relkind `r`/`i` identical before (21:34Z) and after (22:04Z): joplin 95/259, postgres 68/163, template1 68/163; joplin `users`=2 `items`=1051. (4) Collation: 0 mismatches under the NOT NULL form both sides, all `2.41`/`2.41`, glibc `2.41-12+deb13u5` both sides. (5) Server log `postgresql-2026-11-27_220425.log`: 6 lines at the first read, 0 `WARNING|ERROR|FATAL|PANIC|collation`. Lines 7–8 (22:04:58Z, `ERROR: syntax error at or near "\"`) came from a malformed post-apply verification query (a shell-quoted `\x27`), not from the server. Lines 11–19 (22:10:47Z, three `operator is not unique: "char" || unknown` ERROR/HINT/STATEMENT triples) came from the PR review's own probe; lines 9–10 are a routine checkpoint. `SHOW hba_file` → `/etc/postgresql/pg_hba.conf`; server `18.7 (Debian 18.7-1.pgdg13+5)`. New container `c88da535e682`, created 22:04:23Z, `healthy`, `RestartCount 0`, `.Image` `64c8b0d31e4a`. `joplin-server` was not recreated (`62263cc07660`), stayed `healthy` and held 2 backends on `joplin`. Whether the force-recreate ends watchtower's nightly report is expected (container `.Image` now equals the registry's index) but not yet observed; the next scan is 11-28 04:30 PST. **Rollback:** none is meaningful, since the amd64 image is unchanged; the pre-357 dump is the restore point. |
| 2026-12-24 | postgres **18.7 → 18.7**, a Debian base rebuild with a glibc patch revision (#376) | Watchtower reported `postgres:18` `768da55bc594`; the registry had moved to `5bf055c7e002` (tagged `18.7`, `18.7-trixie`, `18`, `18-trixie`; built 2026-12-19T02:31Z), and that landed. Amd64 manifest `32f5fdbf4d27 → 07315615d76e`, still `PG_VERSION=18.7-1.pgdg13+5`. Package changes checked: glibc `2.41-12+deb13u5 → deb13u6`, libssl `3.5.9 → 3.5.10`, ICU unchanged. **The five checks:** (1) `pg_dumpall` → `/data/backups/pg_dumpall-pre-376-20261224T054109Z.sql.gz`, 824,922,244 bytes raw and 401,814,743 compressed, cluster marker present before and after compression, `gzip -t` OK. (2) As above; registry unchanged at 05:42Z, just before the apply. (3) `pg_class` `r`/`i` identical before and after: joplin 95/259, postgres 68/163, template1 68/163; joplin `users`=2, `items`=1051. (4) Collation: 0 mismatches both sides. That check can't see a revision-level locale change; the deb13u6 changelog was read instead: CVE and charset-conversion fixes, **no localedata or strcoll entry**, so no REINDEX. (5) Server log `postgresql-2026-12-24_054344.log`: 0 `WARNING|ERROR|FATAL|PANIC|collation` just after the restart. Three peer-authentication `FATAL`s at 05:54:32Z are failed probes from this change's review, not the server. **Applied** 05:42:54–05:43:52Z, `failed=0`, `hba_file` still `/etc/postgresql/pg_hba.conf`; a second apply recreated nothing. joplin-server stayed up through the restart. **Rollback:** no tag points at the superseded build; `postgres@sha256:64c8b0d31e4a…` still resolves to amd64 `32f5fdbf4d27`. |
