# Vaultwarden Password Manager

## Description

[Vaultwarden](https://github.com/dani-garcia/vaultwarden) is an unofficial [Bitwarden](https://bitwarden.com/)-compatible password manager server written in Rust. It provides a secure, self-hosted alternative to commercial password managers, offering all the core features of Bitwarden including password storage, secure note taking, two-factor authentication, and organization management with significantly lower resource requirements.

Key features:

- Bitwarden-compatible API and client support
- Password and secure note storage
- Two-factor authentication (2FA) support
- Organization and collection management
- Secure password sharing
- Web vault interface
- Emergency access functionality
- Send feature for secure temporary sharing
- SMTP integration for email notifications

## Data Folder Permissions

The Vaultwarden container requires write access to store vault data, attachments, and logs. Set up the data directory with appropriate permissions:

```bash
# Create the data directory
sudo mkdir -p /data/vaultwarden

# Set ownership to the Vaultwarden user (UID 1000)
sudo chown -R 1000:1000 /data/vaultwarden

# Set appropriate permissions
sudo chmod -R 755 /data/vaultwarden
```

The data directory will contain:

- SQLite database files (vault data)
- Attachment files (if file attachments are enabled)
- Log files (application logs)
- Configuration backups
- Send files (temporary secure sharing)

## Security Considerations

These are the controls the role actually enforces, not aspirations:

- **`ADMIN_TOKEN` is an Argon2id PHC hash, never the raw token (#81).** The container
  only ever holds `vault_vaultwarden_admin_token_hash` (Argon2id, t=3, m=65540 KiB, p=4 —
  vaultwarden's own `vaultwarden hash` default `bitwarden` preset), so `docker inspect`,
  `printenv`, the on-disk `.env`, and any backup of them expose a value that verifies a
  login but cannot produce one. You still log in to `/admin` with the *plain* token, which
  lives only in `vault_vaultwarden_admin_token_plain` in the encrypted vault and is
  templated nowhere. To rotate: change the plain var, re-hash it
  (`docker run --rm -it vaultwarden/server:latest /vaultwarden hash`, storing the
  `$argon2id$...` value without the `ADMIN_TOKEN='...'` wrapper it prints), and update the
  hash var in the same vault edit. `tasks/main.yml` asserts the value is a PHC string
  before deploying, because vaultwarden accepts a non-PHC value as a *plaintext* token
  rather than rejecting it. Every value in `templates/env.j2` is single-quoted: compose's
  dotenv parser interpolates `$VAR` in unquoted values, which would truncate the
  `$`-delimited PHC segments — emitting only an ungated stderr warning, then exiting 0.
  Full write-up:
  [docs/solutions/security-issues/vaultwarden-admin-token-dollar-truncation-and-plaintext-fallback.md](../../../../docs/solutions/security-issues/vaultwarden-admin-token-dollar-truncation-and-plaintext-fallback.md).
- **tcp/8086 is restricted to the reverse proxy and operator workstations (#81).** The
  port stays published — NPM runs in a separate LXC and reaches it over the LAN — but the
  role ships a fail-open nftables table `inet vaultwarden_fw` that drops that one port for
  everything except 192.168.25.20 (NPM), 192.168.48.0/24 (operators), and loopback. It
  hooks `prerouting` at priority -150, before Docker's DNAT at -100, because an input-hook
  rule is *invisible* to docker-published ports; see
  [docs/solutions/integration-issues/nftables-input-hook-inert-for-docker-published-ports.md](../../../../docs/solutions/integration-issues/nftables-input-hook-inert-for-docker-published-ports.md).
  The table is built by the shared `roles/nft_scoped_fw` (#114) from the per-port
  allowlist `vaultwarden_firewall.ports`, which is **per-host** and lives in
  `inventory/host_vars/<host>/vars.yml` (#140) — the role default is `{}`, so a host
  that deploys this role without declaring one fails the `nft_scoped_fw` assert rather
  than silently inheriting another host's reverse-proxy IP. Vaultwarden runs on
  `eq12_docker` only today, where NPM proxies `bw/wv.<domain>` ->
  `deb-docker.lan:8086`. Every real (non-check) deploy
  probes the kernel for the table, reloads inline when it is missing or the ruleset
  changed, and hard-asserts — a `RemainAfterExit` oneshot reports "active" even after an
  external `flush ruleset`, so unit state proves nothing.
- **Pre-upgrade backups are gated on the vault data, not the container (#107).** Whenever
  `/data/vaultwarden` holds data and the deploy would hand it to a different image —
  including a container-absent start after a `docker rm` — the role stops the container
  (if any), archives the data to `{{ data_mount }}/backups/vaultwarden-<ts>.tgz`, and
  prunes to `vaultwarden_backup_retention` (default 7, asserted >= 1). A failed backup
  discards a partial archive, restarts the vault (if any) on its existing image, and
  aborts with the underlying error rather than upgrading unbacked. A routine no-op deploy
  stops nothing and archives nothing. The probe distinguishes "no data directory" from
  "directory unreadable" and fails on the latter — silently reading an unmountable vault
  as "empty" is how an upgrade goes unbacked.
- Traffic from clients arrives over TLS via the NPM reverse proxy; 8086 itself is plain
  HTTP and must never be exposed beyond the allowlist above.
- Monitor `/data/vaultwarden/vaultwarden.log` for `Invalid admin token` and other
  suspicious access attempts.

The service runs on port 8086 and provides the web vault interface for user access and administration.

## Bump log

`vaultwarden/server` floats on `:latest` with the `enable` + `monitor-only` posture:
watchtower reports a new digest, and only a deliberate
`task deploy:service -- --limit eq12_docker --tags vaultwarden` adopts it. The role's own
gate pulls the image, compares its id against the running container, and takes the
`vaultwarden-<ts>.tgz` archive **only when they differ** — so a routine no-op deploy stops
nothing. Nothing else records the running version; this table is that record. Same
convention as `roles/services/watchtower/README.md`.

**Caveat that cost time in #275:** watchtower's notification names the digest it staged at
its last scan, not what a deploy will adopt — `pull: always` re-consults the registry, and
`:latest` may have moved on. Read the landed version out of the running container.

| Date | From → To | Notes |
| ---- | --------- | ----- |
| 2026-09-17 | 1.37.2 → **1.37.3** (#275) | Landed version matched what watchtower reported. Security-weighted release: 2FA remember-tokens are now revoked when credentials or 2FA change, prelogin and auth-request endpoints are rate limited, 2FA failures log IP and username, and admins can reset a user's 2FA. Also fixes password change against newer web-vault clients and a MariaDB 12.2.2 migration (not our backend — we are SQLite on `/data/vaultwarden`). Adds `SSO_SIGNUPS_ALLOWED`; we set neither it nor any new variable, so `templates/env.j2` is unchanged. **No breaking changes, and existing `$argon2id$` `ADMIN_TOKEN` hashes stay valid** — the role's PHC-shape assert (the `Assert the Vaultwarden admin token is an Argon2id PHC hash` task) passed unchanged. **Verified 2026-09-17 06:21–06:30Z:** pre-upgrade archive `vaultwarden-20260916T232106.tgz` (6.8 MB) written and the retention prune dropped the oldest; `Version 1.37.3` in the startup banner; `/alive` returns a live timestamp; container `healthy`. Rollback tag, digest-verified against the running image before the apply: `vaultwarden/server:1.37.2`. |
| 2026-10-08 | 1.37.3 → **1.37.4** (#296) | Landed version matched what watchtower reported (`efb3cde96201`, registry unchanged at 03:24Z and 03:32Z). **Security release: seven advisories**, the High one (8.1) being that revoked organization members kept access to the org vault's items; the rest cover 2FA, org invitations, attachments, org event logs, cipher sharing and the org API key. Upgrade notes checked against our config, none reach us: `X-Forwarded-For` client-IP selection is now rightmost-untrusted (we set `IP_HEADER: CF-Connecting-IP`, single-valued); removed `EXPERIMENTAL_CLIENT_FEATURE_FLAGS` entries and `DUO_USE_IFRAME` (we set neither); legacy `/identity/accounts/register` and `/api/accounts/prelogin` removed (healthcheck uses `/alive`); and `bw send receive` stops working on CLI 2026.4.2 and older (Sends themselves are unaffected). Web vault unchanged at v2026.7.0. **One SQLite migration, `20260902120000` (`ALTER TABLE users ADD COLUMN key_id`), whose `down.sql` is empty — so an image rollback alone does not undo it; the clean rollback is the pre-upgrade archive — which discards every vault write made after 03:33Z.** `ADMIN_TOKEN` handling untouched, and the PHC-shape assert passed. **Verified 03:36–03:40Z:** pre-upgrade archive `vaultwarden-20261007T203348.tgz` (6.8 MB, host-local timestamp = 03:33Z) written and retention held at 7; `Version 1.37.4` in the startup banner; `/alive` 200 with a live timestamp; container `healthy`; no `WARN`/`ERROR`/`malformed` in the log; migration `20260902120000` recorded and `users.key_id` present (read-only `PRAGMA table_info`). Rollback tag: `vaultwarden/server:1.37.3` (`1587c45feaa4`), restore the archive with it. |
| 2026-11-03 | 1.37.4 → **1.37.5** (#312) | Watchtower reported `4fe17f415f90`, which landed as notified. Hub maps it to `1.37.5` and `latest`. The amd64 manifest moved `2bb2e0344616 → f8863ab25193`, and the registry had not drifted when re-checked immediately before the apply. **Security release with two advisories**, private pending CVE assignment: website icons (GHSA-x9cq-f669-vrr4, Medium 5.3) and emergency access (GHSA-9pjj-f9g5-3x4c, Medium 4.3). **The upgrade note that could have bricked startup:** invalid config values now abort startup, and numeric options have tighter types. Every numeric value in `files/compose.yaml` was checked against the 1.37.5 `src/config.rs` declarations before the apply, and all are in range: `LOGIN_RATELIMIT_*` and `ADMIN_RATELIMIT_*` (u16, ≥1; we set 10/60), `SIGNUPS_VERIFY_RESEND_TIME` (u32; 3600), `SIGNUPS_VERIFY_RESEND_LIMIT` (u16; 5), `SMTP_PORT` (u16; 587). `WEBSOCKET_ENABLED` no longer appears in `config.rs` at all, so it is ignored, not rejected. It is dead config, harmless, and could be dropped. The bundled web vault is now v2026.10.1. **Backup**: the role's gate stopped the container and archived it to `vaultwarden-20261102T184625.tgz` (6,921,425 bytes, local time). `gzip -t` passed and the archive contains `db.sqlite3`, `rsa_key.pem` and `rsa_key.pub.pem`. **Verified 02:47Z**: the startup banner reads `Version 1.37.5`. The container is `healthy` with `RestartCount=0`, `/alive` returns 200, and `inet vaultwarden_fw` is present. `/data/vaultwarden/vaultwarden.log` (`LOG_LEVEL: warn`) has no writes since 11-01, so the restart produced no warnings or errors. An end-to-end client login and sync was not exercised. **Rollback**: `vaultwarden/server:1.37.4` still resolves to the exact superseded amd64 manifest `2bb2e0344616`. Pair it with the archive above, because any SQLite schema migration is one-way. |
| 2026-12-24 | 1.37.5 → **1.38.0** (#376) | Watchtower reported `56a42f2a8c00`, which landed as notified. Amd64 manifest `f8863ab25193 → 95bb647cb333`. **Security release with two Medium advisories**, private pending CVE assignment: admin panel role changes (GHSA-mjm7-vhfm-hjp7, 6.8) and account recovery enrollment (GHSA-9f85-5g8x-mrr8, 5.7). **Client compatibility:** clients 2026.12.0+ need this server version, and accounts *created* on 1.38.0 use V2 encryption and can't be used with clients older than 2026.10.1. Existing accounts are unchanged for now. `ENFORCE_SINGLE_ORG_WITH_RESET_PW_POLICY` now defaults to `true`; we don't set it. **Known bug, accepted:** some SQLite transactions fail at once with `database is locked` when another write is in flight (dani-garcia/vaultwarden#8142). They roll back cleanly; the fix (#8143) is on main but not in a release yet. **One-way:** 13 SQLite migrations applied (`__diesel_schema_migrations` 58 → 71), so the clean rollback is `vaultwarden/server:1.37.5` (still resolves to the superseded image) **plus** the pre-upgrade archive, which loses every vault write made after 05:44Z. **Backup:** `vaultwarden-20261223T214357.tgz` (host-local timestamp), 7,456,143 bytes, readable, contains `db.sqlite3`. **Applied** 05:43:53–05:44:30Z, `failed=0`. **Verified** by comparing the archived database with the live one: 4 users, 2114 ciphers, 15 folders, 3 organizations and 34 devices in both, `integrity_check` ok in both. `/alive` answers, container `healthy`, no errors logged. A client login was not tested. |
