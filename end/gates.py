"""Run the skill's own checkers. A non-zero exit stops the pipeline and does not rewrite."""

import re
import subprocess
import sys
from pathlib import Path

from end.product_names import UNIT_TOKEN

ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / "AI" / "skills" / "manju-laoli-skill"
ASSET_CHECK = SUITE / "short-drama-director" / "scripts" / "check_asset_blocks.py"
GATE_CHECK = SUITE / "sd-feed-engine" / "scripts" / "gate_check.py"
VALIDATOR = SUITE / "short-drama-director" / "scripts" / "validate_prompt.py"
P45_CHECK = SUITE / "sd-storyboard-engine" / "scripts" / "check_p45.py"
BOARD = SUITE / "short-drama-director" / "scripts" / "build_board_lite.py"

_SEGMENT = re.compile(r"(?:%s|段)\s*(\d+)" % UNIT_TOKEN)
_VERIFY = ("已核验", "与资产图册一致")


def run_script(script, args, timeout=90):
    script = Path(script)
    if not script.is_file():
        return 2, "缺少机检脚本 %s" % script
    try:
        proc = subprocess.run(
            [sys.executable, str(script), *list(args)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return 1, str(error)
    return proc.returncode, proc.stdout or ""


def segment_count(text):
    return len(set(_SEGMENT.findall(str(text or ""))))


def check_asset_blocks(path):
    return run_script(ASSET_CHECK, [str(path), "--min-blocks", "1"])


def check_gate(path, model, mode):
    return run_script(
        GATE_CHECK,
        [str(path), "--model", model or "h3", "--mode", mode or "M1"],
    )


_H3_FEED = re.compile(
    r"(?m)^(?:\s*subject_definitions\s*(?:[:：]|$)|【\s*subject_definitions\s*】)"
)
_H3_SECTIONS = (
    "subject_definitions",
    "detailed_description",
    "overall_soundscape",
    "non_diegetic_music",
)
# Stable sentence the repair brief matches. Do not reuse the Seedance missing-unit line.
H3_STRUCTURE_MARK = "稿子不是 H3 结构"


def feed_uses_h3(text, model):
    """The model lock chooses this checker. Draft section markers do not.

    H3 always stays on the H3 path, including a prose unit that already has
    ``## 【封装单元 N/M】`` but no Ref2VA fields. ``text`` is unused so older
    callers can still pass the draft.
    """
    del text
    return (model or "h3") == "h3"


def _ref2va_heading(text):
    return bool(_H3_FEED.search(str(text or "")))


def _h3_structure_line():
    return (
        "[-] FAIL: %s。模型已锁定 H3，封装稿必须写成 Ref2VA 四段式（%s）。"
        "字段名单独成行并带冒号，顺序固定。不能用自由正文或七段式顶替。"
        % (H3_STRUCTURE_MARK, "、".join(_H3_SECTIONS))
    )


def _h3_unit_structure_line(number):
    return (
        "[-] FAIL: [段%s] 这一段不是 H3 结构，缺 subject_definitions 及其余三段。"
        "改成 Ref2VA 四段式（%s），不要补【画幅风格】或【时间轴分镜】。"
        % (number, "、".join(_H3_SECTIONS))
    )


def h3_structure_report(text):
    """FAIL text when an H3-locked draft is not Ref2VA. Empty when it can be checked.

    A ``subject_definitions`` heading is enough to enter ``validate_prompt``,
    which still reports a missing sibling section as H1. A unit with no such
    heading is not H3 structure, even when the packing-unit title is already right.
    """
    from end.product_names import UNIT_CLAIM, UNIT_HEAD_ANY

    raw = str(text or "")
    heads = list(UNIT_HEAD_ANY.finditer(raw))
    missing = []
    if heads:
        for index, head in enumerate(heads):
            end = heads[index + 1].start() if index + 1 < len(heads) else len(raw)
            chunk = raw[head.start():end]
            if _ref2va_heading(chunk):
                continue
            claim = UNIT_CLAIM.match(head.group(0))
            number = int(claim.group(2)) if claim else index + 1
            missing.append(number)
        if not missing:
            return ""
    elif _ref2va_heading(raw):
        return ""
    lines = [_h3_structure_line()]
    for number in missing:
        lines.append(_h3_unit_structure_line(number))
    return "\n".join(lines)


def _prepare_h3_feed(path, text):
    """A bare subject_definitions line is still an H3 feed. Give it a colon before checking.

    ``summary`` and ``retention_analysis`` are removed here so a draft that still
    has them is cleaned instead of failing only because those extra fields exist.
    """
    if "subject_definitions" not in str(text or ""):
        return text
    from end.stage_runner import normalize_h3_shot_cuts, render_feed_text, strip_omitted_h3_sections

    rendered = strip_omitted_h3_sections(normalize_h3_shot_cuts(render_feed_text(text)))
    bare = bool(re.search(r"(?m)^[ \t]*subject_definitions[ \t]*$", str(text or "")))
    if rendered.strip() and rendered.strip() != str(text or "").strip():
        Path(path).write_text(rendered.strip() + "\n", encoding="utf-8")
        return rendered
    return text


def _drop_hidden_c31(code, report):
    """C31 lines are not shown. They must not keep a failing exit by themselves.

    Repair builds units from FAIL lines. Stripping C31 and still returning 1
    leaves a gate with no row to edit, so the same failure comes back.
    """
    lines = [line for line in str(report or "").splitlines() if "C31 " not in line]
    kept = "\n".join(lines).strip()
    if code != 1:
        return code, kept
    if any("FAIL" in line for line in lines):
        return 1, kept
    return 0, kept


def _wan_section_names(chunk):
    from Agents.workers.feed.wan_format import WAN_FIELD_LINE, canonical_wan_name

    found = set()
    for line in str(chunk or "").splitlines():
        match = WAN_FIELD_LINE.match(line.strip())
        if not match:
            continue
        name = canonical_wan_name(match.group("name"))
        if name:
            found.add(name)
    return found


def wan_structure_report(text):
    """FAIL text when an H3-locked draft is not in the official Wan shell."""
    from end.product_names import UNIT_CLAIM, UNIT_HEAD_ANY
    from Agents.workers.feed.wan_format import WAN_SECTIONS

    raw = str(text or "")
    heads = list(UNIT_HEAD_ANY.finditer(raw))
    required = list(WAN_SECTIONS)
    missing_units = []
    if heads:
        for index, head in enumerate(heads):
            end = heads[index + 1].start() if index + 1 < len(heads) else len(raw)
            chunk = raw[head.start():end]
            found = _wan_section_names(chunk)
            missed = [name for name in required if name not in found]
            if missed:
                claim = UNIT_CLAIM.match(head.group(0))
                number = int(claim.group(2)) if claim else index + 1
                missing_units.append((number, missed))
        if not missing_units:
            return ""
    elif _wan_section_names(raw):
        missed = [name for name in required if name not in _wan_section_names(raw)]
        if not missed:
            return ""
        missing_units.append((1, missed))
    else:
        return (
            "[-] FAIL: 封装稿必须按万相 3.0 官方公式写（总体描述、参考素材引用、分镜、台词、音效 / BGM、风格 / 情绪、负向清单）。"
            "不要再写成 H3 四段英文字段或 <d>。"
        )
    lines = [
        "[-] FAIL: 封装稿必须按万相 3.0 官方公式写（总体描述、参考素材引用、分镜、台词、音效 / BGM、风格 / 情绪、负向清单）。"
        "不要再写成 H3 四段英文字段或 <d>。"
    ]
    for number, missed in missing_units:
        lines.append(
            "[-] FAIL: [段%s] 这一段不是万相结构，缺 %s。"
            % (number, "、".join(missed))
        )
    return "\n".join(lines)


def check_feed(path, model, mode, track):
    text = ""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        text = ""
    if feed_uses_h3(text, model):
        from Agents.workers.feed.wan_format import is_wan_shaped

        wan = is_wan_shaped(text)
        h3 = _ref2va_heading(text)
        if wan and not h3:
            structure = wan_structure_report(text)
            if structure:
                return 1, structure
            from end.prompt_gate import feed_unit_mismatch

            mismatch = feed_unit_mismatch(text)
            if mismatch:
                return 1, mismatch
            # issue #3：万相封装稿噪声机检（台词转义/重复/孤行无 + 空音效）。
            # 生产 h3/wan 路径在此提前返回，不经 check_gate，故须在此接入同源
            # 闸门（gate_check.py --model h3 走万相噪声分支）；确定性清理已在
            # board_shots.bind_feed_unit 先行，此闸兜底清理未尽的清晰违规。
            noise_code, noise_report = run_script(GATE_CHECK, [str(path), "--model", "h3"])
            if noise_code != 0:
                return noise_code, noise_report
            return 0, ""
        text = _prepare_h3_feed(path, text)
        structure = h3_structure_report(text)
        if structure:
            return 1, structure
        from end.prompt_gate import feed_unit_mismatch

        mismatch = feed_unit_mismatch(text)
        if mismatch:
            return 1, mismatch
        code, report = check_prompt(path, model or "h3", track or "1")
        return _drop_hidden_c31(code, report)
    return check_gate(path, model, mode)


def check_prompt(path, model, track):
    text = ""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        text = ""
    if (model or "h3") == "h3" and "subject_definitions" in text:
        text = _prepare_h3_feed(path, text)
    # The stored h3 lock follows the Wan 3.0 video path (cc9f410): H-series
    # structure checks with the Wan 2-30s window. MiniMax's official 4-15s
    # stays on --model h3 in the standalone validator only.
    validator_model = "wan" if (model or "h3") in ("h3", "wan", "wan3") else (model or "h3")
    args = [str(path), "--model", validator_model, "--track", str(track or "1")]
    if segment_count(text) >= 2:
        args.append("--by-segment")
    return _drop_hidden_c31(*run_script(VALIDATOR, args))


def check_p45(path, segments=None, material_mode="M1"):
    args = [str(path)]
    if segments:
        args.extend(["--segments", str(segments)])
    if material_mode == "M2":
        args.append("--m2")
    return run_script(P45_CHECK, args)


def unverified_claim(text, mode):
    if mode == "M2":
        return ""
    raw = str(text or "")
    for phrase in _VERIFY:
        if phrase in raw:
            return phrase
    return ""


_UPLOAD_TOKEN = re.compile(r"\bU\d+\b")
_UPLOAD_CITE = ("照片", "上传", "素材", "产品图", "已入库", "肖像", "参考图", "人像")


def invented_upload_ids(text, items):
    """Upload ids cited in prose that are not on the intake list.

    Real intake ids are U1, U2, … U0 is never assigned. Longer tokens such as
    U01 are only flagged when the nearby words treat them as an uploaded still.
    """
    known = set()
    for item in items or []:
        if isinstance(item, dict) and item.get("id"):
            known.add(str(item.get("id")))
    found = []
    raw = str(text or "")
    for match in _UPLOAD_TOKEN.finditer(raw):
        token = match.group(0)
        if token in known or token in found:
            continue
        if not re.fullmatch(r"U\d{1,2}", token):
            continue
        window = raw[max(0, match.start() - 16) : match.end() + 8]
        cited = any(word in window for word in _UPLOAD_CITE)
        if cited or re.fullmatch(r"U\d", token):
            found.append(token)
    return found


def invented_upload_claim(text, items):
    bad = invented_upload_ids(text, items)
    if not bad:
        return ""
    listed = "、".join(
        "%s %s" % (item.get("id"), item.get("title") or "")
        for item in (items or [])
        if isinstance(item, dict) and item.get("id")
    ) or "（没有上传图）"
    return (
        "写了没有上传的图 %s。已上传只有：%s。"
        "不要编造上传编号，读图是产品或包装时不要写成人物照片。"
        % ("、".join(bad), listed)
    )


# Coverage is deliberately more permissive than _UPLOAD_TOKEN: a citation glued
# to Chinese prose (参考U1) still covers the upload. The lookarounds only keep
# U1 from matching inside a longer token such as U10 or AU1.
_UPLOAD_MENTION = re.compile(r"(?<![A-Za-z0-9])U\d+(?![A-Za-z0-9])")
# issue #5：文本覆盖收紧到「引用语义位置」。只有出现在引用行（含 参考/引用/
# reference）或「图N（…）」资产关联括号里的 id 才算覆盖；无关 prose 里的孤立
# id（上传素材U1的特征 / 将U1作为道具引用 这类句子）不再算覆盖。spec.assets 的
# references/depends_on/stand-in 硬挂仍算覆盖，bind_upload_references 出图兜底不变。
_UPLOAD_CITE_LINE = ("参考", "引用")
_ASSET_ASSOC = re.compile(r"图\d+\s*[（(]([^）)]*)[）)]")


def _semantic_upload_mentions(text):
    """Upload ids cited at a reference-semantic position in the draft text.

    A line counts when it carries a reference keyword (参考/引用/reference) —
    then every upload id on that line is a citation — or when the id sits inside
    a 「图N（…）」 asset-association parenthetical. An isolated id in unrelated
    prose is not a citation.
    """
    cited = set()
    for line in str(text or "").splitlines():
        tokens = _UPLOAD_MENTION.findall(line)
        if not tokens:
            continue
        if any(word in line for word in _UPLOAD_CITE_LINE) or "reference" in line.lower():
            cited.update(tokens)
            continue
        for assoc in _ASSET_ASSOC.finditer(line):
            cited.update(_UPLOAD_MENTION.findall(assoc.group(1)))
    return cited


def uncovered_upload_refs(text, items, assets=None):
    """Uploaded ids that no generated asset references yet.

    The brief enrichment promises 每张上传图都要被一张要生成的资产引用. An upload
    counts as covered when the asset draft cites its id at a reference-semantic
    position (a 参考/引用/reference line, or inside a 图N（…） asset association),
    or a spec asset lists it in references / depends_on, or an asset carries the
    upload id itself (bind_upload_references turns stand-ins and upload parents
    into a generated asset's reference). An isolated id in unrelated prose does
    not cover. Returns [] when nothing was uploaded, so drafts without uploads
    are never checked.
    """
    known = []
    for item in items or []:
        if isinstance(item, dict) and item.get("id"):
            known.append(str(item["id"]))
    if not known:
        return []
    cited = _semantic_upload_mentions(text)
    referenced = set()
    for asset in assets or []:
        if not isinstance(asset, dict):
            continue
        refs = asset.get("references")
        if isinstance(refs, str):
            refs = [refs]
        for ref in refs or []:
            if isinstance(ref, dict):
                ref = ref.get("id")
            text_ref = str(ref or "").strip()
            if text_ref:
                referenced.add(text_ref)
        parent = str(asset.get("depends_on") or "").strip()
        if parent:
            referenced.add(parent)
        asset_id = str(asset.get("id") or "").strip()
        if asset_id:
            referenced.add(asset_id)
    return [
        upload_id
        for upload_id in known
        if upload_id not in cited and upload_id not in referenced
    ]


def uncovered_upload_claim(text, items, assets=None):
    bad = uncovered_upload_refs(text, items, assets)
    if not bad:
        return ""
    listed = "、".join(
        "%s %s" % (item.get("id"), item.get("title") or "")
        for item in (items or [])
        if isinstance(item, dict) and str(item.get("id")) in bad
    )
    return (
        "上传图没有被资产引用：%s。每张上传图都要被一张要生成的资产 references 引用。"
        "把上传 id 写进对应资产的 references：产品、包装、药品挂道具图，人物挂对应角色图，"
        "不要另造一张和上传图同名的资产。" % listed
    )


_SHOT_LINE = re.compile(r"^##\s*(?:镜号\s*)?(S\d+)\b", re.I)
_DIALOGUE_FIELD = re.compile(r"^对白\s*[:：]\s*(.*)$")
_EMOTION_PREFIX = re.compile(r"^情绪\s*[:：]")

# issue #4 residual：无前缀纯情绪词列表（对白：压抑、冷峻、审视）。上一轮只拦
# 「情绪：…」带前缀的污染，无前缀列表因启发式误伤风险高而保守放弃。这里用一套
# 极保守的结构 + 词表判定补齐：只有「无说话人、无引号、无句子标点、顿号/逗号
# 分隔的 ≥2 个不同短词，且每个词都是情绪/状态形容词」才拦。正常对白（说话人
# （神态）：台词、带情绪注解、名为「情绪专家」的说话人、「无」、完整句子台词、
# 普通名词/动词列表）一律放行。
#
# 词表来自任务清单 + 真实样本 output/real-flow-check/93874d8761e6/script.md 的
# 情绪行（压抑、冷峻、审视 / 虚伪热闹、紧张、隐忍 / 庄严、突发、惊恐 /
# 震惊、掌控、恐惧反转），并补常见情绪词。复合词（虚伪热闹/恐惧反转）整体收录。
_EMOTION_WORDS = frozenset(
    """
    压抑 冷峻 审视 虚伪 热闹 紧张 隐忍 庄严 突发 惊恐 焦虑 恐惧 愤怒 悲伤
    喜悦 温柔 坚定 慌乱 决绝 困惑 疏离 震惊 掌控 虚伪热闹 恐惧反转
    开心 快乐 难过 伤心 高兴 兴奋 激动 平静 淡定 从容 坦然 茫然 冷漠 冷酷
    抑郁 忧郁 烦躁 急躁 暴躁 惶恐 恐慌 不安 忐忑 尴尬 羞愧 愧疚 嫉妒 羡慕
    思念 眷恋 绝望 崩溃 麻木 呆滞 疯狂 痴狂 陶醉 沉迷 警惕 戒备 怀疑 猜忌
    轻蔑 蔑视 鄙视 傲慢 自负 自卑 怯懦 懦弱 勇敢 无畏 果敢 刚毅 坚毅 顽强
    倔强 固执 执拗 温顺 顺从 恭顺 谦卑 卑微 高傲 清高 孤傲 孤僻 开朗 乐观
    悲观 消极 热情 冷淡 疏远 生疏 拘谨 局促 凄凉 凄冷 悲痛 悲愤 哀伤 忧伤
    担忧 忧虑 愁苦 哀愁 沉重 沉闷 凝重 肃穆 庄重 威严 严峻 阴郁 阴沉 陌生
    熟悉 平和 温和 柔和 善良 慈祥 仁慈 厌恶 凶恶 邪恶 凶狠 狠厉 呆板 木然
    漠然 淡然 欣然 愤然 愕然 肃然 凛然 凄然 怆然 惶然 悚然 怅然 惆怅 怅惘
    迷惘 惘然 迷茫 寂寞 落寞 孤寂 孤独 拘束 紧绷 僵硬 生硬 冷硬 急切 迫切
    紧迫 恳切 诚恳 真挚 诚挚 真诚 虔诚 心虚 谦虚 伪善 怠慢 缓慢 严谨 谨慎
    慎重 森严 阴森 凛冽 冷冽 黯淡 黯然 昏暗 阴暗 清爽 爽朗 畅快 舒畅 欢畅
    愉悦 欢腾 欢快 欢喜 欣喜 欢欣 怡然 沉醉 痴迷 狂喜 窃喜 雀跃 哀怨 幽怨
    怨恨 愤恨 恼怒 懊恼 烦闷 郁闷 焦灼 忧虑 惊惧 畏惧 恐慌 惊惶 惊悚 惊愕
    错愕 诧异 惊诧 可怜 怜悯 悲悯 内疚 惭愧 懊悔 悔恨 遗憾 缺憾 羞怯 害羞
    羞耻 耻辱 妒忌 嫉恨 愤懑 郁结 凄惨 悲惨 惨淡 痛苦 沉痛 悲怆 哀痛 愁闷
    烦扰 困扰 迷惑 疑惑 疑虑 迟疑 踌躇 彷徨 迷乱 慌乱 惊慌 慌张 惊怕 惧怕
    畏缩 退缩 怯场 紧张 松弛 弛缓 舒展 舒坦 踏实 安稳 安宁 安然 宁静 寂静
    幽静 恬静 冷静 安静 沉静 娴静 温婉 温存 体贴 关切 关怀 怜爱 爱怜 珍爱
    眷恋 依恋 留恋 痴迷 沉醉 陶醉 沉迷 沉溺 狂热 热血 激昂 慷慨 激昂 振奋
    昂扬 高昂 低落 消沉 颓废 颓丧 沮丧 气馁 泄气 灰心 失望 绝望 无助 无奈
    怅惘 惆怅 落寞 寂寥 空虚 空洞 麻木 漠然 淡然 超然 释然 坦然 安然 怡然
    """.split()
)
# 「形容词性」的正向证据：情绪/状态形容词常见的构词语素。仅当短词含至少一个
# 语素时才走非词表通道，避免把「苹果、香蕉」这类普通名词列表误判成情绪。
# 刻意不收 和/安/善/硬/微/重/紧/急/张 等高频非情绪语素（和平/安全/善良/坚硬/
# 重要/紧急/夸张 等会被误伤），这些情绪词改由词表整体收录。
_STATE_MORPHEMES = frozenset(
    "然郁惧怒哀伤悲喜乐欢慌恐惊焦虑忧愁冷峻肃穆弛柔温坚毅决绝困惑疏离闷沉凝"
    "庄严怯懦躁烦恼愤恨怨妒嫉羞耻愧疚悔憾怜悯慈善恶狠呆滞木痴狂疯静宁详睦洽"
    "融悦欣怡畅爽凄惨苦痛惶悚愕诧迷茫惘怅惆寞寂孤独傲慢卑谦虚伪诚挚恳切迫绷"
    "僵陌熟稔拘谨慎威厉森阴暗淡黯冽凛慕恋疑蔑勇敢倔执朗醉惕"
)
# 句子动词/主语/代词/语气词等「非形容词」字符，出现在词里即放行（难过/执着
# 等含 过/着 的词不受影响，因为这里只列代词与语气词，不含 过/着/了）。
_CHAR_STOP = frozenset("我你他她它咱您谁吗呢吧啊呀哦嗯哈呵嘿们喽呗噢喔唔")
# 含情绪语素但本身是动词/名词的常见词，词级排除，防「沉思、阴影」之类误伤。
_WORD_STOP = frozenset(
    """
    我们 你们 他们 她们 它们 咱们 自己 大家 别人 人家
    静坐 静物 沉思 沉淀 沉浸 沉溺 下沉 沉没 沉降 沉船 凝固 凝结 凝聚
    阴影 阴天 阴雨 暗示 暗号 暗算 黑暗 独立 独自 单独 独特 执行 执政 执照
    切割 切开 一切 切实 示威 威胁 威力 权威 厉害 厉行 森林 恶化 恶习
    苦瓜 苦力 吃苦 刻苦 痛点 头痛 熟练 熟食 熟睡 木头 木材 树木 木偶
    端详 融资 融化 迷路 迷失 逼迫 压迫 僵持 醉酒 麻醉 虚拟 疑问 疑点
    淡水 淡季 发呆 呆账 慢慢 快慢
    """.split()
)
# 句子标点/引号/括号/ markup：出现任意一个就说明是完整句子、说话人注解或
# 引用 markup，不是裸情绪列表，放行。全角/半角冒号也在内，故「说话人：台词」
# 「顾深（情绪：压抑）：…」「情绪专家：你好」都因含冒号/括号而放行。
_LIST_BLOCK_CHARS = "。！？!?…；;：:～~\"'「」『』“”‘’《》（）()【】〔〕[]{}〈〉"
_LIST_SPLIT = re.compile(r"[、，,]")
_CJK_WORD = re.compile(r"^[\u4e00-\u9fff]{2,4}$")
# 「X说/X说道」等无冒号说话人开头（顾深说…），放行。情绪词不以 说/说道 结尾，
# 故不会误放；霸道/传说 等以 道/说 结尾的词不在情绪词表，本就放行。
_SPEAKER_VERB = re.compile(
    r"^[\u4e00-\u9fffA-Za-z·]{1,12}(?:说道|问道|喊道|答道|开口|回答|说)"
)


def _is_emotion_list(value):
    """True only for a bare, speaker-less list of short emotion/state adjectives.

    Conservative by construction: any colon/quote/bracket/sentence punctuation,
    a speaker verb, fewer than two distinct words, or any word that is not a
    2–4 character CJK emotion adjective makes this return False (legal dialogue
    passes). A word qualifies via the emotion vocabulary, or via a state
    morpheme while avoiding the verb/noun/pronoun stoplists.
    """
    raw = str(value or "").strip()
    if not raw:
        return False
    if any(ch in raw for ch in _LIST_BLOCK_CHARS):
        return False
    if _SPEAKER_VERB.match(raw):
        return False
    words = [part.strip() for part in _LIST_SPLIT.split(raw)]
    words = [word for word in words if word]
    if len(words) < 2 or len(set(words)) < 2:
        return False
    for word in words:
        if not _CJK_WORD.fullmatch(word):
            return False
        if word in _EMOTION_WORDS:
            continue
        if word in _WORD_STOP:
            return False
        if any(ch in _CHAR_STOP for ch in word):
            return False
        if not any(ch in _STATE_MORPHEMES for ch in word):
            return False
    return True


def dialogue_emotion_shots(text):
    """(shot id, dialogue value) pairs where 对白 carries a script 情绪 line.

    Two pollution shapes are flagged: the value starts with 情绪：/情绪: (the
    clear prefix case), or the value is a bare speaker-less list of short
    emotion adjectives (压抑、冷峻、审视). A speaker annotated with emotion
    (顾深（情绪：压抑）：…) keeps its speaker and stays legal, as does 无, a
    complete sentence, or a plain noun/verb list. The first 对白 line per shot
    wins, matching project_shots.
    """
    found = []
    current = None
    seen = set()
    for line in str(text or "").splitlines():
        stripped = line.strip()
        head = _SHOT_LINE.match(stripped)
        if head:
            number = int(re.search(r"\d+", head.group(1)).group(0))
            current = "S%02d" % number
            continue
        if current is None or current in seen:
            continue
        field = _DIALOGUE_FIELD.match(stripped)
        if not field:
            continue
        seen.add(current)
        value = field.group(1).strip()
        if _EMOTION_PREFIX.match(value) or _is_emotion_list(value):
            found.append((current, value))
    return found


def dialogue_emotion_claim(text):
    bad = dialogue_emotion_shots(text)
    if not bad:
        return ""
    listed = "、".join("%s「%s」" % (shot, value) for shot, value in bad)
    return (
        "对白字段写成了情绪描述：%s。情绪是剧本的字段，不是台词，不要填进分镜对白。"
        "这一镜没有台词就写「对白：无」；有台词写「说话人（神态）：台词」。" % listed
    )
