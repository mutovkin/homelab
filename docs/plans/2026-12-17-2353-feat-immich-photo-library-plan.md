---
title: Immich with a read-only photo library and automatic stacking - Plan
type: feat
date: 2026-12-17
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-brainstorm
---

# Immich with a read-only photo library and automatic stacking - Plan

Tracking: Part 1 is #368. Part 2 and the deferred items get their own issues.

**Goal:** one tile per shot in Immich for the existing NAS photo archive, without moving, renaming or modifying a single archive file.

## Scope
- In: Immich enabled on the N5 Pro Docker host; NAS storage for Immich data; read-only photo library; stacking script; snapshots and database backup.
- Out (later plans): Echo Show frames, family onboarding and Google Photos import, home-videos library, Jellyfin.
- Prerequisite outside this repo: a split-tunnel WireGuard profile for away-from-home access. Immich is never exposed to the internet.

## Decisions carried forward
- Lightroom and the existing sync stay the only writers to the archive; Immich only reads it.
- Ratings and keywords are edited in Lightroom; family input in Immich uses favourites, albums and people.
- Unedited DNG renderings are acceptable as covers where no export exists. No manual export pass.
- Phone uploads, previews and transcodes live on the NAS; the database and ML model cache stay on local SSD.
- Private values (domain, addresses, names, album titles) go in the vault or stay out of the repo; prose uses `<domain>`.

## Part 1: Immich running
1. New NAS dataset for Immich data, exported read-write to the Docker host over the host-only NFS network.
2. Photo archive exported read-only to the same host, and mounted read-only in the container (two independent locks).
3. Upload location moved off the container's local disk onto the new dataset; storage template on, so uploads are readable folders per user and date.
4. Scheduled ZFS snapshots on both the archive and the Immich dataset.
5. Scheduled Immich database dump onto the NAS dataset, with a restore drill that compares object counts.
6. Enable the latent role on the host; add the vault secret; confirm rootfs space for the ROCm ML image first.
7. Trial: one bracket-heavy album as the only import path. Check DNG, 16-bit JXL and TIFF rendering, sidecar ratings and keywords, and GPU use by ML and transcoding.
8. Only after the trial passes: widen the import path to the full archive, with a nightly scan.

## Part 2: stacking script
1. A small scheduled job that talks only to the Immich API. It creates and updates stacks; it never touches files.
2. Version stacks: group assets whose filenames share the leading date-time-camera-number prefix. Extra patterns cover the older naming schemes.
3. Sequence stacks: group consecutive frames from one camera shot within about two seconds, covering both brackets and bursts.
4. Cover choice, in order: newest-generation export by filename keyword, then format (JXL, JPEG, TIFF, HEIC), then denoised DNG, then camera DNG, then raw.
5. Sequence cover: the frame with the median exposure, which is the zero-EV frame of a bracket; first frame when exposures are equal.
6. Dry-run mode that prints proposed stacks and covers; idempotent re-runs; rebuilds stacks for files that moved.
7. A report of same-file copies found in two albums, for optional manual cleanup. The script deletes nothing.

## Acceptance
- A write attempt into the archive from inside the container fails, and archive checksums on the trial album are unchanged after a full scan and stack run.
- On the trial album, tile count equals the expected distinct-shot count, and a hand-checked sample of covers is right, including bracket covers.
- A second stack run reports zero changes.
- ML jobs show GPU activity; a phone upload lands on the NAS dataset in the templated folder.
- Database restore drill passes.

## Open, to settle during the trial
- Whether a metadata edit on a read-only asset is kept in Immich's database or lost on rescan.
- Whether the Immich API exposes enough exposure data for the median rule, or the script must read EXIF from files.
- Preview storage size per asset, measured on the trial album before the full import.
