#!/usr/bin/env python3
"""Offline tests for immich-stack.py's grouping and cover choice (#370). No network."""

import importlib.util
import io
import json
import pathlib
import unittest

spec = importlib.util.spec_from_file_location("immich_stack", pathlib.Path(__file__).with_name("immich-stack.py"))
ims = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ims)

ROOT = "/mnt/photos"


def raw_asset(name, sub="", sec=0.0, t="1/60", n=5.6, iso=200, modified="2025-09-01T00:00:00Z",
              album="2021/Album", stack=None, model="DC-G9", capture=True, file_sec=None):
    path = f"{ROOT}/{album}/{sub + '/' if sub else ''}{name}"
    stamp = f"2021-09-06T12:00:{sec:06.3f}+00:00"
    exif = {"exposureTime": t, "fNumber": n, "iso": iso, "make": "Panasonic", "model": model}
    if capture:
        exif["dateTimeOriginal"] = stamp
    else:
        exif = {}
    return {
        "id": name + "@" + album, "originalFileName": name, "originalPath": path,
        "fileModifiedAt": modified,
        "localDateTime": f"2026-01-01T00:00:{(file_sec if file_sec is not None else sec):06.3f}Z",
        "stack": {"id": stack} if stack else None, "exifInfo": exif,
    }


def asset(*args, **kwargs):
    return ims.Asset(raw_asset(*args, **kwargs), ROOT)


def names(group):
    return sorted(a.name for a in group)


class Grouping(unittest.TestCase):
    def test_versions_across_subfolders_with_final_export_on_top(self):
        g, unmatched, cross = ims.build_groups([
            asset("20210906-120000-P1000001.rw2"),
            asset("20210906-120000-P1000001-DxO_DeepPRIME XD2s_XD.dng", "DxO"),
            asset("20210906-120000-P1000001-DxO_DeepPRIME XD2s_XD_final.jxl", "DxO"),
            asset("20210906-120000-P1000001-DxO_DeepPRIME XD2s_XD.jpg", "DxO", modified="2026-01-01T00:00:00Z"),
        ], 2.0)
        self.assertEqual(len(g), 1)
        self.assertEqual(len(g[0]), 4)
        self.assertEqual(ims.pick_cover(g[0]).name, "20210906-120000-P1000001-DxO_DeepPRIME XD2s_XD_final.jxl")
        self.assertEqual((unmatched, cross), ([], {}))

    def test_latest_export_wins_without_a_final(self):
        g, _, _ = ims.build_groups([
            asset("20210906-120000-P1000001.rw2"),
            asset("20210906-120000-P1000001.jxl", modified="2025-01-01T00:00:00Z"),
            asset("20210906-120000-P1000001.tif", modified="2026-01-01T00:00:00Z"),
        ], 2.0)
        self.assertEqual(ims.pick_cover(g[0]).name, "20210906-120000-P1000001.tif")

    def test_single_file_is_not_a_stack_and_old_names_are_unmatched(self):
        g, unmatched, _ = ims.build_groups([
            asset("20210906-120000-P1000001.rw2"),
            asset("19991011-122330.jpg"),
            asset("DSCF1799.jpg"),
        ], 2.0)
        self.assertEqual(g, [])
        self.assertEqual(len(unmatched), 2)

    def test_bracket_cover_is_the_middle_exposure_even_when_shot_off_zero(self):
        # 0, +1, -1, +2, -2 around a base the photographer had nudged: the median wins.
        speeds = ["1/100", "1/50", "1/200", "1/25", "1/400"]
        files = [asset(f"20210906-120000-P10000{10 + i}.rw2", sec=i * 0.2, t=s) for i, s in enumerate(speeds)]
        g, _, _ = ims.build_groups(files, 2.0)
        self.assertEqual(len(g), 1)
        self.assertEqual(len(g[0]), 5)
        self.assertEqual(ims.pick_cover(g[0]).name, "20210906-120000-P1000010.rw2")

    def test_cover_follows_the_bracket_median_when_only_some_frames_were_processed(self):
        speeds = ["1/100", "1/50", "1/200", "1/25", "1/400"]          # 0 +1 -1 +2 -2
        files = [asset(f"20210906-120000-P10000{70 + i}.rw2", sec=i * 0.2, t=s) for i, s in enumerate(speeds)]
        # DxO versions exist for the 0, +1 and +2 frames only: their own median is the +1 frame.
        files += [asset(f"20210906-120000-P10000{70 + i}-DxO_DeepPRIME.dng", "DxO", sec=i * 0.2, t=speeds[i])
                  for i in (0, 1, 3)]
        g, _, _ = ims.build_groups(files, 2.0)
        self.assertEqual(ims.pick_cover(g[0]).name, "20210906-120000-P1000070-DxO_DeepPRIME.dng")

    def test_repeated_bracket_is_one_stack_per_bracket(self):
        speeds = ["1/100", "1/50", "1/200"] * 2
        files = [asset(f"20210906-120000-P10000{20 + i}.rw2", sec=i * 0.3, t=s) for i, s in enumerate(speeds)]
        g, _, _ = ims.build_groups(files, 2.0)
        self.assertEqual(sorted(len(x) for x in g), [3, 3])

    def test_repeated_bracket_splits_even_when_the_base_exposure_drifted(self):
        # Second bracket metered a third of a stop brighter (measured on the trial album).
        speeds = ["1/100", "1/50", "1/200", "1/25", "1/400", "1/80", "1/40", "1/160", "1/20", "1/320"]
        files = [asset(f"20210906-120000-P10000{40 + i}.rw2", sec=i * 0.3, t=s) for i, s in enumerate(speeds)]
        g, _, _ = ims.build_groups(files, 2.0)
        self.assertEqual(sorted(len(x) for x in g), [5, 5])

    def test_burst_with_slight_exposure_drift_stays_one_stack(self):
        speeds = ["1/100", "1/100", "1/125", "1/100", "1/125", "1/100"]
        files = [asset(f"20210906-120000-P10000{60 + i}.rw2", sec=i * 0.1, t=s) for i, s in enumerate(speeds)]
        g, _, _ = ims.build_groups(files, 2.0)
        self.assertEqual([len(x) for x in g], [6])

    def test_burst_is_one_stack_and_a_pause_or_counter_gap_splits(self):
        burst = [asset(f"20210906-120000-P10000{30 + i}.rw2", sec=i * 0.1) for i in range(4)]
        later = asset("20210906-120010-P1000034.rw2", sec=10.0)            # consecutive, 9.7 s later
        skipped = asset("20210906-120010-P1000036.rw2", sec=10.1)          # counter gap
        g, _, _ = ims.build_groups(burst + [later, skipped], 2.0)
        self.assertEqual([len(x) for x in g], [4])

    def test_same_shot_in_two_albums_is_reported_not_merged(self):
        g, _, cross = ims.build_groups([
            asset("20210906-120000-P1000001.rw2", album="2021/A"),
            asset("20210906-120000-P1000001.rw2", album="2021/B"),
        ], 2.0)
        self.assertEqual(g, [])
        self.assertEqual(list(cross.values()), [["2021/A", "2021/B"]])

    def test_merged_hdr_dng_outranks_dxo_and_raw(self):
        g, _, _ = ims.build_groups([
            asset("20210906-120000-P1000001.rw2"),
            asset("20210906-120000-P1000001-DxO_DeepPRIME.dng"),
            asset("20210906-120000-P1000001-HDR.dng"),
        ], 2.0)
        self.assertEqual(ims.pick_cover(g[0]).name, "20210906-120000-P1000001-HDR.dng")


class Planning(unittest.TestCase):
    def setUp(self):
        self.files = [asset("20210906-120000-P1000001.rw2"), asset("20210906-120000-P1000001.jxl")]

    def plan(self, existing, stack_ids=(None, None)):
        for a, sid in zip(self.files, stack_ids):
            a.stack_id = sid
        g, _, _ = ims.build_groups(self.files, 2.0)
        return ims.plan(g, existing)[0][0]

    def test_create_ok_recover_regroup_conflict(self):
        raw, jxl = (a.id for a in self.files)
        self.assertEqual(self.plan({}), "create")
        self.assertEqual(self.plan({"s": (jxl, frozenset([raw, jxl]))}, ("s", "s")), "ok")
        # Same files, another cover: possibly the owner's choice, so report-only by default.
        self.assertEqual(self.plan({"s": (raw, frozenset([raw, jxl]))}, ("s", "s")), "cover-differs")
        for a in self.files:
            a.stack_id = "s"
        g, _, _ = ims.build_groups(self.files, 2.0)
        self.assertEqual(ims.plan(g, {"s": (raw, frozenset([raw, jxl]))}, fix_covers=True)[0][0], "recover")
        # A manual stack that also holds a file this script would not group: hands off.
        self.assertEqual(self.plan({"s": (raw, frozenset([raw, "foreign"]))}, ("s", None)), "conflict")
        # A stack the API did not list (not ours to see): hands off.
        self.assertEqual(self.plan({}, ("ghost", None)), "conflict")

    def test_regroup_when_an_existing_stack_is_a_subset(self):
        extra = asset("20210906-120000-P1000001-DxO_DeepPRIME.dng")
        self.files.append(extra)
        raw, jxl = self.files[0].id, self.files[1].id
        self.assertEqual(self.plan({"s": (jxl, frozenset([raw, jxl]))}, ("s", "s", None)), "regroup")


class ReviewFindings(unittest.TestCase):
    """One test per defect the #370 review found; each failed before its fix."""

    def test_files_without_a_capture_date_are_never_chained(self):
        # Scans from five different days, written to disk one second apart.
        files = [asset(f"2005010{d}-1{d}0000-IMG_100{d}.jpg", capture=False, file_sec=d) for d in range(1, 6)]
        g, _, _ = ims.build_groups(files, 2.0)
        self.assertEqual(g, [])

    def test_file_name_times_must_agree_with_exif_times(self):
        # EXIF says 0.2 s apart, the file names say an hour apart: not a sequence.
        files = [asset("20210906-120000-P1000001.rw2", sec=0.0), asset("20210906-130000-P1000002.rw2", sec=0.2)]
        g, _, _ = ims.build_groups(files, 2.0)
        self.assertEqual(g, [])

    def test_duplicate_ids_from_paging_are_dropped_and_scope_is_applied_while_loading(self):
        one = raw_asset("20210906-120000-P1000001.rw2")
        other = raw_asset("20210906-120000-P1000001.jxl", album="2022/Other")
        trashed = dict(raw_asset("20210906-120000-P1000009.rw2"), isTrashed=True)
        loaded = ims.load_assets([one, dict(one), other, trashed], ROOT, f"{ROOT}/2021/")
        self.assertEqual([a.name for a in loaded], ["20210906-120000-P1000001.rw2"])

    def test_raw_plus_jpeg_bracket_cover_is_the_middle_frame_not_the_newest_file(self):
        speeds = ["1/100", "1/50", "1/200"]                               # 0 +1 -1
        files = []
        for i, s in enumerate(speeds):
            files.append(asset(f"20210906-120000-P10000{80 + i}.rw2", sec=i * 0.2, t=s))
            files.append(asset(f"20210906-120000-P10000{80 + i}.jpg", sec=i * 0.2, t=s,
                               modified=f"2025-09-0{i + 1}T00:00:00Z"))   # the -1 frame is newest
        g, _, _ = ims.build_groups(files, 2.0)
        self.assertEqual(len(g), 1)
        self.assertEqual(ims.pick_cover(g[0]).name, "20210906-120000-P1000080.jpg")

    def test_in_camera_jpeg_does_not_outrank_the_dxo_dng(self):
        g, _, _ = ims.build_groups([
            asset("20210906-120000-P1000001.rw2"),
            asset("20210906-120000-P1000001.jpg"),
            asset("20210906-120000-P1000001-DxO_DeepPRIME.dng", "DxO"),
        ], 2.0)
        self.assertEqual(ims.pick_cover(g[0]).name, "20210906-120000-P1000001-DxO_DeepPRIME.dng")

    def test_other_file_types_do_not_become_the_shot_representative(self):
        files = [asset("20210906-120000-P1000010.rw2", sec=0.0),
                 asset("20210906-120000-P1000011.rw2", sec=0.2),
                 asset("20210906-120000-P1000011.webp", sec=0.2, model="")]
        g, _, _ = ims.build_groups(files, 2.0)
        self.assertEqual([len(x) for x in g], [3])

    def test_two_cameras_and_two_prefixes_are_separate_streams(self):
        g, _, _ = ims.build_groups([
            asset("20210906-120000-IMG_1234.cr2", sec=0.0, model="EOS A"),
            asset("20210906-120000-IMG_1235.cr2", sec=0.5, model="EOS B"),
            asset("20210906-120000-P1001236.rw2", sec=0.6),
            asset("20210906-120000-DSC1237.arw", sec=0.7),
        ], 2.0)
        self.assertEqual(g, [])

    def test_long_exposures_extend_the_allowed_gap(self):
        files = [asset("20210906-120000-P1000001.rw2", sec=0.0, t="8"),
                 asset("20210906-120009-P1000002.rw2", sec=9.0, t="8")]
        g, _, _ = ims.build_groups(files, 2.0)
        self.assertEqual([len(x) for x in g], [2])

    def test_root_is_matched_as_a_directory_not_a_string_prefix(self):
        self.assertEqual(ims.album_of("/mnt/photos2/2021/X/f.jpg", "/mnt/photos"), "mnt/photos2")
        self.assertEqual(ims.album_of("/mnt/photos/2021/X/DxO/f.jpg", "/mnt/photos"), "2021/X")


class FakeApi:
    def __init__(self, fail_on=()):
        self.calls, self.fail_on, self.n = [], set(fail_on), 0

    def call(self, method, path, body=None):
        self.n += 1
        if self.n in self.fail_on:
            raise ims.ApiError(f"{method} {path}: boom")
        self.calls.append((method, path, body))
        return {"id": f"new{self.n}"} if method == "POST" else None

    def stacks(self):
        return {"new1": ("x", frozenset())}


class Applying(unittest.TestCase):
    def actions(self):
        a = [asset("20210906-120000-P1000001.rw2"), asset("20210906-120000-P1000001.jxl")]
        b = [asset("20210906-120500-P1000050.rw2"), asset("20210906-120500-P1000050.jxl")]
        return [("create", a, a[1], []), ("regroup", b, b[1], ["old"])], b

    def test_a_failure_does_not_stop_the_run_and_the_journal_can_restore(self):
        actions, b = self.actions()
        existing = {"old": (b[0].id, frozenset([b[0].id, b[1].id]))}
        api, journal = FakeApi(fail_on={3}), io.StringIO()       # 1 create, 2 delete old, 3 create FAILS
        done, failed = ims.apply_actions(api, actions, existing, journal)
        self.assertEqual((dict(done), failed), ({"create": 1}, 1))
        entries = [json.loads(line) for line in journal.getvalue().splitlines()]
        self.assertEqual(entries[0]["created"], "new1")
        self.assertEqual(entries[0]["action"], "create")
        # The half-done regroup recorded what it removed, cover first on the wire.
        self.assertEqual(entries[1]["removed"][0]["primary"], b[0].id)
        self.assertIn("error", entries[1])
        self.assertEqual(api.calls[0][2]["assetIds"][0], actions[0][2].id)

    def test_undo_removes_created_stacks_and_restores_removed_ones(self):
        actions, b = self.actions()
        existing = {"old": (b[0].id, frozenset([b[0].id, b[1].id]))}
        journal = io.StringIO()
        ims.apply_actions(FakeApi(fail_on={3}), actions, existing, journal)
        path = pathlib.Path(self.id().replace(".", "_") + ".jsonl")
        path = pathlib.Path(__import__("tempfile").gettempdir()) / path
        path.write_text(journal.getvalue())
        api = FakeApi()
        self.addCleanup(path.unlink)
        self.assertEqual(ims.undo(api, str(path)), 0)
        self.assertIn(("DELETE", "/stacks/new1", None), api.calls)
        restored = [c for c in api.calls if c[0] == "POST"]
        self.assertEqual(restored[0][2]["assetIds"], [b[0].id, b[1].id])


if __name__ == "__main__":
    unittest.main()
