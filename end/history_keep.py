"""Copy files before the active projection is retired.

The copy lives under ``history/<stamp>-<reason>/`` with ``manifest.json``.
Archiving itself never removes anything; see ``plan_retention`` /
``prune_history`` for the retention side, which is opt-in and logs every
removal before it happens. Callers may then drop the active path so a
new run cannot treat the old bytes as the current result.
"""

import hashlib
import json
import os
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path


def _safe(reason):
    text = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in str(reason or "retire"))
    return text.strip("-")[:40] or "retire"


class ArchiveError(RuntimeError):
    """A snapshot did not land. Callers must not delete or rewrite the originals."""


def _fingerprint(path):
    """Hash and size. A size change while reading is a failed snapshot."""
    path = Path(path)
    try:
        size = path.stat().st_size
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
        if path.stat().st_size != size:
            raise ArchiveError("源在读取期间变了，已停止删除")
    except ArchiveError:
        raise
    except OSError as error:
        raise ArchiveError("归档读文件失败，已停止删除：%s" % error) from error
    return {"bytes": size, "sha256": digest.hexdigest()}


def _same(left, right):
    return left["bytes"] == right["bytes"] and left["sha256"] == right["sha256"]


def snapshot_project(folder, reason, relative_paths):
    """Copy every existing path, then check each copy against the pre-copy source.

    The source hash and size are recorded before ``copy2``. After every file
    has been copied, each copy's hash and size must match that record, and the
    source must still match it. Any miss raises. This function does not delete
    or rewrite the sources.
    """
    folder = Path(folder)
    existing = []
    seen = set()
    for relative in relative_paths or []:
        rel = str(relative or "").strip().lstrip("/")
        if not rel or rel in seen or rel.startswith("history/"):
            continue
        seen.add(rel)
        if (folder / rel).is_file():
            existing.append(rel)
    if not existing:
        return None
    before = {rel: _fingerprint(folder / rel) for rel in existing}
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    dest = folder / "history" / ("%s-%s" % (stamp, _safe(reason)))
    try:
        dest.mkdir(parents=True, exist_ok=True)
        for rel in existing:
            source = folder / rel
            if not _same(_fingerprint(source), before[rel]):
                raise ArchiveError("源在复制前变了，已停止删除：%s" % rel)
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        verified = []
        for rel in existing:
            if not _same(_fingerprint(folder / rel), before[rel]):
                raise ArchiveError("源在复制期间变了，已停止删除：%s" % rel)
            target = dest / rel
            if not target.is_file():
                raise ArchiveError("归档缺文件，已停止删除：%s" % rel)
            if not _same(_fingerprint(target), before[rel]):
                raise ArchiveError("副本与复制前的源不一致，已停止删除：%s" % rel)
            verified.append({"path": rel, "bytes": before[rel]["bytes"], "sha256": before[rel]["sha256"]})
        (dest / "manifest.json").write_text(
            json.dumps({"reason": str(reason or ""), "files": verified}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except ArchiveError:
        raise
    except OSError as error:
        raise ArchiveError("归档失败，已停止删除：%s" % error) from error
    return dest


def archive_paths(folder, reason, relative_paths):
    """Copy existing files and verify the copies. Returns None when nothing existed."""
    return snapshot_project(folder, reason, relative_paths)


def archive_file(folder, path, reason):
    """Copy one file if it sits inside ``folder``."""
    folder = Path(folder)
    path = Path(path)
    if not path.is_file():
        return None
    try:
        relative = str(path.resolve().relative_to(folder.resolve()))
    except ValueError:
        return None
    return archive_paths(folder, reason, [relative])


# ------------------------------------------------------------------ 保留策略
#
# 上面三个函数只复制、从不删除，所以 ``history/`` 是**只增不减**的。实测（2026-12-10 本机，
# ``du`` 与逐文件 ``st_size`` 两种口径一致）：
#   · ``data`` 1.5G，其中 ``data/web_projects`` 1.4G（310 个项目目录）；
#   · 全部 ``history/`` 加起来 **39.6 MB / 19 份归档 / 18 个项目**，即现网 310 个项目里
#     只有 18 个真被归档过——增长集中在"重试 / 作废"这几个动作上，不随时间线性长；
#   · 单份最大：``5f651ad3a329/history/20261129T052544383282Z-invalidate`` = **39.2 MB**
#     （该项目 ``outputs`` 本身 51 MB：一次 invalidate 把待删媒体整个复制了一份）；
#   · 其余 18 份是 ``human-script`` 文本快照，共 0.42 MB ≈ **23 KB/份**。
#   量级：一发 45 秒 @480P ≈ 15 MB ⇒ 媒体类 reason（``invalidate`` / ``reset-*``）每重试一轮
#   就是 15~40 MB；文本类 reason 一年也到不了 1 MB。所以闸门要卡在媒体归档上。
#
# 默认值按这个量级定，并且**对现网零删除**（跑 ``--all`` 计划：18 个项目全部 0 份、0 字节）：
#   · ``KEEP_PER_REASON = 5``：同一类动作连续 5 次的证据都留着，第 6 份起才动最旧的那一份。
#     一次事故排查通常要看最近 2~3 次重试，5 份是"够回溯"和"不无限堆"的中间值。
#   · ``MAX_HISTORY_BYTES = 64 MB``（单个项目的 ``history/``）：约 4 份 15 MB 的媒体归档。
#     现网最大的那格是 39.2 MB，所以这条线不会今天就删东西，只在"重试几次 + 多项目"堆起来
#     之后才咬合——310 个项目全按上限也就 20 GB，而盘上现值 1.4G / 余量 393G。
#
# **为什么不自动执行**：归档本身是这一路删除纪律的证据（``end/stage_runner.py`` 那句
# "a skeleton shrink must archive before any deletion" 就靠它兜底）。在 ``snapshot_project``
# 里顺手裁剪，等于让"要删活动文件的人"自己决定"删掉上一道保险"，一旦判据写错就是
# 不可逆地毁掉唯一证据。所以删除只有一个入口：``prune_history(apply=True)``（CLI ``--apply``），
# 由人发起；每一次删除在动手**之前**就把清单写进 ``history/_retention.log``。

#: 每个 (项目, reason) 组保留的最近份数。
KEEP_PER_REASON = 5
#: 单个项目 ``history/`` 的总量上限（字节）。
MAX_HISTORY_BYTES = 64 * 1024 * 1024
#: 留痕文件名（在 ``<project>/history/`` 里）。它是文件，永远不会被当成归档目录。
RETENTION_LOG_NAME = "_retention.log"
#: 活动文件：保留策略**逐条**核对候选不在这些路径下（判据 ① 已经排除了它们，
#: 这一格是防"以后有人放宽判据 ①"的第二道闸）。
PROTECTED_RELATIVES = (
    "outputs", "spec.json", "locks.json", "run_state.json", "reviews.json", "project.md",
)

_LOCKS = {}
_LOCK_GUARD = threading.Lock()


class RetentionError(RuntimeError):
    """候选不是本模块归档出来的副本，或留痕没能落盘。调用方必须停在删除之前。"""


def _folder_lock(folder):
    """归档的读 / 删都走 ``render_loop.project_lock`` 那一把，不新造锁风格。

    写归档的调用方（``end/render_loop``、``end/script_revision``、``end/trace``）都在项目锁
    底下跑；删除只有拿同一把锁才谈得上"不打断一份正在写的归档"。本模块被 ``render_loop``
    惰性 import，反向 import 必须也是惰性的（独立 CLI 里 ``end.db`` 一类的依赖可能起不来），
    所以 import 不动时退回本模块自己那份 name→RLock 表：形状与 ``render_loop._LOCKS`` 相同。
    """
    key = str(Path(folder).resolve()) if Path(folder).exists() else str(Path(folder).name)
    try:
        from end.render_loop import project_lock

        return project_lock(Path(folder).name)
    except Exception:                                      # noqa: BLE001（独立 CLI：退回同形状的本地表）
        with _LOCK_GUARD:
            lock = _LOCKS.get(key)
            if lock is None:
                lock = threading.RLock()
                _LOCKS[key] = lock
            return lock


def _split_archive_name(name):
    """``<stamp>-<reason>`` → ``(stamp, reason)``；不是这个形状就不是归档目录（返回 None）。

    stamp 由 ``snapshot_project`` 用 ``%Y%m%dT%H%M%S%fZ`` 生成，里面没有 ``-``，
    所以"第一个 ``-`` 切开"是稳的；reason 走 ``_safe``，自身可以带 ``-``。
    """
    stamp, sep, reason = str(name).partition("-")
    if not sep or not stamp or not reason or not stamp.endswith("Z") or "T" not in stamp:
        return None
    body = stamp[:-1]
    date_part, _, time_part = body.partition("T")
    if not (date_part.isdigit() and time_part.isdigit()):
        return None
    return stamp, reason


def _stamp_seconds(stamp):
    """归档时间（epoch 秒）。名字里的时间戳读不出时返回 None，由调用方退回 mtime。"""
    try:
        return datetime.strptime(stamp, "%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def _tree_files(path):
    """归档目录里的 ``[(相对路径, 字节)]``。

    看见符号链接就抛：链接指向的东西**在归档目录之外**，跟着删就等于越过"只删副本"那条线。
    """
    rows = []
    root = Path(path)
    for dir_path, dir_names, file_names in os.walk(str(root)):
        base = Path(dir_path)
        for name in sorted(dir_names):
            if (base / name).is_symlink():
                raise RetentionError("归档目录里有符号链接目录，停止删除：%s" % (base / name))
        for name in sorted(file_names):
            item = base / name
            if item.is_symlink():
                raise RetentionError("归档目录里有符号链接文件，停止删除：%s" % item)
            try:
                rows.append((item.relative_to(root).as_posix(), item.stat().st_size))
            except OSError:
                rows.append((item.relative_to(root).as_posix(), 0))
    return rows


def _assert_archive_only(folder, target):
    """判据：这一格必须是本模块归档出来的副本；返回**解析后的绝对路径**供删除用。"""
    root = Path(folder).resolve()
    resolved = Path(target)
    if resolved.is_symlink():
        raise RetentionError("候选是符号链接，不是归档副本：%s" % resolved)
    resolved = resolved.resolve()
    if resolved.parent != root / "history":
        raise RetentionError("候选不是 <项目>/history/ 的直接子目录：%s" % resolved)
    if _split_archive_name(resolved.name) is None:
        raise RetentionError("候选目录名不是 <时间戳>-<reason> 归档形状：%s" % resolved.name)
    relative = resolved.relative_to(root)
    for blocked in PROTECTED_RELATIVES:
        text = str(relative)
        if text == blocked or text.startswith(blocked.rstrip("/") + "/"):
            raise RetentionError("保留策略不许触碰活动文件：%s" % text)
    manifest = resolved / "manifest.json"
    if not manifest.is_file() or manifest.is_symlink():
        raise RetentionError("候选没有 manifest.json，不是本模块归档出来的副本：%s" % resolved.name)
    return resolved


def _manifest_rows(path):
    """``manifest.json`` 里的清单；读不到返回 ``None``（= 不认这一格是自己的副本）。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("files"), list):
        return None
    return data


def plan_retention(folder, keep_per_reason=KEEP_PER_REASON, max_bytes=MAX_HISTORY_BYTES):
    """只看不动：这一格的保留策略该怎么收，哪些候选会被删、为什么。

    纯读。``folder`` 是项目根（``data/web_projects/<id>``）。返回一份能直接打进日志/CLI 的
    字典；``delete`` 里的每一条都带 ``why``，``skipped`` 交代"看着像但不是我们的副本"的东西。
    """
    folder = Path(folder)
    keep = max(1, int(keep_per_reason))
    budget = int(max_bytes)
    history = folder / "history"
    entries = []
    skipped = []
    candidates = []
    if history.is_dir() and not history.is_symlink():
        candidates = sorted([child for child in history.iterdir() if child.is_dir()], key=lambda p: p.name)
    for child in candidates:
        if child.is_symlink():
            skipped.append({"archive": child.name, "why": "符号链接目录，不是归档副本"})
            continue
        parts = _split_archive_name(child.name)
        if parts is None:
            skipped.append({"archive": child.name, "why": "目录名不是 <时间戳>-<reason> 归档形状"})
            continue
        if _manifest_rows(child / "manifest.json") is None:
            skipped.append({"archive": child.name, "why": "没有 manifest.json，不是本模块归档出来的副本"})
            continue
        try:
            files = _tree_files(child)
        except RetentionError as error:
            skipped.append({"archive": child.name, "why": str(error)})
            continue
        manifest = _manifest_rows(child / "manifest.json") or {}
        moment = _stamp_seconds(parts[0])
        if moment is None:
            try:
                moment = child.stat().st_mtime
            except OSError:
                moment = 0.0
        entries.append({
            "archive": "history/%s" % child.name,
            "name": child.name,
            "group": parts[1],
            "manifest_reason": str(manifest.get("reason") or parts[1]),
            "path": str(child),
            "bytes": sum(size for _rel, size in files),
            "files": files,
            "moment": float(moment),
        })
    entries.sort(key=lambda row: (-row["moment"], row["name"]))   # 新 → 旧
    groups = {}
    for row in entries:
        groups.setdefault(row["group"], []).append(row)
    for rows in groups.values():
        for index, row in enumerate(rows):
            if index >= keep:
                row["why"] = "同类归档（reason=%s）保留最近 %d 份，这是第 %d 份" % (
                    row["group"], keep, index + 1)
                row["rule"] = "per_reason"
    total = sum(row["bytes"] for row in entries)
    used = 0
    for index, row in enumerate(entries):
        used += row["bytes"]
        if used <= budget or "why" in row or index == 0:
            continue
        # index == 0 那一条永不删：留至少一份证据优先于总量上限（over_budget 里说清楚）
        row["why"] = "history 总量上限 %d 字节，累计到这一份越线" % budget
        row["rule"] = "total_bytes"
    delete = [row for row in entries if row.get("why")]
    delete.sort(key=lambda row: (row["moment"], row["name"]))      # 从最旧开始删、开始记
    kept = [row for row in entries if not row.get("why")]
    return {
        "folder": str(folder),
        "project": folder.name,
        "keep_per_reason": keep,
        "max_bytes": budget,
        "archives": len(entries),
        "history_bytes": total,
        "kept": [{key: row[key] for key in ("archive", "group", "bytes", "moment")} for row in kept],
        "delete": [{key: row[key] for key in ("archive", "path", "group", "bytes", "why", "rule", "files",
                                              "manifest_reason", "moment")} for row in delete],
        "skipped": skipped,
        "freed_bytes": sum(row["bytes"] for row in delete),
        "over_budget": bool(kept) and kept[0]["bytes"] > budget,
    }


def _log_retention(folder, row):
    """留痕先落盘再动手。写不进去就不许删——不可逆操作必须能被审计。"""
    path = Path(folder) / "history" / RETENTION_LOG_NAME
    payload = dict(row)
    payload.setdefault("at", datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ"))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError as error:
        raise RetentionError("留痕写不下去，停止删除：%s" % error) from error
    return payload


def _manifest_evidence(target, files):
    """删除前的证据：清单里每一份的 sha256。拿不到就抛——宁可不停手，也不删一份对不上账的副本。"""
    rows = []
    for relative, size in files:
        item = Path(target) / relative
        try:
            digest = _fingerprint(item)["sha256"] if item.is_file() else None
        except ArchiveError as error:
            raise RetentionError("归档副本核对失败，停止删除：%s" % error) from error
        rows.append({"path": relative, "bytes": size, "sha256": digest})
    return rows


def prune_history(folder, keep_per_reason=KEEP_PER_REASON, max_bytes=MAX_HISTORY_BYTES, apply=False):
    """按保留策略收口 ``<项目>/history/``。

    ``apply`` 默认 ``False``：只出计划、一个字节都不动。``apply=True`` 才删，而且是
    **先在 ``history/_retention.log`` 写下这一份的完整清单（路径 / 字节 / sha256 / 为什么）
    再 ``rmtree``**；中途失败会补一条 ``delete_failed`` 并停下，剩下的归档原样不动。
    删除对象由 ``_assert_archive_only`` 逐条再判一次：只可能是 ``<项目>/history/<stamp>-<reason>/``
    且带 ``manifest.json`` 的目录，``outputs/``、``spec.json``、``locks.json`` 一律进不来。
    """
    folder = Path(folder)
    with _folder_lock(folder):
        result = plan_retention(folder, keep_per_reason=keep_per_reason, max_bytes=max_bytes)
        result["apply"] = bool(apply)
        result["freed_bytes"] = 0
        if not result["delete"]:
            return result
        if not apply:
            for row in result["delete"]:
                _log_retention(folder, {
                    "action": "plan", "project": folder.name, "archive": row["archive"],
                    "group": row["group"], "why": row["why"], "bytes": row["bytes"],
                })
            result["note"] = "未执行：加 apply=True（CLI --apply）才会真删"
            return result
        freed = 0
        for row in result["delete"]:
            target = _assert_archive_only(folder, row["path"])          # 删除前的最后一道判据
            _log_retention(folder, {
                "action": "delete", "project": folder.name, "archive": row["archive"],
                "group": row["group"], "reason": row["manifest_reason"], "why": row["why"],
                "rule": row["rule"], "bytes": row["bytes"],
                "files": _manifest_evidence(target, row["files"]),
                "keep_per_reason": result["keep_per_reason"],
                "max_bytes": result["max_bytes"],
                "history_bytes_before": result["history_bytes"],
            })
            try:
                shutil.rmtree(target)
            except OSError as error:
                _log_retention(folder, {"action": "delete_failed", "project": folder.name,
                                        "archive": row["archive"], "error": str(error)})
                raise RetentionError("归档副本删除失败，已停止后续删除：%s" % error) from error
            freed += row["bytes"]
        result["freed_bytes"] = freed
        result["history_bytes_after"] = result["history_bytes"] - freed
        return result


def main(argv=None):
    """人工入口：``python -m end.history_keep --all [--apply]``（默认只出计划）。"""
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--project", "-p", action="append", default=[],
                        help="项目 id 或项目目录，可重复")
    parser.add_argument("--all", action="store_true", help="扫 %s 下所有项目" % "data/web_projects")
    parser.add_argument("--root", default="", help="覆盖项目根（默认 end.db.DATA）")
    parser.add_argument("--keep", type=int, default=KEEP_PER_REASON,
                        help="每个 reason 组保留最近几份（默认 %d）" % KEEP_PER_REASON)
    parser.add_argument("--max-mb", type=int, default=MAX_HISTORY_BYTES // (1024 * 1024),
                        help="单项目 history 总量上限 MB（默认 %d）" % (MAX_HISTORY_BYTES // (1024 * 1024)))
    parser.add_argument("--apply", action="store_true",
                        help="真的删除（不加就只出计划，一个字节都不动）")
    options = parser.parse_args(argv)

    root = Path(options.root) if options.root else _default_root()
    folders = [Path(item) if Path(item).is_dir() else root / item for item in options.project]
    if options.all:
        folders = sorted([child for child in root.iterdir() if child.is_dir()]) if root.is_dir() else []
    if not folders:
        parser.error("给我 --project <id|path> 或 --all（默认不删任何东西）")
    max_bytes = int(options.max_mb) * 1024 * 1024
    total = 0
    for folder in folders:
        try:
            result = prune_history(folder, keep_per_reason=options.keep, max_bytes=max_bytes,
                                   apply=bool(options.apply))
        except (OSError, RetentionError) as error:
            print("%s：停止 —— %s" % (folder.name, error))
            total += 1
            continue
        print("%s：归档 %d 份 / 现占 %s / 计划删 %d 份（%s）%s" % (
            folder.name, result["archives"], _mb(result["history_bytes"]), len(result["delete"]),
            _mb(result["freed_bytes"]),
            ("已删除" if result["apply"] else "未执行：加 --apply 才删") if result["delete"] else "—— 在限制内，不动"))
        for row in result["delete"]:
            print("    %s  %s" % (row["archive"], row["why"]))
        for row in result["skipped"]:
            print("    跳过 %s：%s" % (row["archive"], row["why"]))
    return 1 if total else 0


def _default_root():
    try:
        from end import db

        return Path(db.DATA)
    except Exception:                                      # noqa: BLE001（CLI 兜底：环境变量/相对路径）
        return Path(os.environ.get("AIVIDEO_DATA_DIR") or "data") / "web_projects"


def _mb(value):
    return "%.1f MB" % (max(0, int(value)) / 1048576.0)


if __name__ == "__main__":
    raise SystemExit(main())
