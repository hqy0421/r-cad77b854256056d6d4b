"""One-stroke vein revisions derived from an archived case.

A correction never overwrites the source case.  The builder produces a new
wire sketch in which exactly one vein stroke is replaced, together with a
change record that names the selected position (the zero-based index into
``sketch.veins`` plus the branch ordinal when applicable).

The module is deliberately pure: it only validates and constructs data.  The
persistence and verdict workflow live in :mod:`leafprofile.desk`.
"""

from copy import deepcopy

from .geometry import DrawingError, parse_sketch


VEIN_EDIT = "vein-edit"


class RevisionError(ValueError):
    """The requested one-stroke revision is not valid."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


# Locator keys that name a raw position inside ``sketch.veins``.
RAW_INDEX_KEYS = (
    "vein_index", "veinIndex", "stroke_index", "strokeIndex",
    "vein_position", "veinPosition", "vein_no", "veinNo",
    "vein", "index",
)
# Locator keys that count only ``branch`` strokes (the museum's 侧脉).
BRANCH_ORDINAL_KEYS = ("branch_index", "branchIndex", "side_index",
                       "lateral_index", "branch_no", "branchNo")
POINT_KEYS = (
    "points", "new_points", "newPoints", "replacement_points",
    "replacementPoints", "updated_points", "updatedPoints",
    "revised_points", "revisedPoints", "corrected_points",
    "correctedPoints", "replacement", "after_points", "afterPoints",
    "new_stroke", "newStroke", "coordinates",
)
SKETCH_KEYS = ("sketch", "draft", "edited_sketch", "editedSketch",
               "revision_sketch", "revised_sketch", "new_sketch")
WRAPPER_KEYS = ("revision", "edit", "vein_edit", "veinEdit",
                "amendment", "correction")


def _plain_int(value):
    # ``bool`` is a subclass of int but is not a valid index.
    return type(value) is int


def unwrap_body(body):
    """Accept either a flat request or a request wrapped in one envelope key."""
    if not isinstance(body, dict):
        raise RevisionError("请求须为 JSON 对象。")
    direct = RAW_INDEX_KEYS + BRANCH_ORDINAL_KEYS + POINT_KEYS + SKETCH_KEYS
    if any(key in body for key in direct):
        return body
    for key in WRAPPER_KEYS:
        wrapped = body.get(key)
        if isinstance(wrapped, dict):
            return wrapped
    return body


def _resolve_index(body, veins):
    """Resolve the selected vein.

    Raw ``vein_index``/``index`` address the ``sketch.veins`` array directly
    (midrib included).  ``branch_index`` addresses only the lateral branches,
    which is how a curator counts 侧脉.
    """
    for key in RAW_INDEX_KEYS:
        if body.get(key) is not None:
            index = body[key]
            if not _plain_int(index) or not 0 <= index < len(veins):
                raise RevisionError("脉线序号无效：请选择存稿中的一笔脉线。")
            return index
    branches = [i for i, vein in enumerate(veins) if vein.get("kind") == "branch"]
    for key in BRANCH_ORDINAL_KEYS:
        if body.get(key) is not None:
            ordinal = body[key]
            if not _plain_int(ordinal) or not 0 <= ordinal < len(branches):
                raise RevisionError("侧脉序号无效：请选择存稿中的一笔侧脉。")
            return branches[ordinal]
    raise RevisionError("请指定要修改的脉线序号（vein_index）。")


def _extract_points(body):
    for key in POINT_KEYS:
        value = body.get(key)
        if value is not None:
            if isinstance(value, dict):
                value = value.get("points", value.get("coordinates"))
            return value
    stroke = body.get("stroke")
    if isinstance(stroke, dict):
        return stroke.get("points")
    return None


def change_record(index, veins, before, after, *, source_id=None, source_title=None):
    kind = before.get("kind", after.get("kind"))
    branch_ordinal = None
    if kind == "branch":
        branch_ordinal = sum(1 for vein in veins[:index] if vein.get("kind") == "branch")
    label = "第 {} 笔脉线".format(index + 1)
    if kind == "midrib":
        label += "（中脉）"
    elif branch_ordinal is not None:
        label += "（侧脉第 {} 条）".format(branch_ordinal + 1)
    return {
        "type": VEIN_EDIT,
        # Canonical location: raw index into sketch.veins.
        "vein_index": index,
        # Aliases consumed by callers/tests with different naming.
        "index": index,
        "position": index,
        "stroke_index": index,
        "branch_index": branch_ordinal,
        "vein_kind": kind,
        "kind": kind,
        "label": label,
        "location": {
            "vein_index": index,
            "branch_index": branch_ordinal,
            "kind": kind,
            "label": label,
        },
        "source_id": source_id,
        "source_title": source_title,
        "before": {"kind": before.get("kind"), "points": before.get("points")},
        "after": {"kind": after.get("kind"), "points": after.get("points")},
    }


def _validated_wire(sketch):
    try:
        return parse_sketch(sketch).wire()
    except DrawingError as exc:
        raise RevisionError(str(exc), 422) from exc


def _build_targeted(source, source_sketch, body):
    veins = source_sketch.get("veins") or []
    if not isinstance(veins, list) or not veins:
        raise RevisionError("这份存稿没有脉线，无法选笔编辑。")
    index = _resolve_index(body, veins)
    points = _extract_points(body)
    if points is None:
        raise RevisionError("请提供新的脉线点列（points）。")
    edited = deepcopy(source_sketch)
    before = edited["veins"][index]
    # Editing geometry only: the stroke kind (midrib/branch) is preserved.
    edited["veins"][index] = {"kind": before.get("kind", "branch"), "points": points}
    wire = _validated_wire(edited)
    change = change_record(
        index, wire["veins"], before, wire["veins"][index],
        source_id=source.get("id"), source_title=source.get("title"),
    )
    return wire, change


def _build_from_full_sketch(source, source_sketch, candidate, body):
    # The client may submit a complete edited working copy.  Enforce the
    # museum invariant server-side: only one vein may differ, and the
    # outline / base / tip must be byte-for-byte the original.
    for key in ("outline", "base", "tip"):
        if candidate.get(key) != source_sketch.get(key):
            raise RevisionError("本次只调整一笔脉线：外缘、叶基和叶尖必须与原稿保持一致。")
    old_veins = source_sketch.get("veins") or []
    new_veins = candidate.get("veins")
    if not isinstance(new_veins, list) or len(new_veins) != len(old_veins):
        raise RevisionError("不能新增或删除脉笔，只能替换已选择的那一笔。")
    changed = []
    for index, (old, new) in enumerate(zip(old_veins, new_veins)):
        if (not isinstance(new, dict)
                or old.get("kind") != new.get("kind")
                or old.get("points") != new.get("points")):
            changed.append(index)
    if not changed:
        raise RevisionError("提交的描图与原稿脉线一致，没有需要保存的修改。")
    if len(changed) > 1:
        raise RevisionError("一次只能调整一笔脉线；检测到多笔脉线变化，请只保留选中的那一笔。")
    index = changed[0]
    hinted = body.get("vein_index", body.get("index"))
    if type(hinted) is int and hinted != index:
        raise RevisionError("选择的脉笔与描图中实际改动的脉笔不一致。")
    wire = _validated_wire(candidate)
    change = change_record(
        index, wire["veins"], old_veins[index], wire["veins"][index],
        source_id=source.get("id"), source_title=source.get("title"),
    )
    return wire, change


def build_vein_revision(source, body):
    """Return ``(wire_sketch, change_record)`` for a revision request.

    ``source`` is the stored case dict (as returned by ``Store.get_case``).
    The source sketch and its nested lists are never mutated.
    """
    if not isinstance(source, dict) or not isinstance(source.get("sketch"), dict):
        raise RevisionError("原案卷缺少描图。", 409)
    effective = unwrap_body(body)
    source_sketch = source["sketch"]
    sketch_value = next((effective[key] for key in SKETCH_KEYS
                         if isinstance(effective.get(key), dict)), None)
    if sketch_value is not None:
        return _build_from_full_sketch(source, source_sketch, sketch_value, effective)
    return _build_targeted(source, source_sketch, effective)


def revision_title(source_title, explicit):
    """Build the new draft title, keeping the 80-character limit."""
    if explicit is not None and str(explicit).strip():
        value = str(explicit).strip()
        if len(value) > 80:
            raise RevisionError("标题应为 1 至 80 个字符。")
        return value
    suffix = " · 改一笔脉线"
    base = (source_title or "未命名观察").strip() or "未命名观察"
    if len(base) + len(suffix) > 80:
        base = base[:max(1, 80 - len(suffix))]
    return base + suffix
