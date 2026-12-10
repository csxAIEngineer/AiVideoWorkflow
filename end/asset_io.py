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


# ---------------------------------------------------------------------------
# 参考音频：发布通道 + 按路线包的闸门（S4）
#
# 三条素材通道同形，没有第二套实现：
#   图片  store.publish / save          → <root>/<pid>/outputs/images/<name>  → projects/<pid>/images/<name>
#   视频  store.publish_clip / ensure_clip → …/outputs/clips/<name>          → projects/<pid>/clips/<name>
#   音频  store.publish_audio / ensure_audio → …/outputs/audio/<name>        → projects/<pid>/audio/<name>
# 发布凭据都是同名 ``.oss.json`` / ``.cos.json`` 侧车（write_publish_marker），
# 续期都是 ``store.refresh_url``（OSS 重 presign；COS 是公共读写桶，本来就没有 TTL）。
# ---------------------------------------------------------------------------

# 厂商白名单：happywan 官方只接 wav 与 mp3。m4a / aac / flac / ogg 不在这里，也不该在
# 这里"顺手加一个"——加了我们发出去一样被拒，只是把失败从本地推到远端。
AUDIO_FORMATS = ("wav", "mp3")


def _audio_probe_wav(data):
    """PCM wav 的时长走 stdlib wave；非 PCM（float / 压缩）读不出来就报，不猜。"""
    import io
    import wave

    with wave.open(io.BytesIO(data), "rb") as handle:
        frames = int(handle.getnframes())
        rate = int(handle.getframerate())
        if frames <= 0 or rate <= 0:
            raise ValueError("这个 wav 头里没有有效时长（frames=%d rate=%d）" % (frames, rate))
        return {
            "format": "wav",
            "duration_s": round(frames / float(rate), 3),
            "sample_rate": rate,
            "channels": int(handle.getnchannels() or 0),
            "bitrate_kbps": None,
            "vbr": False,
        }


_MPEG_VERSIONS = (2.5, None, 2, 1)          # 位值 0..3
# (version, layer 位) -> 码率表（kbps）。layer 位：01=III, 10=II, 11=I，所以键里的
# 1 是 Layer III、2 是 II、3 是 I——别按"第几层"的自然序去读它。
_BITRATES = {
    (1, 1): [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 320],
    (1, 2): [0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384, 448],
    (1, 3): [0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448, 448],
    (2, 1): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 160],
    (2, 2): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 160],
    (2, 3): [0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256, 256],
    (2.5, 1): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 160],
    (2.5, 2): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 160],
    (2.5, 3): [0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256, 256],
}
_SAMPLE_RATES = {1: [44100, 48000, 32000], 2: [22050, 24000, 16000], 2.5: [11025, 12000, 8000]}
_SAMPLES_PER_FRAME = {(1, 1): 1152, (1, 2): 1152, (1, 3): 384,
                      (2, 1): 576, (2, 2): 1152, (2, 3): 384,
                      (2.5, 1): 576, (2.5, 2): 1152, (2.5, 3): 384}


def _audio_probe_mp3(data):
    """零依赖读 mp3 时长：跳 ID3v2 → 解第一帧头 → 有 Xing/VBRI 就按帧数算，没有按 CBR 估。

    CBR 估算对 VBR 且缺 Xing 头的文件会偏；这类文件本来就少，而且我们拿时长是为了**卡总时长
    上限**（宁大不小更安全），所以偏了也只是早拒。真要精确请调用方直接把 ffprobe 的秒数传进
    ``duration_s``，那一条优先于这里的一切。
    """
    start = 0
    if data[:3] == b"ID3" and len(data) >= 10:
        size = ((data[6] & 0x7F) << 21) | ((data[7] & 0x7F) << 14) | ((data[8] & 0x7F) << 7) | (data[9] & 0x7F)
        start = 10 + size
    tail = 0
    if len(data) >= 128 and data[-128:-125] == b"TAG":
        tail = 128
    pos = start
    header = None
    limit = min(len(data) - tail - 4, start + 64 * 1024)
    while pos < limit:
        if data[pos] != 0xFF:
            pos += 1
            continue
        head = data[pos:pos + 4]
        if len(head) < 4:
            break
        version = _MPEG_VERSIONS[(head[1] >> 3) & 3]
        layer = (head[1] >> 1) & 3
        bitrate_index = (head[2] >> 4) & 0xF
        rate_index = (head[2] >> 2) & 3
        if version is None or layer == 0 or bitrate_index in (0, 15) or rate_index == 3:
            pos += 1
            continue
        table = _BITRATES.get((version, layer))
        if not table or bitrate_index >= len(table):
            pos += 1
            continue
        bitrate = table[bitrate_index]
        if bitrate <= 0:
            pos += 1
            continue
        header = {"pos": pos, "version": version, "layer": layer,
                  "bitrate_kbps": bitrate, "sample_rate": _SAMPLE_RATES[version][rate_index],
                  "padding": (head[2] >> 1) & 1, "channel_mode": (head[3] >> 6) & 3}
        break
    if header is None:
        raise ValueError("这个 mp3 找不到帧头，测不出时长")
    samples = _SAMPLES_PER_FRAME[(header["version"], header["layer"])]
    body_bytes = len(data) - tail - header["pos"]
    # Layer I 的帧长算式与 II/III 不同（少一个 144 的倍数关系），一并分开，别拿 III 的除数套 I。
    scale = 144000 if header["version"] == 1 else 72000
    if header["layer"] == 3:
        scale = 48000 if header["version"] == 1 else 24000
    frame_size = int(scale * header["bitrate_kbps"] / header["sample_rate"]) + header["padding"]
    frames = body_bytes / float(frame_size) if frame_size > 0 else 0.0
    seconds = frames * samples / float(header["sample_rate"])
    vbr = False
    # Xing/Info（CBR 侧常见 Info 占位）在帧头之后，偏移按版本与声道数错开 side info。
    mono = header["channel_mode"] == 3
    side = (32 if not mono else 17) if header["version"] == 1 else (17 if not mono else 9)
    probe = data[header["pos"] + 4: header["pos"] + 4 + side + 40]
    marker = probe.find(b"Xing")
    if marker < 0:
        marker = probe.find(b"Info")
    if marker >= 0 and len(probe) >= marker + 8:
        flags = int.from_bytes(probe[marker + 4: marker + 8], "big")
        if flags & 1 and len(probe) >= marker + 12:
            frames = int.from_bytes(probe[marker + 8: marker + 12], "big")
            seconds = frames * samples / float(header["sample_rate"])
            vbr = bool(probe[marker + 4: marker + 8] and not (flags & 2))
    if data[header["pos"] + 4 + side: header["pos"] + 4 + side + 4] == b"VBRI":
        vbri = data[header["pos"] + 4 + side: header["pos"] + 4 + side + 26]
        if len(vbri) >= 14:
            frames = int.from_bytes(vbri[11:14], "big")
            seconds = frames * samples / float(header["sample_rate"])
            vbr = True
    if seconds <= 0:
        raise ValueError("这个 mp3 算出来时长为 0")
    return {
        "format": "mp3",
        "duration_s": round(seconds, 3),
        "sample_rate": header["sample_rate"],
        "channels": 1 if mono else 2,
        "bitrate_kbps": header["bitrate_kbps"],
        "vbr": vbr,
    }


def audio_probe(source, duration_s=None):
    """量一条音频的格式 / 字节 / 时长。``source`` 是路径或 bytes。

    ``duration_s`` 由调用方给定（ffprobe 之类）时直接采信——包里的总时长上限要的是秒数，
    谁测的不重要，测不出来的才不能发。
    """
    from pathlib import Path

    if hasattr(source, "read"):
        data = source.read()
        name = getattr(source, "name", "") or ""
    else:
        path = Path(str(source))
        if not path.is_file():
            raise ValueError("没有这个音频文件")
        data = path.read_bytes()
        name = path.name
    if not data:
        raise ValueError("没有这段音频")
    suffix = ("." + str(name).rsplit(".", 1)[-1]).lower() if "." in str(name) else ""
    if suffix.lstrip(".") not in AUDIO_FORMATS:
        raise ValueError("音频格式只能是 %s（厂商只接这两种），实测 %s"
                         % ("/".join(AUDIO_FORMATS), suffix or "未知"))
    known = None
    if duration_s is not None:
        try:
            known = float(duration_s)
        except (TypeError, ValueError):
            known = None
        if known is not None and known <= 0:
            known = None
    try:
        probe = _audio_probe_wav(data) if suffix == ".wav" else _audio_probe_mp3(data)
    except ValueError:
        raise
    except Exception as error:                                  # noqa: BLE001  wave.Error 之类
        # 测不出时长 = 判不了总时长上限 = 不能发。错误里说清是哪一种格式、为什么。
        raise ValueError("%s 读不出时长（%s：%s）——判不了总时长上限就不能发"
                         % (suffix, type(error).__name__, str(error)[:120]))
    probe["size_bytes"] = len(data)
    if known is not None:
        probe["duration_s"] = round(known, 3)
        probe["duration_source"] = "caller"
    else:
        probe["duration_source"] = "xing/vbri" if (probe["vbr"] and suffix == ".mp3") else (
            "wave" if suffix == ".wav" else "cbr-estimate")
    probe.pop("vbr", None)
    probe.pop("layer", None)
    return probe


def audio_ref_limits(route=None):
    """这条路线包的音频上限：条数 / 总时长 / 单文件字节。

    数据只来自 ``config/route_packs.json`` 的 ``limits.ref{audio, audio_total_s, audio_file_mb}``。
    **认不出包，或者包里没登记 ``audio`` 这一格 → 直接报错，不回落任何常数**（仓库纪律：
    默认值不许冒充路线事实，同 ``end/render/prompts.py:assemble_shot_media`` 对
    ``limits.ref.image`` 的处理）。
    ``audio_total_s`` / ``audio_file_mb`` 没登记时返回 ``None`` 并记进 ``undeclared``——
    闸门用到它们时再报"这条路线还没登记这一格"，而不是偷偷放行一个没判过的维度。
    """
    import pack_resolver

    key = "" if route is None else str(route).strip()
    if not key:
        raise ValueError("没给路线，不能按路线包判定参考音频上限（limits.ref.audio）")
    pack_id = ""
    try:
        from end.gates import route_pack

        pack_id = route_pack(key) or ""
    except Exception:                                              # noqa: BLE001  闸门导入失败≠路线不存在
        pack_id = ""
    if not pack_id:
        try:
            pack_id = str(pack_resolver.pack_for_locks({"model": key}) or "")
        except Exception:                                          # noqa: BLE001
            pack_id = ""
    if not pack_id:
        raise ValueError(
            "认不出路线 %s 对应的路线包，不能判定参考音频上限——条数与总时长只认 "
            "config/route_packs.json 的 limits.ref.audio，不回落常数" % (key or "(空)")
        )
    try:
        limits = dict(pack_resolver.resolve_pack(pack_id).limits or {})
    except pack_resolver.PackError as error:
        raise ValueError("路线包 %s 读不出来：%s" % (pack_id, str(error)[:120]))
    ref = limits.get("ref") if isinstance(limits.get("ref"), dict) else None
    if ref is None:
        raise ValueError("路线包 %s 没有登记 limits.ref，不能判定参考音频上限" % pack_id)
    if "audio" not in ref:
        raise ValueError("路线包 %s 没有登记 limits.ref.audio，不能判定参考音频条数上限" % pack_id)
    try:
        count = int(ref.get("audio"))
    except (TypeError, ValueError):
        raise ValueError("路线包 %s 的 limits.ref.audio 必须是整数" % pack_id)
    if count < 0:
        raise ValueError("路线包 %s 的 limits.ref.audio 不能是负数" % pack_id)

    def _number(name):
        raw = ref.get(name)
        if raw is None:
            return None
        try:
            value = float(raw)
        except (TypeError, ValueError):
            raise ValueError("路线包 %s 的 limits.ref.%s 必须是数字" % (pack_id, name))
        return value if value > 0 else None

    total_s = _number("audio_total_s")
    file_mb = _number("audio_file_mb")
    undeclared = []
    if total_s is None:
        undeclared.append("audio_total_s")
    if file_mb is None:
        undeclared.append("audio_file_mb")
    return {
        "pack_id": pack_id,
        "count": count,
        "total_s": total_s,
        "file_bytes": int(file_mb * 1024 * 1024) if file_mb else None,
        "undeclared": undeclared,
    }


def _item_duration(item):
    for key in ("duration_s", "duration", "seconds", "duration_seconds"):
        raw = (item or {}).get(key)
        if raw is None:
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    return None


def check_reference_audio(probe, caps, existing=None):
    """一条音频发不发得出去。返回 ``{"ok", "reason", "used"}``；**只判，不上传**。

    ``caps`` 来自 :func:`audio_ref_limits`（按路线包），``existing`` 是这条路线上已经挂着的
    音频（带 ``duration_s`` 或 ``duration``）。判序是 **格式 → 条数 → 总时长 → 单文件**：
    条数是每条路线都登记了的一格（``limits.ref.audio``），先判它，"这条路线到第几条封顶"
    在任何包上都答得出来；总时长与单文件这两格包可能没写，没写就**硬失败**——
    没有事实就不能放行，补登记是 config/route_packs.json 的事，不是在这里编一个数。
    """
    size = int((probe or {}).get("size_bytes") or 0)
    seconds = _item_duration(probe)
    held = [value for value in (_item_duration(item) for item in (existing or [])) if value is not None]
    total = sum(held) + (seconds or 0.0)
    used = {"count": len(held) + 1, "total_s": round(total, 3), "size_bytes": size}
    fmt = str((probe or {}).get("format") or "").lower()
    if fmt not in AUDIO_FORMATS:
        return {"ok": False, "reason": "音频格式只能是 %s（厂商只接这两种），实测 %s"
                % ("/".join(AUDIO_FORMATS), fmt or "未知"), "used": used}
    if caps.get("count") is None:
        return {"ok": False, "reason": "路线包 %s 没有登记 limits.ref.audio，不能判定条数上限"
                % caps.get("pack_id"), "used": used}
    if int(caps["count"]) <= 0:
        return {"ok": False, "reason": "路线包 %s 的 limits.ref.audio = 0，这条路线不收参考音频"
                % caps.get("pack_id"), "used": used}
    if len(held) + 1 > int(caps["count"]):
        return {"ok": False, "reason": "参考音频最多 %d 条（路线包 %s），已经挂了 %d 条"
                % (int(caps["count"]), caps.get("pack_id"), len(held)), "used": used}
    if caps.get("total_s") is None:
        return {"ok": False, "reason": "路线包 %s 未登记 limits.ref.audio_total_s，"
                "不能判定参考音频总时长上限——先在包里补这条事实再发" % caps.get("pack_id"), "used": used}
    if total > float(caps["total_s"]):
        return {"ok": False, "reason": "参考音频总时长上限 %s 秒（路线包 %s），挂上这条之后 %.1f 秒"
                % (_fmt_seconds(caps["total_s"]), caps.get("pack_id"), total), "used": used}
    if caps.get("file_bytes") is None:
        return {"ok": False, "reason": "路线包 %s 未登记 limits.ref.audio_file_mb，"
                "不能判定单文件上限——先在包里补这条事实再发" % caps.get("pack_id"), "used": used}
    if size > int(caps["file_bytes"]):
        return {"ok": False, "reason": "单个音频文件上限 %s MB（路线包 %s），实测 %.1f MB"
                % (round(int(caps["file_bytes"]) / 1048576.0, 1), caps.get("pack_id"), size / 1048576.0),
                "used": used}
    return {"ok": True, "reason": "", "used": used}


def _fmt_seconds(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return str(int(number)) if abs(number - int(number)) < 1e-9 else str(round(number, 3))


def reference_audio_name(index=None, source=None, name=None):
    """发布用的文件名，形状与图片那条（``图N`` / ``图N_upload``）同一条规则：stem + 白名单后缀。

    ``name`` 给了就用它（只允许一个路径段）；否则 ``audio_<slot>`` 加源文件后缀——``audio_1``
    正好和工作流里那个输入槽位同名，出问题时人和机器说的是同一个名字。
    """
    from pathlib import Path

    text = str(name or "").strip()
    if text:
        return text if Path(text).suffix else "%s.wav" % text
    suffix = Path(str(source or "")).suffix.lower()
    if suffix and suffix not in (".%s" % item for item in AUDIO_FORMATS):
        # 不静默改后缀：把 m4a 改名成 .wav 发出去，厂商收到的是一个谎报格式的物体。
        raise ValueError("音频格式只能是 %s（厂商只接这两种），实测 %s"
                         % ("、".join(AUDIO_FORMATS), suffix))
    slot = int(index or 1)
    return "audio_%d%s" % (max(1, slot), suffix or ".wav")


def publish_reference_audio(project_id, source, route=None, existing=None, index=None,
                            name=None, store=None, duration_s=None, data=None):
    """把一个 wav/mp3 发成能交给厂商的素材地址。返回一条素材记录（不写盘、不改 spec：
    挂在哪个资产位上由调用方决定，这里只管"发得出去 + 发之前判够"）。

    返回：``{"name","url","role":"reference_audio","format","duration","duration_s",
    "size_bytes","pack_id","url_expires_at","url_remaining_s"}``。
    ``duration`` 这个名字是故意的：``AI/qwen_api/video_catalog.py:_item_seconds`` 认它，
    提交时那一道总时长闸门才拿得到秒数。

    任何一条判据不过 → 抛 ``ValueError``，且**在网络之前**（不花一次上传的钱）。
    """
    from pathlib import Path

    payload = data
    path = None
    if payload is None:
        path = Path(str(source or ""))
        if not path.is_file():
            raise ValueError("没有这个音频文件")
    filename = reference_audio_name(index=index, source=str(path or source or name or ""), name=name)
    if Path(filename).suffix.lower() not in (".%s" % item for item in AUDIO_FORMATS):
        raise ValueError("音频文件名无效，这条路线支持 %s" % ("、".join(AUDIO_FORMATS)))
    caps = audio_ref_limits(route)
    if payload is None:
        # 只读头几 KB 测时长，别为一条 15MB 的配音整块进内存。
        with path.open("rb") as handle:
            head = handle.read(256 * 1024)
        probe = audio_probe(_NamedBytes(head, filename), duration_s=duration_s)
        probe["size_bytes"] = int(path.stat().st_size)
    else:
        probe = audio_probe(_NamedBytes(bytes(payload), filename), duration_s=duration_s)
    verdict = check_reference_audio(probe, caps, existing=existing)
    if not verdict["ok"]:
        raise ValueError(verdict["reason"])
    chosen = store if store is not None else _default_store()
    if path is not None:
        url = chosen.ensure_audio(project_id, filename, source=str(path))
    else:
        url = chosen.save_audio(project_id, filename, bytes(payload))
    import media_ttl as _ttl

    url_remaining_s = _ttl.url_remaining_s

    remaining = url_remaining_s(url)
    expiry = None if remaining is None else round(float(remaining), 1) + _now()
    entry = {
        "name": filename,
        "url": url,
        "role": "reference_audio",
        "format": probe["format"],
        "duration": probe["duration_s"],
        "duration_s": probe["duration_s"],
        "duration_source": probe.get("duration_source") or "",
        "size_bytes": probe["size_bytes"],
        "pack_id": caps["pack_id"],
        "url_remaining_s": None if remaining is None else round(float(remaining), 1),
        "url_expires_at": None if expiry is None else int(expiry),
    }
    return entry


class _NamedBytes(object):
    """给 bytes 挂个文件名，让 audio_probe 按后缀分派，而不是再造一条按字节的分支。"""

    def __init__(self, data, name):
        self._data = bytes(data or b"")
        self.name = str(name or "")

    def read(self, *_args):
        return self._data


def _default_store():
    from end import server

    return server.get_image_store()


def _now():
    import time

    return float(time.time())


def freshen_media_entries(entries, store=None, min_remaining_s=None, strict=True):
    """提交前把一批素材地址按剩余有效期过一遍，不够就用**本进程的 store** 重签。

    判据只有一份，住在仓库根 `media_ttl.py`（纯函数）。为什么闸门必须在 end 侧：
    签名能力在这里（`refresh_url`），而提交是跨进程 RPC——callable 过不去，
    所以 AI 侧那道 `freshen_media_urls` 在生产里拿不到 refresher，只会记一条
    `blocking=False` 然后放行。它留着是给同进程调用方与测试用的。

    `strict=True` 且有"没修好且必须拦"的条目时抛 RuntimeError（end 层不 import AI 的异常类）。
    本地/COS store 没有 TTL：`refresh_url` 原样返回 → 判据走"不带到期信息"那条分支，不误报。
    """
    import media_ttl as _ttl

    items = [item for item in (entries or []) if isinstance(item, dict) and item.get("url")]
    if not items:
        return list(entries or []), []
    chosen = store if store is not None else _default_store()
    hook = getattr(chosen, "refresh_url", None)
    items, report = _ttl.freshen_urls(items, refresher=hook, min_remaining_s=min_remaining_s)
    if strict:
        broken = _ttl.broken_entries(report)
        if broken:
            raise RuntimeError(
                "%d 条素材地址剩余有效期不够这一发，重签也没修好：%s"
                % (len(broken), "; ".join(
                    "%s(%s)" % (entry.get("role") or "media", entry.get("error") or "")
                    for entry in broken[:3])))
    return items, report


def audio_caps_report(route=None):
    """给看板/排障用的一行事实：这条路线包登记了哪些音频上限。包读不到就抛。"""
    caps = audio_ref_limits(route)
    return {"pack_id": caps["pack_id"], "audio": caps["count"],
            "audio_total_s": caps["total_s"], "audio_file_mb": None if caps["file_bytes"] is None
            else round(caps["file_bytes"] / 1048576.0, 3), "undeclared": list(caps["undeclared"])}
