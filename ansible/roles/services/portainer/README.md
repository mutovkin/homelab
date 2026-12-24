# Portainer

## Description

[Portainer](https://www.portainer.io/) is a lightweight management UI for Docker environments. It provides a web-based interface to manage Docker containers, images, volumes, networks, and stacks. Portainer simplifies Docker management by offering an intuitive dashboard that allows you to monitor container status, view logs, access container terminals, and deploy applications through a user-friendly interface.

Key features:

- Web-based Docker management interface
- Container lifecycle management (start, stop, restart, remove)
- Image management and registry integration
- Volume and network management
- Stack deployment with Docker Compose
- User access control and team management
- Real-time monitoring and logging
- Terminal access to containers

## Data Folder Permissions

Portainer stores its state in a host bind mount, not a named volume:
`/data/portainer:/data`. The Ansible role creates the directory (via the shared
`services/_deploy` pipeline's `svc_data_dirs`), and Portainer runs as root inside
the container, so no extra ownership or permission setup is required.

```bash
# Inspect or back up the data on the docker host
ls -la /data/portainer
```

## Configuration

The service provides:

- Web interface on tcp/9000 — **plaintext HTTP**, not HTTPS
- Direct Docker socket access (read-write `/var/run/docker.sock`) for container
  management

Because a read-write docker socket is root-equivalent on the host, access to the
UI port is restricted by an Ansible-managed **fail-open nftables table**
(`inet portainer_fw`, built by the shared `roles/nft_scoped_fw` from the per-port
allowlist `portainer_firewall.ports` — #114). That allowlist is **per-host** and lives in
`inventory/host_vars/<host>/vars.yml` (#140); the role default is `{}`, so a host
that deploys this role without declaring one fails the `nft_scoped_fw` assert
rather than silently inheriting another host's reverse-proxy IP. Allowed sources
today:

| Host | Sources allowed on tcp/9000 |
| ---- | --------------------------- |
| `eq12_docker` (192.168.25.15) | `192.168.25.20/32` — NPM LXC (CT 104), which proxies `portainer.<domain>` -> `deb-docker.lan:9000`; `192.168.48.0/24` — operator workstation subnet |
| `n5pro_docker` (192.168.30.15) | `192.168.48.0/24` — operator workstation subnet only. NPM has no proxy host for this port (its only n5pro-docker upstream is `lms.<domain>` -> `:9001`), so the inherited NPM grant was removed in #140 |

Loopback is always allowed on both.

Everything else is dropped, including all external IPv6. The table hooks
`prerouting` at priority `-150` (before Docker's DNAT at `dstnat`/-100): the IPv4
path to a docker-published port is DNAT'd and forwarded — it never traverses
`input` — while the `[::]` listener is served by docker-proxy via the input path;
prerouting covers both. A `fib daddr type != local accept` rule scopes the filter
to traffic addressed to this host, so container egress to some external :9000 is
unaffected. It is fail-open by design: stopping
`portainer-firewall.service` or flushing the ruleset leaves the port open rather
than the host unreachable.

The edge-agent port **8000 is not published** — no edge agents are in use.

Watchtower labels are `com.centurylinklabs.watchtower.enable=true` **and**
`com.centurylinklabs.watchtower.monitor-only=true`: Portainer is scanned and
update notifications are sent, but it is never auto-updated, since an unattended
image swap on a container holding a read-write docker socket is not acceptable.
Both labels are required — `monitor-only` alone is inert under
`WATCHTOWER_LABEL_ENABLE=true`.

Access Portainer at `http://<docker-host>:9000` from an allowlisted source after
first startup to complete the initial setup and create an admin user.

## Bump log

`portainer/portainer-ee:lts` floats on the LTS channel with the `enable` +
`monitor-only` posture described above, so a new digest is reported by watchtower and
adopted only by a deliberate
`task deploy:service -- --limit eq12_docker,n5pro_docker --tags portainer`, where the
shared `_deploy` role's `pull: always` does the update. Nothing else records which
Portainer these containers actually run — this table is that record. Same convention as
`roles/services/watchtower/README.md`.

**This role is deployed on BOTH docker hosts.** Watchtower runs on each of them
independently, so a notification that arrives from one host's 04:30 session is almost
always pending on the other too. Check both and bump both in the same run, or the fleet
silently splits versions. Read the landed version from the running container's own API
(`curl -s http://localhost:9000/api/status`), not from the tag.

| Date | From → To | Notes |
| ---- | --------- | ----- |
| 2026-09-20 | **2.45.0 → 2.45.1** on both hosts (#282) | The one real version bump of the three adopted in #282 (telegraf and postgres were rebuilds at the same version). Watchtower reported `0cd22f754ac5`; that digest also carries `2.45.1`, `latest` and — currently — `sts`, so LTS and STS are the same build this round. Registry had not drifted: notified == local tag == registry at 19:25Z and again at 19:27Z immediately before the apply. **2.45.1 is a security release**, which is why it was taken promptly on a container holding a read-write docker socket: SSRF hardening on outbound requests (Helm chart resolution and Git HTTP/HTTPS now go through an SSRF-aware transport), certificate-based auth for Azure Blob backups disabled under FIPS, and **six** CVEs patched via dependency bumps that reach a server-only deployment like ours — `golang.org/x/mod` 0.40.0 (CVE-2026-56865, -56864), `golang.org/x/crypto` 0.56.0 (CVE-2026-56854, -78662, -56855) and `grpc` 1.83.2 (CVE-2026-84304) — plus Swarm networking and registry-credential fixes. The release names ten CVEs in total; the other four (kubectl v1.37.0 CVE-2026-39821, helm v4.2.4 CVE-2026-46600, Alpine openssl/libcurl/jq CVE-2026-63073 and CVE-2026-75803) are in the **kubectl shell image**, which this deployment does not use — counted separately rather than folded into one headline number. None of the known issues in the notes reach us (they are Async Edge and Podman environments; we run neither). **This bump MIGRATED the database, one way, on both hosts** — the fact that most changes the rollback story, and the one `/api/status` cannot tell you. The container log is explicit: `Backing up database from=/data/portainer.db to=/data/backups/portainer.db.bak`, then `migrating database from version 2.45.0 to 2.45.1`, `refreshing RBAC roles`, `refreshing user authorizations`, `DB migrated to_version=2.45.1`. **So reverting to image `18750221de87` does NOT revert the state**: the 2.45.0 binary would meet a BoltDB stamped 2.45.1. The real rollback artifact is Portainer's own pre-migration copy, `/data/portainer/backups/portainer.db.bak` (eq12_docker 1,048,576 B, n5pro_docker 131,072 B, both written 19:27:3xZ) — it is a **single slot and the next upgrade's migration overwrites it**, so an image rollback must be paired with restoring that file, and it must be copied aside first if it is to survive. Always `docker logs portainer | grep -i migrat` before calling a Portainer bump verified. **Verified 2026-09-20 19:27–19:28Z on both hosts:** `/api/status` reports `"Version":"2.45.1"`, and the `InstanceID` is unchanged on each host (`aad44a30…` on eq12_docker, `8d2c1ef2…` on n5pro_docker). Be honest about what that second one proves: `InstanceID` lives in `portainer.db` on a bind mount, so it survives almost anything short of deleting the mount — it would look identical after a failed migration or with every user orphaned. It rules out a fresh install and nothing more, and `/api/status` is an unauthenticated handler that touches neither the docker endpoint nor auth. What it does NOT cover — an authenticated `POST /api/auth` against a real account, and `GET /api/endpoints` showing `Status: 1` with a snapshot newer than the restart — is the check that would actually exercise the RBAC and user-authorization refresh this migration performed. The post-init migration line (`executing post init migration for environment endpoint_id=3`) appears on **eq12_docker only** — n5pro_docker's log has no post-init entry, which is consistent with the two hosts managing different environments but was not chased down. The authenticated path was not probed on either host; treat it as unverified until someone does. The `inet portainer_fw` allowlist table is present on both hosts after the recreate, so the published `:9000` did not silently reopen. **Rollback — the strongest of the three adopted in #282, because this one was a real version bump:** `portainer/portainer-ee:2.45.0` still resolves upstream to `sha256:18750221de87…`, verified against the superseded local image, so it is a genuine pullable reference and satisfies `docker_host`'s prune assumption ("an immutable upstream tag whose digest was verified against the running image"). The local copy on both hosts is now dangling and unreferenced and will be reaped by the next `docker_prune` (#276/#281), which is fine precisely because the tag survives it — unlike the rebuild-class entries in the observability and postgresql logs (#284). |
| 2026-10-17 | **2.45.1 → 2.45.2** on both hosts (#307) | Watchtower on eq12_docker reported `64593d0645ee`; n5pro_docker had flagged the same digest daily since 2026-10-15. Hub maps it to `2.45.2`, also `sts`, so LTS and STS are again the same build. amd64 config `398e92fbba00 → 490b4e2c07ca`, a real bump. Registry == notified immediately before both applies. **Release review**: no CVE ids and "Deprecated: None / Removed: None". The one fix that reaches a Docker-only deployment is a bypass of "hide bind mounts for non-admins"; the rest are Kubernetes-only. **This bump MIGRATED the database again, one way, on both hosts**: `migrating database from version 2.45.1 to 2.45.2`, `refreshing RBAC roles`, `refreshing user authorizations`, `DB migrated to_version=2.45.2`. Post-init migration again appears on eq12_docker only. The single-slot rollback copy `/data/portainer/backups/portainer.db.bak` was rewritten by this migration (eq12_docker 1,048,576 B at 20:01:51Z; n5pro_docker 131,072 B at 20:03:18Z). It now holds the 2.45.1 database, which is the right pairing for an image rollback to `2.45.1`, and the next upgrade will overwrite it. **Verified**: `/api/status` reports `2.45.2` on both hosts with unchanged InstanceIDs (`aad44a30…`, `8d2c1ef2…`). That rules out a fresh install and nothing more; the authenticated path was not probed, as in #282. Both containers report `running`, `RestartCount=0`, and the `inet portainer_fw` table is present on both hosts. **Rollback**: `portainer/portainer-ee:2.45.1` still resolves upstream to `0cd22f754ac5…`, the exact superseded image (amd64 config `398e92fbba00`). Pair it with restoring the `.bak` above. |
| 2026-11-02 | **2.45.2 → 2.45.3** on both hosts (#310) | Watchtower reported `8166e2376756`, which landed as notified. Hub maps it to `2.45.3`, `lts` and `latest`. The amd64 manifest moved `087267c8c3e3 → a1d45613d38b`, a real bump. **Release review**: this is a security release. Go 1.26.10 and `x/net` 0.60.0 patch 14 CVEs that reach a server-only deployment: CVE-2026-56857 and -78663 (critical), plus -111943, -97032, -97031, -94440, -94439, -78669, -78667, -78660, -78659, -56866, -94448 and -97030. Two more (CVE-2026-39821, -50163) are in the kubectl-shell image, which we don't use. **Breaking:** eMudhra/emSign roots are no longer trusted. That affects OAuth/LDAPS, registries and Git hosts using those certs; we use none of them. The release fixes Docker Hub rate-limit and agent-version detection on engines newer than API 1.47, and lists no deprecations or removals. **It migrated the database again, one way, on both hosts:** `migrating database from version 2.45.2 to 2.45.3` and `DB migrated to_version=2.45.3`. The post-init migration (`endpoint_id=3`) again ran on eq12_docker only. The single-slot `/data/portainer/backups/portainer.db.bak` now holds the 2.45.2 database. **Verified 08:02Z**: `/api/status` reports `2.45.3` on both hosts with unchanged InstanceIDs (`aad44a30…`, `8d2c1ef2…`). That rules out a fresh install and nothing more; the authenticated path was not probed, as in #282 and #307. Both containers are `running` with `RestartCount=0`, and `inet portainer_fw` is present on both hosts. **Rollback**: `portainer/portainer-ee:2.45.2` still resolves to the exact superseded amd64 manifest `087267c8c3e3`, checked before the apply. Pair it with restoring the `.bak` above. |
| 2026-11-20 | **2.45.3 → 2.45.4** on both hosts (#350) | Watchtower reported `273e2d4ca339`, which landed as notified. Hub maps it to `2.45.4`, `lts` and `latest`. The amd64 manifest moved `a1d45613d38b → e51c7ca6f376`, a real bump. **Release review**: a security release for non-administrator authorization: stack listing across environments, Docker socket through Compose `use_api_socket`, network joins, websocket attach/exec, GitOps source credential tests, and ECR token disclosure. **Breaking** changes, none of which applies to a single-admin Docker standalone deployment: `curl` removed from the kubectl shell image, non-admin stacks limited to accessible networks, in-app updates pull an exact version tag, GitOps connection tests need write access, and Kubernetes actions run under each user's role. **It migrated the database again, one way, on both hosts:** `migrating database from version 2.45.3 to 2.45.4`, `refreshing RBAC roles`, `refreshing user authorizations`, `DB migrated to_version=2.45.4`. The post-init migration again ran on eq12_docker only. The single-slot `/data/portainer/backups/portainer.db.bak` now holds the 2.45.3 database. **Verified 05:16Z**: `/api/status` reports `2.45.4` on both hosts with unchanged InstanceIDs (`aad44a30…`, `8d2c1ef2…`). That rules out a fresh install and nothing more; the authenticated path was not probed. Both containers are `running` with `RestartCount=0`, `inet portainer_fw` is present on both hosts, and a second deploy reported `changed=0`. **Rollback**: `portainer/portainer-ee:2.45.3` still resolves to `8166e2376756`, checked after the apply. Pair it with restoring the `.bak` above. |
| 2026-12-24 | **2.45.4 → 2.45.6** on both hosts (#376) | Watchtower reported `8844dd9628a1`; the registry had moved to `c4cc8751a345` (Hub: `2.45.6`, `lts`, `latest`), and that is what landed on both hosts. Amd64 manifest `e51c7ca6f376 → 8849c9db4a03`. **Release review** covers 2.45.5 and 2.45.6: access-control fixes for non-administrators plus Go, `x/net` and `x/crypto` CVE updates. **Breaking in 2.45.5:** console, exec and attach WebSockets authenticated by session cookie now need an `Origin` matching Portainer's own, so a proxy that rewrites `Host` breaks them. NPM's `proxy.conf` sets `Host $host`, which is the supported form; a console session through the proxy was not opened. The custom-template and Edge ID changes don't apply here. **It migrated the database again, one way, on both hosts** (`DB migrated to_version=2.45.6`); the post-init migration ran on eq12_docker only. **Verified** 05:48Z: `/api/status` reports `2.45.6` on both with unchanged InstanceIDs (`aad44a30…`, `8d2c1ef2…`), `RestartCount=0`, `inet portainer_fw` present on both. A second apply on eq12_docker recreated nothing. **Rollback:** `portainer/portainer-ee:2.45.4` still resolves to `273e2d4ca339`; pair it with `/data/portainer/backups/portainer.db.bak`. |
