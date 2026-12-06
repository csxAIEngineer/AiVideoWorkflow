"""Pro P0 addressable artifact model: the canvas node graph.

This is the pure data layer for the infinite canvas
(docs/basic-pro-architecture.md §2 L2 / §4 P0). It registers no RPC, makes no
model calls, never reads ``project["mode"]`` or any tier, and imports only the
stdlib. It is a root-level ``end`` module, so it adds no cross-layer import edge.

A canvas is a plain dict::

    {"nodes": {node_id: node}, "history": [record], "next_seq": int}

A node carries a stable id (``"<kind>:<seq>"``), its text, a revision counter,
provenance (who made it / based on which input version / which model), a status,
and an extensible ``params`` bag. Kinds are NOT a closed set: P1 (controllable
storyboard), P2 (controllable image) and P3 (controllable AI edit) add new kinds
and new ``params`` keys instead of a new subsystem.

``next_seq`` is the persistent, monotonic id counter. It is written to disk and
never re-derived from the *surviving* nodes, so deleting a node never releases
its sequence number: an old id is never handed to a new node (which would let a
stale client reference silently hit the wrong artifact). Legacy files without
``next_seq`` are migrated on load.

History records, in three op kinds:
- ``{"op": "patch", node_id, before, after}``       -- a text/params content change
- ``{"op": "provenance", node_id, before, after}``  -- a metadata-only change
- ``{"op": "revert", node_id, before, after}``      -- an undo; re-runnable to undo the undo

``revision`` counts *content* versions (text/params), so a provenance-only patch
does not advance it. ``revert`` restores text/params/revision/provenance from the
latest ``before`` and records the undo itself, keeping every step traceable.
"""

import copy
import json
import logging
from pathlib import Path

logger = logging.getLogger("end.canvas")

# The eight kinds named by the architecture doc. This tuple is documentation
# only: node creation does NOT validate against it, so future tiers can add
# kinds without touching this module.
KINDS = ("brief", "script", "scene", "shot", "asset", "image", "clip", "join")

# Which downstream stages must rerun when a node of each kind changes. Kinds
# absent from this table (and clip / join, the terminal artifacts) have no
# downstream rerun, so they map to the empty set. The dirty set is *produced*
# here but never consumed; integration / pro-authority own the rerun.
_DOWNSTREAM = {
    "scene": frozenset(("storyboard", "feed")),
    "script": frozenset(("asset", "storyboard", "feed")),
    "asset": frozenset(("image",)),
    "shot": frozenset(("clip",)),
    "image": frozenset(("clip",)),
    "brief": frozenset(("script", "asset", "storyboard", "feed")),
}


def _empty():
    return {"nodes": {}, "history": [], "next_seq": 1}


def _canvas_path(folder):
    return Path(folder) / "canvas.json"


def _parse_sequence(node_id):
    """Return the trailing integer of ``"kind:seq"``, or 0 when malformed."""
    if not isinstance(node_id, str) or ":" not in node_id:
        return 0
    tail = node_id.rsplit(":", 1)[1]
    try:
        return int(tail)
    except (TypeError, ValueError):
        return 0


def _max_seq(nodes):
    """Largest sequence number among the given nodes (0 when none)."""
    best = 0
    for node in (nodes or {}).values():
        seq = _parse_sequence(node.get("id", ""))
        if seq > best:
            best = seq
    return best


def _dirty_set(kind):
    return set(_DOWNSTREAM.get(kind, ()))


def load_canvas(folder):
    """Read canvas.json under ``folder``; missing or corrupt file -> empty graph.

    Never raises: a corrupt (unparseable or malformed) file is logged and
    treated as an empty graph. Legacy/manual files without ``next_seq`` are
    migrated in memory to ``max(existing seq) + 1``, and a stored counter that
    falls behind the largest existing id is bumped up, so a future ``new_node``
    can never mint a colliding id.
    """
    path = _canvas_path(folder)
    if not path.is_file():
        return _empty()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("canvas: 无法解析 %s，返回空图（%s）", path, exc)
        return _empty()
    if not isinstance(data, dict):
        logger.warning("canvas: %s 顶层不是对象，返回空图", path)
        return _empty()
    nodes = data.get("nodes")
    history = data.get("history")
    if not isinstance(nodes, dict):
        nodes = {}
    if not isinstance(history, list):
        history = []
    existing_max = _max_seq(nodes)
    next_seq = data.get("next_seq")
    if isinstance(next_seq, int) and not isinstance(next_seq, bool) and next_seq >= 0:
        next_seq = max(next_seq, existing_max + 1)
    else:
        next_seq = existing_max + 1
    return {"nodes": nodes, "history": history, "next_seq": next_seq}


def save_canvas(folder, canvas):
    """Atomically write ``canvas`` to canvas.json under ``folder``."""
    path = _canvas_path(folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(canvas, ensure_ascii=False, indent=2)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(path)


def new_node(canvas, kind, text, provenance=None, params=None, status="draft"):
    """Create and insert a node with a stable, project-unique id.

    The sequence number comes from the persistent ``canvas["next_seq"]`` counter
    (not a list index and not the surviving nodes), then the counter advances.
    Deleting a node therefore never releases its number: ids are never reused.
    The returned dict is the live node already stored under ``canvas["nodes"]``.
    """
    canvas.setdefault("nodes", {})
    floor = _max_seq(canvas["nodes"]) + 1
    stored = canvas.get("next_seq")
    if not isinstance(stored, int) or isinstance(stored, bool) or stored < floor:
        stored = floor
    canvas["next_seq"] = stored + 1
    node = {
        "id": "%s:%d" % (kind, stored),
        "kind": kind,
        "text": text,
        "revision": 0,
        "provenance": dict(provenance or {}),
        "status": status,
        "params": dict(params or {}),
    }
    canvas["nodes"][node["id"]] = node
    return node


def get_node(canvas, node_id):
    """Return the node for ``node_id``, or None when absent."""
    return canvas.get("nodes", {}).get(node_id)


def patch(canvas, node_id, text=None, params=None, provenance=None):
    """Direct an edit at one node and return the affected downstream stages.

    Idempotent on all three dimensions: when the resulting ``text``, ``params``
    and ``provenance`` are all identical to the current values nothing changes --
    no revision bump, no history, empty dirty set. ``params`` is a full
    replacement (not a merge); ``provenance`` is merged onto the existing dict.

    A text/params change advances ``revision`` and returns the downstream stages
    for the node's kind. A provenance-only change is still persisted (it is the
    "who / which input version / which model" lineage), but ``revision`` -- a
    *content* version -- does not advance, the dirty set is empty, and the record
    is tagged ``op="provenance"``.
    """
    nodes = canvas.setdefault("nodes", {})
    if node_id not in nodes:
        raise KeyError(node_id)
    node = nodes[node_id]

    new_text = node.get("text") if text is None else text
    new_params = dict(node.get("params", {})) if params is None else dict(params)

    current_prov = node.get("provenance", {})
    if not isinstance(current_prov, dict):
        current_prov = {}
    merged_prov = dict(current_prov)
    if provenance:
        merged_prov.update(provenance)

    text_changed = new_text != node.get("text")
    params_changed = new_params != node.get("params", {})
    prov_changed = merged_prov != current_prov

    if not (text_changed or params_changed or prov_changed):
        return canvas, set()

    before = copy.deepcopy(node)
    if text_changed:
        node["text"] = new_text
    if params_changed:
        node["params"] = new_params
    if prov_changed:
        node["provenance"] = merged_prov
    content_changed = text_changed or params_changed
    if content_changed:
        node["revision"] = int(node.get("revision", 0)) + 1
    after = copy.deepcopy(node)

    op = "patch" if content_changed else "provenance"
    canvas.setdefault("history", []).append(
        {"op": op, "node_id": node_id, "before": before, "after": after}
    )
    if content_changed:
        return canvas, _dirty_set(node.get("kind"))
    return canvas, set()


def revert(canvas, node_id):
    """Undo the node's most recent change and record the undo itself.

    Restores ``text`` / ``params`` / ``revision`` (and provenance) from the
    latest ``before`` snapshot for this node, then appends an
    ``op="revert"`` record so the undo is itself undoable: a second revert flips
    back to the pre-revert state. Returns ``(canvas, True)`` on a restore, or
    ``(canvas, False)`` when the node is missing or has no history to revert.
    """
    nodes = canvas.get("nodes", {})
    if node_id not in nodes:
        return canvas, False
    before = None
    for record in reversed(canvas.get("history", [])):
        if (
            isinstance(record, dict)
            and record.get("node_id") == node_id
            and isinstance(record.get("before"), dict)
        ):
            before = record["before"]
            break
    if before is None:
        return canvas, False

    node = nodes[node_id]
    snapshot_before = copy.deepcopy(node)
    node["text"] = before.get("text")
    node["params"] = dict(before.get("params", {}))
    node["revision"] = before.get("revision", 0)
    if "provenance" in before:
        node["provenance"] = copy.deepcopy(before["provenance"])
    canvas.setdefault("history", []).append(
        {
            "op": "revert",
            "node_id": node_id,
            "before": snapshot_before,
            "after": copy.deepcopy(node),
        }
    )
    return canvas, True


def find_by_spec_ref(canvas, ref):
    """Return the first node whose ``params["spec_ref"]`` equals ``ref``, or None."""
    wanted = str(ref or "")
    for node in (canvas.get("nodes") or {}).values():
        if not isinstance(node, dict):
            continue
        if str((node.get("params") or {}).get("spec_ref") or "") == wanted:
            return node
    return None


def seed_from_spec(canvas, spec):
    """Materialize the node graph from a real project spec, idempotently.

    ``spec`` is a plain dict (never an ``end`` object), so this module stays pure.
    The script becomes one ``script`` node (``spec_ref="script"``, text
    ``spec["script"]``); each asset becomes one ``asset`` node (``spec_ref`` = the
    item's ``id`` such as ``图1``, text = the item's ``prompt``); each shot becomes
    one ``shot`` node (``spec_ref`` = ``S01``, text = the item's ``prompt``).

    Incremental and idempotent: a node whose ``spec_ref`` already exists is left
    untouched — id, revision and any user-patched text are never rewritten, so a
    repeated seed neither duplicates nodes nor clobbers edits. Only spec items that
    have not been materialized yet get a node. Missing ``assets``/``shots`` keys,
    empty lists, and items without an id are skipped without error.
    """
    if not isinstance(spec, dict):
        return canvas
    canvas.setdefault("nodes", {})
    canvas.setdefault("history", [])

    def _ensure(kind, text, ref):
        if find_by_spec_ref(canvas, ref) is None:
            new_node(canvas, kind, str(text or ""), params={"spec_ref": ref})

    _ensure("script", spec.get("script"), "script")
    for item in spec.get("assets") or []:
        if not isinstance(item, dict):
            continue
        ref = item.get("id")
        if ref is None or not str(ref).strip():
            continue
        _ensure("asset", item.get("prompt"), str(ref))
    for item in spec.get("shots") or []:
        if not isinstance(item, dict):
            continue
        ref = item.get("id")
        if ref is None or not str(ref).strip():
            continue
        _ensure("shot", item.get("prompt"), str(ref))
    return canvas


def build_groups(spec):
    """Group the canvas's shot/asset nodes by feed unit (投喂单元).

    One feed unit = one group wrapping the shots it packs plus the images
    (assets) that unit references and its member shots reference. The script
    node is the shared root and is deliberately left OUT of every group.

    Returns a list of dicts::

        [{"id": <unit id>, "title": <unit id>, "shots": [shot id ...],
          "assets": [asset id ...]}, ...]

    When the spec has no ``feed_units``, every shot/asset collapses into a
    single group ``{"id": "all", "title": "全片", ...}``. The shot→unit mapping
    reuses ``end.stages.feed_format.group_shot_durations`` -- the same packing
    ``end.seam_ledger._shot_slices`` uses -- so the canvas groups always agree
    with the real feed packing. It never raises: malformed input degrades to
    ever more permissive groupings, ending with an image-subset match.
    """
    if not isinstance(spec, dict):
        return []
    shots = [
        item for item in spec.get("shots") or []
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    ]
    assets = [
        item for item in spec.get("assets") or []
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    ]
    units = [
        item for item in spec.get("feed_units") or []
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    ]

    if not units:
        return [{
            "id": "all",
            "title": "全片",
            "shots": [str(s["id"]) for s in shots],
            "assets": [str(a["id"]) for a in assets],
        }]

    slices = _slice_shots_by_units(shots, units)
    groups = []
    for index, unit in enumerate(units):
        member_shots = slices[index] if index < len(slices) else []
        unit_id = str(unit.get("id"))
        groups.append({
            "id": unit_id,
            "title": unit_id,
            "shots": [str(s["id"]) for s in member_shots],
            "assets": _unit_asset_ids(unit, member_shots),
        })
    return groups


def _slice_shots_by_units(shots, units):
    """Pack ``shots`` into ``len(units)`` consecutive slices.

    Primary path is the authoritative ``group_shot_durations`` packing (identical
    to ``seam_ledger._shot_slices``). When the packed count disagrees with the
    unit count, fall back to a greedy consecutive pack toward each unit's target
    duration; when durations are unavailable/unusable, fall back to matching each
    shot to the unit with the most image overlap. Always returns ``len(units)``
    slices (possibly empty), never raises.
    """
    if not shots:
        return [[] for _ in units]
    target_count = len(units)

    # 1) authoritative packing (only when every shot carries a usable duration).
    durations = []
    usable = True
    for shot in shots:
        try:
            seconds = float(shot.get("duration"))
        except (TypeError, ValueError):
            usable = False
            break
        if seconds <= 0:
            usable = False
            break
        durations.append(seconds)
    if usable:
        try:
            from end.stages.feed_format import group_shot_durations

            packed = group_shot_durations(durations)
            if len(packed) == target_count:
                slices = []
                cursor = 0
                for group in packed:
                    count = len(group)
                    slices.append(shots[cursor:cursor + count])
                    cursor += count
                if cursor == len(shots):
                    return slices
        except Exception:  # noqa: BLE001 - robustness over strictness
            pass
        greedy = _greedy_consecutive(shots, units, durations)
        if greedy is not None:
            return greedy

    # 2) final fallback: image-subset match (also handles unusable durations).
    return _match_shots_by_images(shots, units)


def _greedy_consecutive(shots, units, durations):
    """Greedily assign consecutive shots toward each unit's target duration.

    Returns None when no unit carries a usable target duration (so the caller
    can fall through to the image-subset match).
    """
    targets = []
    for unit in units:
        try:
            target = float(unit.get("duration"))
        except (TypeError, ValueError):
            target = None
        targets.append(target if target is not None and target > 0 else None)
    if not any(t is not None for t in targets):
        return None

    total = len(shots)
    slices = []
    cursor = 0
    remaining = len(units)
    for index, unit in enumerate(units):
        remaining -= 1
        max_take = total - cursor - remaining
        if max_take < 1:
            slices.append([])
            continue
        take = 1
        target = targets[index]
        if target is not None and max_take > 1 and cursor + take < total:
            acc = durations[cursor]
            while take < max_take and acc < target:
                acc += durations[cursor + take]
                take += 1
        slices.append(shots[cursor:cursor + take])
        cursor += take
    if cursor < total:
        slices[-1].extend(shots[cursor:])
    return slices


def _match_shots_by_images(shots, units):
    """Last-resort fallback: assign each shot to the unit with the most image overlap."""
    unit_images = []
    for unit in units:
        unit_images.append(set(
            str(value).strip()
            for value in (unit.get("images") or [])
            if str(value or "").strip()
        ))
    slices = [[] for _ in units]
    for shot in shots:
        shot_images = set(
            str(value).strip()
            for value in (shot.get("images") or [])
            if str(value or "").strip()
        )
        best = 0
        best_score = -1
        for index, uimgs in enumerate(unit_images):
            if not uimgs or not shot_images:
                score = 0
            else:
                score = len(shot_images & uimgs)
            if score > best_score:
                best_score = score
                best = index
        slices[best].append(shot)
    return slices


def _unit_asset_ids(unit, member_shots):
    """Ordered asset ids for one unit: its own images then its member shots' images."""
    seen = []

    def add(value):
        key = str(value).strip() if value is not None else ""
        if key and key not in seen:
            seen.append(key)

    for image in unit.get("images") or []:
        add(image)
    for shot in member_shots:
        for image in shot.get("images") or []:
            add(image)
    return seen
