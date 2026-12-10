"""ffmpeg 工艺与字幕（AR-04 R2，自 end/render_loop.py 纯移动）。

拼接/烧录命令构造与 ASS 字幕生成。无状态纯工艺；线程/暂停、run_state、
尾帧承接与 RenderContext 仍留在 end/render_loop.py。旧模块保留 re-export
门面，tests 的 patch("end.render_loop.X") 目标不变。
"""

import re
import shutil
import subprocess
from pathlib import Path

# 路线包判据（参考视频总时长上限）的单源读者是根级 locks.py。
from end.locks import reference_video_total_limit

SUBTITLE_FONT = "Noto Sans CJK SC"
SUBTITLE_FONTS_DIR = "/usr/share/fonts/opentype/noto"
FRAME_WIDTH = 768
FRAME_HEIGHT = 1344
FRAME_SIZES = {
    "9:16": (768, 1344),
    "16:9": (1344, 768),
    "21:9": (1792, 768),
}
CAPTION_LIMIT = 12
_INNER_PUNCT = "，。、；："
# 当前路线的**参考视频总时长上限**（秒）：取路线包 ``limits.ref.video_total_s``，包没写这一格
# 就落出厂 15（wan3-30 未登记，15 秒来自 wan3.0-video 官方文档）；happywan-45 登记的是 45。
# 旧名 REFERENCE_VIDEO_TAIL_SECONDS 保留：本轮调用侧（end/render_loop.py）不改，它按这个名字
# import，且 tests/test_tail_clip.py 钉的是「值 15 + 两处同一个对象」。
REFERENCE_VIDEO_TOTAL_LIMIT_SECONDS = reference_video_total_limit() or 15
REFERENCE_VIDEO_TAIL_SECONDS = REFERENCE_VIDEO_TOTAL_LIMIT_SECONDS
# 成片秒数对账的容器容差（秒）：实测同一参数的容器时长比请求值多 **+0.042s**
# （45→45.042、30→30.042），这是封装写进去的，不是厂商少给。阈值必须容忍它，
# 又要抓得住"请求 45 实拿 30"这种真事故，所以取 0.5s：比固有偏差大一个量级、比任何
# 一档计费秒数小一个量级。
CLIP_DURATION_TOLERANCE_SECONDS = 0.5


def _ffmpeg_bin():
    home_bin = str(Path.home() / ".local" / "bin" / "ffmpeg")
    for candidate in (
        shutil.which("ffmpeg"),
        home_bin,
        "/opt/homebrew/bin/ffmpeg",
        "/usr/local/bin/ffmpeg",
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def _clip_geometry(ffmpeg, path):
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    text = proc.stdout or ""
    duration = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", text)
    seconds = None
    if duration:
        hours, minutes, secs = duration.groups()
        seconds = int(hours) * 3600 + int(minutes) * 60 + float(secs)
    return {"duration": seconds, "has_audio": "Audio:" in text}


def _ffprobe_bin():
    """ffprobe 与 ffmpeg 同目录装（``_ffmpeg_bin`` 找到的话它的兄弟就是 ffprobe）。"""
    for candidate in (
        shutil.which("ffprobe"),
        str(Path.home() / ".local" / "bin" / "ffprobe"),
        "/opt/homebrew/bin/ffprobe",
        "/usr/local/bin/ffprobe",
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    ffmpeg = _ffmpeg_bin()
    if ffmpeg:
        sibling = Path(ffmpeg).parent / "ffprobe"
        if sibling.is_file():
            return str(sibling)
    return None


def ffprobe_seconds(path, ffprobe=None):
    """实测容器时长（秒）。测不出来返回 ``None``，**不抛也不编一个数**。

    ``ffprobe`` 传空串 = 调用方已确认本机没有 ffprobe（不再自己找）；不传（``None``）才现找。

    用 ``format=duration``：这是封装层写的总时长，正是"厂商到底给了多少秒"要对的那一位
    （``+0.042s`` 的固有偏差就来自它）。``N/A``（无 moov 总时长的流式文件）与坏值都给 None，
    由调用方决定要不要再退到 ``_clip_geometry``。
    """
    target = Path(path)
    if not target.is_file() or target.stat().st_size <= 0:
        return None
    probe = _ffprobe_bin() if ffprobe is None else ffprobe
    if not probe:
        return None
    try:
        proc = subprocess.run(
            [probe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(target)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if proc.returncode != 0:
        return None
    text = (proc.stdout or "").strip()
    if not text or text.upper() in ("N/A", "NONE"):
        return None
    try:
        seconds = float(text.splitlines()[0].strip())
    except (TypeError, ValueError, IndexError):
        return None
    return seconds if seconds > 0 else None


# 视频封装的文件头签名：有它才说明"这该是一条能测出秒数的视频"。
_CONTAINER_MAGICS = (
    ("webm/mkv", b"\x1a\x45\xdf\xa3"),
    ("flv", b"FLV"),
    ("avi", b"RIFF"),
    ("mpeg-ps", b"\x00\x00\x01\xba"),
)


def media_container_kind(path):
    """这份字节像不像一个视频容器 → ``mp4`` / ``webm/mkv`` / …；不像 → ``""``。

    存在的意义只有一件事：把"**该测出来却没测出来**"（损坏的成片，必须拦）和
    "这本来就不是厂商回的视频字节"（占位文件、非媒体附件）分成两类，不混成一句"测不出"。
    """
    try:
        target = Path(path)
        if not target.is_file():
            return ""
        with target.open("rb") as handle:
            head = handle.read(64)
    except OSError:
        return ""
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return "mp4"
    for name, magic in _CONTAINER_MAGICS:
        if head[:len(magic)] == magic:
            return name
    return ""


def clip_seconds_ledger(clips, measured=None, requested=None):
    """拼接前的秒数台账：把每一发**实测**秒数按拼接顺序排好。

    ``measured`` / ``requested`` 都是 ``{clip 路径: 秒数}``（键也认文件名）；没有实测值
    （键缺失或值为 ``None``）就记 ``None``，绝不拿请求秒数顶上。返回的形状是给 run_state 用的，
    字幕 / P5 读同一份：

        ``{"per_clip": [{"file", "seconds", "requested"}], "measured": [...], "missing": [...],
           "measured_total", "requested_total", "clip_count", "tolerance"}``
    """
    def _lookup(table, clip):
        if not table:
            return None
        value = table.get(str(Path(clip)))
        if value is None:
            value = table.get(Path(clip).name)
        return value

    rows = []
    missing = []
    total = 0.0
    asked_total = 0.0
    have_all = bool(measured)
    have_asked = False
    for clip in clips or []:
        seconds = _lookup(measured, clip)
        try:
            wanted = _lookup(requested, clip)
            wanted = float(wanted) if wanted is not None else None
        except (TypeError, ValueError):
            wanted = None
        if wanted is not None and wanted > 0:
            asked_total += wanted
            have_asked = True
        if seconds is None:
            have_all = False
            missing.append(Path(clip).name)
        else:
            try:
                total += float(seconds)
            except (TypeError, ValueError):
                have_all = False
                missing.append(Path(clip).name)
                seconds = None
        rows.append({"file": Path(clip).name, "seconds": seconds, "requested": wanted})
    return {
        "per_clip": rows,
        "measured": [row["seconds"] for row in rows if row["seconds"] is not None],
        "missing": missing,
        "measured_total": round(total, 3) if (have_all and rows) else None,
        "requested_total": round(asked_total, 3) if (have_asked and rows) else None,
        "clip_count": len(rows),
        "tolerance": CLIP_DURATION_TOLERANCE_SECONDS,
    }


def ffmpeg_tail_clip(source, dest, seconds=REFERENCE_VIDEO_TOTAL_LIMIT_SECONDS):
    """把 ``source`` 尾部 ``seconds`` 秒重编码写到 ``dest``，成功返回 dest。

    ``seconds`` 的缺省就是**当前路线的参考视频总时长上限**：路线包
    ``limits.ref.video_total_s``，包没登记这一格 → 出厂 15 秒（wan3.0-video 官方限制，
    见模块顶部 REFERENCE_VIDEO_TOTAL_LIMIT_SECONDS）。承接的上一单元成片可能长达 30s，
    所以只截尾部这么多秒。``-sseof`` 从尾部定位、``-t`` 截断，重编码（而非流拷贝）保证
    产物精确 ≤seconds 且首帧可解。无 ffmpeg、源缺失或编码失败一律返回 None，不抛——
    承接尾段拿不到不该阻断提交。调用方（end/render_loop.py）本轮照旧显式传秒数。
    """
    ffmpeg = _ffmpeg_bin()
    if not ffmpeg:
        return None
    source = Path(source)
    dest = Path(dest)
    try:
        seconds = float(seconds)
        if seconds <= 0 or not source.is_file() or source.stat().st_size <= 0:
            return None
        dest.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-sseof",
                "-%g" % seconds,
                "-i",
                str(source),
                "-t",
                "%g" % seconds,
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "20",
                "-c:a",
                "aac",
                "-movflags",
                "+faststart",
                str(dest),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
    except (OSError, ValueError):
        return None
    if proc.returncode != 0 or not dest.is_file() or dest.stat().st_size <= 0:
        return None
    return dest


def frame_size(aspect):
    size = FRAME_SIZES.get(str(aspect or "").strip())
    if not size:
        raise RuntimeError("没有锁定画幅，不能默认竖屏")
    return size


def resolve_aspect(spec, brief=""):
    from end.locks import locked_aspect

    value = str((spec or {}).get("aspect_ratio") or "").strip()
    if value in FRAME_SIZES:
        return value
    return locked_aspect(brief)


def ffmpeg_join(clips, target, aspect):
    ffmpeg = _ffmpeg_bin()
    if not ffmpeg:
        raise RuntimeError("本机没有 ffmpeg")
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    list_path = target.parent / "concat_list.txt"
    lines = []
    geometries = []
    for clip in clips:
        path = Path(clip).resolve()
        geometries.append(_clip_geometry(ffmpeg, path))
        lines.append("file '%s'" % path.as_posix().replace("'", "'\\''"))
    list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    proc = subprocess.run(
        _normalize_join_command(ffmpeg, clips, geometries, target, aspect),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if proc.returncode != 0 or not target.is_file() or target.stat().st_size <= 0:
        raise RuntimeError("ffmpeg 拼接失败：%s" % ((proc.stdout or "")[-400:]))
    return target


def _normalize_join_command(ffmpeg, clips, geometries, target, aspect):
    """Fit every clip into the locked frame, then concat with fresh timestamps.

    Stream copy keeps each clip's own size and repeats an audio timestamp at
    every cut. Players hold the picture there and replay that sound.
    """
    width, height = frame_size(aspect)
    filters = []
    labels = []
    for index, item in enumerate(geometries):
        filters.append(
            "[%d:v]scale=%d:%d:force_original_aspect_ratio=decrease,"
            "pad=%d:%d:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24,format=yuv420p[v%d]"
            % (index, width, height, width, height, index)
        )
        if item.get("has_audio"):
            filters.append(
                "[%d:a]aformat=sample_rates=32000:channel_layouts=stereo,"
                "aresample=async=1:first_pts=0,asetpts=PTS-STARTPTS[a%d]"
                % (index, index)
            )
        else:
            duration = item.get("duration") or 5
            filters.append(
                "anullsrc=r=32000:cl=stereo,atrim=0:%s,asetpts=PTS-STARTPTS[a%d]"
                % (duration, index)
            )
        labels.append("[v%d][a%d]" % (index, index))
    filters.append("%sconcat=n=%d:v=1:a=1[v][a]" % ("".join(labels), len(clips)))
    command = [ffmpeg, "-y"]
    for clip in clips:
        command.extend(["-i", str(Path(clip).resolve())])
    command.extend(
        [
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(target),
        ]
    )
    return command


def display_caption(text):
    """Show the script line: keep ？ and ！, turn inner pauses into a full-width space."""
    raw = str(text or "").strip().strip("「」\"'")
    while raw and raw[-1] in _INNER_PUNCT:
        raw = raw[:-1].rstrip()
    shown = "".join("\u3000" if char in _INNER_PUNCT else char for char in raw)
    shown = re.sub(r"\u3000+", "\u3000", shown).strip("\u3000")
    return shown.replace("\n", " ").strip()


def split_caption(text, limit=CAPTION_LIMIT):
    """One screen line. Longer sentences break at a pause, then by character count."""
    if not text:
        return []
    if len(text) <= limit:
        return [text]
    parts = [part for part in text.split("\u3000") if part]
    if len(parts) <= 1:
        return [text[index:index + limit] for index in range(0, len(text), limit)]
    lines = []
    current = ""
    for part in parts:
        trial = part if not current else current + "\u3000" + part
        if current and len(trial) > limit:
            lines.append(current)
            current = part
        else:
            current = trial
    if current:
        lines.append(current)
    flattened = []
    for line in lines:
        if len(line) <= limit:
            flattened.append(line)
        else:
            flattened.extend(line[index:index + limit] for index in range(0, len(line), limit))
    return flattened


def subtitle_cues(shots):
    """Time each spoken line across its shot. The words stay the script's words."""
    cursor = 0.0
    cues = []
    for shot in shots or []:
        duration = float(shot.get("duration") or 0)
        narration = str(shot.get("narration") or "").strip()
        pieces = []
        if narration:
            pieces.extend(split_caption(display_caption(narration)))
        else:
            for item in shot.get("spoken") or []:
                pieces.extend(split_caption(display_caption(item.get("line") or "")))
        if pieces and duration > 0:
            weights = [max(1, len(piece.replace("\u3000", ""))) for piece in pieces]
            total = float(sum(weights))
            start = cursor
            for index, (piece, weight) in enumerate(zip(pieces, weights)):
                if index == len(pieces) - 1:
                    end = cursor + duration
                else:
                    end = start + duration * weight / total
                cues.append({"start": start, "end": end, "text": piece})
                start = end
        if duration > 0:
            cursor += duration
    return cues


def _ass_time(seconds):
    hundredths = max(0, int(round(float(seconds) * 100)))
    hours, hundredths = divmod(hundredths, 360000)
    minutes, hundredths = divmod(hundredths, 6000)
    whole, hundredths = divmod(hundredths, 100)
    return "%d:%02d:%02d.%02d" % (hours, minutes, whole, hundredths)


def _ass_text(text):
    return str(text).replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


def build_subtitle_ass(cues, width=FRAME_WIDTH, height=FRAME_HEIGHT):
    """ASS in frame pixels: type 4.3% of height, baseline 24% up from the bottom."""
    font_size = max(18, int(round(height * 0.043)))
    outline = max(2, int(round(height * 0.0042)))
    margin_v = max(24, int(round(height * 0.24)))
    margin_h = max(24, int(round(width * 0.06)))
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "WrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n"
        "PlayResX: %s\n"
        "PlayResY: %s\n"
        "\n[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, "
        "ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
        "MarginL, MarginR, MarginV, Encoding\n"
        "Style: 正片,%s,%s,&H00FFFFFF,&H00FFFFFF,"
        "&H00120D0B,&H80000000,-1,0,0,0,100,100,0,0,1,%s,1,2,"
        "%s,%s,%s,1\n"
        "\n[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, "
        "Effect, Text\n"
    ) % (width, height, SUBTITLE_FONT, font_size, outline, margin_h, margin_h, margin_v)
    lines = [
        "Dialogue: 0,%s,%s,正片,,0,0,0,,%s"
        % (_ass_time(cue["start"]), _ass_time(cue["end"]), _ass_text(cue["text"]))
        for cue in cues
    ]
    return header + "\n".join(lines) + "\n"


def write_subtitle_ass(cues, path, width=FRAME_WIDTH, height=FRAME_HEIGHT):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(build_subtitle_ass(cues, width, height), encoding="utf-8")
    return path


def _ass_filter(path):
    escaped = Path(path).resolve().as_posix().replace("\\", r"\\").replace(":", r"\:").replace("'", r"\'")
    filt = "ass='%s'" % escaped
    if Path(SUBTITLE_FONTS_DIR).is_dir():
        filt += ":fontsdir=%s" % SUBTITLE_FONTS_DIR
    return filt


def _missing_subtitle_glyphs(log):
    return "failed to find any fallback with glyph" in (log or "")


def ffmpeg_burn_subtitles(video, ass_path, target):
    """Burn 字幕.ass into a copy of the joined film. The source file stays intact."""
    ffmpeg = _ffmpeg_bin()
    if not ffmpeg:
        raise RuntimeError("本机没有 ffmpeg")
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    video_filter = _ass_filter(ass_path)
    base = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "warning",
        "-y",
        "-i",
        str(video),
        "-vf",
        video_filter,
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
    ]
    proc = subprocess.run(
        base + ["-c:a", "copy", str(target)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if proc.returncode != 0:
        proc = subprocess.run(
            base + ["-c:a", "aac", "-b:a", "192k", str(target)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
    log = proc.stdout or ""
    if proc.returncode != 0 or not target.is_file() or target.stat().st_size <= 0:
        raise RuntimeError("ffmpeg 烧录字幕失败：%s" % log[-400:])
    if _missing_subtitle_glyphs(log):
        target.unlink(missing_ok=True)
        raise RuntimeError("字幕字体没有中文字形，成片没有烧上字")
    return target


def burn_joined_subtitles(joined, ass_path, burner=None, source=None):
    """Keep the unsubtitled concat, then replace the deliverable with the burned film.

    source is the mixed master when a soundtrack is on, so a later burn does not
    replace that mix with the quiet concat.
    """
    joined = Path(joined)
    if source:
        raw = Path(source)
        if not raw.is_file():
            raise RuntimeError("混音母带不存在，不能烧字幕")
    else:
        raw = joined.with_name("concat.mp4")
        if not raw.is_file():
            raw.write_bytes(joined.read_bytes())
    burned = joined.with_name("joined.burn.mp4")
    if burner:
        burner(raw, ass_path, burned)
    else:
        # 门面纪律：tests patch end.render_loop.ffmpeg_burn_subtitles，
        # 内部调用经旧模块命名空间解析。
        from end import render_loop
        render_loop.ffmpeg_burn_subtitles(raw, ass_path, burned)
    if not burned.is_file() or burned.stat().st_size <= 0:
        raise RuntimeError("烧录字幕没有写出成片")
    burned.replace(joined)
    return joined


def join_clips(clips, target, joiner=None, aspect="", measured=None, report=None):
    """拼接。``measured`` 是每发的**实测秒数**（``{clip: 秒}``，测不出的缺项就是缺项）。

    实测秒数在**拼接之前**必须在这一步可见：这里先把重复路径去掉（真正进 concat 的就是去重后
    那一份），再按拼接顺序排出台账，用 ``report`` 那个列表带出来给调用方落 run_state
    （形状同 ``end.workflow_from_spec.assemble_steps(report=...)``）。字幕与 P5 从此读真秒数，
    而不是分镜写的秒数——30.042 秒的片段拼完仍被当 45 秒交付，就是这么漏掉的。
    工艺本身不吃这份数据，``measured`` 缺省（老调用方 / 老项目）时行为与改动前逐位相同。
    """
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Same clip path twice means the same generated file plays twice in a row.
    unique = []
    seen = set()
    for clip in clips or []:
        key = str(Path(clip).resolve()) if Path(clip).exists() else str(clip)
        if key in seen:
            continue
        seen.add(key)
        unique.append(clip)
    clips = unique
    if measured is not None or report is not None:
        row = clip_seconds_ledger(clips, measured)
        if report is not None:
            report.append(row)
    if len(clips) == 1:
        source = Path(clips[0])
        if source.resolve() != target.resolve():
            target.write_bytes(source.read_bytes())
        return target
    if joiner:
        return joiner(clips, target)
    return ffmpeg_join(clips, target, aspect)
