#!/usr/bin/env python3
"""Stack the files that belong to one shot in Immich (#370).

Immich has no automatic stacking. The photo archive holds several files per shot
(camera RAW, a DxO-processed DNG, exports), plus exposure brackets and bursts, so an
unstacked timeline shows the same picture two or three times. This script groups them
through the Immich API and picks the cover.

It creates and regroups STACKS only. It never deletes, moves or edits a photo. A stack
that mixes in files the script would not group is reported and left alone; a stack that
lies wholly inside an intended group is replaced by the larger one. A cover that differs
from the script's choice is left alone unless --fix-covers is given.

Dry run by default; pass --apply to change anything. Every --apply writes a journal, and
--undo <journal> reverses that run. Standard library only.

    scripts/immich-stack.py --url https://photos.<domain> --key-file ~/.config/immich/stacking-api-key \\
        --path-prefix "/mnt/photos/2021/2021-09-06 - Getty Villa"

Grouping
  version   files in one album whose names share the shot prefix
            (YYYYMMDD-HHMMSS-<counter>), whatever subfolder they sit in
  sequence  brackets and bursts: shots from one camera with consecutive counters whose
            capture times AND file-name times are within --gap seconds (plus the previous
            exposure time). Shots without an EXIF capture date are never chained.
            A bracket repeated back to back is one stack PER bracket: a new stack starts
            when a frame's exposure falls back inside the range the sequence already
            spans. That holds for orders where each frame widens the range (0 + - ++ --,
            or - 0 +); other orders and sub-half-stop brackets come out as smaller or
            merged stacks.

Cover, best first
  export marked final > other export (JXL/JPEG/TIFF/HEIC/PNG) > merged DNG (HDR/pano)
  > DxO DNG > camera DNG > in-camera JPEG beside its RAW > camera RAW
  In a sequence the frame nearest the median exposure of its shots wins, which is the
  0 EV frame of a symmetric bracket; among several files of that frame, the most recently
  modified export.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone

SHOT_RE = re.compile(r"^(\d{8})-(\d{6})-([A-Za-z_]*?)(\d{3,})(?![0-9])")
EXPORT_EXT = {"jxl": 0, "jpg": 1, "jpeg": 1, "heic": 2, "tif": 3, "tiff": 3, "png": 4}
RAW_EXT = {"rw2", "cr2", "cr3", "crw", "arw", "sr2", "srf", "orf", "nef", "nrw", "raf", "srw",
           "pef", "mrw", "x3f", "dcr", "kdc", "raw", "rwl", "3fr", "erf", "iiq"}
FINAL_RE = re.compile(r"(?i)(?:^|[-_ ])final(?:[-_ .]|$)")
MERGED_RE = re.compile(r"(?i)[-_ ](hdr|pano|panorama)(?:[-_ .]|$)")

# Cover classes, best first.
C_FINAL, C_EXPORT, C_MERGED, C_DXO, C_DNG, C_CAMJPEG, C_RAW, C_OTHER = range(8)
CLASS_NAMES = ["final export", "export", "merged DNG", "DxO DNG", "camera DNG", "camera JPEG",
               "camera RAW", "other"]


class ApiError(Exception):
    pass


def parse_shot(name: str):
    """(date, time, camera prefix, counter) for a modern file name, else None."""
    m = SHOT_RE.match(name)
    if not m:
        return None
    return m.group(1), m.group(2), m.group(3), int(m.group(4))


def shot_name_time(shot):
    try:
        return datetime.strptime(shot[0] + shot[1], "%Y%m%d%H%M%S")
    except ValueError:
        return None


def classify(name: str) -> int:
    stem, _, ext = name.rpartition(".")
    ext = ext.lower()
    if ext in EXPORT_EXT:
        return C_FINAL if FINAL_RE.search(stem) else C_EXPORT
    if ext == "dng":
        if "dxo" in stem.lower():
            return C_DXO
        if MERGED_RE.search(stem):
            return C_MERGED
        return C_DNG
    if ext in RAW_EXT:
        return C_RAW
    return C_OTHER


def is_bare_shot_name(name: str) -> bool:
    """True for `<date>-<time>-<counter>.<ext>` with nothing after the counter."""
    m = SHOT_RE.match(name)
    rest = name[m.end():] if m else ""
    return rest.startswith(".") and rest.count(".") == 1


def album_of(path: str, root: str) -> str:
    """First two directories under the library root: <year>/<album>."""
    root = root.rstrip("/") + "/"
    rel = path[len(root):] if path.startswith(root) else path.lstrip("/")
    parts = rel.split("/")[:-1]
    return "/".join(parts[:2])


def parse_time(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def exposure_seconds(value):
    if value in (None, ""):
        return None
    try:
        if isinstance(value, str) and "/" in value:
            num, den = value.split("/", 1)
            return float(num) / float(den)
        return float(value)
    except (ValueError, ZeroDivisionError):
        return None


def exposure_value(exif):
    """EV normalised to ISO 100. Lower means a brighter exposure. None if unknown."""
    t = exposure_seconds(exif.get("exposureTime"))
    n = exif.get("fNumber")
    iso = exif.get("iso")
    if not t or not n or not iso or t <= 0 or n <= 0 or iso <= 0:
        return None
    return math.log2(n * n / t) - math.log2(iso / 100.0)


class Asset:
    __slots__ = ("id", "name", "path", "cls", "shot", "album", "taken", "has_capture_date",
                 "modified", "ev", "exposure", "camera", "stack_id")

    def __init__(self, raw: dict, root: str):
        exif = raw.get("exifInfo") or {}
        self.id = raw["id"]
        self.name = raw.get("originalFileName") or os.path.basename(raw.get("originalPath", ""))
        self.path = raw.get("originalPath", "")
        self.cls = classify(self.name)
        self.shot = parse_shot(self.name)
        self.album = album_of(self.path, root)
        capture = parse_time(exif.get("dateTimeOriginal"))
        # Without an EXIF capture date Immich falls back to a FILE date, and files written
        # in one batch sit seconds apart whatever day they were taken.
        self.has_capture_date = capture is not None
        self.taken = capture or parse_time(raw.get("localDateTime"))
        self.modified = parse_time(raw.get("fileModifiedAt"))
        self.ev = exposure_value(exif)
        self.exposure = exposure_seconds(exif.get("exposureTime")) or 0.0
        self.camera = (exif.get("make") or "", exif.get("model") or "")
        self.stack_id = (raw.get("stack") or {}).get("id")


def build_groups(assets, gap: float):
    """Return (groups, unmatched, cross_album).

    groups       list of asset lists, each one intended stack (2+ assets)
    unmatched    assets whose names do not follow the shot naming scheme
    cross_album  {shot key: [albums]} for shots present in more than one album
    """
    versions = defaultdict(list)
    unmatched = []
    albums_by_shot = defaultdict(set)
    for a in assets:
        if a.shot is None:
            unmatched.append(a)
            continue
        versions[(a.album, a.shot)].append(a)
        albums_by_shot[a.shot].add(a.album)
    cross_album = {s: sorted(al) for s, al in albums_by_shot.items() if len(al) > 1}

    # An in-camera JPEG (bare shot name, RAW beside it) is not an export of the RAW.
    for members in versions.values():
        if any(m.cls in (C_RAW, C_DNG) for m in members):
            for m in members:
                if m.cls == C_EXPORT and is_bare_shot_name(m.name):
                    m.cls = C_CAMJPEG

    # One representative per shot for sequence detection: the file closest to the camera.
    by_stream = defaultdict(list)
    for (album, shot), members in versions.items():
        rep = max(members, key=lambda m: (m.cls != C_OTHER, m.has_capture_date, m.cls))
        ev = rep.ev if rep.ev is not None else next((m.ev for m in members if m.ev is not None), None)
        by_stream[(album, shot[2], rep.camera)].append({
            "counter": shot[3], "taken": rep.taken if rep.has_capture_date else None,
            "name_time": shot_name_time(shot), "exposure": rep.exposure, "key": (album, shot), "ev": ev})

    parent = {key: key for key in versions}

    def find(k):
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    for stream in by_stream.values():
        stream.sort(key=lambda r: (r["counter"], r["name_time"] or datetime.min))
        seq_evs = []  # exposures of the sequence being built, first frame first
        for prev, cur in zip(stream, stream[1:]):
            if not seq_evs:
                seq_evs = [prev["ev"]]
            linked = frames_adjacent(prev, cur, gap)
            if linked and starts_new_bracket(seq_evs, cur["ev"]):
                linked = False
            if linked:
                parent[find(cur["key"])] = find(prev["key"])
                seq_evs.append(cur["ev"])
            else:
                seq_evs = [cur["ev"]]

    merged = defaultdict(list)
    for key, members in versions.items():
        merged[find(key)].extend(members)
    groups = [g for g in merged.values() if len(g) > 1]
    return groups, unmatched, cross_album


def frames_adjacent(prev, cur, gap: float) -> bool:
    """Consecutive counters, and BOTH clocks agree the frames are moments apart."""
    if cur["counter"] != prev["counter"] + 1:
        return False
    if prev["taken"] is None or cur["taken"] is None:
        return False
    if prev["name_time"] is None or cur["name_time"] is None:
        return False
    allowed = gap + prev["exposure"]
    by_exif = (cur["taken"] - prev["taken"]).total_seconds()
    by_name = (cur["name_time"] - prev["name_time"]).total_seconds()
    # File names carry whole seconds, hence the extra second.
    return 0 <= by_exif <= allowed and 0 <= by_name <= allowed + 1


def starts_new_bracket(seq_evs, ev, burst_spread=0.45, margin=0.15) -> bool:
    """True when `ev` restarts a bracket.

    In the common bracket orders every frame after the first EXTENDS the exposure range.
    A frame that lands back inside the range the sequence already covers is therefore
    taken as the first frame of the next bracket, even when auto-exposure moved the base
    a little between the two. A burst (exposures within `burst_spread` EV of each other)
    never restarts.
    """
    known = [e for e in seq_evs if e is not None]
    if ev is None or len(known) < 2:
        return False
    lo, hi = min(known), max(known)
    if hi - lo <= burst_spread:
        return False
    return lo - margin <= ev <= hi + margin


def pick_cover(group):
    best = min(a.cls for a in group)
    pool = [a for a in group if a.cls == best]
    # The median is taken over the SHOTS of the sequence, not over the pool: when only
    # some frames of a bracket were processed, the cover is still the processed frame
    # nearest the bracket's middle exposure.
    per_shot = {}
    for a in group:
        if a.ev is not None:
            per_shot.setdefault(a.shot, a.ev)
    if len({a.shot for a in pool}) > 1 and per_shot:
        mid = statistics.median(per_shot.values())

        def distance(a):
            ev = per_shot.get(a.shot)
            return abs(ev - mid) if ev is not None else float("inf")

        nearest = min(distance(a) for a in pool)
        first_shot = min((a for a in pool if distance(a) == nearest),
                         key=lambda a: (a.taken.timestamp() if a.taken else 0.0, a.name)).shot
        pool = [a for a in pool if a.shot == first_shot]
    return max(pool, key=lambda a: (
        a.modified.timestamp() if a.modified else 0.0,
        -EXPORT_EXT.get(a.name.rpartition(".")[2].lower(), 9),
        a.name))


def plan(groups, existing, fix_covers=False):
    """Compare intended stacks with existing ones.

    existing: {stack id: (primary asset id, frozenset(asset ids))}
    Returns a list of (action, group, cover, stack ids involved).
    """
    actions = []
    for group in groups:
        cover = pick_cover(group)
        want = frozenset(a.id for a in group)
        touching = {a.stack_id for a in group if a.stack_id}
        if not touching:
            actions.append(("create", group, cover, []))
            continue
        known = [sid for sid in touching if sid in existing]
        if len(known) != len(touching):
            actions.append(("conflict", group, cover, sorted(touching)))
            continue
        if len(known) == 1 and existing[known[0]][1] == want:
            if existing[known[0]][0] == cover.id:
                actions.append(("ok", group, cover, known))
            else:
                # Same files, another cover: that may be the owner's own choice.
                actions.append(("recover" if fix_covers else "cover-differs", group, cover, known))
            continue
        # Regroup only when every existing stack lies wholly inside the intended one.
        if all(existing[sid][1] <= want for sid in known):
            actions.append(("regroup", group, cover, sorted(known)))
        else:
            actions.append(("conflict", group, cover, sorted(known)))
    return actions


class Immich:
    def __init__(self, url: str, key: str):
        self.base = url.rstrip("/") + "/api"
        self.key = key

    def call(self, method: str, path: str, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={
            "x-api-key": self.key, "Accept": "application/json", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as err:
            detail = err.read().decode(errors="replace")[:300]
            raise ApiError(f"{method} {path}: HTTP {err.code} {detail}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            raise ApiError(f"{method} {path}: {err}") from None
        return json.loads(raw) if raw else None

    def assets(self, library_id=None):
        page = "1"
        while page:
            body = {"size": 1000, "page": int(page), "withExif": True, "withStacked": True, "type": "IMAGE"}
            if library_id:
                body["libraryId"] = library_id
            res = self.call("POST", "/search/metadata", body)["assets"]
            yield from res["items"]
            page = res.get("nextPage")

    def stacks(self):
        return {s["id"]: (s["primaryAssetId"], frozenset(a["id"] for a in s["assets"]))
                for s in self.call("GET", "/stacks")}


def load_assets(raw_assets, root, path_prefix=None):
    """Asset objects in scope, one per id. Raw API dicts are not kept (about 6 KB each)."""
    seen = {}
    for raw in raw_assets:
        if raw.get("isTrashed") or raw.get("isOffline") or raw["id"] in seen:
            continue
        if path_prefix and not raw.get("originalPath", "").startswith(path_prefix):
            continue
        seen[raw["id"]] = Asset(raw, root)
    return list(seen.values())


def ordered_ids(group, cover):
    return [cover.id] + [a.id for a in sorted(group, key=lambda a: a.name) if a is not cover]


def apply_actions(api, actions, existing, journal):
    """Carry out the plan. One failed action never stops the rest. Returns (done, failed)."""
    done, failed = Counter(), 0
    todo = [a for a in actions if a[0] in ("create", "recover", "regroup")]
    for n, (action, group, cover, sids) in enumerate(todo, 1):
        entry = {"action": action, "cover": cover.name}
        try:
            if action == "create":
                entry["created"] = api.call("POST", "/stacks", {"assetIds": ordered_ids(group, cover)})["id"]
            elif action == "recover":
                entry.update(stack=sids[0], old_primary=existing[sids[0]][0])
                api.call("PUT", f"/stacks/{sids[0]}", {"primaryAssetId": cover.id})
            else:
                entry["removed"] = [{"primary": existing[s][0], "assets": sorted(existing[s][1])} for s in sids]
                for sid in sids:
                    api.call("DELETE", f"/stacks/{sid}")
                entry["created"] = api.call("POST", "/stacks", {"assetIds": ordered_ids(group, cover)})["id"]
            done[action] += 1
        except ApiError as err:
            failed += 1
            entry["error"] = str(err)
            print(f"  FAILED [{action}] {cover.name}: {err}", file=sys.stderr)
        journal.write(json.dumps(entry) + "\n")
        journal.flush()
        if n % 500 == 0:
            print(f"  ... {n}/{len(todo)}")
    return done, failed


def undo(api, journal_path):
    """Reverse one --apply run from its journal, newest change first."""
    with open(journal_path, encoding="utf-8") as fh:
        entries = [json.loads(line) for line in fh if line.strip()]
    current = api.stacks()
    done, failed = Counter(), 0
    for entry in reversed(entries):
        try:
            if entry.get("created") and entry["created"] in current:
                api.call("DELETE", f"/stacks/{entry['created']}")
                done["stack removed"] += 1
            for old in entry.get("removed", []):
                ids = [old["primary"]] + [i for i in old["assets"] if i != old["primary"]]
                api.call("POST", "/stacks", {"assetIds": ids})
                done["stack restored"] += 1
            if entry.get("action") == "recover" and "error" not in entry and entry["stack"] in current:
                api.call("PUT", f"/stacks/{entry['stack']}", {"primaryAssetId": entry["old_primary"]})
                done["cover restored"] += 1
        except ApiError as err:
            failed += 1
            print(f"  FAILED undo of {entry.get('cover')}: {err}", file=sys.stderr)
    print(f"undo: {dict(done) or 'nothing to do'}; {failed} failed")
    return 1 if failed else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--url", required=True, help="Immich base URL, without /api")
    ap.add_argument("--key-file", required=True, help="file holding the API key (never passed on the command line)")
    ap.add_argument("--root", default="/mnt/photos", help="library root as Immich sees it (default: %(default)s)")
    ap.add_argument("--path-prefix", help="only consider assets whose path starts with this")
    ap.add_argument("--library-id", help="only consider assets of this library")
    ap.add_argument("--gap", type=float, default=2.0, help="max seconds between sequence frames (default: %(default)s)")
    ap.add_argument("--apply", action="store_true", help="make the changes (default: dry run)")
    ap.add_argument("--fix-covers", action="store_true",
                    help="also reset the cover of stacks whose files match but whose cover differs")
    ap.add_argument("--journal-dir", default="~/.local/state/immich-stack",
                    help="where --apply writes its journal (default: %(default)s)")
    ap.add_argument("--undo", metavar="JOURNAL", help="reverse the --apply run recorded in this journal, then exit")
    ap.add_argument("--show", type=int, default=8, help="how many planned stacks to print (default: %(default)s)")
    args = ap.parse_args(argv)

    with open(os.path.expanduser(args.key_file), encoding="utf-8") as fh:
        key = fh.read().strip()
    if not key:
        raise SystemExit(f"{args.key_file} is empty")
    api = Immich(args.url, key)

    try:
        if args.undo:
            return undo(api, os.path.expanduser(args.undo))
        assets = load_assets(api.assets(args.library_id), args.root, args.path_prefix)
        existing = api.stacks()
    except ApiError as err:
        raise SystemExit(f"Immich API: {err}") from None
    if not assets:
        raise SystemExit("no assets in scope: check --path-prefix / --library-id and the key's permissions")

    # Asset search does not report stack membership (measured on v4.0.0), so it is taken
    # from the stack list. Without this a second --apply would stack everything twice.
    member_of = {aid: sid for sid, (_, members) in existing.items() for aid in members}
    for a in assets:
        a.stack_id = member_of.get(a.id, a.stack_id)

    groups, unmatched, cross_album = build_groups(assets, args.gap)
    actions = plan(groups, existing, args.fix_covers)

    tally = Counter(a[0] for a in actions)
    covers = Counter(CLASS_NAMES[a[2].cls] for a in actions)
    stacked = sum(len(a[1]) for a in actions)
    sizes = Counter(len(a[1]) for a in actions)
    print(f"assets in scope      {len(assets)}")
    print(f"intended stacks      {len(actions)}  covering {stacked} assets; {len(assets) - stacked - len(unmatched)} singles")
    print(f"stack sizes          {dict(sorted(sizes.items()))}")
    print(f"cover by kind        {dict(covers)}")
    print(f"plan                 {dict(tally)}")
    print(f"unmatched file names {len(unmatched)} (left alone)")
    print(f"shots in >1 album    {len(cross_album)} (reported, not merged)")
    for shot, albums in sorted(cross_album.items())[:args.show]:
        print(f"    {shot[0]}-{shot[1]}-{shot[2]}{shot[3]}: {albums}")
    for action, group, cover, sids in sorted(actions, key=lambda a: -len(a[1]))[:args.show]:
        print(f"  [{action}] {len(group)} files, cover: {cover.name}")
        for a in sorted(group, key=lambda a: a.name):
            ev = f"EV {a.ev:5.2f}" if a.ev is not None else "EV   ?  "
            print(f"      {'*' if a is cover else ' '} {ev}  {CLASS_NAMES[a.cls]:<12}  {a.name}")
    for action, group, cover, sids in actions:
        if action == "conflict":
            print(f"  [conflict] existing stack(s) {sids} mix in other files; left alone: {cover.name}")
        elif action == "cover-differs":
            print(f"  [cover-differs] stack {sids[0]} keeps its cover; the script would pick {cover.name}")

    if not args.apply:
        print("\ndry run: nothing changed. Re-run with --apply to make these changes.")
        return 0
    if not any(a[0] in ("create", "recover", "regroup") for a in actions):
        print("\napplied: nothing to do")
        return 0

    journal_dir = os.path.expanduser(args.journal_dir)
    os.makedirs(journal_dir, exist_ok=True)
    journal_path = os.path.join(journal_dir, time.strftime("%Y%m%d-%H%M%S") + ".jsonl")
    with open(journal_path, "x", encoding="utf-8") as journal:
        done, failed = apply_actions(api, actions, existing, journal)
    print(f"\napplied: {dict(done) or 'nothing'}; {failed} failed")
    print(f"journal: {journal_path}   (undo with --undo {journal_path})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
