#!/usr/bin/env python3
"""Offline tests for immich-stack.py's grouping and cover choice (#370). No network."""

import importlib.util
import pathlib
import unittest

spec = importlib.util.spec_from_file_location("immich_stack", pathlib.Path(__file__).with_name("immich-stack.py"))
ims = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ims)

ROOT = "/mnt/photos"


def asset(name, sub="", sec=0.0, t="1/60", n=5.6, iso=200, modified="2025-09-01T00:00:00Z",
          album="2021/Album", stack=None):
    path = f"{ROOT}/{album}/{sub + '/' if sub else ''}{name}"
    return ims.Asset({
        "id": name + "@" + album, "originalFileName": name, "originalPath": path,
        "fileModifiedAt": modified,
        "stack": {"id": stack} if stack else None,
        "exifInfo": {"dateTimeOriginal": f"2021-09-06T12:00:{sec:06.3f}+00:00",
                     "exposureTime": t, "fNumber": n, "iso": iso, "make": "Panasonic", "model": "DC-G9"},
    }, ROOT)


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
        self.assertEqual(self.plan({"s": (raw, frozenset([raw, jxl]))}, ("s", "s")), "recover")
        # A manual stack that also holds a file this script would not group: hands off.
        self.assertEqual(self.plan({"s": (raw, frozenset([raw, "foreign"]))}, ("s", None)), "conflict")
        # A stack the API did not list (not ours to see): hands off.
        self.assertEqual(self.plan({}, ("ghost", None)), "conflict")

    def test_regroup_when_an_existing_stack_is_a_subset(self):
        extra = asset("20210906-120000-P1000001-DxO_DeepPRIME.dng")
        self.files.append(extra)
        raw, jxl = self.files[0].id, self.files[1].id
        self.assertEqual(self.plan({"s": (jxl, frozenset([raw, jxl]))}, ("s", "s", None)), "regroup")


if __name__ == "__main__":
    unittest.main()
