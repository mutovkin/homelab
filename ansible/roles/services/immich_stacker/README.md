# immich_stacker

Runs [immich-stacker](https://github.com/mutovkin/immich-stacker) beside Immich (#370):
one container that looks at the photo archive and at Immich every hour and groups the
files of one shot (RAW, DxO DNG, exports, brackets) into Immich stacks, plus three
albums. It talks to Immich over the API and reads the archive read-only. Upstream guide:
`docs/service.md` in that repository, at the pinned version.

**Status: deployed on n5pro_docker since 2026-12-25, applying changes since the same day**
(the owner read the first dry plan). Which guards
have been seen to fail is listed under "What the deploy proves".

## What runs

| Container | Image | Purpose |
| --------- | ----- | ------- |
| `immich-stacker` | `ghcr.io/mutovkin/immich-stacker`, exact version + digest | the service |
| `immich-stacker-postgres` | `postgres:18` | cache of file checksums and tags; rebuildable, never backed up |

No ports, no proxy, no Docker socket. Both join Immich's `immich_network` as an external
network (the n5pro subnet pins are full), so like ImmichFrame they can reach Immich's
database, cache and ML containers as well as `immich-server`.

## Dry by default

`immich_stacker_apply: false` runs `serve`, which logs its plan and changes nothing.
`true` runs `serve --apply`, which creates stacks. Flip it in host_vars only after the
owner has read a plan, and only with the journals backed up (below).

## Identity and access

- Runs as 1000:1000 by default with the archive's group (`immich_stacker_photos_gid`)
  added. On n5pro_docker it runs as the archive's owner (3000:3000) instead, because
  thousands of files there are owner-only and the group cannot open them. Nothing but
  the read-only NFS mount then stops a write, so the role proves three things with a
  throwaway container before every start: every file and folder is readable, the
  volume is an NFS mount that is read-only in its own options (the probe's `:ro` bind
  would refuse a write by itself, so the refusal alone proves nothing about the
  volume), and a write fails with "Read-only file system".
- The archive is Immich's own read-only NFS volume (`immich_immich_photos`), mounted at
  the same path Immich uses.
- The Immich API key and the database password are 0400 files, never environment
  variables. The key is the one made for stacking; it must never gain `asset.update` or
  `asset.delete`.

## Journals

`<data_mount>/immich_stacker/state/.local/state/immich-stack` (local disk; the tool uses file locks) records which
stacks the tool made and which the owner took apart. Without it the service would plan
to remake dissolved stacks, so the role refuses to start on an empty folder.

- Seed once from the machine that ran the tool by hand:
  `-e immich_stacker_seed_journals=~/.local/state/immich-stack`. Existing files on the
  host are never overwritten.
- **Copied to the NAS every 10 minutes** (#391) when
  `immich_stacker_journal_backup_volume` names a docker NFS volume: on n5pro_docker
  that is Immich's data volume, folder `stacker-journals`, which the NAS snapshots.
  Files are never deleted there, and each run compares every copy byte for byte. Every
  deploy runs the copy once and fails if it does. The role refuses
  `immich_stacker_apply: true` without it.
- Restore: copy the folder from the NAS to the operator machine and seed it as above
  into an empty journal folder. Not rehearsed end to end.

## First run

The first run reads every photo in full for a checksum (about 7.4 TB, 2 files at a
time). It is resumable. A first run needs `SERVICE_TIMEOUT: 24h` in
`immich_stacker_settings_extra` (the default is 6h); n5pro_docker carried it until its
first plan was logged on 2026-12-25. Start a first run only when Immich's metadata
extraction queue is empty (thumbnails, faces, search and OCR do not matter): the service holds back stacks in folders
whose photos have no metadata yet, so an early plan is incomplete.

## What the deploy proves

| Check | Seen failing |
| ----- | ------------ |
| every file and folder in the archive is readable by the service user | yes, 2026-12-25: as 1000 + group 3000, `unreadable=7408`, `changed=0` |
| the archive volume exists (a missing one would be created empty by the probe) | yes, 2026-12-25: a made-up volume name, `changed=0`, no volume created |
| the archive volume is NFS and read-only in its own mount options | yes, 2026-12-25: aimed at Immich's read-write data volume, `mount=nfs4 … rw,…`, `changed=0` |
| a write into the archive fails with "Read-only file system" | no |
| the image's healthcheck says healthy, this container logged `service started`, no `run failed` in the last 10 minutes | no |
| a seed folder holds journals and all of them reached the host | yes, 2026-12-25: an empty folder, `changed=0` (the missing-file clause: no) |
| the boot heal unit ran without error | no |
| undo: the journal exists, the one-shot exits 0 | no, never exercised |
| `immich_stacker_apply: true` needs a journal backup volume | yes, 2026-12-25: `changed=0` |
| the journal copy lands on an NFS volume and every copy matches | yes, 2026-12-25: aimed at a local volume, nothing copied (the mismatch clause: no) |

That catches a wrong database or mount. A wrong Immich key or URL shows only when the
first scan ends, because the service scans before it first calls Immich. It does NOT
prove a plan: read the log for `dry run finished`, `nothing to do` or `changes applied`.

## Boot order and secrets

- `immich-stacker-heal.service` runs `docker compose up -d` at boot, after
  `immich-nfs-heal.service` has waited for the NFS exports. Without it a CT that boots
  before TrueNAS leaves the service down, because the archive volume is mounted when
  the container starts. It skips a stack whose last deploy was a one-shot `undo`. The
  deploy runs the unit once; a real cold boot has not been tested.
- A new API key in the vault restarts the service on the next deploy (the key file is
  read once at startup). Never seen firing.
- A new database password does NOT reach postgres: it applies the password only when
  its data folder is first made. The cache is rebuildable, so to rotate: stop the
  stack, delete `pgdata`, deploy, and accept one full rescan. Nothing in the role
  enforces this: a changed password with the old `pgdata` deploys green and breaks at
  the service's next restart.

## Undo

`-e immich_stacker_undo_journal=<file>` replaces the service with a one-shot `undo` of
that journal (newest first, one deploy each). The deploy checks the journal exists,
waits for the one-shot and requires exit code 0. Repeating the same undo deploy runs
the undo again. The next plain deploy starts `serve`
again, with whatever `immich_stacker_apply` says. Never exercised here.

## Updates

The service is pinned by version and digest and carries no watchtower labels, so no
notifications for it; its `postgres:18` is `enable` + `monitor-only`. Before a bump:
read the release notes, set `immich_stacker_apply: false`, deploy, read the plan.

| Date | Landed version | Note |
| ---- | -------------- | ---- |
| 2026-12-25 | 0.1.0 (digest in `defaults/main.yml`) | First deploy (#370), dry. First plan: 235,931 assets, 53,482 stacks (39,800 to create, 13,681 already right), 0 conflicts, 58 unreadable files. The Proxmox host was rebooted mid-scan; the service came back by itself and finished. |
