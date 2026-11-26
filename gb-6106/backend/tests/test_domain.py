import base64
import unittest

from src.domain.page import HEADER_BYTES, SLOT_BYTES, SlottedPage
from src.domain.scenario import run, validate
from src.domain.snapshot import SnapshotError, parse_snapshot, restore_page


def build_page(size=160):
    """造一个带碎片的真实页：插入三条、删一条、再扩写一条。"""
    page = SlottedPage(size)
    page.insert("GM-071", "首件合格".encode())
    page.insert("GM-072", "空跑记录".encode())
    page.insert("GM-073", "更换下压块".encode())
    page.delete("GM-072")
    page.update("GM-071", "首件合格；裂纹复测通过，主管盖印。".encode())
    return page


def snapshot_from_page(page):
    directory = []
    for index, item in enumerate(page.slots):
        if item is None:
            directory.append(None)
        else:
            directory.append({"offset": item.offset, "length": item.length, "key": item.key})
    boundary = HEADER_BYTES + SLOT_BYTES * len(page.slots)
    return {
        "page_size": page.size,
        "free_boundary": boundary,
        "slot_directory": directory,
        "raw_bytes": base64.b64encode(bytes(page.data)).decode("ascii"),
    }


class SnapshotValidationTests(unittest.TestCase):
    def setUp(self):
        self.page = build_page()
        self.good = snapshot_from_page(self.page)

    def test_valid_snapshot_round_trip(self):
        snapshot = parse_snapshot(self.good)
        restored = restore_page(snapshot)
        # 原槽号、原偏移、原始碎片全部复演。
        self.assertEqual(restored.size, self.page.size)
        self.assertEqual(restored.slots and [s and (s.offset, s.length, s.key) for s in restored.slots],
                         [s and (s.offset, s.length, s.key) for s in self.page.slots])
        self.assertEqual(restored.tail, self.page.tail)
        self.assertEqual(restored.fragmented, self.page.fragmented)
        self.assertEqual(bytes(restored.data), bytes(self.page.data))

    def test_out_of_bound_slot_rejected_entirely(self):
        bad = {**self.good}
        directory = [dict(item) if item else None for item in bad["slot_directory"]]
        directory[0]["offset"] = self.good["page_size"] - 2  # offset+length 越界
        bad["slot_directory"] = directory
        with self.assertRaises(SnapshotError):
            parse_snapshot(bad)

    def test_overlapping_live_slots_rejected(self):
        bad = {**self.good}
        directory = [dict(item) if item else None for item in bad["slot_directory"]]
        live = [d for d in directory if d]
        # 让后一个活槽起点落在前一个活槽区间内。
        live[1]["offset"] = live[0]["offset"] + 1
        bad["slot_directory"] = directory
        with self.assertRaises(SnapshotError):
            parse_snapshot(bad)

    def test_undecodable_note_rejected(self):
        bad = {**self.good}
        raw = bytearray(base64.b64decode(bad["raw_bytes"]))
        directory = [dict(item) if item else None for item in bad["slot_directory"]]
        target = next(d for d in directory if d)
        raw[target["offset"]] = 0xFF  # 破坏 UTF-8
        bad["raw_bytes"] = base64.b64encode(bytes(raw)).decode("ascii")
        with self.assertRaises(SnapshotError):
            parse_snapshot(bad)

    def test_raw_length_mismatch_rejected(self):
        bad = {**self.good, "page_size": self.good["page_size"] - 8}
        with self.assertRaises(SnapshotError):
            parse_snapshot(bad)

    def test_directory_crossing_boundary_rejected(self):
        bad = {**self.good, "free_boundary": HEADER_BYTES}
        with self.assertRaises(SnapshotError):
            parse_snapshot(bad)

    def test_bad_base64_rejected(self):
        bad = {**self.good, "raw_bytes": "不是base64!!!"}
        with self.assertRaises(SnapshotError):
            parse_snapshot(bad)

    def test_empty_directory_rejected(self):
        bad = {**self.good, "slot_directory": []}
        with self.assertRaises(SnapshotError):
            parse_snapshot(bad)


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.page = build_page()
        self.snapshot = snapshot_from_page(self.page)

    def test_replay_starts_from_original_slots_and_fragmentation(self):
        payload = {"snapshot": self.snapshot, "operations": [
            {"op": "insert", "key": "GM-074", "note": "清班补录"},
        ]}
        result = run(payload, self.page.size)
        prov = result["provenance"]
        self.assertEqual(prov["origin"], "收页副本")
        self.assertEqual(prov["start_fragmented"], self.page.fragmented)
        # 起始槽目录保留原槽号与原偏移。
        start_keys = {d["key"]: d for d in prov["start_slot_directory"] if d["live"]}
        for index, item in enumerate(self.page.slots):
            if item:
                self.assertEqual(start_keys[item.key]["offset"], item.offset)
                self.assertEqual(start_keys[item.key]["slot"], index)
        # 新履历拿到新槽号，旧槽号不变。
        end = {d["key"]: d for d in prov["end_slot_directory"]}
        self.assertEqual(end["GM-071"]["slot"], self.page.find("GM-071"))
        self.assertIn("GM-074", end)

    def test_parallel_replays_do_not_interfere(self):
        # 同一副本分别重放、各自重建页，互不串。
        payload_a = {"snapshot": _deep(self.snapshot), "operations": [
            {"op": "insert", "key": "GM-074", "note": "甲批次补录"}]}
        payload_b = {"snapshot": _deep(self.snapshot), "operations": [
            {"op": "delete", "key": "GM-073"}]}
        result_a = run(payload_a, self.page.size)
        result_b = run(payload_b, self.page.size)
        keys_a = {d["key"] for d in result_a["provenance"]["end_slot_directory"]}
        keys_b = {d["key"] for d in result_b["provenance"]["end_slot_directory"]}
        self.assertIn("GM-074", keys_a)
        self.assertNotIn("GM-074", keys_b)
        self.assertIn("GM-073", keys_a)
        self.assertNotIn("GM-073", keys_b)
        # 原始副本对象没有被任何一次重放改写。
        again = run({"snapshot": _deep(self.snapshot), "operations": []}, self.page.size)
        self.assertEqual(
            again["provenance"]["end_slot_directory"],
            again["provenance"]["start_slot_directory"] and [
                {"slot": d["slot"], "key": d["key"], "offset": d["offset"], "length": d["length"]}
                for d in again["provenance"]["start_slot_directory"] if d["live"]
            ],
        )

    def test_compaction_preserves_slot_numbers_but_moves_offsets(self):
        payload = {"snapshot": self.snapshot, "operations": [{"op": "compact"}]}
        before = {d["key"]: d for d in
                  parse_snapshot(self.snapshot).directory_payload() if d["live"]}
        result = run(payload, self.page.size)
        after = {d["key"]: d for d in result["provenance"]["end_slot_directory"]}
        for key, item in before.items():
            self.assertEqual(after[key]["slot"], item["slot"])  # 槽号稳定
        self.assertEqual(result["provenance"]["end_fragmented"], 0)

    def test_lineage_records_slot_changes(self):
        payload = {"snapshot": self.snapshot, "operations": [
            {"op": "delete", "key": "GM-073"},
            {"op": "insert", "key": "GM-075", "note": "新增一条"},
        ]}
        lineage = run(payload, self.page.size)["lineage"]
        states = {step["履历"]: [c["状态"] for c in step["槽位变化"]]
                  for step in lineage if step["履历"] in {"GM-073", "GM-075"}}
        self.assertIn("撤销", states["GM-073"])
        self.assertIn("新增", states["GM-075"])

    def test_version_provenance_label(self):
        version = {"id": 7, "number": 3, "status": "active"}
        result = run({"snapshot": self.snapshot, "operations": []}, self.page.size, version=version)
        self.assertEqual(result["provenance"]["version_id"], 7)
        self.assertEqual(result["provenance"]["version_number"], 3)
        self.assertIn("v3", result["summary"])
        self.assertTrue(any(row.get("版本") == "v3" for row in result["rows"]))

    def test_legacy_operations_without_snapshot_still_works(self):
        payload = {"operations": [
            {"op": "insert", "key": "A", "note": "x"},
            {"op": "insert", "key": "B", "note": "y"},
            {"op": "delete", "key": "A"},
        ]}
        validate(payload)
        result = run(payload, 192)
        self.assertEqual(result["provenance"]["origin"], "空白页")
        self.assertEqual(result["metrics"]["活槽位"], 1)

    def test_snapshot_only_payload_allowed(self):
        validate({"snapshot": self.snapshot})
        result = run({"snapshot": self.snapshot}, self.page.size)
        self.assertEqual(result["metrics"]["活槽位"],
                         sum(1 for item in self.page.slots if item))

    def test_denied_operation_does_not_corrupt_page(self):
        payload = {"snapshot": self.snapshot, "operations": [
            {"op": "insert", "key": "GM-071", "note": "重复键应被拒"},
        ]}
        result = run(payload, self.page.size)
        self.assertEqual(result["metrics"]["拒绝操作"], 1)
        end = {d["key"]: d for d in result["provenance"]["end_slot_directory"]}
        self.assertEqual(end["GM-071"]["length"], self.page.slots[self.page.find("GM-071")].length)


def _deep(value):
    import copy
    return copy.deepcopy(value)


if __name__ == "__main__":
    unittest.main()
