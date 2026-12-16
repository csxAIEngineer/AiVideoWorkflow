"""Program-owned script skeleton extracted before any model write."""

import re

from end.locks import lock_brief
from hint_contracts import HintContract, register

# 场次标题认 H1～H6（案例 5685c555d477/d223f252c659 §8）：模型把场次写成单个 #
# （`# EP001-SC01｜内·窑坊·夜（0s - 25s）`）时，旧口径 ^#{2,6} 抽不到场次 →
# 分镜骨架 shots 为空 → 分镜门误报「无法从剧本抽出场次骨架」。放宽到 #{1,6}；
# 「是不是场次」仍由 _is_scene_heading 判（须有场次 ID 或时间范围），所以普通
# 文章 H1（无场次 ID/时间范围，如 `# 第001集｜皮肤卫士`）不会被当场次。
_SCENE_HEAD = re.compile(r"^#{1,6}\s+(.+?)\s*$")
_SCENE_ID = re.compile(r"(EP\d+[-_]?SC\d+|SC\d+|第\d+场|场\s*\d+)", re.I)
_TIME_RANGE = re.compile(
    r"[（(]\s*(\d+(?:\.\d+)?)\s*s?\s*[-–—~至到]\s*(\d+(?:\.\d+)?)\s*s?\s*[)）]",
    re.I,
)
_TIME_SPAN = re.compile(r"[（(]\s*(\d+(?:\.\d+)?)\s*s\s*[)）]", re.I)
_DURATION_LINE = re.compile(
    r"(?m)^([ \t]*[-*]?[ \t]*(?:DURATION_TARGET|成片时长秒|成片时长)[ \t]*[:=：][ \t]*).+$"
)
_ASPECT_LINE = re.compile(
    r"(?m)^([ \t]*[-*]?[ \t]*(?:ASPECT_RATIO|成片画幅|画幅)[ \t]*[:=：][ \t]*).+$"
)
_STYLE_LINE = re.compile(
    r"(?m)^([ \t]*[-*]?[ \t]*(?:画风正文|STYLE_LOOK|画面风格)[ \t]*[:=：][ \t]*).+$"
)
_END_MARK = re.compile(r"(?m)^#{2,6}\s*本集结束\s*$")
# 合规口径与 _SCENE_HEAD 同步认 H1（案例 §8）：形状仍是 EP-SC 场号｜地点时分
# （起s - 止s），只放宽标题层级。注意消费点两类：_nonconforming_scene_headings
# 拿整行（含 #）来 match；其余消费点统一前置 "## " 再 match，两种都兼容。
_CONFORMING_HEADING = re.compile(
    r"^#{1,6}\s+(EP\d+-SC\d+)\s*｜\s*.+?"
    r"[（(]\s*\d+(?:\.\d+)?\s*s\s*[-–—~至到]\s*\d+(?:\.\d+)?\s*s\s*[)）]\s*$",
    re.I,
)
_CLOCK_RANGE = re.compile(
    r"[（(]\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*[-–—~至到]\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*[)）]"
)
_SEGMENT_HEAD = re.compile(r"Segment\s+\d+", re.I)


# ── 槽位归属：一处声明、多处消费（P3.5 前置①）────────────────────────────────────
# 这是全仓唯一的「哪一格可写、哪一格只读」清单。骨架文案（format_script_skeleton）、
# 机检（script_skeleton_failures）、返修简报与语义审查都必须从这里取措辞；
# 任何地方再手抄一遍「情节、对白、情绪」就是第二真源，会重新长出 F1 那种对撞。
SLOT_CONTRACT = (
    {"cell": "场号", "kind": "lock"},
    {"cell": "时段", "kind": "lock"},
    {"cell": "用户锁", "kind": "lock"},
    {"cell": "情节", "kind": "fill"},
    {"cell": "对白", "kind": "fill"},
    {"cell": "情绪", "kind": "fill"},
    # 出场 = 该场**画面**里的角色与关键道具。只以画外音出声的角色不要求登记，
    # 登记了也不算违规（见 speaker_channel / scene_speaker_cast_issues）。
    # in_struct: 这一格会随已确认场次一起印在只读块里，所以措辞必须点名它是填写槽。
    {"cell": "出场", "kind": "fill", "in_struct": True},
)
SLOT_KIND = {item["cell"]: item["kind"] for item in SLOT_CONTRACT}
FILL_SLOTS = tuple(item["cell"] for item in SLOT_CONTRACT if item["kind"] == "fill")
LOCK_SLOTS = tuple(item["cell"] for item in SLOT_CONTRACT if item["kind"] == "lock")


def slot_kind(cell):
    """SLOT_CONTRACT 的唯一读入口：'fill' / 'lock' / ''（未登记）."""
    return SLOT_KIND.get(str(cell or "").strip(), "")


def slot_cells(kind="fill"):
    """按归属取槽位清单；措辞由本函数派生，别再手抄。"""
    wanted = str(kind or "fill").strip()
    return tuple(item["cell"] for item in SLOT_CONTRACT if item["kind"] == wanted)


def struct_note():
    """只读块标题那一行的措辞（骨架侧消费 SLOT_CONTRACT）。

    块里印了 `in_struct` 的格子，就在标题里点名它是填写槽——否则「已确认结构（只读）」
    压着一行「出场：…」，模型与返修都以为这格不许动（docs §2.2 的四处口径之一）。
    """
    cells = "、".join(item["cell"] for item in SLOT_CONTRACT if item.get("in_struct"))
    base = "已确认结构（只读，不得增删场次、改场号或改已锁定的时段"
    if not cells:
        return base + "）："
    return base + "；%s 是填写槽，可按点名的失败项增删）：" % cells


def slot_contract_brief():
    """返修简报侧的消费入口（纯函数，无 IO）。

    需要别人接线（本任务不改这两个文件）：
      ``Agents/worker.py:revision_brief()`` 与 ``Agents/workers/script.py:semantic_revision_brief()``
      （以及 ``end/stage_runner.py`` 的链式 / suite 简报）在「只改点名的失败项」那句
      **之后**插入 ``slot_contract_brief()`` 的返回值，无参数。
    它替代「结构只读」+「还要填出场」这对互斥措辞：归属直接从 SLOT_CONTRACT 渲染。
    """
    fill = "、".join(slot_cells("fill"))
    lock = "、".join(slot_cells("lock"))
    return (
        "槽位归属：%s是填写槽（按点名的失败项可增删改写）；%s是锁定槽（只读，不得改写）。"
        "「出场」只列该场画面里可见的角色与关键道具；只以 O.S./VO/画外音/内心 出声的角色"
        "可以不登记进出场，登记了也不算违规。" % (fill, lock)
    )


# ── 首写预切场次-时长骨架（案例 5685c555d477 §13.1，用户裁决 option a）──────────
# 剧本机检把场次当总时长的精确划分（逐场 sum=锁，隐含连续不重叠），但旧首写提示词
# 只给格式示例＋总时长，没给场次数/每场时长预算/划分契约——模型即兴分场必然违约
# （重叠时段/漏出场），而返修「只改点名项/结构只读」又修不动结构。治本：首写且无
# 已确认场次、有时长锁时，程序先预切一组确定性场次-时段，模型只填内容。
# 目标每场约 15s：N=max(1, round(总时长/15))。秒数分配复用 storyboard_skeleton
# 的 _distribute（整数秒、和=total），不自造第二份分配逻辑。
_PLANNED_SCENE_SECONDS = 15


def _planned_duration(locks):
    """时长锁里的正整数秒；None/空/非正/非整数 → None（不预切）。"""
    value = (locks or {}).get("duration_seconds")
    if value in (None, "") or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 0 or not number.is_integer():
        return None
    return int(number)


def _planned_scenes(locks):
    """首写预切场次：时段连续、不重叠、起于 0、止于时长锁、整数秒、逐场 sum=锁。

    场号 EP001-SC01..SCnn。每个场次带 ``planned: True`` 标记——它们是首写提示词
    的脚手架，**不是用户已确认结构**：
    - 机检的「锁定场次缺失/被改写」核对跳过它们（sum/出场/cast 判据照常，见
      script_skeleton_failures）——stage_gates/script_opinion 用 draft:"" 建骨架
      检现成稿，不能拿预切场号当新锁。
    - heading 只含场号+时段（无｜地点时分），_locked_heading 判它不够格当锁 →
      restore_script_locks 不会把占位标题回写进稿、也不会插缺失的占位场。
    """
    total = _planned_duration(locks)
    if total is None:
        return []
    # 延迟导入：storyboard_skeleton 模块级 import 本模块的 parse_script_scenes，
    # 顶层互导会成环。同层 Agents→Agents 不产生 tests/import_edges.py 的跨层边。
    from Agents.workers.storyboard_skeleton import _distribute

    count = max(1, min(int(round(total / float(_PLANNED_SCENE_SECONDS))), total))
    scenes = []
    start = 0
    for index, duration in enumerate(_distribute(total, count), start=1):
        end = start + duration
        scene_id = "EP001-SC%02d" % index
        scenes.append({
            "id": scene_id,
            "heading": "%s（%ds - %ds）" % (scene_id, start, end),
            "duration": duration,
            "start": start,
            "end": end,
            "body": "",
            "cast": "",
            "cast_names": [],
            "planned": True,
        })
        start = end
    return scenes


def script_skeleton(state):
    """User locks plus already confirmed scene structure. No invented scenes.

    首写（无上一稿）且有时长锁时，scenes 是程序预切的场次-时长骨架
    （_planned_scenes，带 planned 标记）：场次数与每场起止秒由锁决定，
    模型只填内容，不得增删场次或改时段。有上一稿时维持 parse_script_scenes
    原行为；无时长锁时 scenes 仍为空。
    """
    state = state or {}
    locks = dict(state.get("locks") or {})
    prior = str(state.get("draft") or state.get("prior_draft") or "").strip()
    scenes = parse_script_scenes(prior) if prior else _planned_scenes(locks)
    return {
        "locks": locks,
        "scenes": scenes,
        "fill": FILL_SLOTS,
    }


def format_script_skeleton(skeleton):
    """Read-only contract text prepended to first-write and repair prompts."""
    skeleton = skeleton or {}
    locks = skeleton.get("locks") or {}
    brief = lock_brief(locks)
    lines = [
        "当前剧本骨架如下。锁定槽只读，不要改写：%s。" % "、".join(slot_cells("lock")),
        "不要在骨架外另起一篇完整剧本。",
        "只填填写槽：%s。" % "、".join(slot_cells("fill")),
        brief,
    ]
    scenes = list(skeleton.get("scenes") or [])
    planned = bool(scenes) and all(scene.get("planned") for scene in scenes)
    if planned:
        lines.extend(_format_planned_scenes(scenes))
    elif scenes:
        lines.append(struct_note())
        for scene in scenes:
            heading = str(scene.get("heading") or "").strip()
            if heading:
                if _locked_heading(scene):
                    lines.append("- %s" % heading)
                else:
                    # 上一稿的坏标题不能印成「只读」：模型会照着它写，与失败项里的
                    # 「须为 ## EP001-SC01｜内·地点·日（0s - 15s）」直接对撞。
                    lines.append(
                        "- %s（这一行标题不是锁定格式，必须改写成 "
                        "「## %s｜内·地点·日（起s - 止s）」再写正文；场号与时段不变）"
                        % (heading, _scene_id(heading) or "EP001-SC01")
                    )
                cast = str(scene.get("cast") or "").strip()
                if cast and cast != "【填写】":
                    lines.append("  出场：%s" % cast)
                else:
                    lines.append("  出场：【填写】")
    else:
        lines.append("场次标题必须用锁定格式：## EP001-SC01｜内·地点·日（0s - 15s）。用 EP/SC 场号、中文内外与地点时分、秒为单位的时段。不要写 Segment 1，不要写 (00:00 - 00:15) 这种时钟时段。")
        lines.append("还没有已确认的场次结构。不要虚构一场列表再把它当成锁定项。")
        lines.append("每个场次必须有填写槽「出场：角色、道具」，列出该场可见的角色和关键道具。不要由程序代写姓名。")
    # 措辞由 SLOT_CONTRACT 渲染：这里不再另列一遍填写槽清单（原「…还要填出场」是第二真源）。
    if planned:
        # 预切骨架下不能再印「若还没有场次，可在正文里写出结构」——那会与
        # 「场次数/时段已锁定」对撞（§13.1 契约缺口的首写侧措辞）。
        lines.append(
            "填写槽：%s。只写在上面预切的场次里；场次数与每场起止秒已锁定，"
            "不要增删场次、不要改时段，且不得改写上面的用户锁。不要虚构出场姓名。"
            % "、".join(slot_cells("fill"))
        )
    else:
        lines.append(
            "填写槽：%s。写在已确认的场次里；若还没有场次，可在正文里写出结构，"
            "但场次标题必须用上面的锁定格式，且不得改写上面的用户锁。不要虚构出场姓名。"
            % "、".join(slot_cells("fill"))
        )
    return "\n".join(line for line in lines if line)


def _format_planned_scenes(scenes):
    """预切场次的渲染：场号+时段锁定，地点/日夜/出场/动作/台词是填写槽。

    渲染刻意不用「- 」列表行、也不把场号写成独立 markdown 标题行：
    skeleton_fold._locked_script_scenes 会把那两种形状当成「已确认场次」去折叠，
    预切骨架只是首写脚手架，折叠路径必须维持原样（无已确认场次 → 不折叠）。
    契约标记与 scenes-空分支同口径（锁定格式示例/EP/SC/秒/出场：角色、道具/
    不要由程序代写姓名），并与 SLOT_CONTRACT 的「场号/时段只读」一致。
    """
    total = sum(int(scene.get("duration") or 0) for scene in scenes)
    lines = [
        "首写预切场次骨架（程序按时长锁预切，供填写，不是已确认稿）：共 %d 场，"
        "场号与每场起止秒已锁定；时段连续、不重叠，起于 0s、止于 %ss，"
        "逐场时长相加恰=总时长 %s 秒。" % (len(scenes), scenes[-1].get("end"), total),
        "不要增删场次、不要改场号、不要改每场起止秒、不要让时段重叠；"
        "也不要在这组场次之外另写场次或虚构一场列表。",
        "场次标题必须用锁定格式：## EP001-SC01｜内·地点·日（0s - 15s）。用 EP/SC 场号、中文内外与地点时分、秒为单位的时段。不要写 Segment 1，不要写 (00:00 - 00:15) 这种时钟时段。",
        "每场只填内容：把标题里的【内/外】【地点】【日/夜】填成真实值，场号与括号里的起止秒照抄预切行；正文写情节/动作与对白。",
        "每个场次必须有填写槽「出场：角色、道具」，列出该场可见的角色和关键道具。不要由程序代写姓名。"
        "出声说话人必须在该场「出场：」名单里；只以画外音出声的角色写成「角色名（O.S.）」或「角色名（VO）」。",
    ]
    for scene in scenes:
        lines.append(
            "%s（%ds - %ds）：标题写成 ## %s｜【内/外】·【地点】·【日/夜】（%ds - %ds）；"
            "出场：【填写】；正文填情节/动作与对白。"
            % (scene["id"], scene["start"], scene["end"],
               scene["id"], scene["start"], scene["end"])
        )
    return lines


_CAST_LINE = re.compile(r"^出场\s*[:：]\s*(.*)$")
_SPEAKER_LINE = re.compile(r"^(.+?)\s*[：:]\s*\S")
# 时间码 / beat 行（`00:00 - 00:05 [静]`、`0:00-0:10｜钩子`）：**冒号是时:分，不是说话人冒号**。
# 实测项目 813f56c83fe6 就是被这条误判烧掉 3 轮自动返修：
# `_SPEAKER_LINE` 非贪婪匹配到 "00"，于是报"出声说话人「00」未出现在出场名单"。
# 真人名的写法里不会有 `数字:两位数字` 开头 + 时间范围，所以按行首形态排除，
# 不去猜"哪些名字像时间"（那是永远补不完的黑名单）。
_TIMECODE_HEAD = re.compile(
    r"^\s*\d{1,2}:\d{2}(?::\d{2})?\s*(?:[-–—~至到]|\s+)\s*\d{1,2}:\d{2}(?::\d{2})?(?!\d)"
)
# 字段名 / 旁白族的判定已收进根级注册表（extensibility.py，L1 单一真源）。
# 这里不再各自维护词表——原先这三张表与 hook.py / gates.py 的两份封装稿栏名表
# 内容互不一致，连"封装稿栏名"都写了两遍且各漏一半。根因与三层修法见
# docs/script-field-label-ambiguity.md。
#
# ⚠️ 注册表治不了"新字段名没人登记"（黑名单对开放集合不完备）。
#    真正的防线是**位置判定**：见 _dialogue_section_lines()（L2）。
from extensibility import (  # noqa: E402
    is_feed_section,
    is_narration_speaker,
    is_script_field,
    is_structural_speaker,
    is_tech_field,
)


def parse_script_scenes(text, include_legacy=False):
    """Scene headings already present in an accepted script. Empty if none.

    include_legacy reads Segment / clock-range headings so storyboard can
    allocate shots from an older official script. Script machine-check still
    rejects those headings as non-conforming.
    """
    found = []
    for heading, body in _scene_blocks(text, include_legacy=include_legacy):
        scene_id = _scene_id(heading)
        duration = _scene_duration(heading)
        if include_legacy:
            if not scene_id:
                scene_id = _legacy_scene_id(heading)
            if duration is None:
                duration = _clock_duration(heading)
        names, cast = _cast_from_body(body)
        found.append({
            "id": scene_id or heading,
            "heading": heading,
            "duration": duration,
            "body": body,
            "cast": cast,
            "cast_names": names,
        })
    return found


def _scene_blocks(text, include_legacy=False):
    found = []
    current = None
    buf = []
    for line in str(text or "").splitlines():
        match = _SCENE_HEAD.match(line.strip())
        heading = match.group(1).strip() if match else ""
        if heading and _is_scene_heading(heading, include_legacy=include_legacy):
            if current is not None:
                found.append((current, "\n".join(buf)))
            current = heading
            buf = []
            continue
        if current is not None:
            buf.append(line)
    if current is not None:
        found.append((current, "\n".join(buf)))
    return found


def _is_scene_heading(heading, include_legacy=False):
    scene_id = _scene_id(heading)
    if include_legacy and not scene_id:
        scene_id = _legacy_scene_id(heading)
    is_scene = bool(scene_id or _TIME_RANGE.search(heading))
    if include_legacy and (_SEGMENT_HEAD.search(heading) or _CLOCK_RANGE.search(heading)):
        is_scene = True
    return is_scene


def _cast_from_body(body):
    for line in str(body or "").splitlines():
        # 模型常把出场写成 markdown 加粗「**出场**：林遥」；去掉 * 再匹配，
        # 否则 _CAST_LINE(^出场) 匹配不到，误报「场次缺出场」。
        match = _CAST_LINE.match(re.sub(r"\*+", "", line.strip()))
        if not match:
            continue
        raw = match.group(1).strip()
        names = []
        for name in re.split(r"[、,，;；/]+", raw):
            name = name.strip()
            if not name or name == "【填写】":
                continue
            if name not in names:
                names.append(name)
        return names, raw
    return [], ""


def _norm_name(text):
    """说话人与出场名单**共用**的名字归一化：去 markdown 加粗、剥括号注记、去首尾空白。

    F1 的病根本体就是两侧用了不同剥法（说话人侧 :181 剥括号、出场侧裸切不剥），
    于是「主角（画外音）」写进出场也永远对不上。这里只允许这一条规则。
    """
    return _clean_cast_name(re.sub(r"\*+", "", str(text or "")).strip()).strip()


# 画外通道标记：写在说话人后面的括号里（主角（O.S.）/ 主角（VO）/ 主角（画外音）/
# 主角（内心））。词表与 _NARRATION_SPEAKER(:81) 的裸名豁免同一口径——画外音本来不出画面，
# 所以既不必登记进出场，登记了也不算违规。
_OFFSCREEN_LATIN = {"OS", "VO"}
_OFFSCREEN_CJK = re.compile(r"画外|内心|旁白|独白|字幕")


def speaker_channel(label):
    """从台词行冒号左侧读出通道：('主名', 'offscreen'|'onscreen')。

    括号内容不再被丢掉——它是画外音唯一的书面证据，丢了它机检就只能逼模型把人写进出场。
    """
    text = re.sub(r"\*+", "", str(label or "")).strip()
    notes = "".join(re.findall(r"[（(]([^）)]*)[）)]", text))
    # 「O.S.」「V.O.」这类带点的缩写要当一个 token，别被点拆成 O / S。
    latin = {
        re.sub(r"[^A-Za-z]", "", chunk).upper()
        for chunk in re.findall(r"[A-Za-z](?:[.\s]*[A-Za-z])*", notes)
    }
    offscreen = bool(latin & _OFFSCREEN_LATIN) or bool(_OFFSCREEN_CJK.search(notes))
    return _norm_name(text), ("offscreen" if offscreen else "onscreen")


_DIALOGUE_HEAD = re.compile(r"^\s*对白\s*[:：]\s*(.*)$")


def _dialogue_section_lines(body):
    """``对白：`` 栏里的行；这一场没有这一栏 → ``None``（调用方退回"扫全文"的旧行为）。

    **L2 位置判定**：台词只存在于对白栏内，栏外的 ``X：Y`` 一律是字段行。
    含义由**结构**承载，不由词汇承载 —— 所以简报 / 锁 / 模型新引入的字段名
    （钩子、段缝衔接、以后任何）都不会再被当成说话人。
    根因与三层修法见 docs/script-field-label-ambiguity.md。

    栏在哪结束：下一个**已知字段行**或 ``#`` 标题。已知字段用注册表判
    （is_script_field / is_tech_field / is_structural_speaker / is_feed_section）。

    兜底：没有 ``对白：`` 栏时**不猜**，返回 None 让调用方退回旧行为——
    漏报真台词比误报更糟，所以宁可退回。

    残留缺口（如实记）：**未登记的**新字段名若紧跟在对白行之后、中间没有
    已知字段隔开，仍会被当成说话人。登记它，或补 L3（格式消歧）才能根治。

    ⚠️ 这里只影响"说话人 / 出场"判据：``_scene_speaker_entries`` 返回的是
    ``{name, channel}``，**不带台词原文**，所以不会丢内容。
    """
    lines = str(body or "").splitlines()
    start = None
    inline = ""
    for index, line in enumerate(lines):
        match = _DIALOGUE_HEAD.match(line)
        if match:
            start = index
            inline = match.group(1).strip()
            break
    if start is None:
        return None
    out = []
    if inline:
        out.append(inline)
    for line in lines[start + 1:]:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            break
        head = _SPEAKER_LINE.match(stripped)
        if head:
            label = re.sub(r"\*+", "", head.group(1)).strip()
            if (label.startswith("出场") or is_script_field(label) or is_tech_field(label)
                    or is_structural_speaker(label) or is_feed_section(stripped)):
                break
        out.append(stripped)
    return out


def _scene_speaker_entries(body):
    """该场台词行的说话人条目 ``{name, channel}``。

    与 :625 的「有没有角色说话」判据无关，那条仍用 _scene_speakers。
    """
    section = _dialogue_section_lines(body)
    # 有对白栏 → 只看栏内（L2 位置判定）；没有 → 退回扫全文（旧行为）。
    lines = section if section is not None else str(body or "").splitlines()
    found = []
    for line in lines:
        raw = line.strip()
        # 【音效】/【背景乐】等是声音标注，不是对白说话人。
        if not raw or raw.startswith(("#", "▲", "-", "【")):
            continue
        if _TIMECODE_HEAD.match(raw):
            # beat 时间码行：`00:00 - 00:05 [静]` 里的冒号是"时:分"，不是"说话人："。
            continue
        match = _SPEAKER_LINE.match(raw)
        if not match:
            continue
        label = re.sub(r"\*+", "", match.group(1)).strip()
        # 「**【音效】**：雨声」：加粗包住【】再带冒号时，行首不是【，上面的
        # startswith 跳不掉它，剥完加粗才露出【】。标注行不是说话人——剥完再看一次。
        # （l3-format-2 实测缺口；裸【音效】与【字段名】逃生口行为不变。）
        if (label.startswith("出场") or label.startswith("【")
                or is_script_field(label) or is_tech_field(label)):
            continue
        speaker, channel = speaker_channel(label)
        if (
            not speaker
            or is_narration_speaker(speaker)
            or is_script_field(speaker)
            or is_tech_field(speaker)
        ):
            continue
        # 说话人是短人名/称谓；含句读或过长的是动作描述句（「林遥缩在角落…。屏幕高亮显示：」），
        # 不是对白说话人。
        if re.search(r"[。，！？；、]", speaker) or len(speaker) > 20:
            continue
        found.append({"name": speaker, "channel": channel})
    return found


def _scene_speakers(body):
    """该场所有说话人主名（含具名画外音）。签名与旧行为不变：资产/空出场判据依赖它。"""
    return [entry["name"] for entry in _scene_speaker_entries(body)]


def cast_names_for(scene):
    """该场「出场：」名单，按与说话人侧**同一条** _norm_name 规则归一化。

    用括号感知切分器 _split_cast_raw，避免「主角（拟人化玩家视角/手部动作）」被 ``/`` 切碎。
    """
    scene = scene or {}
    raw = str(scene.get("cast") or "").strip()
    parts = _split_cast_raw(raw) if raw else list(scene.get("cast_names") or [])
    names = []
    for part in parts:
        key = _norm_name(part)
        if not key or key == "【填写】" or _is_absent_name(key):
            continue
        if key not in names:
            names.append(key)
    return names


# 失败分类（P3.5 A 案）：两类问题的修法不同，文案必须点出来，别只贴名字。
KIND_ONSCREEN_ABSENT = "出声说话人缺席"
KIND_OFFSCREEN_UNREGISTERED = "画外音未登记"


def scene_speaker_cast_issues(scene, strict_offscreen=False):
    """一场的「说话人 ⊆ 出场」体检条目（纯函数，无 IO）。

    返回 ``{kind, name, channel, scene_id, text, blocking}`` 列表：

    - ``出声说话人缺席``：台词没标 O.S./VO/画外音/内心 的说话人不在该场出场名单 → **阻断**。
      这条是防「人物凭空说话」的真门，A 案不许放宽。
    - ``画外音未登记``：具名画外音不在该场出场名单 → 默认**不阻断**（画外音不出画面，
      与「旁白/VO」既有豁免同一口径）。``strict_offscreen=True`` 才升级为 FAIL，
      供调用方自行选择更严的口径。具名画外音**已登记**时不产生任何条目。
    """
    scene = scene or {}
    cast = cast_names_for(scene)
    scene_id = scene.get("id") or scene.get("heading") or ""
    body = scene.get("body") or ""
    out, seen = [], set()
    for entry in _scene_speaker_entries(body):
        name = entry["name"]
        if name in cast:
            continue
        key = (entry["channel"], name)
        if key in seen:  # 同一说话人两条台词只点一次名（旧代码逐行重复贴）
            continue
        seen.add(key)
        if entry["channel"] == "offscreen":
            out.append({
                "kind": KIND_OFFSCREEN_UNREGISTERED,
                "name": name,
                "channel": "offscreen",
                "scene_id": scene_id,
                "blocking": bool(strict_offscreen),
                "text": (
                    "画外音说话人「%s」未登记在 %s 的出场名单里——画外音不出画面，"
                    "按口径不要求登记（要让它露脸就同时写进出场和动作行）" % (name, scene_id)
                ),
            })
            continue
        out.append({
            "kind": KIND_ONSCREEN_ABSENT,
            "name": name,
            "channel": "onscreen",
            "scene_id": scene_id,
            "blocking": True,
            "text": (
                "出声说话人「%s」未出现在 %s 的出场名单里。**先判断这一行是不是台词**："
                "若它是字段/标注（不是谁在说话），改写成「【%s】内容」——与本稿的「【音效】」"
                "同一写法，解析器会跳过它。**不要把字段名写进出场名单**：那会引出语义审查的"
                "「幽灵角色」把它删掉，下一轮又撞回这条机检，白烧返修轮次。"
                "若它确实是台词：把「%s」写进该场「出场：」，或改成本场已在场的角色"
                "（确属画外音则写成「%s（O.S.）」）。" % (name, scene_id, name, name, name)
            ),
        })
    return out


def cast_speaker_facts(text):
    """每场的「出场 ⊇ 说话人」事实摘要（纯函数，无 IO）。

    消费者：语义审查（end/script_review.py 把它写进 system 口径）、
    返修简报、以及要复用同一判据的测试。两侧归一化只此一份规则。
    """
    facts = []
    for scene in parse_script_scenes(text):
        cast = cast_names_for(scene)
        entries = _scene_speaker_entries(scene.get("body") or "")
        onscreen = [e["name"] for e in entries if e["channel"] == "onscreen"]
        offscreen = [e["name"] for e in entries if e["channel"] == "offscreen"]
        body = scene.get("body") or ""
        # 正文里除了出场行本身，有没有提到这个名字（动作/画面/情节都算提到）。
        prose = "\n".join(
            line for line in body.splitlines()
            if not _CAST_LINE.match(_strip_bold(line).strip())
        )
        unmentioned = [
            name for name in cast
            if name not in onscreen and name not in offscreen and name not in prose
        ]
        issues = scene_speaker_cast_issues(scene)
        facts.append({
            "id": scene.get("id") or scene.get("heading") or "",
            "heading": scene.get("heading") or "",
            "cast": cast,
            "onscreen": sorted(set(onscreen)),
            "offscreen": sorted(set(offscreen)),
            "unregistered_offscreen": [
                item["name"] for item in issues if item["kind"] == KIND_OFFSCREEN_UNREGISTERED
            ],
            "absent_speakers": [
                item["name"] for item in issues if item["kind"] == KIND_ONSCREEN_ABSENT
            ],
            "unmentioned_cast": unmentioned,
        })
    return facts


_NORM_CAST = re.compile(r"^出场\s*[:：]\s*(.*)$")
_NORM_FIELD = re.compile(r"^(画面|音效|情绪|台词)\s*[:：]\s*(.*)$")
_NORM_ROLE_BULLET = re.compile(r"^[-•]\s*(角色|道具)\s*[:：]\s*(.*)$")
_NORM_ROLE_PLAIN = re.compile(r"^(角色|道具)\s*[:：]\s*(.*)$")
_NO_DIALOGUE = re.compile(r"^无(?:对白|解说|台词|旁白)")
_EP_FROM_ID = re.compile(r"(EP\d+)[-_]SC\d+", re.I)
_BARE_SC_ID = re.compile(r"^SC(\d+)$", re.I)
_SC_NUM = re.compile(r"SC(\d+)", re.I)
_ABSENT_NAMES = {"", "无", "没有", "无道具", "暂无", "无角色", "无人物"}


def _strip_bold(line):
    """Remove markdown emphasis markers so field lines are machine-readable."""
    return re.sub(r"\*+", "", str(line or ""))


def _split_cast_raw(raw):
    """Split a cast list on separators that are not inside parentheses."""
    text = str(raw or "").strip()
    if not text:
        return []
    parts, buf, depth = [], [], 0
    for char in text:
        if char in "（(":
            depth += 1
            buf.append(char)
        elif char in "）)":
            depth = max(0, depth - 1)
            buf.append(char)
        elif depth == 0 and char in "、,，;；/":
            name = "".join(buf).strip()
            if name:
                parts.append(name)
            buf = []
        else:
            buf.append(char)
    name = "".join(buf).strip()
    if name:
        parts.append(name)
    return parts


def _clean_cast_name(name):
    """Drop parenthesised appearance notes, keep the主名."""
    return re.sub(r"[（(][^）)]*[）)]", "", str(name or "")).strip()


def _is_absent_name(name):
    return str(name or "").strip() in _ABSENT_NAMES


def _sc_number(scene_id):
    match = _SC_NUM.search(str(scene_id or ""))
    if match:
        return match.group(1)
    match = re.search(r"第(\d+)场|场\s*(\d+)", str(scene_id or ""))
    if match:
        return match.group(1) or match.group(2)
    return ""


def _infer_ep_prefix(skeleton, lines, headings):
    for scene in (skeleton or {}).get("scenes") or []:
        match = _EP_FROM_ID.search(str(scene.get("id") or ""))
        if match:
            return match.group(1).upper()
    for heading in headings:
        match = _EP_FROM_ID.search(heading)
        if match:
            return match.group(1).upper()
    text = "\n".join(lines)
    match = re.search(r"EPISODE_ID\s*[:：]\s*(EP\d+)", text, re.I)
    if match:
        return match.group(1).upper()
    match = re.search(r"(?m)^#\s*(EP\d+)", text)
    if match:
        return match.group(1).upper()
    return "EP001"


def _canonical_heading(heading, ep):
    """EP-prefix a bare SC heading and normalise EP_SC underscores; keep the rest."""
    text = re.sub(r"(EP\d+)[-_](SC\d+)", r"\1-\2", str(heading or ""), flags=re.I)
    if not _EP_FROM_ID.search(text):
        text = re.sub(
            r"\bSC(\d+)",
            lambda m: "%s-SC%s" % (ep, m.group(1)),
            text,
            flags=re.I,
        )
    return text


def _canonicalize_skeleton_scenes(scenes):
    """EP-prefix and dedup confirmed scenes so restore never re-inserts bare heads.

    A prior bad draft can leave both ``EP001-SC01`` and a trailing empty ``SC01``
    in the skeleton; without this, _restore_scene_headings would treat the bare
    id as missing and append it again, re-anchoring the bad format.
    """
    scenes = list(scenes or [])
    ep = "EP001"
    for scene in scenes:
        match = _EP_FROM_ID.search(str(scene.get("id") or ""))
        if match:
            ep = match.group(1).upper()
            break
    out, index = [], {}
    for scene in scenes:
        scene = dict(scene)
        sid = str(scene.get("id") or "")
        heading = str(scene.get("heading") or "")
        num = _sc_number(sid) or _sc_number(heading)
        if not num:
            out.append(scene)
            continue
        match = _EP_FROM_ID.search(sid)
        scene_ep = match.group(1).upper() if match else ep
        if _BARE_SC_ID.match(sid):
            scene["id"] = "%s-SC%s" % (scene_ep, num)
        elif re.match(r"EP\d+_SC", sid, re.I):
            scene["id"] = sid.replace("_", "-")
        if heading:
            scene["heading"] = _canonical_heading(heading, scene_ep)
        key = (scene_ep, num)
        if key in index:
            prev = out[index[key]]
            prev_empty = not (prev.get("cast_names") or str(prev.get("body") or "").strip())
            cur_empty = not (scene.get("cast_names") or str(scene.get("body") or "").strip())
            if prev_empty and not cur_empty:
                out[index[key]] = scene
            continue
        index[key] = len(out)
        out.append(scene)
    return out


def _split_embedded_speakers(value, cast_names):
    """台词字段里嵌了多个「角色名：台词」时按说话人拆开，各自正确归属。"""
    names = [n for n in cast_names if n and not _is_absent_name(_clean_cast_name(n))]
    if not names:
        return []
    pattern = re.compile(
        "(" + "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) + r")\s*[：:]"
    )
    matches = list(pattern.finditer(value))
    if len(matches) < 2:
        return []
    segments = []
    for idx, match in enumerate(matches):
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(value)
        text = value[match.end():end].strip()
        if text:
            segments.append("%s：%s" % (match.group(1), text))
    return segments


def _normalize_dialogue(value, characters, cast_names):
    """Map a 台词 field to attributed line(s), or drop a pure无对白说明.

    归属策略（避免错角色对口型）：已带说话人原样保留；嵌多个说话人拆开各归；
    仅一个角色归该角色；多角色歧义或无角色保守回退旁白（VO），不猜具体角色。
    """
    value = str(value or "").strip()
    if not value:
        return ""
    core = re.sub(r"^[（(]\s*", "", value)
    core = re.sub(r"\s*[）)]$", "", core).strip()
    if _is_absent_name(core) or _NO_DIALOGUE.match(core):
        return ""
    for name in cast_names:
        if name and (value.startswith(name + "：") or value.startswith(name + ":")):
            return value
    embedded = _split_embedded_speakers(value, cast_names)
    if embedded:
        return "\n".join(embedded)
    chars = [c for c in (characters or []) if c and not _is_absent_name(c)]
    if len(chars) == 1:
        return "%s：%s" % (chars[0], value)
    return "旁白（VO）：%s" % value


def _normalize_scene_body(body):
    """Normalise one scene body: inline cast, plain fields, ▲/【音效】/情绪/台词."""
    cast_indices, first_cast = set(), None
    inline_value, cast_empty, in_cast = None, False, False
    nested_chars, nested_props = [], []
    for i, line in enumerate(body):
        plain = _strip_bold(line).strip()
        if not plain:
            continue
        cast_match = _NORM_CAST.match(plain)
        if cast_match:
            in_cast = True
            cast_indices.add(i)
            if first_cast is None:
                first_cast = i
            value = cast_match.group(1).strip()
            if value:
                inline_value, cast_empty = value, False
            else:
                cast_empty = True
            continue
        bullet = _NORM_ROLE_BULLET.match(plain)
        plain_role = _NORM_ROLE_PLAIN.match(plain)
        if bullet or (plain_role and in_cast and cast_empty):
            match = bullet or plain_role
            kind, value = match.group(1), match.group(2).strip()
            cast_indices.add(i)
            if first_cast is None:
                first_cast = i
            for name in _split_cast_raw(value):
                cleaned = _clean_cast_name(name)
                if _is_absent_name(cleaned):
                    continue
                bucket = nested_chars if kind == "角色" else nested_props
                if cleaned not in bucket:
                    bucket.append(cleaned)
            continue
        in_cast, cast_empty = False, False

    inline_names = _split_cast_raw(inline_value) if inline_value else []
    inline_chars = [
        n for n in inline_names
        if n != "【填写】" and not _is_absent_name(_clean_cast_name(n))
    ]
    if nested_chars or nested_props:
        names = []
        for name in inline_names + nested_chars + nested_props:
            if name and name not in names:
                names.append(name)
        cast_value = "、".join(names)
    elif inline_value is not None:
        cast_value = inline_value
    else:
        cast_value = None
    first_char = nested_chars[0] if nested_chars else (inline_chars[0] if inline_chars else None)
    cast_names = inline_names + nested_chars + nested_props

    out, cast_emitted = [], False
    for i, line in enumerate(body):
        if i in cast_indices:
            if not cast_emitted and i == first_cast and cast_value:
                out.append("出场：" + cast_value)
                cast_emitted = True
            continue
        plain = _strip_bold(line).strip()
        if not plain:
            out.append(line)
            continue
        field = _NORM_FIELD.match(plain)
        if field:
            label, value = field.group(1), field.group(2).strip()
            if label == "画面":
                if value:
                    out.append("▲ " + value)
            elif label == "音效":
                if value and not _is_absent_name(_clean_cast_name(value)):
                    out.append("【音效】" + value)
            elif label == "情绪":
                if value:
                    out.append("情绪：" + value)
            elif label == "台词":
                spoken = _normalize_dialogue(value, nested_chars or inline_chars, cast_names)
                if spoken:
                    out.append(spoken)
            continue
        out.append(_strip_bold(line))
    return out


def normalize_script_format(text, skeleton=None):
    """Normalise a non-standard script to the formal-script format. Idempotent.

    Fixes the repair-loop anchoring bug: bold/nested fields, bare ``## SC0N``
    heads and trailing empty duplicate heads are rewritten to the standard
    inline-cast / ▲ / 【音效】 / 情绪 / 角色名：台词 shape, while standard
    content, the episode title and lock lines are preserved verbatim.
    """
    raw = str(text or "")
    if not raw.strip():
        return raw
    lines = raw.split("\n")
    scene_idx, end_idx = [], None
    for i, line in enumerate(lines):
        stripped = line.strip()
        match = _SCENE_HEAD.match(stripped)
        if match and _is_scene_heading(match.group(1).strip()):
            scene_idx.append(i)
        elif end_idx is None and _END_MARK.match(stripped):
            end_idx = i
    if not scene_idx:
        return raw
    limit = end_idx if end_idx is not None else len(lines)
    scene_idx = [i for i in scene_idx if i < limit]
    if not scene_idx:
        return raw
    headings = [_SCENE_HEAD.match(lines[i].strip()).group(1).strip() for i in scene_idx]
    ep = _infer_ep_prefix(skeleton, lines, headings)

    blocks = []
    for k, i in enumerate(scene_idx):
        body_end = scene_idx[k + 1] if k + 1 < len(scene_idx) else limit
        blocks.append({
            "idx": i,
            "heading": headings[k],
            "body": lines[i + 1:body_end],
            "drop": False,
        })
    seen = {}
    for block in blocks:
        hid = _scene_id(block["heading"])
        num = _sc_number(hid)
        if not num:
            continue
        match = _EP_FROM_ID.search(hid)
        block_ep = match.group(1).upper() if match else ep
        key = (block_ep, num)
        has_content = any(line.strip() for line in block["body"])
        if key in seen:
            prev = seen[key]
            prev_content = any(line.strip() for line in prev["body"])
            if has_content and not prev_content:
                prev["drop"] = True
                seen[key] = block
            elif not has_content:
                block["drop"] = True
            # both have content: keep both rather than lose story text
        else:
            seen[key] = block

    out = lines[:scene_idx[0]]
    for block in blocks:
        if block["drop"]:
            continue
        orig = lines[block["idx"]]
        prefix = orig[: len(orig) - len(orig.lstrip())]
        hashes = re.match(r"#+", orig.strip())
        mark = hashes.group(0) if hashes else "##"
        out.append("%s%s %s" % (prefix, mark, _canonical_heading(block["heading"], ep)))
        out.extend(_normalize_scene_body(block["body"]))
    if end_idx is not None:
        out.extend(lines[end_idx:])
    return "\n".join(out)


def restore_script_locks(text, skeleton):
    """Write user locks and confirmed scene headings back if the model tampered.

    Normalise the draft first so the stored/repair-fed script is standard format,
    then restore lock values and confirmed headings. Skeleton scenes are
    canonicalised so a bad prior draft cannot re-insert bare duplicate heads.
    """
    skeleton = skeleton or {}
    locks = skeleton.get("locks") or {}
    raw = str(text or "")
    raw = normalize_script_format(raw, skeleton)
    raw = _restore_lock_lines(raw, locks)
    scenes = _canonicalize_skeleton_scenes(skeleton.get("scenes") or [])
    return _restore_scene_headings(raw, scenes)


def script_skeleton_failures(text, skeleton):
    """Slot-fidelity failures after a write. Empty when locks still match."""
    skeleton = skeleton or {}
    locks = skeleton.get("locks") or {}
    raw = str(text or "")
    errors = []
    seconds = locks.get("duration_seconds")
    if seconds not in (None, ""):
        found = _header_value(_DURATION_LINE, raw)
        if found is not None and not _same_duration(found, seconds):
            errors.append("时长锁被改写：正文是 %s，锁定为 %s 秒" % (found, seconds))
    aspect = str(locks.get("aspect") or "").strip()
    if aspect:
        found = _header_value(_ASPECT_LINE, raw)
        if found is not None and _normalize_aspect(found) != _normalize_aspect(aspect):
            errors.append("画幅锁被改写：正文是 %s，锁定为 %s" % (found, aspect))
    style = str(locks.get("style_look") or locks.get("style") or "").strip()
    if style:
        found = _header_value(_STYLE_LINE, raw)
        if found is not None and found != style:
            errors.append("画风锁被改写：正文不是锁定的画风正文")
    written = {scene["id"]: scene for scene in parse_script_scenes(raw) if scene.get("id")}
    # 与 restore 一致：先规范化 skeleton 场次（EP 前缀+去重），避免坏上一稿带来的
    # 裸 SC id 被误报「锁定场次缺失」，触发多余修补。
    for scene in _canonicalize_skeleton_scenes(skeleton.get("scenes") or []):
        scene_id = scene.get("id")
        if not scene_id:
            continue
        if scene.get("planned"):
            # 预切场次（§13.1 option a 的首写脚手架）不是用户已确认结构：
            # stage_gates/script_opinion 用 draft:"" 建骨架检现成稿/意见候选，
            # 不能拿预切场号当「锁定场次缺失/被改写」的新锁。下方 sum/出场/cast
            # 判据零改动——稿里实际写出的场次照常受检，预切只约束首写提示词。
            continue
        current = written.get(scene_id)
        if current is None:
            errors.append("锁定场次缺失：%s" % scene_id)
            continue
        if scene.get("heading") and current.get("heading") != scene.get("heading"):
            # 只有合规标题才是锁；上一稿的坏标题在模型改对后必然「不等」，
            # 不排除就会把「标题已修好」误报成「锁定场次被改写」，重新钉回坏标题。
            if _locked_heading(scene):
                errors.append("锁定场次被改写：%s" % scene_id)
    nonconforming = _nonconforming_scene_headings(raw)
    if nonconforming:
        # 稿里已有锁定格式的真场次时，Segment N 标题是模型**多写**的旧格式分段表
        # （实测 707bdc4cf185 尾部 4 个）。正确修法是删掉；旧文案「须为 ## EP001-SC01｜…」
        # 会让模型把垃圾标题改写成真场次，凭空多出 4 场，还撞上场次时段合计门。
        # 没有真场次时（旧官方稿只有 Segment 结构）仍指向锁定格式改写——那是真场次。
        has_conforming = any(
            _CONFORMING_HEADING.match("## %s" % (scene.get("heading") or ""))
            for scene in written.values()
        )
        for heading in nonconforming:
            if has_conforming and _SEGMENT_HEAD.search(heading):
                errors.append(
                    "场次标题不是锁定格式：%s。本稿已有锁定格式的真场次，这一行是多写的旧格式分段表（Segment N）："
                    "删掉这行标题和它名下的残留内容。不要把它改写成 ## EP001-SC01 这样的真场次——"
                    "那会凭空多出场次，并撞上场次时段合计门。" % heading
                )
            else:
                errors.append(
                    "场次标题不是锁定格式：%s。须为合规形状（机检认形状不认层级，## 或 # 均可，推荐 ##）："
                    "## EP001-SC01｜内·地点·日（0s - 15s）" % heading
                )
    if seconds not in (None, ""):
        durations = [
            scene.get("duration")
            for scene in parse_script_scenes(raw)
            if _CONFORMING_HEADING.match("## %s" % (scene.get("heading") or ""))
        ]
        if durations and all(item is not None for item in durations):
            total = sum(float(item) for item in durations)
            target = float(seconds)
            if total != target:
                display = int(total) if float(total).is_integer() else total
                errors.append("场次时段合计是 %s 秒，锁定为 %s 秒" % (display, seconds))
    scenes = parse_script_scenes(raw)

    # B (enforce early): an empty cast is only legal for a genuinely character-less
    # scenery/VO film (no real cast anywhere AND no character dialogue). Otherwise
    # catch it here at the script gate, where repair can still add the cast.
    any_real_cast = any(cast_names_for(s) for s in scenes)
    any_character_speech = any(_scene_speakers(s.get("body") or "") for s in scenes)
    characterless = not any_real_cast and not any_character_speech
    for scene in scenes:
        if not _CONFORMING_HEADING.match("## %s" % (scene.get("heading") or "")):
            continue
        scene_id = scene.get("id") or scene.get("heading")
        if not cast_names_for(scene):
            if not characterless:
                errors.append("场次缺出场：%s 必须有「出场：」并列出至少一个角色或道具" % scene_id)
            continue
        # 归一化两侧同规则；只有**出声**说话人缺席才阻断，具名画外音不登记也放行。
        errors.extend(
            item["text"] for item in scene_speaker_cast_issues(scene) if item["blocking"]
        )
    return errors



def _nonconforming_scene_headings(text):
    found = []
    for line in str(text or "").splitlines():
        raw = line.strip()
        match = _SCENE_HEAD.match(raw)
        if not match:
            continue
        heading = match.group(1).strip()
        if not _is_scene_like_heading(heading):
            continue
        if _CONFORMING_HEADING.match(raw):
            continue
        found.append(heading)
    return found


def _is_scene_like_heading(heading):
    if _SEGMENT_HEAD.search(heading) or _CLOCK_RANGE.search(heading):
        return True
    if _TIME_RANGE.search(heading) or _TIME_SPAN.search(heading):
        return True
    return bool(_scene_id(heading))


def _locked_heading(scene):
    """骨架里**够格当锁**的场次标题；不合规的返回 ""。

    骨架的场次来自上一稿（或用户已确认稿）。上一稿标题不合规时（模型自造
    ``## EP001-SC01（0s-45s）``），它不是确认过的结构，只是待改的坏标题。
    旧代码把它当锁回写，于是模型把标题改对也会被 restore 拽回坏标题、机检
    永远报「场次标题不是锁定格式」——8643b1844c21 的闭环死结就在这里。
    """
    heading = str((scene or {}).get("heading") or "").strip()
    if heading and _CONFORMING_HEADING.match("## %s" % heading):
        return heading
    return ""


def _header_value(pattern, text):
    match = pattern.search(str(text or ""))
    if not match:
        return None
    line = match.group(0)
    parts = re.split(r"[:=：]", line, maxsplit=1)
    if len(parts) < 2:
        return ""
    return parts[1].strip()


def _same_duration(found, seconds):
    match = re.search(r"(\d+(?:\.\d+)?)", str(found or ""))
    if not match:
        return False
    value = float(match.group(1))
    target = float(seconds)
    return value == target


def _normalize_aspect(value):
    return re.sub(r"\s+", "", str(value or "")).replace("：", ":")


def _scene_id(heading):
    match = _SCENE_ID.search(heading)
    if not match:
        return ""
    raw = re.sub(r"\s+", "", match.group(1))
    raw = raw.replace("_", "-")
    if raw.upper().startswith("EP") or raw.upper().startswith("SC"):
        return raw.upper()
    return raw


def _legacy_scene_id(heading):
    match = _SEGMENT_HEAD.search(heading)
    if not match:
        return ""
    number = re.search(r"\d+", match.group(0))
    if not number:
        return ""
    return "SEGMENT-%s" % number.group(0)


def _clock_seconds(hours_or_minutes, minutes_or_seconds, maybe_seconds):
    if maybe_seconds is None:
        return int(hours_or_minutes) * 60 + int(minutes_or_seconds)
    return int(hours_or_minutes) * 3600 + int(minutes_or_seconds) * 60 + int(maybe_seconds)


def _clock_duration(heading):
    match = _CLOCK_RANGE.search(heading)
    if not match:
        return None
    start = _clock_seconds(match.group(1), match.group(2), match.group(3))
    end = _clock_seconds(match.group(4), match.group(5), match.group(6))
    seconds = end - start
    if seconds <= 0:
        return None
    return int(seconds)


def _scene_duration(heading):
    span = _TIME_RANGE.search(heading)
    if span:
        start = float(span.group(1))
        end = float(span.group(2))
        seconds = end - start
        if seconds <= 0:
            return None
        return int(seconds) if seconds.is_integer() else seconds
    single = _TIME_SPAN.search(heading)
    if not single:
        return None
    seconds = float(single.group(1))
    if seconds <= 0:
        return None
    return int(seconds) if seconds.is_integer() else seconds


def _restore_lock_lines(text, locks):
    seconds = locks.get("duration_seconds")
    aspect = str(locks.get("aspect") or "").strip()
    style = str(locks.get("style_look") or locks.get("style") or "").strip()
    raw = str(text or "")
    # Replacement functions keep user text out of the re.sub replacement template,
    # so a backslash in aspect/style is literal, not a bad escape.
    if seconds not in (None, "") and _DURATION_LINE.search(raw):
        raw = _DURATION_LINE.sub(lambda m: m.group(1) + "%s 秒" % seconds, raw, count=1)
    if aspect and _ASPECT_LINE.search(raw):
        raw = _ASPECT_LINE.sub(lambda m: m.group(1) + aspect, raw, count=1)
    if style and _STYLE_LINE.search(raw):
        raw = _STYLE_LINE.sub(lambda m: m.group(1) + style, raw, count=1)
    return raw


def _restore_scene_headings(text, scenes):
    if not scenes:
        return str(text or "")
    lines = str(text or "").splitlines()
    seen = set()
    for index, line in enumerate(lines):
        match = _SCENE_HEAD.match(line.strip())
        if not match:
            continue
        scene_id = _scene_id(match.group(1).strip())
        for scene in scenes:
            if scene_id and scene_id == scene.get("id"):
                locked = _locked_heading(scene)
                if not locked:
                    # 骨架里这一场的标题不合规：它不是锁，交给模型按失败项改标题，
                    # 别用坏标题覆盖模型已经改对的标题。
                    seen.add(scene["id"])
                    break
                prefix = line[: len(line) - len(line.lstrip())]
                hashes = re.match(r"#+", line.strip())
                mark = hashes.group(0) if hashes else "##"
                lines[index] = "%s%s %s" % (prefix, mark, locked)
                seen.add(scene["id"])
                break
    missing = [
        scene for scene in scenes
        if scene.get("id") and scene["id"] not in seen and _locked_heading(scene)
    ]
    if missing:
        insert_at = len(lines)
        for index, line in enumerate(lines):
            if _END_MARK.match(line.strip()):
                insert_at = index
                break
        block = []
        for scene in missing:
            if block:
                block.append("")
            block.append("## %s" % (scene.get("heading") or scene["id"]))
        lines[insert_at:insert_at] = block if insert_at == len(lines) else block + [""]
    return "\n".join(lines)



# ── 提示词契约（只记元数据，正文留在上面的发出点）─────────────────────────────
# 闭环测试：tests/test_hint_contracts_script.py；机制说明：docs/hint-contracts.md。
# 根级导入（from hint_contracts import …）不产生新跨层边：tests/import_edges.py
# 只拦目标 head 属于 end/Agents/AI 的边。

register(HintContract(
    id="script.onscreen_speaker_absent",
    where="Agents/workers/script_skeleton.py:scene_speaker_cast_issues",
    promises=("先判断这一行是不是台词", "【音效】", "出场：", "（O.S.）"),
    forbids=("把字段名写进出场名单",),
    note="【字段名】逃生口必须真的存在：解析器跳过【】开头的行（含 **【音效】**： 加粗变体）。"
         "把字段名写进出场名单会引出语义审查的幽灵角色→删掉→撞回机检，振荡烧返修轮次。"
         "三条出路（【】标注 / 真台词写进出场 / 改 O.S.）各配闭环。",
))

register(HintContract(
    id="script.offscreen_unregistered",
    where="Agents/workers/script_skeleton.py:scene_speaker_cast_issues",
    promises=("不要求登记", "出场和动作行"),
    forbids=(),
    note="默认不阻断（画外音不出画面，与旁白/VO 豁免同口径）；strict_offscreen=True 才升级。"
         "登记了也不算违规。闭环在 strict 门下跑：未登记→FAIL，登记进出场→全绿；"
         "另钉默认门下未登记放行，防止把口径悄悄改严。",
))

register(HintContract(
    id="script.scene_heading_nonconforming",
    where="Agents/workers/script_skeleton.py:script_skeleton_failures",
    promises=("删掉这行标题和它名下的残留内容", "## EP001-SC01｜内·地点·日（0s - 15s）"),
    forbids=("把它改写成 ## EP001-SC01 这样的真场次",),
    note="实测 707bdc4cf185 尾部 4 个 Segment N 垃圾标题：旧文案「须为 ## EP…」让模型把它们"
         "改写成真场次，凭空多出 4 场。现按「稿里是否已有锁定格式真场次」分支：有→删掉；"
         "没有（旧官方稿只有 Segment 结构）→改写成锁定格式。删掉后场次时段合计门不误伤"
         "（该项目 59≠60 的真问题必须保留）。",
))

register(HintContract(
    id="script.first_write_heading_format",
    where="Agents/workers/script_skeleton.py:format_script_skeleton",
    promises=("## EP001-SC01｜内·地点·日（0s - 15s）", "EP/SC", "秒"),
    forbids=("写 Segment 1", "写 (00:00 - 00:15) 这种时钟时段"),
    note="首写骨架承诺的锁定格式出口必须存在（_CONFORMING_HEADING 真的接受它）。"
         "闭环用旧官方稿 official_012e6420539c：Segment/时钟标题 FAIL→同内容改写成"
         "锁定格式（时长合计不变）通过全部门。与 scene_heading_nonconforming 的分工："
         "真场次改格式，多写的分段表删掉。",
))

register(HintContract(
    id="script.scene_cast_required",
    where="Agents/workers/script_skeleton.py:format_script_skeleton",
    promises=("出场：角色、道具",),
    forbids=("由程序代写姓名", "虚构出场姓名"),
    note="每场必须有填写槽「出场：」。闭环用真实已确认稿：删一行出场→「场次缺出场」FAIL，"
         "补回→全绿。「不要虚构姓名」是语义约束，机检够不着（docs 如实记）。",
))
