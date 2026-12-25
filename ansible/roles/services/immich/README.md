# Immich

Self-hosted photo and video management on n5pro_docker (CT 201), live since #368.
Deploy with `task deploy:service -- --tags immich`.

Immich holds two kinds of content, and the role keeps them apart:

- **Its own data** (phone uploads, previews, transcodes, profile pictures, database
  dumps) on a dedicated TrueNAS share, read-write.
- **The existing photo archive**, indexed in place as an external library and
  **read-only**. Lightroom and the operator's sync are the only writers to that tree;
  Immich can never change, move or delete a file in it.

## Services

All four containers live on the role's own `immich_network`. Only `immich-server`
publishes a port. ImmichFrame (`services/immichframe`, #384) joins this network as a
fifth container to reach `immich-server`, and can therefore reach the other three too.
So do `immich-stacker` and its own PostgreSQL (`services/immich_stacker`, #370).

| Service                 | Image                                                              | Port            | Purpose                                        |
| ----------------------- | ------------------------------------------------------------------ | --------------- | ---------------------------------------------- |
| immich-server           | `ghcr.io/immich-app/immich-server:<immich_version>`                | 2283            | API + web UI, thumbnails, transcoding (VAAPI)  |
| immich-machine-learning | `ghcr.io/immich-app/immich-machine-learning:<immich_version>-rocm` | 3003 (internal) | Face/object/CLIP inference on the GPU (#244)   |
| immich-postgres         | `ghcr.io/immich-app/postgres:19-vectorchord…` (digest-pinned)      | 5432 (internal) | Dedicated VectorChord-enabled PostgreSQL (#91) |
| immich-redis            | `docker.io/valkey/valkey:9` (digest-pinned)                        | 6379 (internal) | Job queue                                      |

The exact references and digests live in `files/compose.yaml` only (#250: one place, so
they cannot drift apart).

## Storage

| Container path | Backing | Mode | Holds |
| -------------- | ------- | ---- | ----- |
| `/data` (immich-server) | NFS volume `immich_data` → `immich_nfs_exports.data` | rw, `hard` | `upload/`, `library/`, `thumbs/`, `encoded-video/`, `profile/`, `backups/` |
| `immich_photos_mount` (immich-server) | NFS volume `immich_photos` → `immich_nfs_exports.photos` | **ro**, `hard` | The photo archive |
| `/var/lib/postgresql/data` | CT-local bind `immich_pgdata_dir` | rw | Database |
| `/cache` (ML) | CT-local bind `immich_model_cache_dir` | rw | Downloaded and compiled models |
| `/cache` (immich-server) | CT-local bind `immich_server_cache_dir` | rw | Re-downloadable data (reverse geocoding), new in v4 |

- The database is never on NFS (upstream: "Network shares are not supported for the
  database"). Immich's built-in daily dump writes into `/data/backups`, which **is** on
  the NAS, so the database's recovery copy shares the media share's snapshots.
- Everything under `/data` except `upload/`, `library/` and `profile/` can be
  regenerated from originals.
- `hard` mounts on purpose: see the comment above `volumes:` in `files/compose.yaml`.
- The mount options of a docker volume are fixed when it is created. To change them,
  stop the stack and `docker volume rm immich_immich_data` (or `…_photos`) first; that
  removes a mount definition and nothing on the NAS.

## The archive lock

The archive is protected by three independent locks. Any one is sufficient.

1. **TrueNAS share is Read Only** — the server refuses writes whatever the client asks.
2. **The docker NFS volume is mounted `ro`.**
3. **The volume is bound `:ro`** into `immich-server`. One other container mounts it,
   also `:ro`: `immich-stacker` (`services/immich_stacker`, #370), which checks locks 2
   and 3 for its own mount before every start.

Every deploy asserts locks 2 and 3 separately (`tasks/archive_lock.yml`), because each
alone would satisfy a refused write: lock 2 from the NFS superblock options in the
container's mount table, lock 3 from docker's record of the bind (`RW: false`). It then
attempts one write under the archive mount and fails the deploy unless it is refused.
Lock 1 is proven on request:

```bash
task deploy:service -- --tags immich -e immich_prove_server_lock=true
```

which mounts the same export read-**write** on the CT, attempts one write, and requires
TrueNAS itself to refuse it: the probe's own mount must show `rw`, and the refusal must
be "Read-only file system". A permission error (Maproot not root/root) fails the probe
rather than passing as a lock. Run it after creating or editing the share; nothing
re-proves lock 1 between runs.

Consequences of a read-only library, by design:

- Deleting an archive photo from the Immich UI fails.
- Immich cannot write XMP sidecars there, so edits to rating, description, date or
  location made in Immich are not written back. Make those edits in Lightroom; they
  arrive with the next sync and library scan.
- Stacks, albums, favourites, people and search live in Immich's database and are
  unaffected.

## TrueNAS shares

Not managed by Ansible (the appliance's API credential is deliberately read-mostly:
`truenas_granted_roles`). The role's preflight fails unless `showmount -e` lists both
paths for this host.

First create a dataset for Immich's data at the path in `immich_nfs_exports.data`
(default dataset options are fine). Then two NFS shares:

| Field | Data share | Archive share |
| ----- | ---------- | ------------- |
| Path | `immich_nfs_exports.data` | `immich_nfs_exports.photos` |
| Networks | CT 201's vmbr2 address, `/32` | CT 201's vmbr2 address, `/32` |
| Read Only | **no** | **yes** |
| Maproot User / Group | `root` / `root` | `root` / `root` |
| Mapall User / Group | none | none |

Maproot `root` on both: `immich-server` runs as root, must own what it writes on the
data share, and must be able to read archive folders that are not world-readable. Root
on the archive share is still read-only, because the share is.

Also add a **Periodic Snapshot Task** for each of the two datasets (Data Protection →
Periodic Snapshot Tasks). The archive's snapshots protect it from sync mistakes; the
data dataset's protect phone uploads, which exist nowhere else once they leave the phone.

## Access control

Immich makes the **first account registered** the administrator, without authentication.
Two sources lists in host_vars (`immich_firewall`) are loaded by `nft_scoped_fw`:

- `always` — the operator subnet, admitted in every state.
- `staged` — the reverse proxy's address, admitted **only** once the role's probe
  positively reads at least one row in the user table. A stopped container, a probe
  error or a zero count all withhold it.

The claim probe and the firewall render run before the deploy and again after it, so the
loaded table always reflects the running instance.

First run:

1. Deploy. The play ends with "Immich has NO active admin".
2. From the operator subnet, open `http://<CT 201 address>:2283` and register the admin.
3. Deploy again. The probe now reads one user and the proxy's address is admitted.
4. Create the proxy host for `photos.<domain>` in the reverse proxy (WebSocket support
   on, no upload size limit).

Immich is not exposed to the internet. Away from home it is reached over the VPN.

## External library (operator, in the UI)

Administration → External Libraries → create a library owned by the operator's account
with import paths under `immich_photos_mount` (default `/mnt/photos`). Start with one
album folder, check the results, then widen to the whole archive. Scans run nightly;
Immich cannot see NAS-side changes through inotify.

Turn on the storage template (Administration → Settings → Storage Template) before the
first phone upload, so uploads land in readable per-user, per-date folders under
`/data/library`.

## Database

Immich does **not** use the shared `postgresql` role's server (#91): it requires
VectorChord, and its database image moves in lockstep with the server. Credentials come
from the vault via `templates/env.j2`:

| `.env` var           | Source                                        |
| -------------------- | --------------------------------------------- |
| `IMMICH_DB_USERNAME` | `vault_immich_db_username` (default `immich`) |
| `IMMICH_DB_PASSWORD` | `vault_immich_db_password` (required; letters and digits only, 24+ — asserted) |
| `IMMICH_DB_DATABASE` | `vault_immich_db_database` (default `immich`) |

## Watchtower posture (#83)

`immich-server` and `immich-machine-learning` follow the `v4` tag family and are
**auto-updated** (`enable` only) by operator choice (#380). Upstream documents that tag and
intends breaking changes for majors only. The exact pin used before (#368) reported nothing
to Watchtower, so v4.0.1 went unnoticed. What makes this tolerable:

- Immich's built-in 02:00 database dump, on the TrueNAS share, runs before the 04:30 scan
  and is the rollback point. A deploy also pulls `v4`, at any hour and with no dump of its
  own, so take one first if a release is pending. Dump freshness is not monitored (#372).
- Both containers share the tag family, so one Watchtower session moves both. If upstream
  has published only one of the two images at scan time, they differ until the next scan.
- The database and valkey stay digest-pinned with `monitor-only`. They never move alone.

**Rollback.** Migrations are one-way: an older server refuses to start on a database a
newer one migrated. So restore the pre-update dump BEFORE the old version starts. Anything
written since that dump is lost from the database. On CT 201:

1. Copy the pre-update dump to the CT, stop the apps, and keep the boot heal from starting
   `v4` again (the deploy in step 4 re-enables it). The nightly dumps are in `backups/` on
   the data share, named with the version that wrote them.

   ```bash
   docker cp immich-server:/data/backups/<dump>.sql.gz /data/backups/ &&
   systemctl disable --now immich-nfs-heal.service &&
   docker stop immich-server immich-machine-learning
   ```

2. Set the current database aside and check the dump.

   ```bash
   set -o pipefail
   DUMP=/data/backups/<dump>.sql.gz
   U=$(docker exec immich-postgres printenv POSTGRES_USER)
   D=$(docker exec immich-postgres printenv POSTGRES_DB)
   (umask 077; docker exec immich-postgres pg_dump --clean --if-exists -U "$U" -d "$D" \
     | gzip -1 > /data/backups/immich-before-rollback-$(date +%Y%m%dT%H%M%S).sql.gz) && gzip -t "$DUMP" && echo OK
   ```

3. Only after that `OK`, restore into an EMPTY database. `--clean` alone would leave
   tables the newer release added. The `sed` is upstream's.

   ```bash
   docker exec immich-postgres dropdb -U "$U" --maintenance-db=postgres --force "$D" &&
   docker exec immich-postgres createdb -U "$U" --maintenance-db=postgres "$D" &&
   gunzip -c "$DUMP" \
     | sed "s/SELECT pg_catalog.set_config('search_path', '', false);/SELECT pg_catalog.set_config('search_path', 'public, pg_catalog', true);/g" \
     | docker exec -i immich-postgres psql -Xq -U "$U" -d "$D" --single-transaction -v ON_ERROR_STOP=on
   docker exec immich-postgres psql -XAt -U "$U" -d "$D" \
     -c 'select count(*) from asset' -c 'select count(*) from "user" where "isAdmin"'
   ```

   Stop here if the admin count is 0 or the query errors: a server with no admin lets its first visitor claim it.

4. Set `immich_version: vX.Y.Z` in `defaults/main.yml` (not `-e`: the next plain deploy
   would migrate forward again), then `task deploy:service -- --tags immich`.

Step 3 was rehearsed on 2026-12-24 with the nightly dump of 23 December, in a throwaway
container of the same database image: assets, embeddings, faces, people, OCR boxes, admins,
88 tables and 293 indexes all matched the live database, and a planted leftover table was
gone. The full sequence against the live stack has not been run.

**After wiping the database, redeploy before anything else.** The reverse proxy's grant
is a file that only a deploy re-derives. Bringing a wiped stack back with a reboot or a
hand-run `compose up` leaves the proxy admitted to an instance whose first visitor
becomes admin.

## Bumping

Minor and patch releases need none of this. It is for a new major, or a release whose
notes ask for a newer database image.

1. Read the release notes for breaking changes. A **major** bump changes
   `immich_version` and, typically, the database image's PostgreSQL major: plan that as
   a migration.
2. Copy the `database` and `redis` image references, digests included, from
   `docker/docker-compose.yml` **at the release tag** (never `main`) into
   `files/compose.yaml`, and re-read that file for new environment variables and mounts.
   Never move the database to a LOWER PostgreSQL major: a data directory cannot be
   downgraded.
3. Trigger a database dump (Administration → Job Queues → Create Database Dump) and
   confirm the file under `backups/` on the data share.
4. `task deploy:service -- --tags immich`, then read the landed version the play reports.

| Date | Landed | Notes |
| ---- | ------ | ----- |
| 2026-12-20 | **v4.0.0** (server index `88829492f94a`, ML `-rocm` index `ac1d45101d1d`) on PostgreSQL **19.0**, VectorChord 1.5.0, pgvector 0.8.7 | First deploy (#368), a FRESH v4 database: `version_history` holds only `4.0.0`. Read from `/api/server/version`, `select version()` and `pg_extension` in the running containers. The stack was first brought up on v3.4.3 the same day, then wiped (stack down, `pgdata` deleted, data share emptied; zero assets existed) rather than migrated: an in-place v3 → v4 start logged a `plugin_name_uq` duplicate-key error. All four containers healthy with `no-new-privileges`. Both NFS mounts verified from inside `immich-server` (archive `ro`, data `rw`); the in-container write and the opt-in server-side write (`-e immich_prove_server_lock=true`, run on v3.4.3) were both refused. Staged proxy grant seen in both states: withheld with zero users (reverse-proxy host timed out), admitted once an admin existed (HTTP 200), withheld again after the wipe. Converged run `changed=0`; one earlier repeat failed on a transient ghcr rate-limit during `pull: always` and left the containers untouched. GPU inference exercised by a one-album scan (730 files): CLIP, face and OCR models compiled for `MIGraphXExecutionProvider` with no CPU fallback, `gpu_busy_percent` 0 → 19–31, VRAM 0.2 → 0.9 GiB; 729/730 indexed, 281 faces. Previews 730/730 (RW2, DxO DNG, JPEG XL), 440 MB of `thumbs/` (~0.6 MB/file), about 40 RW2/min at the default concurrency. OCR recompiles its models repeatedly and timed out 4 ML jobs (#371). Claim probe falsified with an admin present: `-e '{"immich_claim_probe_sql":"select count(*) from no_such_table"}'` → probe failed (ignored=2), proxy withheld with the "probe FAILED" message and timed out from the proxy host; the next plain run re-admitted it, no container recreated. After review: tag pinned `v4` → `v4.0.0` (server and ML recreated on the same images); the server-lock probe now requires its own mount to read `rw` and the refusal to be EROFS — seen RED aimed at the read-write data export (`-e immich_lock_probe_export=<data export>` → `WRITABLE`, its own fail_msg, `changed=0`) and GREEN on the archive (`mount-opts: rw,… rw,…` / `refused-erofs`); a `-v` run of the whole role prints no `POSTGRES_PASSWORD`. The separate lock-2 (superblock `ro`) and lock-3 (`RW=false`) asserts are live-green only: neither has been seen to fail. |
| 2026-12-24 | v4.0.0 → **v4.0.1** (server `f77527b0defb`, ML `-rocm` `a70cb3266184`), then switched to the `v4` family (#380) | Patch release: image-processing, plugin-upgrade and library fixes. Its one breaking change, VectorChord 0.4 minimum, doesn't reach us (1.5.0). Upstream's compose at the tag differs only by dropping the database digest; ours stays pinned to the same image. Pre-update dump `immich-pgdump-pre-4.0.1-20261224T064021Z.sql.gz` in `/data/backups` on CT 201, 25,330,025 bytes, completion marker and `gzip -t` OK. Applied 06:40:39–06:41:15Z; a second run reported `changed=0`. Identical before and after: 730 assets, 729 embeddings, 281 faces, 19 people, 111 OCR boxes, 89 tables and views. ML answered on `MIGraphXExecutionProvider`; `av1_vaapi` encodes. No client was tested. |

## GPU acceleration (AMD Radeon 890M)

- `immich-server` uses VAAPI for video transcoding and needs `/dev/dri` only. Enable it
  in Administration → Settings → Video Transcoding → Hardware Acceleration.
- `immich-machine-learning` runs Immich's `-rocm` image and needs `/dev/kfd` **as well
  as** `/dev/dri` — kfd is the compute driver, dri carries the render node it dispatches
  through. That container decodes no video, so its `/dev/dri` is not there for VAAPI;
  dropping it as "unused" breaks ROCm (#244).
- `MACHINE_LEARNING_MODEL_TTL: 300` is Immich's own default, pinned explicitly so an
  upstream change cannot silently widen the idle-draw window. It is **not** a mitigation.
  See [a-knob-set-to-its-default-is-not-a-mitigation](../../../../docs/solutions/conventions/a-knob-set-to-its-default-is-not-a-mitigation.md).
- Both devices are Docker device mappings; the LXC host bind-mounts them into CT 201
  via the `proxmox_guests` role (`gpu_sharing: true` in `host_vars/n5pro/vars.yml`).
- The ML image is ~35 GiB unpacked and MIGraphX compiles models on first inference —
  minutes of 100% GPU is startup, not a hang.

## Boot order

`immich-nfs-heal.service` waits at boot until both exports are published, then runs
`docker compose up -d`: NFS volumes are mounted at container-create time, so a CT that
boots before TrueNAS serves NFS would otherwise leave the stack down for good.
