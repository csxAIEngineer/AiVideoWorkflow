"""Asset image/material IO split out of end/server.py (AR-02, batch 4).

Pure move, behavior unchanged. Names owned by end.server (the _JOB_PROJECT
singleton, patch targets such as read_upload/_png_bytes/get_image_store, and
server-side helpers) are resolved through the old module namespace at call
time so every patch("end.server.X") keeps working. server.py re-exports all
public symbols defined here.
"""

import json
import shutil
import subprocess
import tempfile
from pathlib import Path


def _image_kind(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return ""


def _ffmpeg_png_bytes(data, kind):
    from end import server
    ffmpeg = server._ffmpeg_bin()
    if not ffmpeg:
        raise RuntimeError("本机没有 ffmpeg，不能把图片转成 png")
    suffix = ".jpg" if kind == "jpeg" else ".webp"
    folder = Path(tempfile.mkdtemp(prefix="aivideo-still-"))
    source = folder / ("source" + suffix)
    temporary = folder / "out.png"
    try:
        source.write_bytes(data)
        proc = subprocess.run(
            [ffmpeg, "-y", "-i", str(source), str(temporary)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        if proc.returncode != 0 or not temporary.is_file() or temporary.stat().st_size <= 0:
            raise RuntimeError("ffmpeg 转 png 失败：%s" % ((proc.stdout or "")[-300:]))
        return temporary.read_bytes()
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _png_bytes(data):
    from end import server
    if not data:
        raise ValueError("没有图片")
    if len(data) > server.MAX_ASSET_IMAGE_BYTES:
        raise ValueError("图片太大")
    kind = _image_kind(data)
    if not kind:
        raise ValueError("只接受 png、jpeg、webp")
    if kind == "png":
        return data
    return _ffmpeg_png_bytes(data, kind)


def _replace_mode(value):
    """参考图 understands the upload and generates a still. 资产图 is the still."""
    text = str(value or "").strip()
    if text in ("", "asset", "资产图"):
        return "asset"
    if text in ("reference", "参考图"):
        return "reference"
    raise ValueError("替换方式只能是参考图或资产图")


def _reference_still_id(asset_id):
    """Stable object id for a reference upload. It is not the asset file 图N.png."""
    suffix = "_upload"
    base = str(asset_id or "")
    candidate = base + suffix
    if len(candidate) <= 64:
        return candidate
    return base[: 64 - len(suffix)] + suffix


def _asset_id_ok(asset_id):
    text = str(asset_id or "")
    if not text or text != Path(text).name:
        return False
    return all(ch.isalnum() or ch in "-_" for ch in text)


def _reject_busy_replace(project_id, asset_id):
    from end import server
    from end.db import is_deleted

    if is_deleted(project_id):
        # Re-checked after the long read_upload too: a delete that landed
        # mid-upload must abort the write-back instead of recreating files.
        raise KeyError("没有这个项目")
    project = server.read_project(project_id)
    if project is None:
        raise KeyError("没有这个项目")
    spec = server.load_spec(project_id) or {}
    if server._spec_asset(spec, asset_id) is None:
        raise ValueError("没有这个资产")
    state = server.load_run_state(server.project_dir(project_id))
    step = (state.get("steps") or {}).get(asset_id) or {}
    if step.get("remote_task_id") and step.get("status") in ("running", "retrying"):
        raise RuntimeError("这一步已经提交，完成前不能替换图片")
    return project, spec, step


def _attach_asset_reference(folder, asset_id, reference_id):
    path = Path(folder) / "spec.json"
    spec = {}
    if path.is_file():
        spec = json.loads(path.read_text(encoding="utf-8"))
    assets = spec.get("assets") if isinstance(spec, dict) else None
    if not isinstance(assets, list):
        raise ValueError("还没有资产")
    found = False
    for item in assets:
        if not isinstance(item, dict) or str(item.get("id") or "") != asset_id:
            continue
        found = True
        refs = []
        for ref in item.get("references") or []:
            text = str(ref).strip()
            if text and text != asset_id and text not in refs:
                refs.append(text)
        if reference_id not in refs:
            refs.append(reference_id)
        item["references"] = refs
        break
    if not found:
        raise ValueError("没有这个资产")
    path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    return spec


def _note_reference_reading(folder, project_id, reference_id, reading):
    from end import server
    with server.project_lock(project_id):
        state = server.load_run_state(folder)
        step = (state.get("steps") or {}).get(reference_id)
        if not step:
            return None
        step["reading"] = str(reading or "")
        server.save_run_state(folder, state)
        return step


def _retire_asset_file(folder, asset_id, output_file):
    """Archive the previous 资产图 so the card no longer shows that upload as 图N."""
    from end import server
    targets = []
    recorded = None
    text = str(output_file or "").strip().lstrip("/")
    if text and ".." not in Path(text).parts:
        recorded = Path(folder) / "outputs" / text
    canonical, _relative = server.output_paths(folder, asset_id, "image")
    for path in (recorded, canonical):
        if path is None or path in targets:
            continue
        targets.append(path)
    for path in targets:
        server._unlink_render_output(path, folder, "reference-replace")


def save_asset_image(project_id, asset_id, data, mode=None):
    """Replace one still.

    资产图 uploads the file and stores that public URL on the asset. The still
    stays through a later invalidate. 参考图 stores the file as a reference,
    reads it, and leaves the asset pending so the next image pass generates
    a new still. The upload is not that still.
    """
    from end import server
    chosen = _replace_mode(mode)
    asset_id = str(asset_id or "")
    if not _asset_id_ok(asset_id):
        raise ValueError("没有这个资产")
    png = server._png_bytes(data)
    if chosen == "reference":
        return _save_reference_image(project_id, asset_id, png)
    return _save_direct_asset(project_id, asset_id, png)


def _save_direct_asset(project_id, asset_id, png):
    from end import server
    with server.project_lock(project_id):
        project, _spec, _step = _reject_busy_replace(project_id, asset_id)
        folder = server.project_dir(project_id)
        public_url = server.get_image_store().save(project_id, asset_id, png)
        server.note_local_image(folder, project_id, asset_id, public_url)
        server.lock_asset_still(folder, project_id, asset_id)
        return project


def _save_reference_image(project_id, asset_id, png):
    from end import server
    reference_id = _reference_still_id(asset_id)
    folder = server.project_dir(project_id)
    with server.project_lock(project_id):
        project, _spec, step = _reject_busy_replace(project_id, asset_id)
        was_asset = bool(step.get("asset_still"))
        output_file = step.get("output_file") or ""
        public_url = server.get_image_store().save(project_id, reference_id, png)
        server.note_local_image(folder, project_id, reference_id, public_url)
    image_path = folder / "outputs" / "images" / (reference_id + ".png")
    from end.trace import begin_trace, finish_trace

    prompts = begin_trace(folder, "vision", repair=False, brief="读图")
    token = server._bind_job(project_id)
    try:
        if prompts:
            reading = server.read_upload(image_path, trace_prompts=prompts)
        else:
            reading = server.read_upload(image_path)
    except Exception as error:
        if prompts:
            finish_trace(folder, {}, error=str(error))
        raise
    finally:
        server._JOB_PROJECT.reset(token)
    if prompts:
        finish_trace(folder, {"readings": [{"id": reference_id, "reading": reading}]})
    with server.project_lock(project_id):
        _reject_busy_replace(project_id, asset_id)
        _note_reference_reading(folder, project_id, reference_id, reading)
        _attach_asset_reference(folder, asset_id, reference_id)
        server.release_asset_for_generation(folder, project_id, asset_id)
        if was_asset:
            _retire_asset_file(folder, asset_id, output_file)
        return project


def store_materials(project_id, files):
    """Save the stills from the opening composer and remember each narration."""
    from end import server
    if len(files) > server.MAX_MATERIALS:
        raise ValueError("一次最多上传 8 张图")
    items = []
    folder = server.project_dir(project_id)
    store = server.get_image_store()
    for index, item in enumerate(files, start=1):
        material = server.new_material(index, item.get("narration"), item.get("filename"))
        public_url = store.save(project_id, material["id"], server._png_bytes(item.get("data") or b""))
        server.note_local_image(folder, project_id, material["id"], public_url)
        image_path = folder / "outputs" / "images" / (material["id"] + ".png")
        from end.trace import begin_trace, finish_trace

        prompts = begin_trace(folder, "vision", repair=False, brief="读图")
        token = server._bind_job(project_id)
        try:
            if prompts:
                reading = server.read_upload(image_path, trace_prompts=prompts)
            else:
                reading = server.read_upload(image_path)
        except Exception as error:
            if prompts:
                finish_trace(folder, {}, error=str(error))
            raise
        finally:
            server._JOB_PROJECT.reset(token)
        material["reading"] = reading
        if prompts:
            finish_trace(
                folder,
                {"readings": [{"id": material["id"], "reading": reading}]},
            )
        items.append(material)
    server.save_intake(folder, items)
    return items


def public_materials(project_id):
    from end import server
    items = server.load_intake(server.project_dir(project_id))
    images = server.list_output_images(project_id)
    result = []
    for item in items:
        image = next((info for info in images if str(info.get("name") or "").startswith(item["id"] + ".")), None)
        result.append(
            {
                "id": item["id"],
                "title": item["title"],
                "narration": item["narration"],
                "url": image["url"] if image else "",
            }
        )
    return result
