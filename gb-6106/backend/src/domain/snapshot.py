"""接收与复演压模履历页的「收页副本」。

一份副本是外部检修带回的页快照，必须能原样重建内存中的
:class:`~src.domain.page.SlottedPage`。校验坚持整份退回：任一活槽越界、
活槽之间重叠，或槽内备注不是合法 UTF-8，都直接抛 :class:`ValueError`，
调用方不得落库任何半成品。
"""
import base64
import binascii

from .page import HEADER_BYTES, SLOT_BYTES, SlottedPage, Slot

# 副本各字段允许的最大规模，防止异常输入耗尽内存。
MAX_PAGE_SIZE = 65_536
MAX_SLOT_ENTRY = 4_096


class SnapshotError(ValueError):
    """副本结构或内容不合法，整份退回。"""


def _b64_bytes(raw):
    if not isinstance(raw, str) or not raw:
        raise SnapshotError("副本原始字节须为非空的 base64 字符串")
    try:
        data = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SnapshotError("副本原始字节不是合法 base64") from exc
    return data


def _coerce_int(value, field):
    if isinstance(value, bool) or not isinstance(value, int):
        raise SnapshotError(f"副本{field}须为整数")
    return value


def parse_snapshot(payload):
    """把外部 JSON 副本解析为经过完整校验的 :class:`PageSnapshot`。

    校验通过才返回对象；任何一项不过都抛 :class:`SnapshotError`，
    保证「活槽越界、重叠或备注解不出来就整份退回」。
    """
    if not isinstance(payload, dict):
        raise SnapshotError("收页副本必须是对象")

    page_size = _coerce_int(payload.get("page_size"), "页容量")
    if not HEADER_BYTES <= page_size <= MAX_PAGE_SIZE:
        raise SnapshotError(f"副本页容量须在 {HEADER_BYTES} 至 {MAX_PAGE_SIZE} 字节之间")

    free_boundary = _coerce_int(payload.get("free_boundary"), "空闲边界")
    if not HEADER_BYTES <= free_boundary <= page_size:
        raise SnapshotError("副本空闲边界须落在页头与页尾之间")

    directory = payload.get("slot_directory")
    if not isinstance(directory, list) or not directory:
        raise SnapshotError("副本槽目录须为非空列表")
    if len(directory) > MAX_SLOT_ENTRY:
        raise SnapshotError(f"副本槽目录最多 {MAX_SLOT_ENTRY} 条")
    if HEADER_BYTES + SLOT_BYTES * len(directory) > free_boundary:
        raise SnapshotError("槽目录越过空闲边界，整份退回")

    raw = _b64_bytes(payload.get("raw_bytes"))
    if len(raw) != page_size:
        raise SnapshotError(f"原始字节长度 {len(raw)} 与页容量 {page_size} 不一致")

    slots = []
    live_ranges = []
    for index, entry in enumerate(directory):
        if entry is None:
            slots.append(None)
            continue
        if not isinstance(entry, dict):
            raise SnapshotError(f"槽目录第 {index} 项须为对象或 null")
        offset = _coerce_int(entry.get("offset"), f"第 {index} 槽偏移")
        length = _coerce_int(entry.get("length"), f"第 {index} 槽长度")
        key = entry.get("key")
        if not isinstance(key, str) or not key:
            raise SnapshotError(f"槽目录第 {index} 项缺少记录号")
        if offset < free_boundary or length <= 0 or offset + length > page_size:
            raise SnapshotError(f"活槽 {key} 越界（槽号 {index}），整份退回")
        span = (offset, offset + length)
        for earlier_offset, earlier_end, earlier_key in live_ranges:
            if offset < earlier_end and earlier_offset < offset + length:
                raise SnapshotError(
                    f"活槽 {key}（槽号 {index}）与活槽 {earlier_key} 字节区间重叠，整份退回"
                )
        try:
            raw[offset:offset + length].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SnapshotError(f"活槽 {key}（槽号 {index}）备注解不出 UTF-8，整份退回") from exc
        slots.append(Slot(offset, length, key))
        live_ranges.append((offset, offset + length, key))

    return PageSnapshot(
        page_size=page_size,
        free_boundary=free_boundary,
        slots=slots,
        raw=bytearray(raw),
    )


def restore_page(snapshot):
    """从副本原样重建 :class:`SlottedPage`。

    重放必须从原槽号、原偏移和原有碎片起跑，因此这里直接搬入原始字节并
    保留空洞（已删槽项为 ``None``），不做任何压实。
    """
    page = SlottedPage(snapshot.page_size)
    page.data = bytearray(snapshot.raw)
    page.slots = [
        None if item is None else Slot(item.offset, item.length, item.key)
        for item in snapshot.slots
    ]
    # tail 取所有活槽的最低起点；没有活槽时退回页尾，等同于空页竞技场。
    live_offsets = [item.offset for item in page.slots if item is not None]
    page.tail = min(live_offsets) if live_offsets else snapshot.page_size
    return page


class PageSnapshot:
    """已通过校验的页副本。"""

    def __init__(self, page_size, free_boundary, slots, raw):
        self.page_size = page_size
        self.free_boundary = free_boundary
        self.slots = slots
        self.raw = raw

    def directory_payload(self):
        """导出供证据与追溯使用的槽目录（含可读出的备注）。"""
        result = []
        for index, item in enumerate(self.slots):
            if item is None:
                result.append({"slot": index, "live": False})
                continue
            result.append({
                "slot": index,
                "live": True,
                "key": item.key,
                "offset": item.offset,
                "length": item.length,
                "note": bytes(self.raw[item.offset:item.offset + item.length]).decode("utf-8"),
            })
        return result

    def digest_input(self):
        return {
            "page_size": self.page_size,
            "free_boundary": self.free_boundary,
            "slot_directory": self.directory_payload(),
            "raw_bytes": base64.b64encode(bytes(self.raw)).decode("ascii"),
        }
