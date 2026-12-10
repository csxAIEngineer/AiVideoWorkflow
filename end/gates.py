"""Run the skill's own checkers. A non-zero exit stops the pipeline and does not rewrite."""

import json
import re
import subprocess
import sys
from pathlib import Path

from end.product_names import UNIT_TOKEN
from extensibility import is_feed_section

ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / "AI" / "skills" / "manju-laoli-skill"

# ---------------------------------------------------------------- 路线包事实（P2 判据迁移）
#
# 「把模型名当逻辑开关」的判据搬到 config/route_packs.json：本模块是 end/ 里读包数据的口子，
# stage_gates / Agents.checks / server / rerun / prompt_gate 都经这里的 helper 取事实。
# pack_resolver 是仓库根级零依赖模块（Wave 0 落位），`end/*` 直接 import 根级模块的先例是
# end/locks.py 的 `import locks`。
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import pack_resolver                       # noqa: E402  只用公开 API（tests/test_p2_equivalence.py 面 11）


def route_pack(model):
    """旧模型锁值（h3 / 2.5 / 2.0 / wan3 / wan / 空串）→ 路线包 id。认不出来返回 ``""``，不抛。

    旧的空锁值兜底由数据承接：空串本身就是 wan3-30 的 alias_of 键，不传锁值与传默认标签
    落同一个包。未知锁值（老数据里的大小写变体 / 厂商别名）保持「原样交给老 CLI」的旧行为——
    在这里不抛异常，由调用方的 legacy 兜底分支决定，免得把「闸门报错」变成「闸门崩掉」。
    """
    key = "" if model is None else str(model)
    try:
        return str(pack_resolver.pack_for_locks({"model": key}) or "")
    except pack_resolver.PackError:
        return ""
    except (OSError, ValueError):          # 包文件读不到 / JSON 坏：沿用旧口径，不炸闸门
        return ""


def route_caps(model):
    """路线包 ``caps``（布尔开关位）。认不出路线包 → ``{}``，调用方用 ``dict.get(key, legacy)`` 兜旧口径。"""
    pack = route_pack(model)
    if not pack:
        return {}
    try:
        return dict(pack_resolver.resolve_pack(pack).caps or {})
    except pack_resolver.PackError:
        return {}
    except (OSError, ValueError):
        return {}


def route_limits(model):
    """路线包 ``limits``（数值窗 / 配额）。认不出路线包 → ``{}``。"""
    pack = route_pack(model)
    if not pack:
        return {}
    try:
        return dict(pack_resolver.resolve_pack(pack).limits or {})
    except pack_resolver.PackError:
        return {}
    except (OSError, ValueError):
        return {}


def _folded_caps(model):
    """归一化锁值（去空格 + 小写）后查包 caps。

    旧的画风锁 / 镜号骨架那两处判定本来就先把锁值归一化再比，迁移后归一化留在**锁值**上，
    比较动作没有了——老数据里的大小写与空格变体仍落同一条路线。反过来，非空却全是空格的
    脏值归一化后是空串：它**不能**被当成「空锁值 = 默认路线」，否则脏数据会凭空多挨两道硬门
    （旧口径对它是比不上任何标签 = 不附加）。
    """
    raw = "" if model is None else str(model)
    folded = raw.strip().lower()
    if not folded and raw:
        return {}
    return route_caps(folded)


def uses_wan_shell(model):
    """这条路线产的是万相封装壳（真源 ``caps.shell``）。认不出路线包 → False，同旧口径。"""
    return route_caps(model).get("shell") == "wan7"


def style_lock_required(model):
    """画风锁硬门是否附加（真源 ``caps.style_lock_required``）。

    认不出路线包 / 包里没有这一位 → 不附加。这一条走到时不会变严也不会变松：旧口径对同样的
    脏锁值（认不出路线包的那些）同样不附加，能认出包的锁值一律以包数据为准。
    """
    return bool(_folded_caps(model).get("style_lock_required", False))


def skeleton_gate_required(model):
    """镜号骨架硬门是否附加（真源 ``caps.skeleton_gate_required``）。口径同上。"""
    return bool(_folded_caps(model).get("skeleton_gate_required", False))


def render_allowed(locks):
    """出片总开关：路线包 ``caps.render_allowed`` / ``caps.deliver_prompts_only``。

    认不出路线包就是**不出片**（fail-closed，与旧判定对脏锁值的结果逐位相同；不比较名字）：
      * 锁值缺失（None，read_locks 不会出现）→ 不出片；
      * 空锁值 → wan3-30 → 可出片（旧口径里空锁值也是放行的那一档）；
      * 大小写变体 / 未登记别名 → 不出片。
    """
    if not isinstance(locks, dict):
        locks = {"model": locks} if locks is not None else {}
    raw = locks.get("model")
    if raw is None:
        return False
    pack = route_pack(raw)
    if not pack:
        return False                     # 认不出路线包：不猜路线，也不出片
    caps = route_caps(raw)
    if "render_allowed" not in caps and "deliver_prompts_only" not in caps:
        return False                     # 包没这两位 → 同样 fail-closed
    return bool(caps.get("render_allowed", True)) and not bool(caps.get("deliver_prompts_only", False))


def prompts_only_locks(locks):
    """「只交付提示词」文案口径：不可出片的路线，或锁根本没落。

    比出片闸门更保守的一条，本轮逐位保留：空锁值 / 认不出路线包的锁值今天走的也是这句文案
    （现网 194 份 locks.json 里 138 份 model 是空串——锁机从不问模型题，改这里等于改文案）。
    """
    raw = locks.get("model") if isinstance(locks, dict) else locks
    if raw is None or not str(raw).strip():
        return True
    if not route_pack(raw):
        return True
    return not render_allowed(raw)


# validate_prompt.py 的 --model 是老 CLI 的拼法；真源是路线包的 validator.key。
# 这张表只做「包里的 validator.key → 老 CLI 认得的那个拼法」，不参与选路线。
_VALIDATOR_CLI_MODEL = {"wan7": "wan", "h3_en4": "h3"}


def validator_cli_model(model):
    """老 ``validator_model`` 推导（旧 gates.py:272）：从 ``validator.key`` 取 CLI 兼容拼法。

    seedance 侧与认不出路线包的锁值原样回传锁值，空锁值取该路线在 ``alias_of`` 里的
    首选标签 → 与旧的空值兜底同值。
    """
    raw = "" if model is None else str(model)
    flag = validator_flag(route_pack(raw))
    if flag:
        return flag
    if raw:
        return raw
    return legacy_model_flag(raw)


def validator_flag(pack_id):
    """按 pack id 取老 ``--model`` 的拼法（prompt_gate 那处硬编码路线用）。读不到 → 空串。"""
    pack_id = str(pack_id or "")
    if not pack_id:
        return ""
    try:
        key = str((pack_resolver.resolve_pack(pack_id).validator or {}).get("key") or "")
    except pack_resolver.PackError:
        return ""
    except (OSError, ValueError):
        return ""
    return _VALIDATOR_CLI_MODEL.get(key, "")


def legacy_model_flag(model):
    """gate_check.py / validate_prompt.py 兼容面的 ``--model`` 值（真源是路线包，不是这里）。

    非空锁值原样回传（含认不出的值，同旧行为）；空锁值取该路线 ``alias_of`` 的首选非空标签，
    于是空串与默认标签同值 —— 替代旧的那句空值兜底，判据从「写死的名字」变成「查包表」。
    """
    raw = "" if model is None else str(model)
    if raw:
        return raw
    for label in _alias_labels(route_pack(raw)):
        if label:
            return label
    return raw


def _alias_labels(pack_id):
    """该包 ``alias_of`` 的旧锁值键（表内顺序，首个非空 = 首选标签）。"""
    if not pack_id:
        return []
    try:
        entry = pack_resolver.pack_index().get(pack_id) or {}
    except pack_resolver.PackError:
        return []
    except (OSError, ValueError):
        return []
    alias = entry.get("alias_of")
    return [str(key) for key in alias] if isinstance(alias, dict) else []


def ref_image_max(model):
    """单组参考图上限（闸门 5 / H5）。真源 ``limits.ref.image``；旧锁值有变体表时按变体收窄。

    ``seedance-prompts`` 是「一包两档」：``ref_image_variants = {"2.5": 30, "2.0": 9}``，
    不查变体表会把 2.5 的 30 张收紧成 9 张（本轮红线：CLI 不能因为换判据就变严）。
    认不出路线包 → None（调用方不追加参数，CLI 走自己的老默认表）。
    """
    limits = route_limits(model)
    if not limits:
        return None
    raw = "" if model is None else str(model)
    variants = limits.get("ref_image_variants")
    if isinstance(variants, dict) and raw in variants:
        value = _as_int(variants.get(raw))
        if value is not None:
            return value
    ref = limits.get("ref")
    return _as_int(ref.get("image")) if isinstance(ref, dict) else None


def pack_windows(model, total_seconds=None):
    """``(unit_min, unit_max)``：派生事实 ``derive_pack_facts`` 的单段时长窗。认不出 → ``(None, None)``。"""
    pack = route_pack(model)
    if not pack:
        return None, None
    try:
        facts = pack_resolver.derive_pack_facts(pack, total_seconds)
    except pack_resolver.PackError:
        return None, None
    except (OSError, ValueError):
        return None, None
    return _as_int(facts.get("unit_min")), _as_int(facts.get("unit_max"))


def pack_args(model, total_seconds=None, with_window=True, with_refs=True):
    """把路线包事实追加成机检 CLI 参数（**追加**，旧的 ``--model`` 继续传）。

    只发调用方确定要读的位：``gate_check.py`` 没有时长窗参数，给它 ``--max-refs`` 就够；
    ``validate_prompt.py`` 三个都吃。
    """
    pack = route_pack(model)
    if not pack:
        return []
    args = ["--pack", pack]
    if with_window:
        low, high = pack_windows(model, total_seconds)
        if low is not None:
            args.extend(["--min-seconds", str(low)])
        if high is not None:
            args.extend(["--max-seconds", str(high)])
    if with_refs:
        refs = ref_image_max(model)
        if refs is not None:
            args.extend(["--max-refs", str(refs)])
    return args


def _as_int(value):
    """数值参数：整数就发整数，带小数的窗原样发（别让 4.5 悄悄变成 4 或 None）。"""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return int(number) if number.is_integer() else number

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
    # --model 是老 CLI 的兼容面（六道闸门那侧还按它取默认档），路线包事实以 --pack/--max-refs 追加。
    return run_script(
        GATE_CHECK,
        [str(path), "--model", legacy_model_flag(model), "--mode", mode or "M1"]
        + pack_args(model, with_window=False),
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
    """The route pack chooses this checker. Draft section markers do not.

    判据 = 路线包 ``caps.shell`` 是万相壳（旧写法是比较锁值名字，含义是「这条路线产万相封装壳」）。
    空锁值同旧口径走默认路线：不传锁值与传默认标签落同一个包。
    ``text`` is unused so older callers can still pass the draft.
    """
    del text
    return uses_wan_shell(model)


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


def route_locks_for(identity):
    """路线身份（旧锁值 / pack id / 现成 locks dict）→ 门侧要的 ``locks`` 形状。

    只搬身份，**不认名字**：空槽保持 ``None``（让包侧自己走默认格），非 dict 一律当身份串塞进
    ``{"model": …}``，由 ``locks._route_identity`` 决定它落在哪条包上。这里出现任何模型名
    字面量都是把判据搬回代码，ratchet 会红。
    """
    if isinstance(identity, dict):
        return identity or None
    if identity in (None, ""):
        return None
    return {"model": str(identity)}


# ---------------------------------------------------------------- P2 挂载：四道门的失败进机检
#
# ``end/stages/feed_format.py`` 的越界单元只交出 ``extensibility.Failure``（owner/code/message/
# scope/fix_hint）。门在跑、结果掉在地上 = 没挂：这里把它渲染成现网口径的机检行，三条纪律：
#   1. **FAIL 才拦**——与 ``_drop_hidden_c31``／闸门 CLI 同一判据，只有 warning 不算失败；
#   2. 每行带 ``owner=`` 与「修订：」，``compose_repair_brief`` 才点得出名、也才知道找谁改；
#   3. ``owner=storyboard``（单镜超上限，根因在镜头表）**不写封装单元号**：那一刀在封装层无处可下，
#      点单元号只会把封装返修循环空地点起来。它进 L4 escalate，路由由裁决侧接管。
_GATE_UNIT_MARK = re.compile(r"(?:封装单元|投喂单元)\s*\d+(?:\s*/\s*\d+)?|\[\s*段\s*\d+\s*\]")


def packing_gate_lines(failures):
    """``Failure`` 列表 → 机检行列表（``[-] FAIL:`` / ``[-] WARN:``）。空表 → 空列表。

    认不出的 owner／没登记的 code 一律降级成 WARN：门的新条目要先进 ``packing_gate.GATE_CODES``
    才拦得住人，免得这里凭文案自己发明一套「看着像失败」的口径。
    """
    if not failures:
        return []
    from end.packing_gate import GATE_CODES, OWNER_BOARD, OWNER_FEED

    blocking = {str(code) for code in GATE_CODES.values()}
    lines = []
    for failure in failures:
        owner = str(getattr(failure, "owner", "") or "").strip()
        code = str(getattr(failure, "code", "") or "").strip()
        message = str(getattr(failure, "message", "") or "").strip()
        if not message:
            continue
        scope = str(getattr(failure, "scope", "") or "").strip()
        hint = str(getattr(failure, "fix_hint", "") or "").strip()
        strict = owner in (OWNER_FEED, OWNER_BOARD) and code in blocking
        if owner == OWNER_BOARD:
            # 摘掉单元号（``[段N]`` / ``封装单元 N/M``），只留镜头定位。
            scope = _GATE_UNIT_MARK.sub("本单元", scope)
            message = _GATE_UNIT_MARK.sub("本单元", message)
            hint = _GATE_UNIT_MARK.sub("本单元", hint)
        head = "[-] %s: [%s] owner=%s" % ("FAIL" if strict else "WARN", code or "EXT-PACK",
                                          owner or "unknown")
        if scope:
            head += " %s" % scope
        line = "%s：%s" % (head, message)
        if hint:
            line += " 修订：%s" % hint
        if owner == OWNER_BOARD:
            line += " 路由：storyboard（L4 escalate，封装层不重试）"
        if line not in lines:
            lines.append(line)
    return lines


def merge_gate_lines(result, lines):
    """把现成的机检行并进 ``(code, report)``。有 FAIL 就把退出码抬成 1；只剩 warning 不改判。

    行由调用方给（``packing_gate_lines`` 是唯一分级处），这里只负责追加与抬码——
    空行表**原样返回**同一个 ``(code, report)``，不重新 strip 报告，老项目的输出逐字不变。
    """
    code, report = result
    if not lines:
        return code, report
    body = "\n".join([str(report or "").strip()] + list(lines)).strip()
    if any("[-] FAIL" in line for line in lines):
        code = code or 1
    return code, body


def with_packing_gate_lines(result, failures):
    """把门侧行并进 ``(code, report)``。有 FAIL 就把退出码抬成 1；只剩 warning 不改判。"""
    return merge_gate_lines(result, packing_gate_lines(failures))


# ---------------------------------------------------------------- P4 挂载之三：已记账的失败进机检
#
# 三个记账处（``end/intake.py`` 超额被拒 / ``end/board_shots.apply_feed_binding`` 编号对账 /
# ``end/render_loop`` 提交前 media 对账，外加看板时长账 ``board``）都把
# ``extensibility.Failure`` 落成 ``spec["packing_failures"]`` 的六键条目。**记账那半边全接好了，
# 消费那半边一处都没有**——于是实测项目 79e5e6284835（资产 图1…图10、镜头只挂 图1…图9、
# 稿面「参考素材引用」写到 图10）账上有 EXT-PACK-05、机检照样返回 0，一路出片完成。
# 记账而不拦人 = 给事故写日记。这里补消费点，四条纪律：
#   1. 分级**复用** ``packing_gate_lines``：只有 owner 认得且 code 在 ``packing_gate.GATE_CODES``
#      里才出 FAIL；只有 warning 不抬成失败（沿用上面 P2 挂载那一段的同一口径）；
#   2. ``owner=storyboard`` 走既有那句「路由：storyboard（L4 escalate，封装层不重试）」并把单元号
#      摘成「本单元」——封装层没有可改的那一格，不点封装返修循环；
#   3. **幂等**：条目按 ``(code, scope)`` 去重，行再按「机检头」与报告里已印过的比一遍，
#      同一条账在多轮机检 / 多个来源里重复出现都不许累加成两条 FAIL；
#   4. 键不存在（老项目）或账为空 → 原样返回 ``(code, report)``，一个字节都不动。

PACKING_FAILURES_KEY = "packing_failures"
# 已接线的分账名 → 这一格归谁看。新增 source 必须在这里补一行，并且真的过得了下面的消费
# （``tests/test_gate_consume.py`` 两头扫：记账处漏登记 → 红；这里凭空多一行 → 也红）。
# 常量真源在记账处：``intake.INTAKE_SOURCE`` / ``board_shots.BOARD_SOURCE`` /
# ``board_shots.NUMBERING_SOURCE`` / ``render_loop.SUBMIT_MEDIA_SOURCE``。
PACKING_FAILURE_SOURCES = {
    "intake": "立项素材绑定（上传图旁白换算出的时长越本路线窗，intake 不压数）",
    "board": "看板时长账（分镜行的秒数越窗，看板只投影不裁决）",
    "board_numbering": "看板编号对账（稿面 图N ↔ 镜头实际挂上的 media 位置）",
    "submit_media": "提交前 media 对账（真要发出去的那一份）",
}
# 时长越窗那一类：落点永远在分镜的时长格，不在封装稿。
DURATION_CODES = frozenset(("EXT-PACK-01",))


def packing_failure_records(spec, sources=None):
    """``spec["packing_failures"]`` → 只读条目列表。键不存在 / 不是列表 / 条目不是 dict → ``[]``。

    只交已登记来源（``sources`` 传 None 时用 ``PACKING_FAILURE_SOURCES``）：没登记过的 source
    在这里被挡下，由守卫测试逼着人来接线——而不是悄悄放行，也不是悄悄拦人。
    """
    entries = (spec or {}).get(PACKING_FAILURES_KEY) if isinstance(spec, dict) else None
    if not isinstance(entries, list):
        return []
    allowed = set(sources or PACKING_FAILURE_SOURCES)
    return [entry for entry in entries
            if isinstance(entry, dict) and str(entry.get("source") or "").strip() in allowed]


def _mounted_reference_numbers(spec):
    """镜头参考栏实际挂上的编号账 ``{类: [编号, …]}``（看板行是真源，不是稿面）。"""
    from end.board_shots import parse_reference_numbers

    names = []
    for shot in (spec or {}).get("shots") or []:
        if not isinstance(shot, dict):
            continue
        for name in shot.get("images") or []:
            if isinstance(name, str):
                names.append(name)
            elif isinstance(name, dict):
                names.append(str(name.get("asset_id") or name.get("id") or name.get("url") or ""))
    return parse_reference_numbers(" ".join(names))


def _asset_title_lookup(spec):
    """资产 id → 标题，用来说人话（``图10`` 后面跟的是「图10 是什么」）。"""
    titles = {}
    for asset in (spec or {}).get("assets") or []:
        if isinstance(asset, dict) and asset.get("id"):
            titles[str(asset["id"]).strip()] = str(asset.get("title") or "").strip()
    return titles


def _number_range_text(cls, numbers):
    """``[1..9]`` → ``图1…图9``；两三个 → ``图1、图2``。"""
    nums = sorted(set(int(n) for n in (numbers or [])))
    if not nums:
        return "（一个都没挂）"
    if len(nums) <= 3:
        return "、".join("%s%d" % (cls, n) for n in nums)
    return "%s%d…%s%d" % (cls, nums[0], cls, nums[-1])


def _numbering_ledgers(spec, text):
    """现稿引用的编号 ↔ 镜头参考栏实际挂上的编号（同一套解析口径）。"""
    from end.board_shots import parse_reference_numbers

    draft = str(text or "").strip() or str((spec or {}).get("feed") or "")
    if not draft:
        return {}, {}
    return parse_reference_numbers(draft), _mounted_reference_numbers(spec)


# 账上那句「提示词引用 X（本单元 media 只有 N 个槽）」里被点名的编号（R1 越界那一类）。
_OVER_RANGE = re.compile(r"提示词引用\s+([^（\n]+)")
_REF_TITLE = re.compile(r"「[^」]*」")
_REF_TOKEN = re.compile(r"(视频|音频|图)[ \t]*([0-9]{1,3})")
# 记账处已过期时改用的码：**不登记进 GATE_CODES**，于是走 ``packing_gate_lines`` 既有那条
# 「没登记的 code 出 WARN」的分级 —— 与 ``board_shots.REFERENCE_ORDER_HINT_CODE`` 同一手法，
# 不在这里新造第三种 severity。
STALE_BOOK_CODE = "PACK-BOOK-STALE"


def _record_named_numbers(entry):
    """账里点名的编号（只在越界／未挂那一类说得准）。别的形状（顺序分叉、跨类连号）返回空。"""
    message = str(entry.get("message") or "")
    # 「图9「游戏界面视角·无时间（母版）」、图10…」：资产标题自己带全角括号，先摘掉「…」，
    # 否则 ``_OVER_RANGE`` 那句「截到第一个（为止」会停在第 1 个标题里，只读出 图9。
    # 后果不是少说一句：``_book_entry_is_stale`` 拿残号复核，把 图9（已挂上）当成"账已过期"，
    # 于是真该拦的 图10 被降级成 WARN 放行（实测 tests/test_gate_consume 那条真事故形状）。
    match = _OVER_RANGE.search(_REF_TITLE.sub("", message))
    if not match:
        return []
    return [(cls, int(digits)) for cls, digits in _REF_TOKEN.findall(match.group(1))]


def _book_entry_is_stale(entry, spec, text):
    """账说的那几个编号，现稿已经不引了 / 镜头已经挂上了 → 这本账过期。

    记账处（``apply_feed_binding``）在 ``store_stage`` 时刷新，而封装自审环每一轮都拿同一本账
    拦当前的稿：模型把 图10 从引用行删掉之后，账还是旧的。拿过期的账拦人 = 把返修环空点到
    预算耗尽（白花模型调用），所以这里用**现稿 + 现镜头行**复核一遍。复核不了（账里没点名
    编号）就照账拦——宁可拦，不放过。
    """
    named = _record_named_numbers(entry)
    if not named:
        return False
    cited, mounted = _numbering_ledgers(spec, text)
    for cls, number in named:
        if number in (cited.get(cls) or []):
            if number not in (mounted.get(cls) or []):
                return False                 # 还在稿上、也还没挂 → 账成立
        # 已经不引了 → 这一条不构成拦人的理由，继续看下一个
    return True


def _stale_book_failure(entry, numbers):
    """过期的账降级成可见的 WARN：说清是哪几个编号、怎么销账。"""
    from extensibility import Failure

    scope = str(entry.get("scope") or "").strip()
    named = "、".join("%s%d" % (cls, number) for cls, number in numbers[:5])
    return Failure(str(entry.get("owner") or "").strip(), STALE_BOOK_CODE,
                   "看板编号账已过时（%s 已不在稿面引用里、或镜头已经挂上它），本次不拦人"
                   % (named or "该格"),
                   scope=scope,
                   fix_hint="下一次 store 会重跑看板对账自动销账；不用为这条改稿。")


def _packing_cell_hint(entry, spec, text):
    """把账上那句「编号不对 / 时长越窗」落到具体那一格的改法。

    落点是从现稿与看板行**重算**出来的（``spec["shots"]`` 的参考栏 ↔ 稿面引用的编号），
    不靠复述 message 文案：账写得多粗都不影响这里点得到名。改不动 ``end/board_shots.py``
    （并行 agent 名下），所以补一句落在组装层。算不出落点就返回空串——宁可少说一句，
    不编一句把人往错格子里指。
    """
    source = str(entry.get("source") or "").strip()
    code = str(entry.get("code") or "").strip()
    message = str(entry.get("message") or "").strip()
    scope = str(entry.get("scope") or "").strip()
    if code in DURATION_CODES or source in ("intake", "board"):
        where = scope or ("旁白占位" if source == "intake" else "越窗的那一镜")
        if source == "intake":
            return ("落点：%s 的秒数是旁白量换算出来的——回 P3 分镜把这条旁白压短或另起一镜，"
                    "intake 与封装层都不替你压数。" % where)
        return ("落点：%s 的时长格越了本路线单段窗——回 P3 分镜把这一镜拆短或压旁白，"
                "封装层不替你改秒数。" % where)
    if source not in ("board_numbering", "submit_media"):
        return ""
    # 编号类账（未挂 / 被截断 / 不在图册 / 顺序分叉 / 跨类连号）的**落点句已经在生产层**
    # （`end/board_shots.py` 的三条话术 + `REFERENCE_NOT_FIXED_BY_RENUMBER` 尾句）。
    # 组装层从前替它补一句，现在同一句会在简报里出现两遍——重复不是冗余安全，
    # 是两处措辞从此各改各的，迟早分叉。所以这里只留时长类（生产层没写落点的那些）。
    return ""


def _reference_class(message):
    """编号账里说的是**哪一类素材**（图 / 视频 / 音频），用作去重键的一部分。

    为什么按类而不是按措辞：同一单元里「图类未挂」与「视频类未挂」是两个不同的问题，
    共用 `(code, scope)` 会把第二条吞掉（漏报比误报更糟）。
    而**同一个问题被两处用不同措辞记下时必须仍只留一条**——所以键取"类"，不取 message 前缀：
    我第一版用 `REFERENCE_*_MARK` 前缀当键，立刻把
    `test_c_two_sources_naming_the_same_cell_yield_one_fail` 打成两条，
    那正是"按措辞去重"的反面教材。

    认不出类 → 空串（时长类、跨类连号、顺序分叉仍按 `(code, scope)` 去重，与改前相同）。
    """
    text = str(message or "")
    for cls in ("图", "视频", "音频"):
        if re.search(r"%s\s*\d" % cls, text):
            return cls
    return ""


def consume_packing_failures(spec, text=""):
    """账 → ``[Failure]``（补落点句、过一遍现稿复核、按 ``(code, scope)`` 去重，保持先来后到）。

    返回的是 ``packing_gate_lines`` 吃得下的形状，分级完全交给它，这里不判 FAIL／WARN。
    """
    from extensibility import Failure

    if isinstance(spec, list):                   # 调用方直接交账（条目列表，不是整份 spec）
        spec = {PACKING_FAILURES_KEY: spec}
    seen = set()
    failures = []
    for entry in packing_failure_records(spec):
        owner = str(entry.get("owner") or "").strip()
        code = str(entry.get("code") or "").strip()
        message = str(entry.get("message") or "").strip()
        scope = str(entry.get("scope") or "").strip()
        hint = str(entry.get("fix_hint") or "").strip()
        if not message:
            continue
        try:
            if str(entry.get("source") or "").strip() in ("board_numbering", "submit_media") \
                    and _book_entry_is_stale(entry, spec, text):
                fresh = _stale_book_failure(entry, _record_named_numbers(entry))
            else:
                fresh = Failure(owner, code, message, scope=scope,
                                fix_hint=" ".join(x for x in (hint, _packing_cell_hint(entry, spec, text))
                                                  if x))
        except Exception:                        # noqa: BLE001 落点算不出不能让闸门崩
            fresh = Failure(owner, code, message, scope=scope, fix_hint=hint)
        # 去重键必须是 `(code, scope, 类标记)`：同一单元里「图类未挂」与「视频类未挂」
        # 是**两个不同的问题**，共用 (code, scope) 会把第二条吞掉——那等于漏报，
        # 而漏报的闸门比响错的闸门更糟。
        # 同类同格跨来源/跨轮仍只留一条（幂等）：类取自"这条说的是图/视频/音频哪一类"，
        # 与措辞、与是谁记的账无关。
        key = (fresh.code, scope, _reference_class(fresh.message))
        if key in seen:                          # 同一格、同一类记过两次 → 只留一条
            continue
        seen.add(key)
        failures.append(fresh)
    return failures


def _gate_line_head(line):
    """机检行的「头」= 到第一个全角冒号为止（``[-] FAIL: [code] owner=x scope``）。

    同一头的两行说的是同一格，差的可能只是修订文案——多轮机检里不许各留一条。
    """
    return str(line or "").split("：", 1)[0].strip()


def with_packing_failure_records(result, spec, text=""):
    """把 ``spec["packing_failures"]`` 的账并进 ``(code, report)``；老项目逐字不变。

    去重两道：条目级 ``(code, scope)``（``consume_packing_failures`` 里），行级机检头
    （与报告里已印过的比）——所以同一份账连过两轮、或 CLI 自己已经印过同一格，都不会再累加。
    """
    code, report = result
    failures = consume_packing_failures(spec, text=text)
    if not failures:
        return code, report
    body = str(report or "")
    fresh = []
    for failure in failures:
        if failure.message and failure.message in body:
            continue                             # 同一句话已经在报告里（CLI 自己印的也算）
        fresh.append(failure)
    if not fresh:
        return code, report
    lines = [line for line in packing_gate_lines(fresh)
             if _gate_line_head(line) not in {_gate_line_head(other)
                                              for other in body.splitlines()}]
    return merge_gate_lines((code, report), lines)


def load_project_spec(path, spec=None):
    """显式 ``spec`` 优先；否则从机检文件的位置回推项目 ``spec.json``。

    ``check_feed`` 现网的调用点有一半只传路径（``end/stage_gates.py`` 的 feed 门、
    ``end/server.py`` 的规则复检），这里不让消费点依赖调用方记得传账本：
    ``<项目>/_内部_/feed.md`` → ``<项目>/spec.json``。读不到 / 不是 dict → ``{}``，
    与「老项目没有这个键」走同一条路径。``spec`` 直接给条目列表时也认（包一层同名的键）。
    """
    if isinstance(spec, list):
        return {PACKING_FAILURES_KEY: spec}
    if isinstance(spec, dict):
        return spec
    if spec is not None:
        return {}
    folder = Path(path).resolve().parent
    for candidate in (folder / "spec.json", folder.parent / "spec.json"):
        if not candidate.is_file():
            continue
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}
    return {}


# 台词栏 / 对白栏的栏名：用来界定"哪几行算台词"。
# 钩子行**不是**栏名，所以它落在台词栏里时会被当成台词——这正是要拦的形状。
_DIALOGUE_FIELD_HEAD = re.compile(r"^台词\s*[:：]")
_SPEAKER_COLON = re.compile(r"^([^：:]{1,16})(?:（[^）]{0,24}）)?[：:](.+)$")


def structural_speaker_offenders(lines):
    """候选台词行里「把结构标记当说话人」的那些 → ``[(speaker, line)]``。

    纯函数、不碰盘。判定只认 **speaker 位**：行首到第一个冒号前那一段。
    「钩子：…」在台词栏里 → 拦；钩子写在钩子栏（不在台词栏里）→ 不归这一格管。
    """
    from extensibility import is_structural_speaker

    out = []
    for raw in lines or []:
        text = str(raw or "").strip()
        if not text:
            continue
        match = _SPEAKER_COLON.match(text)
        if not match:
            continue
        speaker = match.group(1).strip()
        if is_structural_speaker(speaker):
            out.append((speaker, match.group(2).strip()))
    return out


def feed_dialogue_lines(text):
    """封装稿台词栏里的行（到下一个栏名为止）。"""
    out = []
    inside = False
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if _DIALOGUE_FIELD_HEAD.match(stripped):
            inside = True
            continue
        if inside and is_feed_section(stripped):
            break
        if inside:
            out.append(stripped)
    return out


def storyboard_dialogue_lines(text):
    """分镜里每一镜 ``对白：`` 栏的值。"""
    out = []
    for line in str(text or "").splitlines():
        match = re.match(r"^\s*对白\s*[:：]\s*(.+)$", line)
        if match:
            out.append(match.group(1).strip())
    return out


def structural_speaker_report(offenders, where):
    """把违规行写成机检 FAIL 文本；没有违规 → 空串（调用方据此决定拦不拦）。

    修订文案必须**只说真话**：分镜格式里没有「钩子」栏（那是另一刀才加的），
    封装稿也不需要钩子行（钩子在剧本层 P1 由 EXT-HOOK-01 校验）。
    早先我写的"写进钩子栏"会把模型指到一个不存在的字段上 —— 它照做找不到栏、
    下一轮还是同样的 FAIL，于是白烧返修轮次。提示词不许承诺还不存在的字段。
    """
    if not offenders:
        return ""
    lines = []
    for speaker, line in offenders[:6]:
        lines.append(
            "[-] FAIL: [EXT-HOOK-02] owner=script %s：「%s：%s」" % (where, speaker, line[:40]))
        lines.append(
            "  「%s」是结构标记，不是角色，不能当说话人。这一行会被渲染成"
            "「%s在画内开口，口型只跟这一句…」，成片里就成了一段凭空冒出来的旁白。" % (speaker, speaker))
        if where.startswith("分镜"):
            lines.append(
                "  修订：钩子不是分镜的交付物（它在剧本层已由 EXT-HOOK-01 校验），"
                "把这一行从对白栏删掉；要让它出声，就改写成「<角色名>：<台词原文>」。")
        else:
            lines.append(
                "  修订：封装稿不需要钩子行（钩子在剧本层已校验），把这一行从台词栏删掉；"
                "要让它出声，就改写成「<角色名>：<台词原文>」。")
    if len(offenders) > 6:
        lines.append("  …共 %d 处" % len(offenders))
    return "\n".join(lines)


def consume_recorded_failures(result, path, spec=None, text=None):
    """机检出口的统一消费点：``(code, report)`` + 项目目录 → 并上已记账的失败。

    账为空 / 键不存在 → **原样返回** ``(code, report)``，不重新排版报告。
    """
    records = load_project_spec(path, spec)
    if not packing_failure_records(records):
        return result
    if text is None:
        try:
            text = Path(path).read_text(encoding="utf-8")
        except OSError:
            text = ""
    return with_packing_failure_records(result, records, text=text)


def _prepare_h3_feed(path, text, model=None, failures=None):
    """A bare subject_definitions line is still an H3 feed. Give it a colon before checking.

    ``summary`` and ``retention_analysis`` are removed here so a draft that still
    has them is cleaned instead of failing only because those extra fields exist.

    P2 挂载：``report`` 交出去、``failures`` 收回来——越界单元的结构化失败从此出得了这个函数，
    由调用方并进机检报告。``model`` 只是路线身份，上限由路线包给（不传就是默认格，与旧口径一致）。
    """
    if "subject_definitions" not in str(text or ""):
        return text
    from end.stage_runner import normalize_h3_shot_cuts, render_feed_text, strip_omitted_h3_sections

    rendered = strip_omitted_h3_sections(normalize_h3_shot_cuts(
        render_feed_text(text), locks=route_locks_for(model), report=failures
    ))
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


def _check_feed_cli(path, model, mode, track):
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
            noise_code, noise_report = run_script(
                GATE_CHECK,
                [str(path), "--model", legacy_model_flag(model)] + pack_args(model, with_window=False),
            )
            if noise_code != 0:
                return noise_code, noise_report
            return 0, ""
        gate_failures = []
        text = _prepare_h3_feed(path, text, model=model, failures=gate_failures)
        structure = h3_structure_report(text)
        if structure:
            return with_packing_gate_lines((1, structure), gate_failures)
        from end.prompt_gate import feed_unit_mismatch

        mismatch = feed_unit_mismatch(text)
        if mismatch:
            return with_packing_gate_lines((1, mismatch), gate_failures)
        code, report = check_prompt(path, model, track or "1", failures=gate_failures)
        return with_packing_gate_lines(_drop_hidden_c31(code, report), gate_failures)
    return check_gate(path, model, mode)


def check_feed(path, model, mode, track, spec=None):
    """P4 封装机检。``(code, report)``，``code != 0`` 就拦住出片。

    在 CLI／四道门之外，这一层还**消费已记账的结构化失败**（``spec["packing_failures"]``：
    intake / board / board_numbering / submit_media 四本账）。``spec`` 不传时从机检文件的位置
    回推 ``<项目>/spec.json``——现网调用点有一半只传路径，消费点不能建在「调用方记得传账本」上。
    没有这本账（老项目 / 空账）→ 与改名前逐字相同。
    """
    result = consume_recorded_failures(_check_feed_cli(path, model, mode, track), path, spec=spec)
    code, text = result
    try:
        feed_text = Path(path).read_text(encoding="utf-8")
    except OSError:
        feed_text = ""
    report = structural_speaker_report(
        structural_speaker_offenders(feed_dialogue_lines(feed_text)), "封装稿台词栏")
    if not report:
        return result
    return 1, (text + "\n" + report) if text else report


def check_prompt(path, model, track, failures=None):
    text = ""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        text = ""
    if uses_wan_shell(model) and "subject_definitions" in text:
        text = _prepare_h3_feed(path, text, model=model, failures=failures)
    # The stored h3 lock follows the Wan 3.0 video path (cc9f410): H-series
    # structure checks with the Wan 2-30s window. MiniMax's official 4-15s
    # stays on --model h3 in the standalone validator only.
    # 两条都换成路线包事实：--model 是老 CLI 的拼法（validator.key 映射），
    # 时长窗与图上限以 --pack/--min-seconds/--max-seconds/--max-refs 追加。
    validator_model = validator_cli_model(model)
    args = [str(path), "--model", validator_model, "--track", str(track or "1")]
    args += pack_args(model)          # --pack / --min-seconds / --max-seconds / --max-refs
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
