import re

from .fixtures import FIXTURES
from .page import HEADER_BYTES, SLOT_BYTES, SlottedPage
from .snapshot import SnapshotError, parse_snapshot, restore_page


CONFIG = {
    "title": "砺光玻璃·压模履历槽页检修",
    "team": "砺光玻璃 C4 线 7 人工装与质保小组",
    "description": "撤销空跑、补录压模复测，在清班前验证单页压实和追溯槽号。",
    "direction": "槽式页空间管理与压实",
    "mechanism": "定长槽目录、UTF-8 字节数组、页内更新迁移与压实，活记录的槽号保持稳定。",
    "modules": ["模具交班", "压模变更单", "槽页重放", "追溯地址表"],
    "unit": "压模变更单",
    "max_parameter": 4096,
    "parameter_label": "模拟页容量（字节，16–4096）",
    "default_parameter": 192,
    "facts": ["活槽位", "拒绝操作", "最大碎片"],
    "palette": 6,
    "fixture": "C4#03 · GM-C4-P07",
}

ACTIONS = {"insert": "录入", "delete": "撤销", "update": "补记", "compact": "整理"}


def validate(payload):
    if not isinstance(payload, dict):
        raise ValueError("资料必须是对象")
    if "snapshot" in payload:
        # 副本校验坚持整份退回：越界、重叠或 UTF-8 解不出来都会抛错。
        parse_snapshot(payload["snapshot"])
    operations = payload.get("operations")
    if operations is None:
        if "snapshot" not in payload:
            raise ValueError("operations 必须是操作列表")
        operations = []
    if not isinstance(operations, list):
        raise ValueError("operations 必须是操作列表")
    if not 0 <= len(operations) <= 100:
        raise ValueError("每单允许 0 至 100 条操作")
    if "snapshot" not in payload and not operations:
        raise ValueError("没有收页副本时，至少需要一条操作")
    for step, operation in enumerate(operations, 1):
        if not isinstance(operation, dict):
            raise ValueError(f"第 {step} 步必须是对象")
        action = operation.get("op")
        if not isinstance(action, str) or action not in ACTIONS:
            raise ValueError(f"第 {step} 步不支持该操作")
        if action != "compact":
            key = operation.get("key")
            if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,24}", key):
                raise ValueError(f"第 {step} 步记录号须为 1 至 24 位字母、数字、下划线或连字符")
        if action in {"insert", "update"}:
            note = operation.get("note")
            if not isinstance(note, str) or not note or len(note) > 1000:
                raise ValueError(f"第 {step} 步备注须为 1 至 1000 个字符")
            try:
                note.encode()
            except UnicodeEncodeError:
                raise ValueError(f"第 {step} 步备注不是有效 UTF-8 文本") from None


def _slot_map(page):
    """当前全部活槽的可追溯描述，按槽号排列。"""
    return [
        {"slot": index, "key": item.key, "offset": item.offset, "length": item.length}
        for index, item in enumerate(page.slots)
        if item is not None
    ]


def _desc_by_key(page):
    return {item["key"]: item for item in _slot_map(page)}


def _diff_slots(before, after):
    """对比一步前后的活槽，产出槽位变化（新增、迁移、原地、撤销）。"""
    changes = []
    keys = set(before) | set(after)
    for key in sorted(keys):
        old = before.get(key)
        new = after.get(key)
        if old is None and new is not None:
            state = "新增"
        elif old is not None and new is None:
            state = "撤销"
        elif old["offset"] != new["offset"] or old["length"] != new["length"]:
            state = "迁移"
        else:
            state = "原地"
        changes.append({
            "履历": key, "状态": state,
            "槽号": new["slot"] if new else old["slot"],
            "原偏移": old["offset"] if old else None,
            "现偏移": new["offset"] if new else None,
            "记录字节": new["length"] if new else old["length"],
        })
    return changes


def run(payload, parameter, db=None, version=None):
    validate(payload)
    snapshot_payload = payload.get("snapshot")
    if snapshot_payload is not None:
        # 每个批次独立解析、独立重建，同一副本并行试跑也不会互串。
        snapshot = parse_snapshot(snapshot_payload)
        page = restore_page(snapshot)
        page_size = snapshot.page_size
        origin = "收页副本"
        start_directory = snapshot.directory_payload()
        start_fragmented = page.fragmented
    else:
        if parameter < HEADER_BYTES:
            raise ValueError(f"至少需要 {HEADER_BYTES} 字节页头")
        page = SlottedPage(parameter)
        page_size = parameter
        origin = "空白页"
        start_directory = []
        start_fragmented = 0

    operations = payload.get("operations", [])
    denied = 0
    peak_waste = start_fragmented
    compactions = 0
    rows = []
    lineage = []
    for step, operation in enumerate(operations, 1):
        action = operation["op"]
        key = "" if action == "compact" else operation["key"]
        prior = page.find(key)
        pointer = page.slots[prior].offset if prior is not None else None
        slot_id = prior
        message = "完成"
        before = _desc_by_key(page)
        try:
            if action == "compact":
                page.compact()
                compactions += 1
            elif action == "delete":
                slot_id = page.delete(key)
            else:
                write = page.insert if action == "insert" else page.update
                slot_id, compacted = write(key, operation["note"].encode())
                if compacted:
                    compactions += 1
                    message = "压实后落盘"
        except ValueError as exc:
            denied += 1
            message = str(exc)
        after = _desc_by_key(page)
        changes = _diff_slots(before, after)
        moved = [item for item in changes if item["状态"] in {"迁移", "新增", "撤销"}]
        lineage.append({"步骤": step, "操作": ACTIONS[action], "履历": key, "槽位变化": moved})
        slot = page.slots[slot_id] if slot_id is not None else None
        peak_waste = max(peak_waste, page.fragmented)
        rows.append({
            "步骤": step, "操作": ACTIONS[action], "履历": key, "槽号": slot_id,
            "原偏移": pointer, "现偏移": slot.offset if slot else None,
            "记录字节": slot.length if slot else None, "连续空闲": page.contiguous,
            "碎片字节": page.fragmented, "结果": message,
        })

    version_label = f"v{version['number']}" if version else "未挂版本"
    for index, item in enumerate(page.slots):
        if item:
            rows.append({
                "步骤": None, "操作": "追溯地址", "版本": version_label, "履历": item.key,
                "槽号": index, "原偏移": None, "现偏移": item.offset, "记录字节": item.length,
                "连续空闲": page.contiguous, "碎片字节": page.fragmented,
                "结果": page.read(index).decode(),
            })

    live = sum(item is not None for item in page.slots)
    provenance = {
        "origin": origin,
        "page_size": page_size,
        "version_id": version["id"] if version else None,
        "version_number": version["number"] if version else None,
        "version_status": version["status"] if version else None,
        "start_slot_directory": start_directory,
        "end_slot_directory": _slot_map(page),
        "start_free_boundary": (
            min((entry["offset"] for entry in start_directory if entry["live"]), default=page_size)
        ),
        "end_free_boundary": page.tail,
        "start_fragmented": start_fragmented,
        "end_fragmented": page.fragmented,
        "slot_bytes": SLOT_BYTES,
        "header_bytes": HEADER_BYTES,
    }
    return {
        "summary": (
            f"自{origin}复演：最终保留 {live} 条履历，压实 {compactions} 次，"
            f"拒绝 {denied} 条操作，所用版本 {version_label}。"
        ),
        "metrics": {"活槽位": live, "拒绝操作": denied, "最大碎片": peak_waste,
                    "压实次数": compactions, "剩余字节": page.free,
                    "起始碎片": start_fragmented, "页容量": page_size},
        "rows": rows,
        "lineage": lineage,
        "provenance": provenance,
    }


# 旧名称保留给可能的外部引用；快照结构错误同样是 ValueError 子类。
__all__ = ["CONFIG", "ACTIONS", "FIXTURES", "validate", "run", "SnapshotError"]
