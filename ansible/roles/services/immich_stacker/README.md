# immich_stacker

Runs [immich-stacker](https://github.com/mutovkin/immich-stacker) beside Immich (#370):
one container that looks at the photo archive and at Immich every hour and groups the
files of one shot (RAW, DxO DNG, exports, brackets) into Immich stacks, plus three
albums. It talks to Immich over the API and reads the archive read-only. Upstream guide:
`docs/service.md` in that repository, at the pinned version.

**Status: NOT deployed. Check mode only; no guard below has been seen to fail.**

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
  the read-only NFS mount then stops a write, so the role proves both things with a
  throwaway container before every start: every file and folder is readable, and a
  write fails with "Read-only file system".
- The archive is Immich's own read-only NFS volume (`immich_immich_photos`), mounted at
  the same path Immich uses.
- The Immich API key and the database password are 0400 files, never environment
  variables. The key is the one made for stacking; it must never gain `asset.update` or
  `asset.delete`.

## Journals

`{{ immich_stacker_journal_dir }}` (local disk; the tool uses file locks) records which
stacks the tool made and which the owner took apart. Without it the service would plan
to remake dissolved stacks, so the role refuses to start on an empty folder.

- Seed once from the machine that ran the tool by hand:
  `-e immich_stacker_seed_journals=~/.local/state/immich-stack`. Existing files on the
  host are never overwritten.
- **Not backed up yet.** The container host has no backup of local data. A copy to the
  NAS is a precondition for `immich_stacker_apply: true`.

## First run

The first run reads every photo in full for a checksum (about 7.4 TB, 2 files at a
time). It is resumable. Host_vars carry `SERVICE_TIMEOUT: 24h` in
`immich_stacker_settings_extra` for it; remove that once the first plan is logged. Start
it only when Immich's job queues are empty: the service holds back stacks in folders
whose photos have no metadata yet, so an early plan is incomplete.

## What the deploy proves

After 45 seconds: the container is running with no restarts, has logged at least one
line and no `run failed`. That catches a wrong key, URL, database or mount. It does NOT
prove a plan: read the log for `dry run finished`, `nothing to do` or `changes applied`.

## Undo

`-e immich_stacker_undo_journal=<file>` replaces the service with a one-shot `undo` of
that journal (newest first, one deploy each). The next plain deploy starts `serve`
again, with whatever `immich_stacker_apply` says. Never exercised here.

## Updates

Pinned by version and digest, no watchtower labels, so no notifications. Before a bump:
read the release notes, set `immich_stacker_apply: false`, deploy, read the plan.

| Date | Landed version | Note |
| ---- | -------------- | ---- |
