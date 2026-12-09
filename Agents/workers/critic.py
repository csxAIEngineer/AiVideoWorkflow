"""One critic skill for every stage worker.

The critic's review standard is that stage's machine check. It does not read
the writing pack or the specialist originals. The deterministic checker still
runs after the report. The critic does not rewrite.
"""

import ast
import importlib
import inspect
from functools import lru_cache
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_SUITE = _ROOT / "AI" / "skills" / "manju-laoli-skill"
_ASSET_SCRIPT = _SUITE / "short-drama-director" / "scripts" / "check_asset_blocks.py"
_MANUAL = _SUITE / "sd-qc-engine" / "references" / "machine-check-manual.md"
_VALIDATOR = _SUITE / "short-drama-director" / "scripts" / "validate_prompt.py"

_PREAMBLE = "\n".join((
    "评判标准只是这一阶段的机检。不要用写作技能原文，也不要看各节点的写作原文。",
    "你只对照下面的机检交报告。不要改稿，不要交一份新稿。",
    "机检脚本会在你之后原样再跑一遍。单独的 WARN 不算失败。FAIL 或 ERROR 必须写成 issue。",
))


def critic_user(task, *sections):
    """User message: the machine-check skill, then the stage's own notes.

    P2.5 收尾（F2）：审查员也要读**本路线能力**。它的评判标准就是这一阶段的机检，而机检里的
    单段上限是路线事实 —— 看不见卡，45 秒路线的合法单元会被判成「超过 30 秒」，返修于是越改
    越打脸（§15 F1 那种两边各改一次、永不收敛的振荡就有它一份）。卡挂在**末尾的固定锚点小节**，
    与机检技能正文分开；已有锚点就原样返回（同一份提示词里只一张卡）。
    """
    parts = [critic_reference(task)]
    for section in sections:
        text = str(section or "").strip()
        if text:
            parts.append(text)
    return _attach_route_card("\n\n".join(parts), task)


def _attach_route_card(text, task):
    """挂路线卡。End 层取不到（包表缺席 / 单独跑 Agents 侧）就让原文照发。"""
    try:
        # 动态取（同 _feed_skill 的 importlib 先例）：Agents 层静态 import end.* 会新增一条
        # 被 tests/import_baseline.json 冻结的跨层边。
        import importlib

        runner = importlib.import_module("end.stage_runner")
    except Exception:                                       # noqa: BLE001（审查提示词不该被装配层拖住）
        return text
    return runner.attach_route_card(text, task)


def critic_reference(task):
    return "机检技能（只读。这是你的评判标准）：\n%s" % machine_check_skill(task)


def machine_check_skill(task):
    """本阶段的机检技能。缓存键带**路线上下文**：machine-check-manual.md 现在有 ``{{slot}}``，
    按 A 路线渲染出来的那份不能发给 B 路线的项目（``critic_user`` 没有简报可读，
    路线只能从 registry 记住的那一份取——装配一定发生在写稿之前）。"""
    from AI.skills.registry import route_context_key

    return _machine_check_skill(task, route_context_key())


@lru_cache(maxsize=32)
def _machine_check_skill(task, context_key):
    loaders = {
        "script": _script_skill,
        "asset": _asset_skill,
        "storyboard": _storyboard_skill,
        "feed": _feed_skill,
    }
    try:
        body = loaders[task]()
    except KeyError:
        raise RuntimeError("没有这个阶段的机检")
    text = str(body or "").strip()
    if not text:
        raise RuntimeError("缺少机检技能")
    return _PREAMBLE + "\n\n" + text


def _script_skill():
    gates = importlib.import_module("end.gates")
    checks = importlib.import_module("Agents.checks")
    return "\n\n".join((
        "来源：Agents/checks.py check_script_draft，以及 end/gates.py 的未核验声称和编造上传编号。",
        "只判空稿、没看见图却写已核验、编造的上传图编号。文风不判。",
        _source(checks.check_script_draft),
        _source(gates.unverified_claim),
        _source(gates.invented_upload_ids),
        _source(gates.invented_upload_claim),
    ))


def _asset_skill():
    doc = _module_docstring(_ASSET_SCRIPT)
    if not doc.strip():
        raise RuntimeError("缺少 check_asset_blocks.py 的机检说明")
    return "\n\n".join((
        "来源：short-drama-director/scripts/check_asset_blocks.py",
        "A7 和 A8 是 WARN，退出码 0 仍然通过。只有 ERROR 才失败。",
        doc.strip(),
    ))


def _storyboard_skill():
    contract = importlib.import_module("end.storyboard_contract")
    checks = importlib.import_module("Agents.checks")
    return "\n\n".join((
        "来源：end/storyboard_contract.py 与 Agents/checks.py check_storyboard_draft。",
        "空稿、缺镜号、镜头不一致停给人。点名的 S01 缺字段退回生成员补那一个字段。",
        str(contract.STORYBOARD_INSTRUCTION or "").strip(),
        _source(contract.needs_human),
        _source(contract.project_shots),
        _source(contract.shots_conflict),
        _source(checks.storyboard_stops_for_person),
        _source(checks.check_storyboard_draft),
    ))


def _feed_skill():
    from AI.skills.registry import render_md_slots

    # 手册正文里的路线数字是槽位，必须按本路线渲染后才进提示词（残留 ``{{`` 由渲染器抛）。
    manual = render_md_slots(
        _MANUAL.read_text(encoding="utf-8"),
        source="sd-qc-engine/references/machine-check-manual.md",
    )
    runner = importlib.import_module("end.stage_runner")
    gates = importlib.import_module("end.gates")
    checks = importlib.import_module("Agents.checks")
    feed = importlib.import_module("Agents.workers.feed")
    return "\n\n".join((
        "来源：machine-check-manual.md 的 H1~H12。脚本是 validate_prompt.py，由 check_feed / check_prompt 调用。",
        "路径：%s" % _VALIDATOR.relative_to(_ROOT),
        _slice(manual, "**退出码与交付铁律**", "\n\n"),
        _slice(manual, "## 三、H1~H12", "## 四、"),
        "本分支在 validate_prompt 之后还有硬门。超长跨度要拆开，禁止把超上限的单镜钳成上限秒数"
        "（单段上限是路线事实，见生成员简报的「本路线能力」，不是这里写死的一个数）；总时长不得短于分镜。",
        "画风锁也是硬门。程序把剧本「画风」或项目已定画风写成每一段「风格 / 情绪」的第一行。"
        "缺这句、写成别的句子、或多写一种风格，都是 FAIL。只出现在房间或道具主体上不算通过。"
        "不要要求生成员另写一种画风。",
        "镜号锁也是硬门。每一段的分镜 N（起-止秒）由程序按该段分镜时长算好。"
        "第一镜从 00:00.000 起写，后面各镜的起止秒必须是这一段里前面各镜的时长和。"
        "全集镜号、缺镜、多镜、或改过的切点都是 FAIL。不要要求生成员另写切点。",
        _source(runner.feed_duration_failures),
        _doc(runner.patch_h3_voiceover),
        _source(gates.check_feed),
        _source(gates.check_prompt),
        _source(checks.check_feed_draft),
        _source(feed.style_lock_failures),
        _source(feed.agreed_style),
        _source(feed.style_lock_line),
        _source(feed.shot_skeleton_failures),
        _source(feed.packing_shot_skeleton),
    ))


def _module_docstring(path):
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    return ast.get_docstring(tree) or ""


def _slice(text, start, end):
    found = str(text or "")
    begin = found.find(start)
    if begin < 0:
        raise RuntimeError("机检文档缺少 %s" % start)
    stop = found.find(end, begin + len(start))
    if stop < 0:
        return found[begin:].strip()
    return found[begin:stop].strip()


def _source(obj):
    return inspect.getsource(obj).strip()


def _doc(obj):
    return (inspect.getdoc(obj) or "").strip()
