# -*- coding: utf-8 -*-
"""
gate_check.py · 六道闸门校验器（判定口径修正 · 闸门6 扩展素材形态）
用法：python gate_check.py <投喂稿.md> [--model 2.5|2.0|h3] [--assets N] [--mode M0|M1|M2|auto] [--tol 0.8]
      [--pack <路线包id>] [--max-refs N] [--char-soft N --char-hard N]（P2：判据真源在 config/route_packs.json，--model 仍是兼容面）
设计依据：sd-feed-engine/references/feed-mode-and-gates.md §二（六道闸门）
定位：人工前置闸门的机器化兜底，与总控 scripts/validate_prompt.py（C1~C26＋增量主码 C27~C30 机检）互补。

修正（2026-10-08 · 用户实测反馈）：
  旧版闸门2 用「标准档中值 (need_fast+need_slow)/2」判定念不念得完，
  等于假设演员只能按 4~4.5 字/秒念 → 把大量能快念完的台词误判成"念不完"，
  进而误触发"精简台词"。
  现改为：**判定基准 = 最快档 6 字/秒**（`字数÷6 + 停顿`）。
    镜长 ≥ 该值 → 一定念得完，合规，不得判超载；
    只有连 6 字/秒 都塞不进 → 才是真念不完（WARN）。
    介于两者之间（最快能过、标准档不够）→ 仅 INFO「需快念」，非缺陷、不触发精简。
  语速档只由"节奏维"语气词决定；音质/力度词（压着嗓子/嘶哑/沉声）不必然慢。

闸门 6 扩展（素材形态一致性 · 权威 = 总控 references/asset-delivery-modes.md）：
  本包**不持有图**——图由用户在外部平台生成并持有。素材形态三档 M0/M1/M2（默认 M1）。
  闸门 6 = 6A 编号一致性 + 6B 素材形态一致性：
    未声明形态 → WARN；M0 稿内出现图号 → FAIL（形态违约）；
    M1 有图号但无《素材接线单》→ WARN；稿内图号 ∉ 接线单图号 → FAIL；
    出现"已核验/核对一致"类断言而形态非 M2 → FAIL（虚假核验）。

S4 之三（编号口径 + 字数预算同源）：
  闸门 3 字数：软/硬上限改从**路线包**读（``limits.char_budget``，一包两档时按
    ``limits.char_variants[档]`` 收窄），与正文槽 {{char_soft}}/{{char_hard}} 同一份数据；
    包读不到时**照旧兜老分档但必发 WARN**（不再静默用与包无关的常数）。
  闸门 6A·补 编号按类分别计数：图 / 视频 / 音频三类各自从 1 起、顺序 = 接线单行序 = media 数组序；
    跨类连号（"图5、视频6"）与越出接线单行数的编号 → FAIL，提及序倒挂 → WARN。
    权威 = short-drama-director/references/happywan-adapter.md §一（万相同规则：§三.8）。
    提交侧的真账（media 数组 ↔ 编号）在 end/board_shots.py:audit_reference_numbering，
    本脚本只判稿面（AI → end 是跨层 import 禁区，规则两处各写一份并互相点名）。
"""
import re, sys, io, os, argparse

if __name__ == '__main__' and hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

# ---------- 语速表 ----------
# 只有"节奏维"词才真正决定语速档；"压着嗓子/嘶哑/沉声"是音质力度描述，不必然慢。
SPEED_BANDS = [
    (r'耳语|气声|一字一顿|一字一停|一字一句|拖长|断续|哽咽|抽气', 2.5, 3.5, '慢速重音（节奏维慢）'),
    (r'低语|低声|压抑|嘶哑|沉声|沉冷|宣判|喃喃|放缓', 3.5, 4.5, '偏慢'),
    (r'争吵|吼|喊|嚷|咆哮|抢话|慌乱|急促|连珠|语速快', 5.0, 6.0, '快速/争吵/抢话'),
]
SPEED_DEFAULT = (3.5, 6.0, '标准~高速（判定按 6 字/秒）')

PAUSE = [('，', 0.2), ('、', 0.2), ('。', 0.4), ('？', 0.4), ('！', 0.4), ('…', 0.8), ('——', 0.6)]

# ---------- 闸门5 单组图片上限（★2026-10-17 分档修复）----------
# 病根：原实现写死 `if len(figs) > 9`，**不读 --model**，与文档闸门5（H3≤9 / 2.5≤30 / 2.0 单图）
# 脱节 → 双向误判：2.5 挂 10~30 张被误杀（文档允许 30），2.0 挂 2~9 张被漏放。
# 2.0 取值依据：官方参考图槽为「单参考图锁形象、无首尾帧」，但粉丝实测（2026-10-17）
#   平台侧多锚点上传 3~4 张资产图可跑通 → 机检暂取保守值 9，避免既压死实测工作流又放过滥用。
# 权威 = sd-feed-engine/references/feed-mode-and-gates.md 闸门5 与
#        short-drama-director/references/asset-delivery-modes.md 数量上限段。
# P2 判据迁移：真源已是 config/route_packs.json（--pack / --max-refs），本表只作
#   「调用方没给路线包事实」时的兼容兜底——单文件分发、老脚本调用都靠它，值与今天一致。
IMG_LIMIT_BY_MODEL = {'2.5': 30, '2.0': 9, 'h3': 9, 'jimeng': 9}
IMG_LIMIT_DEFAULT = 9

# ---------- 闸门3 字数预算的老分档（★S4之三 起只作「包读不到」时的显式兜底）----------
# 与旧实现逐位一致：2.5 档 2600/3000，其余 1900/2000（= base 包 slots.char_soft/char_hard）。
# 命中这里**必须发 WARN**（见 char_budget 的来源位）：正文那两格是包给的，兜底数字跟包无关，
# 静默用它就等于让「提示词说 2800、机检按 2600 判」这个病根换个地方继续活着。
CHAR_BUDGET_BY_MODEL = {'2.5': (2600, 3000)}
CHAR_BUDGET_LEGACY = (1900, 2000)

# ---------- 路线包事实（P2：判据从模型名搬到 config/route_packs.json）----------
# 优先级：--img-limit（人工覆盖）> --max-refs（调用方直接给的事实）> --pack 的 limits
# > 上面那张老模型表。红线：CLI 不能因为调用方没传 --pack 就变严或变松。
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), *(['..'] * 5)))


def _pack_resolver():
    """根级 pack_resolver；脱离仓库单文件分发时返回 None（→ 走老表，不炸）。"""
    try:
        if REPO_ROOT not in sys.path:
            sys.path.insert(0, REPO_ROOT)
        import pack_resolver
        return pack_resolver
    except Exception:                      # noqa: BLE001  没有包数据 = 兼容面
        return None


def pack_data(pack_id):
    """``--pack`` → ``(caps, limits)``。没给 / 读不到 / 未知包 → ``({}, {})``。"""
    pr = _pack_resolver() if pack_id else None
    if pr is None:
        return {}, {}
    try:
        pack = pr.resolve_pack(str(pack_id))
    except Exception:                      # noqa: BLE001  坏数据不能让机检崩
        return {}, {}
    return dict(pack.caps or {}), dict(pack.limits or {})


def pack_shell(pack_id):
    """该路线的产出壳（wan7 / h3_en4 / seedance7）。读不到 → ''（调用方退回老判据）。"""
    return str((pack_data(pack_id)[0] or {}).get('shell') or '')


def _as_number(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return int(number) if number.is_integer() else number


def resolve_pack_id(pack='', model=''):
    """路线身份：显式 `--pack` 优先，其次把旧锁值经 `alias_of` 翻成包 id。

    为什么必须有这一格：`img_limit` / `char_budget` 过去**只在给了 --pack 时**才读包，
    于是 `--model h3` 这条老拼法悄悄用一套与包无关的旧表数字，而 `--pack wan3-30` 读包。
    两条拼法本该等价（`alias_of` 就是为这件事存在的），差别只让等价测试红、并逼我们
    给老拼法加一条「未与包同源」的 WARN —— 那是把接线缺口当成用户的工作。
    翻不出包（未知锁值 / 单文件分发没有包数据）→ 空串，调用方照旧走兼容面。
    """
    given = str(pack or '').strip()
    if given:
        return given
    pr = _pack_resolver()
    if pr is None:
        return ''
    try:
        return str(pr.pack_for_locks({'model': str(model or '').strip()}) or '').strip()
    except Exception:                      # noqa: BLE001  认不出就当没包
        return ''


def pack_ref_image_max(pack_id, model=''):
    """路线包图上限：``limits.ref.image``；seedance 是「一包两档」，旧锁值命中
    ``limits.ref_image_variants`` 时按变体收窄（不查变体会把 2.5 的 30 张收紧成 9 张）。"""
    _caps, limits = pack_data(pack_id)
    if not limits:
        return None
    variants = limits.get('ref_image_variants')
    if isinstance(variants, dict) and str(model) in variants:
        value = _as_number(variants.get(str(model)))
        if value is not None:
            return value
    ref = limits.get('ref')
    return _as_number(ref.get('image')) if isinstance(ref, dict) else None


def img_limit(model, override=0, max_refs=None, pack=''):
    """闸门5 上限解算：覆盖 > 事实参数 --max-refs > 路线包 > 老模型分档表。"""
    if override:
        return override
    direct = _as_number(max_refs)
    if direct is not None:
        return direct
    resolved = resolve_pack_id(pack, model)
    from_pack = pack_ref_image_max(resolved, model) if resolved else None
    if from_pack is not None:
        return from_pack
    return IMG_LIMIT_BY_MODEL.get(model, IMG_LIMIT_DEFAULT)


def img_gate_check(nfig, model, override=0, max_refs=None, pack=''):
    """闸门5 判定：返回 (是否超限, 上限)。★2026-10-17 抽出为纯函数，供 self-test 双向验证。"""
    lim = img_limit(model, override, max_refs, pack)
    return (nfig > lim, lim)


# ---------- 闸门3 字数预算（★S4之三：判据从 model 名搬回路线包 limits.char_budget）----------
# 病根：旧实现把数字写死在代码里——`w_soft, w_hard = (2600, 3000) if model == '2.5' else (1900, 2000)`。
# 上一轮 P2.5 已把正文槽化成 `{{char_soft}}`/`{{char_hard}}`
# （feed-mode-and-gates.md:46、sd-feed-engine/SKILL.md:97、
#   short-drama-director/references/prompt-feeding-checklist.md:82、
#   sd-qc-engine/references/machine-check-manual.md:56），
# 但机检自己没消费那两个槽 → 「提示词说 2800、机检按 2600 判」，两条路线共用一组老数字。
# 同源契约写在 feed-mode-and-gates.md:110：「同源数据 = 路线包 limits.char_budget …
# 机检同步：gate_check.py 闸门3 读同一份包数据」。这里就是那句「机检同步」落地。
# 注意**不读 resolve_slots**：槽值来自 manifest 的 default（1900/2000），拿它当路线事实会把
# 长提示词路线（happywan-45 = 2800/3000）压回出厂档；limits 才是数据侧的单源。
def _as_budget(value):
    """``[2800, 3000]`` → ``(2800, 3000)``；形状/数值不合（缺位、倒挂、非数）→ ``None``。"""
    if isinstance(value, (list, tuple)) and len(value) == 2:
        soft, hard = _as_number(value[0]), _as_number(value[1])
        if soft is not None and hard is not None and 0 < soft <= hard:
            return int(soft), int(hard)
    return None


def pack_char_budget(pack_id, model=''):
    """路线包 → ``((soft, hard) | None, 原因)``。原因 ∈ ``{'', 'no-data', 'no-key'}``。

    ``limits.char_budget = [软, 硬]``；seedance 那种「一包两档」再按 ``limits.char_variants[档]``
    收窄——与 ``pack_ref_image_max`` 查 ``ref_image_variants`` 同一手法（不查变体会把 2.5 的
    2600/3000 压成 base 的 1900/2000，或反之）。
    """
    _caps, limits = pack_data(pack_id)
    if not limits:
        return None, 'no-data'
    variants = limits.get('char_variants')
    budget = None
    if isinstance(variants, dict) and str(model) in variants:
        budget = _as_budget(variants.get(str(model)))
    if budget is None:
        budget = _as_budget(limits.get('char_budget'))
    return (budget, '') if budget else (None, 'no-key')


def char_budget(model='', pack='', soft_override=None, hard_override=None):
    """闸门3 预算解算：显式覆盖 > 路线包 ``limits.char_budget`` > 老 model 分档表。

    返回 ``(soft, hard, 来源)``，来源 ∈ ``{'override', 'pack', 'no-key', 'no-data'}``。
    **兜老值必须让调用方看得见**（来源不是 'pack'/'override' 就发 WARN）——红线与闸门5 同一条：
    CLI 不能因为调用方没传 --pack 就悄悄变严或变松，但也不能悄悄用一套跟包无关的数字。
    """
    from_pack, reason = (None, 'no-data')
    resolved = resolve_pack_id(pack, model)
    if resolved:
        from_pack, reason = pack_char_budget(resolved, model)
    legacy = CHAR_BUDGET_BY_MODEL.get(str(model), CHAR_BUDGET_LEGACY)
    soft, hard = _as_number(soft_override), _as_number(hard_override)
    if soft is not None or hard is not None:
        base = from_pack or legacy
        got = (int(soft) if soft else base[0], int(hard) if hard else base[1])
        return got[0], max(got[0], got[1]), 'override'
    if from_pack:
        return from_pack[0], from_pack[1], 'pack'
    return legacy[0], legacy[1], reason or 'no-data'


def parse_units(text):
    """切分封装单元，返回 [(标题, 代码框正文)]，兼容 ## 【封装单元...】 / 旧稿投喂单元标题 / ### 段N... / ### 第N段... / 代码框内含【画幅风格】"""
    unit_hdr_re = re.compile(
        r'^(?:##\s*【(?:封装单元|投喂单元)[^\n]*|###+\s*(?:第\s*\d+\s*段|段\s*\d+)[^\n]*)',
        re.M,
    )
    matches = list(unit_hdr_re.finditer(text))
    units = []
    if matches:
        for i, m in enumerate(matches):
            title = m.group(0).lstrip('#').strip()
            start = m.end()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            chunk = text[start:end]
            fm = re.search(r'```(?:text|prompt)?\s*\n(.*?)```', chunk, re.S)
            if fm and '【画幅风格】' in fm.group(1):
                units.append((title, fm.group(1)))
            elif '【画幅风格】' in chunk and '【时间轴分镜】' in chunk:
                units.append((title, chunk.strip()))
            elif re.search(r'【\s*(?:subject_definitions|scene_description|camera)\s*】', chunk):
                units.append((title, chunk.strip()))
    if not units:
        # 兜底：直接扫描所有包含【画幅风格】与【时间轴分镜】的代码框或段落
        for idx, fm in enumerate(re.finditer(r'```(?:text|prompt)?\s*\n(.*?)```', text, re.S), 1):
            if '【画幅风格】' in fm.group(1) and '【时间轴分镜】' in fm.group(1):
                units.append((f'段{idx}', fm.group(1)))
    return units


# 兼容三形态时码（MM:SS-MM:SS / Xs-Ys / N-N秒）与全半角【镜头N】及「镜号在前/时码在前」双语序
GC_TIME_RE = re.compile(
    r'(\d{1,2}):(\d{2})(?:[.:](\d{1,2}))?\s*[-~～→]\s*(\d{1,2}):(\d{2})(?:[.:](\d{1,2}))?'
    r'|(\d+(?:\.\d+)?)\s*s\s*[-~～→]\s*(\d+(?:\.\d+)?)\s*s'
    r'|(?:\A|(?<=[\s\[【\]】]))\s*([0-9]|[1-5]\d)(?:\.\d+)?\s*[-~～→]\s*([0-9]|[1-5]\d)(?:\.\d+)?秒',
    re.I)
GC_SHOT_NO_RE = re.compile(r'[\[【]?\s*镜头\s*(\d+)\s*[\]】]?')


def frac_to_sec(frac):
    """秒的小数位 → 秒值（★2026-10-14 Agent 修复：统一小数秒口径）。

    `5`→0.5 · `50`→0.5 · `05`→0.05 —— **按位数换算，不写死 ÷100**。
    原实现写 `fr / 100.0`，把 1 位小数 `.5` 算成 0.05：`00:03.5` → 3.05s。
    闸门 2（字数÷6 对镜长）靠这里的秒值判定，口径错会让边缘稿误放行/误拦截。
    本口径须与总控 `scripts/sd_core.frac_to_sec`、`validate_prompt._frac_to_sec` 三处一致。
    """
    if not frac:
        return 0.0
    return int(frac) / (10 ** len(frac))


def parse_shots(body):
    """解析镜行，返回 [(镜号, 起秒, 止秒, 全行)]，兼容 MM:SS(.s) / Xs-Ys / N-N秒 与全半角镜号。"""
    shots = []
    auto_no = 0
    for line in body.splitlines():
        tm = GC_TIME_RE.search(line)
        if not tm:
            continue
        if tm.group(1) is not None:
            s = int(tm.group(1)) * 60 + int(tm.group(2)) + frac_to_sec(tm.group(3))
            e = int(tm.group(4)) * 60 + int(tm.group(5)) + frac_to_sec(tm.group(6))
        elif tm.group(7) is not None:
            s, e = float(tm.group(7)), float(tm.group(8))
        else:
            s, e = float(tm.group(9)), float(tm.group(10))
        sm = GC_SHOT_NO_RE.search(line)
        auto_no += 1
        no = int(sm.group(1)) if sm else auto_no
        shots.append((no, s, e, line))
    return shots


def parse_lines(body):
    """解析台词，返回 [(角色, 语气, 台词, 全行)]"""
    out = []
    # 修正：引号定界改非贪婪 `(.*?)"】` —— 台词内嵌引号（如「先认一句"我做得够好了"」）
    # 会把旧的 `[^"]*` 截断或整句漏检（静默失检）。新式以「"】」为唯一收尾锚点。
    pattern = r'【([^【】（(:：\n]+?)(?:[（(]([^）)\n]*)[）)])?\s*[:：]\s*["“](.*?)["”]\s*】'
    for m in re.finditer(pattern, body):
        out.append((m.group(1).strip(), (m.group(2) or '').strip(), m.group(3), m.group(0)))
    return out


# ---------- 闸门 6B · 素材形态（权威 = 总控 references/asset-delivery-modes.md） ----------
MODE_DECL = re.compile(r'素材形态[：:]\s*[（(]?\s*(M[012])')
# ★审计补丁P1：放宽标题前缀——「## 五·补 A｜素材接线单」「### 素材接线单（M1 必备）」同为合规写法，
#   旧正则只认「## 素材接线单」开头，导致带章节序号的稿被判「未附接线单」（实测假告警）。
WIRING_HEAD = re.compile(r'^#{2,3}\s*[^\n]{0,12}素材接线单[^\n]*\n', re.M)
# "已核验/核对一致"类虚假核验断言（排除否定与禁止语境）
FAKE_VERIFY = re.compile(r'(?<![未不])已核验|(?<![未不])核对一致|(?<![未不])核验通过|已与《?资产图册》?一致')
NEG_CTX = re.compile(r'未|不|禁止|不得|没有|无核验|仅适用|非')


def split_wiring(text):
    """把整份交付拆成 (提示词正文, 接线单段)。接线单段不计入稿内图号判定。"""
    m = WIRING_HEAD.search(text)
    if not m:
        return text, ''
    rest = text[m.end():]
    nxt = re.search(r'^##\s', rest, re.M)
    end = m.end() + nxt.start() if nxt else len(text)
    return text[:m.start()] + text[end:], text[m.start():end]


def check_asset_mode(text, mode_arg, fails, warns):
    """闸门 6B：素材形态一致性。返回实际生效形态。"""
    decl = MODE_DECL.search(text)
    if mode_arg in (None, '', 'auto'):
        if decl:
            mode = decl.group(1)
        else:
            mode = 'M1'
            warns.append('闸门6B 未声明素材形态（首行应写「素材形态：M0/M1/M2」）——'
                         '形态未定，本次按默认 M1 判定；未声明不得交付')
    else:
        mode = mode_arg.upper()
        if not decl:
            warns.append(f'闸门6B 未声明素材形态，本次按命令行 --mode {mode} 判定——'
                         '交付稿首行仍须补声明')
        elif decl.group(1) != mode:
            warns.append(f'闸门6B 声明形态 {decl.group(1)} 与 --mode {mode} 不一致，'
                         f'按声明 {decl.group(1)} 判定——请核对')
            mode = decl.group(1)

    prompt_text, wiring_text = split_wiring(text)
    figs_prompt = sorted(set(int(x) for x in re.findall(r'图(\d+)', prompt_text)))
    figs_wiring = sorted(set(int(x) for x in re.findall(r'图(\d+)', wiring_text)))

    if mode == 'M0' and figs_prompt:
        fails.append(f'闸门6B 形态违约：声明 M0（纯提示词）却出现图号 {figs_prompt}'
                     '——图号槽位与 M0 互斥，须删净或改声明 M1')
    if mode == 'M1' and figs_prompt:
        if not wiring_text:
            warns.append(f'闸门6B 形态违约：M1 稿件引用图号 {figs_prompt} 但未附《素材接线单》'
                         '——接线单是 M1 交付必备件（§ 素材接线单）')
        else:
            oob = [f for f in figs_prompt if f not in figs_wiring]
            if oob:
                fails.append(f'闸门6B 稿内图号 {oob} 不在《素材接线单》内'
                             '——用户会去挂一张不存在的图')
            if '不控制' not in wiring_text:
                warns.append('闸门6B 接线单缺少「不控制什么」列/说明'
                             '——一张图被当多张用是主要污染源')
    if mode in ('M0', 'M1'):
        for i, line in enumerate(text.split('\n'), 1):
            if FAKE_VERIFY.search(line) and not NEG_CTX.search(line):
                fails.append(f'闸门6B 虚假核验断言（第 {i} 行，形态 {mode}）'
                             '——本包看不到图，不得声称已核验/与资产图册一致')
                break
    return mode


# ---------- 闸门 6A·补 · 素材编号按类分别计数（S4之三 · 权威 = happywan-adapter.md §一）----------
# 厂商口径：第 k 个 reference_image = 图k、第 k 个 reference_video = 视频k、第 k 个
# reference_audio = 音频k；**每类各自从 1 起、顺序与 media 数组一致、不跨类连号**
# （不存在"图5、视频6"）。这条判据在稿面上的落点就是《素材接线单》的行序
# （asset-mapping-and-rules.md §二 铁律 2「顺序写进接线单的排列」）。
# 为什么这里再写一遍：真源是提交侧的 media 数组，对账函数在 `end/board_shots.py`
# （`parse_reference_numbers` / `audit_reference_numbering`，那里才有 media 账）；
# 而 `AI → end` 是跨层 import 禁区（tests/import_contract.py + import_baseline.json 钉着），
# 所以规则两处各写一份、互相点名——与 `frac_to_sec` 三处同口径同一手法。
REF_NUM_RE = re.compile(r'(?<![意图试绘插补配截略拼])(视频|音频|图)[ \t]*([0-9]{1,3})')
REF_NUM_CLASSES = ('图', '视频', '音频')


def ref_numbers(text):
    """稿面 → ``{类: [编号…按首现序去重]}``。「意图/插图/配图」里的图不吃（前瞻守卫）。"""
    found = {}
    for cls, digits in REF_NUM_RE.findall(str(text or '')):
        try:
            number = int(digits)
        except (TypeError, ValueError):
            continue
        bucket = found.setdefault(cls, [])
        if number not in bucket:
            bucket.append(number)
    return found


def ref_numbering_failures(body, wiring='', ui=1, doc=''):
    """闸门 6A·补：编号按类分别计数。返回 ``(FAIL 文案 list, WARN 文案 list)``。

    * **跨类连号**（图1…图5 之后写 视频6）→ FAIL。判据收窄得很狠：只有当本类**整份文档里
      都没有 1 号**（既不在正文也不在接线单）、接线单也给不出那么多同类行时才报——
      「本单元只提 图3、另一单元提 图1」是正常切分，不是连号；
    * **越出接线单**（引用 图9 而单里 图 类只有 5 行）→ FAIL：用户会去挂一张不存在的图，
      厂商按 media 位置记编号，第 6 个槽指向的是别的东西；
    * **接线单自身**（图/视频/音频任一类的编号不是从 1 连号）→ FAIL：行序 = 挂载序 = 编号；
    * **正文提及序倒挂**（先说 图3 再说 图1）→ WARN：稿面能修，但media 序由接线单定，不必然错。
    """
    fails, warns = [], []
    body_nums = ref_numbers(body)
    table_nums = ref_numbers(wiring) if wiring else {}
    doc_nums = ref_numbers('\n'.join((str(doc or ''), str(wiring or ''), str(body or ''))))
    for cls in REF_NUM_CLASSES:
        seen = body_nums.get(cls) or []
        if not seen:
            continue
        others = [n for other, values in body_nums.items() if other != cls for n in values]
        rows = table_nums.get(cls) or []
        ceiling = max(rows) if rows else 0
        if (others and min(seen) == max(others) + 1 and (not ceiling or min(seen) > ceiling)
                and 1 not in (doc_nums.get(cls) or [])):
            fails.append(f'闸门6A 段{ui}：跨类连号 {"、".join("%s%d" % (cls, n) for n in seen[:5])}'
                         '——编号按类分别计数（第 1 个同类素材就是 %s1），不存在「图5、视频6」' % cls)
            continue
        if ceiling:
            over = [n for n in seen if n > ceiling]
            if over:
                fails.append(f'闸门6A 段{ui}：引用 {"、".join("%s%d" % (cls, n) for n in over[:5])} '
                             f'超出《素材接线单》该类的 {ceiling} 行——厂商按 media 位置记编号，'
                             '没有这一号')
                continue
        if len(seen) > 1 and any(b <= a for a, b in zip(seen, seen[1:])):
            warns.append(f'闸门6A 段{ui}：{"、".join("%s%d" % (cls, n) for n in seen[:8])} '
                         '的提及序与编号序不一致——顺序须与 media 数组一致（接线单行序）')
    for cls in REF_NUM_CLASSES:
        rows = sorted(set(table_nums.get(cls) or []))
        if rows and rows != list(range(1, len(rows) + 1)):
            fails.append(f'闸门6A 接线单 {cls} 类编号 {rows} 不从 1 连号'
                         '——行序 = 用户挂载顺序 = 厂商按位置记的编号，缺号/起跳都会错一位')
    return fails, warns


def speech_seconds(line, tone):
    """估算台词秒数 → (最快可行, 最慢舒适, 字数, lo, hi)
    need_fast = n/hi + pause  ← ★判定基准（V7.3.0：hi 通常 = 6 字/秒）
    need_slow = n/lo + pause  ← 舒适参考
    """
    lo, hi = SPEED_DEFAULT[0], SPEED_DEFAULT[1]
    for pat, a, b, _ in SPEED_BANDS:
        if re.search(pat, tone):
            lo, hi = a, b
            break
    n = len(re.findall(r'[\u4e00-\u9fff\w]', line))
    pause = sum(line.count(c) * p for c, p in PAUSE)
    return n / hi + pause, n / lo + pause, n, lo, hi


# ---------- 万相 3.0 封装稿噪声机检（issue #3 · 台词转义/重复/孤行无 + 空音效）----------
# 权威 = short-drama-director/references/wan-adapter.md §一（栏名必须保留，无内容写「无」）、
#        §二（无对白必须显式写「无台词」）。本段只判清晰违规，不动正常单行对白。
WAN_UNIT_HDR = re.compile(r'^##\s*【封装单元[^\n]*', re.M)
_WAN_FIELD_HDR = re.compile(
    r'^(总体描述|参考素材引用|分镜|台词|音效\s*/\s*BGM|风格\s*/\s*情绪|负向清单)\s*[:：][ \t]*(.*)$'
)
_WAN_ESCAPE = '\\"'
_WAN_SPEAKER_SPLIT = re.compile(r'^([^：:\n]{1,30})[:：]\s*(.*)$')
_WAN_VERBS = ('说道', '说', '道', '喊', '问', '答', '开口', '低语', '轻声', '喃喃')
_WAN_LABELS = ('情绪', '情节', '动作', '声音', '音效', '风格', '氛围', '表演', '提示', '音乐', 'BGM')
_WAN_QUOTE_STRIP = "\"“”' "


def parse_wan_units(text):
    """切分万相封装单元（## 【封装单元 N/M】 + 七栏正文），返回 [(标题, 正文)]。"""
    heads = list(WAN_UNIT_HDR.finditer(str(text or '')))
    units = []
    for index, match in enumerate(heads):
        end = heads[index + 1].start() if index + 1 < len(heads) else len(text)
        title = match.group(0).lstrip('#').strip()
        units.append((title, text[match.end():end]))
    return units


def _wan_field_bodies(body):
    """七栏正文 dict（栏名去空格归一：音效 / BGM → 音效/BGM）。"""
    fields = {}
    current = None
    buf = []
    for line in str(body or '').splitlines():
        match = _WAN_FIELD_HDR.match(line.strip())
        if match:
            if current is not None:
                fields[current] = '\n'.join(buf).strip()
            current = re.sub(r'\s+', '', match.group(1))
            buf = [match.group(2)] if match.group(2).strip() else []
        elif current is not None:
            buf.append(line)
    if current is not None:
        fields[current] = '\n'.join(buf).strip()
    return fields


def _wan_speaker_name(head):
    name = re.sub(r'[（(][^）)]*[）)]', '', str(head or '')).strip()
    for verb in _WAN_VERBS:
        if name.endswith(verb):
            name = name[:-len(verb)]
            break
    return name.strip()


def _wan_utterance_key(line):
    text = str(line or '').strip().replace(_WAN_ESCAPE, '"')
    match = _WAN_SPEAKER_SPLIT.match(text)
    if not match:
        return text.strip(_WAN_QUOTE_STRIP).strip()
    name = _wan_speaker_name(match.group(1))
    body = match.group(2).strip().strip(_WAN_QUOTE_STRIP).strip()
    if name:
        nested = re.match(r'^%s\s*(?:[（(][^）)]*[）)])?\s*[:：]\s*(.*)$' % re.escape(name), body)
        if nested:
            body = nested.group(1).strip().strip(_WAN_QUOTE_STRIP).strip()
    return body


def _wan_is_dialogue(line):
    text = str(line or '').strip()
    if not text or text in ('无', '无。', '无台词', '无对白'):
        return False
    match = _WAN_SPEAKER_SPLIT.match(text)
    if match:
        head = re.sub(r'[（(][^）)]*[）)]', '', match.group(1)).strip()
        if any(head.startswith(label) for label in _WAN_LABELS):
            return False
        return True
    return bool(re.search(r'["“]', text))


def wan_noise_failures(title, body, fails, warns):
    """台词转义残留/重复/孤行「无」→ FAIL；音效 / BGM 正文空 → WARN（应写「无」）。"""
    fields = _wan_field_bodies(body)
    lines = [l.strip() for l in fields.get('台词', '').splitlines() if l.strip()]
    if any(_WAN_ESCAPE in l for l in lines):
        fails.append('闸门W %s：台词行转义残留（\\"）——JSON 转义未清，须保留干净规范行' % title)
    keys = [_wan_utterance_key(l) for l in lines if _wan_is_dialogue(l)]
    dup = sorted({k for k in keys if k and keys.count(k) > 1})
    if dup:
        fails.append('闸门W %s：台词行重复（同一句出现多次）→ %s' % (title, dup[0][:30]))
    if any(_wan_is_dialogue(l) for l in lines) and any(l in ('无', '无。') for l in lines):
        fails.append('闸门W %s：台词栏孤行「无」与对白并存——空值残留，须删（无对白应写「无台词」）' % title)
    sound = fields.get('音效/BGM')
    if sound is not None and not sound.strip():
        warns.append('闸门W %s：音效 / BGM 栏正文空——栏名保留，无内容应写「无」（wan-adapter §一）' % title)


def self_test():
    """闸门自身解析自检（★2026-10-14 Agent 新增）。

    锁两类「静默失效」：① 小数秒解算（`.5` 曾被算成 0.05s）；② 投喂单元切分。
    这两类一旦失手，闸门会照打 PASS——假 PASS 比假 FAIL 危险一个量级。
    """
    ok = 0
    if frac_to_sec('5') != 0.5 or frac_to_sec('50') != 0.5 or frac_to_sec('05') != 0.05 \
       or frac_to_sec(None) != 0.0:
        print('FAIL self-test: frac_to_sec 位数换算错误（.5 应为 0.5s，.05 应为 0.05s）'); ok = 1
    sh = parse_shots('【时间轴分镜】\n'
                     '00:00-00:04 [镜头1] 中景。甲。\n'
                     '00:04-00:08 [镜头2] 近景。甲。\n'
                     '00:08-00:10.5 [镜头3] 特写。甲。\n'
                     '00:10.5-00:15 [镜头4] 全景。甲。')
    if len(sh) != 4:
        print(f'FAIL self-test: parse_shots 应解析 4 镜，实得 {len(sh)}（丢镜即本用例拦截目标）'); ok = 1
    elif abs(sh[2][2] - 10.5) > 1e-9 or abs(sh[3][1] - 10.5) > 1e-9:
        print(f'FAIL self-test: 00:10.5 应解为 10.5s（旧缺陷为 10.05s），实得 {sh[2][2]}'); ok = 1
    unit_md = ('## 【封装单元 1/1 · 段1】\n'
               '```text\n【画幅风格】16:9 横屏\n【时间轴分镜】\n'
               '00:00-00:04 [镜头1] 中景 · 平视 · 固定。甲开口。声音：无。台词：【甲：“你好。”】\n'
               '```\n')
    us = parse_units(unit_md)
    if len(us) != 1 or '【画幅风格】' not in us[0][1]:
        print(f'FAIL self-test: parse_units 应切出 1 个封装单元，实得 {len(us)}'); ok = 1
    legacy = parse_units(unit_md.replace('封装单元', '投喂单元'))
    if len(legacy) != 1:
        print(f'FAIL self-test: 旧标题仍应切开，实得 {len(legacy)}'); ok = 1
    # ★2026-10-17 闸门5 分档双向用例（原实现写死 >9，两向都会判错）
    #   误杀向：2.5 挂 12 张，文档允许 30 → 必须判合规（旧实现 FAIL）
    if img_gate_check(12, '2.5')[0]:
        print('FAIL self-test: 闸门5 在 model=2.5 挂 12 图应合规（上限 30），旧写死 9 会误杀'); ok = 1
    elif not img_gate_check(31, '2.5')[0]:
        print('FAIL self-test: 闸门5 在 model=2.5 挂 31 图应超限（上限 30），实判合规'); ok = 1
    #   漏放向：2.0 挂 12 张，上限 9 → 必须判超限（旧实现只到 >9 才拦，2~9 张全放过）
    if not img_gate_check(12, '2.0')[0]:
        print('FAIL self-test: 闸门5 在 model=2.0 挂 12 图应超限（上限 9），实判合规'); ok = 1
    elif img_gate_check(5, '2.0')[0]:
        print('FAIL self-test: 闸门5 在 model=2.0 挂 5 图应合规（粉丝实测 ≥3 可跑通），实判超限'); ok = 1
    elif not img_gate_check(10, 'h3')[0]:
        print('FAIL self-test: 闸门5 在 model=h3 挂 10 图应超限（上限 9），实判合规'); ok = 1
    elif img_gate_check(40, '2.5', 40)[0]:
        print('FAIL self-test: 闸门5 --img-limit 覆盖失效（40 应放行 40 图）'); ok = 1
    # ★issue #3 万相封装稿噪声机检双向用例
    esc = '男主说：\\"男主：今晚，眼睛先下班。\\"'
    noisy = ('## 【封装单元 1/1】\n台词:\n' + esc + '\n男主说："今晚，眼睛先下班。"\n无\n'
             '音效 / BGM:\n风格 / 情绪:\n冷调\n')
    wu = parse_wan_units(noisy)
    if len(wu) != 1:
        print(f'FAIL self-test: parse_wan_units 应切出 1 个万相单元，实得 {len(wu)}'); ok = 1
    else:
        wf, ww = [], []
        wan_noise_failures(wu[0][0], wu[0][1], wf, ww)
        if not any('转义残留' in x for x in wf):
            print('FAIL self-test: 台词转义残留应判 FAIL'); ok = 1
        if not any('重复' in x for x in wf):
            print('FAIL self-test: 转义行与干净行同句应判重复 FAIL'); ok = 1
        if not any('孤行' in x for x in wf):
            print('FAIL self-test: 对白并存时孤行「无」应判 FAIL'); ok = 1
        if not any('音效' in x for x in ww):
            print('FAIL self-test: 音效 / BGM 正文空应判 WARN'); ok = 1
    clean = ('## 【封装单元 1/1】\n台词:\n男主说："今晚，眼睛先下班。"\n'
             '音效 / BGM:\n雨声。\n风格 / 情绪:\n冷调\n')
    ct, cb = parse_wan_units(clean)[0]
    cf, cw = [], []
    wan_noise_failures(ct, cb, cf, cw)
    if cf or cw:
        print(f'FAIL self-test: 干净万相稿不应告警，实得 FAIL={cf} WARN={cw}'); ok = 1
    # 合法「无台词」与仅「无」表示本镜无对白：不得误判
    silent = '## 【封装单元 1/1】\n台词:\n无台词\n音效 / BGM:\n环境底噪。\n'
    st, sb = parse_wan_units(silent)[0]
    sf, sw = [], []
    wan_noise_failures(st, sb, sf, sw)
    if sf:
        print(f'FAIL self-test: 合法「无台词」不应判 FAIL，实得 {sf}'); ok = 1
    # ★S4之三 闸门3 字数预算双向用例：读的是包，不是 model 名
    hw = char_budget('2.5', 'happywan-45')
    w3 = char_budget('2.5', 'wan3-30')
    if hw[2] != 'pack' or hw[:2] != (2800, 3000):
        print(f'FAIL self-test: 闸门3 应从路线包读预算（happywan-45 = 2800/3000），实得 {hw}'); ok = 1
    if w3[2] != 'pack' or w3[:2] != (1900, 2000):
        print(f'FAIL self-test: 闸门3 在 wan3-30 应读 1900/2000，实得 {w3}'); ok = 1
    elif hw[:2] == w3[:2]:
        print('FAIL self-test: 两条路线读出同一组字数预算 = 根本没读包'); ok = 1
    # 一包两档：char_variants 命中档值（不查变体会把 2.5 的 2600/3000 压成 1900/2000）
    sd25 = char_budget('2.5', 'seedance-prompts')
    sd20 = char_budget('2.0', 'seedance-prompts')
    if sd25[:2] != (2600, 3000) or sd20[:2] != (1900, 2000):
        print(f'FAIL self-test: 闸门3 未按 char_variants 收窄（2.5={sd25[:2]} / 2.0={sd20[:2]}）'); ok = 1
    # S4 之后的同源契约（两行都要成立）：
    #   · **数值红线不变**：没传 --pack 也不许变严或变松；
    #   · 已知旧锁值经 `alias_of` 能翻出包 → 出处就是包（`pack`），不再需要 WARN；
    #     只有翻不出包（未知锁值 / 未知包名 / 没有包数据）才落 `no-data` 并留来源位。
    for label, got, want in (('无 --pack（2.5 有 alias）', char_budget('2.5', ''), (2600, 3000, 'pack')),
                             ('无 --pack（2.0 有 alias）', char_budget('2.0', ''), (1900, 2000, 'pack')),
                             ('未知包名', char_budget('2.5', 'no-such-pack-xyz'), (2600, 3000, 'no-data')),
                             # 未知锁值翻不出包 → 落 CHAR_BUDGET_LEGACY（出厂档 1900/2000），
                             # 出处标 no-data 让调用方发 WARN。值与改前一字不差。
                             ('未知锁值', char_budget('9.9-不存在', ''), (1900, 2000, 'no-data'))):
        if got != want:
            print(f'FAIL self-test: 闸门3 兜底口径错（{label}）：应 {want}，实得 {got}'); ok = 1
    if char_budget('2.5', 'happywan-45', 100, 200)[:2] != (100, 200):
        print('FAIL self-test: 闸门3 --char-soft/--char-hard 覆盖失效'); ok = 1
    # ★S4之三 闸门6A·补 编号按类分别计数双向用例
    linked, _lw = ref_numbering_failures('分镜1 用 图1、图2、图3、图4、图5，再接 视频6。', '', 1)
    if not any('跨类连号' in x for x in linked):
        print(f'FAIL self-test: 「图5、视频6」应判跨类连号 FAIL，实得 {linked}'); ok = 1
    split, _sw = ref_numbering_failures('本段只用 视频1。', '图1 a\n图2 b\n视频1 c\n音频1 d', 1)
    if split:
        print(f'FAIL self-test: 每类各自从 1 起的正常稿不应判错，实得 {split}'); ok = 1
    beyond, _bw = ref_numbering_failures('引用 图9 锁场景。', '图1 a\n图2 b\n图3 c', 1)
    if not any('超出《素材接线单》' in x for x in beyond):
        print(f'FAIL self-test: 稿内编号越出接线单行数应判 FAIL，实得 {beyond}'); ok = 1
    _nb, table_warns = ref_numbering_failures('图2 在前、图1 在后。', '图1 a\n图2 b', 1)
    if not any('提及序' in x for x in table_warns):
        print('FAIL self-test: 提及序倒挂应出 WARN'); ok = 1
    gaps, _gw = ref_numbering_failures('见 图1。', '图1 a\n图3 b', 1)
    if not any('不从 1 连号' in x for x in gaps):
        print(f'FAIL self-test: 接线单缺号（图1、图3）应判 FAIL，实得 {gaps}'); ok = 1
    if not ok:
        print('[+] gate_check self-test PASSED')
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('path', nargs='?')
    ap.add_argument('--model', default='2.5')
    ap.add_argument('--pack', default='', help='路线包 id（config/route_packs.json）。给了就以包数据为准，'
                                              '没给则退回 --model 的老分档表（值不变）。'
                                              '闸门3 的字数预算也读它（limits.char_budget / '
                                              'limits.char_variants）。')
    ap.add_argument('--max-refs', type=int, default=None, dest='max_refs',
                    help='闸门5 单组图片上限的路线包事实（调用方从 pack limits 解出）。'
                         '优先级低于 --img-limit，高于 --pack 自查与老分档表。')
    ap.add_argument('--assets', type=int, default=9, help='项目资产库总图数')
    ap.add_argument('--char-soft', type=int, default=None, dest='char_soft',
                    help='闸门3 软上限人工覆盖（默认从路线包 limits.char_budget 读；包读不到才退老分档，并出 WARN）')
    ap.add_argument('--char-hard', type=int, default=None, dest='char_hard',
                    help='闸门3 硬上限人工覆盖（同 --char-soft；只给一格时另一格仍按包/兜底取）')
    ap.add_argument('--img-limit', type=int, default=0, dest='img_limit',
                    help='闸门5 单组图片上限手动覆盖（0=按 --model 分档：2.5→30 / 2.0→9 / h3→9）。'
                         '2026-10-17 新增：原实现写死 9，不读模型')
    ap.add_argument('--mode', default='auto', choices=['auto', 'M0', 'M1', 'M2', 'm0', 'm1', 'm2'],
                    help='素材形态（V7.3.0）：auto=按交付稿首行「素材形态：Mx」声明判定，'
                         '未声明时按默认 M1 并告警。权威 = references/asset-delivery-modes.md')
    ap.add_argument('--tol', type=float, default=0.8,
                    help='闸门2 判定容差(s)：V7.3.0 以最快档 6 字/秒为判定基准，'
                         '仅当「字数÷6 + 停顿 > 镜长 + tol」才判真念不完。默认 0.8')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()

    if a.self_test:
        sys.exit(self_test())
    if not a.path:
        ap.print_help(); sys.exit(2)

    with open(a.path, encoding='utf-8') as source:
        text = source.read()
    units = parse_units(text)
    wan_units = parse_wan_units(text)
    # 万相噪声机检只适用于 h3/wan 视频路径。non-h3（2.5/2.0）模型即使正文带
    # 「## 【封装单元】」头，缺七段式单元仍须报 MISSING_UNITS（既有契约），
    # 不能被 wan 头绕过。
    # 「走万相封装壳」的判据：旧写法比较模型名，真源是路线包 caps.shell。
    # 没给 --pack（或读不到包数据）时退回老那行，保证单文件调用与今天逐位一致。
    _shell = pack_shell(a.pack)
    is_wan_model = (_shell == 'wan7') if _shell else a.model in ('h3', 'wan', 'wan3')
    if not units and not (wan_units and is_wan_model):
        print('未找到封装单元（## 【封装单元 N/M】格式）'); sys.exit(2)

    if not units and wan_units and is_wan_model:
        # 万相 3.0 封装稿（七栏中文）走噪声机检；七段式闸门不适用于该形态。
        print(f'=== 万相封装稿噪声机检 · {os.path.basename(a.path)} ===')
        w_fails, w_warns = [], []
        for title, body in wan_units:
            wan_noise_failures(title, body, w_fails, w_warns)
        print(f'封装单元：{len(wan_units)} 段\n')
        if w_fails:
            print(f'FAIL {len(w_fails)} 条：')
            for x in w_fails:
                print('  ✗', x)
        if w_warns:
            print(f'WARN {len(w_warns)} 条：')
            for x in w_warns:
                print('  !', x)
        if not w_fails and not w_warns:
            print('  万相封装稿噪声机检全过（0 FAIL 0 WARN）')
        print(f'\n汇总：FAIL={len(w_fails)}  WARN={len(w_warns)}')
        sys.exit(1 if w_fails else 0)

    print(f'=== 六道闸门校验 · {os.path.basename(a.path)} · model={a.model} ===')

    warns, fails, infos = [], [], []
    mode = check_asset_mode(text, a.mode, fails, warns)
    _prompt_text, wiring_text = split_wiring(text)

    # 闸门3 预算解算（★S4之三）：数字来自路线包，兜老值必须留痕——不静默。
    c_soft, c_hard, c_src = char_budget(a.model, a.pack, a.char_soft, a.char_hard)
    # 显示与 WARN 都用**解析后**的包 id：`--model h3` 经 alias_of 就是 wan3-30，
    # 来源行若还印原始的空 `--pack`，两条拼法就会输出两种出处（实测把等价测试打红）。
    c_pack = resolve_pack_id(a.pack, a.model)
    if c_src in ('no-data', 'no-key'):
        if not c_pack:
            why = '没给 --pack（单文件/老 CLI 调用形态）'
        elif c_src == 'no-data':
            why = '路线包 %s 在 config/route_packs.json 里读不到' % c_pack
        else:
            why = '路线包 %s 没登记 limits.char_budget / char_variants' % c_pack
        warns.append(f'闸门3 字数预算未与路线包同源：{why} → 本次按旧分档 {c_soft}/{c_hard}'
                     f'（model={a.model}）判定，与正文 {{{{char_soft}}}}/{{{{char_hard}}}} 可能不一致；'
                     '补包数据才是修这条的正路')
    budget_note = (f'路线包 {c_pack} · limits.char_budget' if c_src == 'pack'
                   else ('--char-soft/--char-hard 覆盖' if c_src == 'override'
                         else f'model={a.model} 旧分档'))

    print(f'投喂单元：{len(units)} 段  |  闸门2 判定基准：最快档 6 字/秒（V7.3.0）'
          f'  |  素材形态：{mode}（闸门6B · V7.3.0）')
    print(f'  闸门3 字数预算：软 {c_soft} / 硬 {c_hard}（来源：{budget_note}）\n')

    # ---- 闸门 0 · 结构完整性自检（防字符损坏导致下游全漏检）----
    previous_no = None
    for ui, (title, body) in enumerate(units, 1):
        for m in re.finditer(r'【[^】\n]*$', body, re.M):
            fails.append(f'闸门0 段{ui}：【 未闭合（行尾缺 】）→ {m.group(0)[:40]}')
        if body.count('【') != body.count('】'):
            fails.append(f'闸门0 段{ui}：【/】数量不等（{body.count("【")} vs {body.count("】")}）')
        for m in re.finditer(r'台词：【[^】\n]*\n', body):
            fails.append(f'闸门0 段{ui}：台词行未见 】 收尾 → {m.group(0)[:40]}')
        # 镜号连续
        nums = [int(x) for x in GC_SHOT_NO_RE.findall(body)]
        if nums:
            if (nums != list(range(nums[0], nums[0] + len(nums))) or nums[0] < 1
                    or (previous_no is not None and nums[0] not in (1, previous_no + 1))):
                fails.append(f'闸门0 段{ui}：镜号不连续 {nums}')
            previous_no = nums[-1]
        # 七段式必备字段（2026-10-09：【接续状态】尾行已废止，从必备列表移除）
        for f in ['【画幅风格】', '【场景资产】', '【核心人物】', '【站位声明】', '【时间轴分镜】']:
            if f not in body:
                fails.append(f'闸门0 段{ui}：缺字段 {f}')
        if '【接续状态】' in body:
            fails.append(f'闸门0 段{ui}：出现已废止的【接续状态】栏（2026-10-09 废止，机检 C11 反转为残留拦截）')

    for ui, (title, body) in enumerate(units, 1):
        shots = parse_shots(body)
        lines = parse_lines(body)
        dur = (shots[-1][2] - shots[0][1]) if shots else 0
        chars = len(body)
        figs = sorted(set(int(x) for x in re.findall(r'图(\d+)', body)))
        print(f'--- 段{ui}: {title}')
        print(f'    镜数={len(shots)}  段长={dur}s  字数={chars}  引用图号={figs}')

        # 闸门1 节奏档位：10s 以上只有 1-2 镜
        if dur >= 10 and len(shots) <= 2:
            warns.append(f'闸门1 段{ui}：{dur}s 只有 {len(shots)} 镜，需慢节奏白名单或补标点镜')
        # 闸门1b 镜长分布
        if shots:
            lens = [e - s for _, s, e, _ in shots]
            if len(lens) >= 4:
                from collections import Counter
                top = Counter(lens).most_common(1)[0]
                if top[1] / len(lens) >= 0.7:
                    warns.append(f'闸门1 段{ui}：镜长雷同（{top[0]}s × {top[1]}/{len(lens)}）')

        # 闸门2 台词时长（以最快档 6 字/秒为判定基准）
        for role, tone, line, _ in lines:
            if not tone:
                fails.append(f'闸门2 段{ui}：台词缺语气位「{role}」（C16b）')
        for index, (no, s, e, shot_text) in enumerate(shots):
            dialogue = parse_lines(shot_text)
            if not dialogue:
                continue
            needs = [speech_seconds(line, tone) for _, tone, line, _ in dialogue]
            need_fast = sum(item[0] for item in needs)
            mid = sum((item[0] + item[1]) / 2 for item in needs)
            # 只有末镜显式声明定格时扣减；否定定格和普通收尾不扣秒。
            freeze = re.search(r'(?:末|最后)\s*([0-9]+(?:\.[0-9]+)?|一)\s*秒\s*(?:硬)?定格', shot_text)
            reserve = 0.0
            if index == len(shots) - 1 and freeze and not re.search(
                    r'不|非|无|禁止|取消', shot_text[max(0, freeze.start() - 4):freeze.start()]):
                reserve = 1.0 if freeze.group(1) == '一' else float(freeze.group(1))
            budget = max(0.0, e - s - reserve)
            if need_fast > budget + a.tol:
                warns.append(f'闸门2 段{ui} 镜头{no}：{len(dialogue)} 句累计最快需 '
                             f'{need_fast:.1f}s，可用仅 {budget}s → 真念不完')
            elif mid > budget + a.tol:
                infos.append(f'闸门2 段{ui} 镜头{no}：累计最快 {need_fast:.1f}s，'
                             f'标准档需 {mid:.1f}s，可用 {budget}s → 需快念（非缺陷）')

        # 闸门3 字数（★S4之三：预算读路线包 limits.char_budget，不再按 model 名写死）
        if chars > c_hard:
            fails.append(f'闸门3 段{ui}：字数 {chars} > {c_hard}（{budget_note} 硬上限），必须压缩')
        elif chars > c_soft:
            warns.append(f'闸门3 段{ui}：字数 {chars} 落在 {c_soft + 1}~{c_hard}（{budget_note}），建议压一轮')

        # 闸门4 可投喂语义
        for bad in ['接下一大分镜', '接下一段', '接分镜', '承接上一段', '接上段']:
            if bad in body:
                fails.append(f'闸门4 段{ui}：含交接话术「{bad}」')
        # 参数行应在代码框外
        for bad in ['9:16', '16:9', '21:9', '分辨率', 'aspect_ratio']:
            if re.search(r'(?<!【画幅风格】)…?' + re.escape(bad), body) and bad in ('aspect_ratio', '分辨率'):
                warns.append(f'闸门4 段{ui}：参数「{bad}」疑似留在代码框内')

        # 闸门5 单组图片数（★2026-10-17 改为按 A 锁模型分档，原写死 9 会误杀 2.5）
        over, img_lim = img_gate_check(len(figs), a.model, a.img_limit, a.max_refs, a.pack)
        if over:
            fails.append(f'闸门5 段{ui}：单段引用 {len(figs)} 个图号 > {img_lim}（model={a.model} 上限）')
        elif len(figs) > 9 and a.model == '2.5':
            infos.append(f'闸门5 段{ui}：单段引用 {len(figs)} 个图号（2.5 上限 {img_lim}，合规）'
                         f'——超过 9 张时请确认每张都有明确职责，多余图位会稀释一致性')

        # 闸门6A 编号一致性（图号是否在资产库范围内）
        oob = [f for f in figs if f > a.assets]
        if oob:
            fails.append(f'闸门6A 段{ui}：引用图号 {oob} 超出资产库（共 {a.assets} 图）')
        # 闸门6A·补 编号按类分别计数（S4之三 · 权威 = happywan-adapter.md §一）：
        # 跨类连号 / 越出接线单行序 = FAIL，提及序倒挂 = WARN。
        ref_fails, ref_warns = ref_numbering_failures(body, wiring_text, ui)
        fails.extend(ref_fails)
        warns.extend(ref_warns)

    print()
    print('=== 结果 ===')
    if fails:
        print(f'FAIL {len(fails)} 条：')
        for x in fails:
            print('  ✗', x)
    if warns:
        print(f'WARN {len(warns)} 条：')
        for x in warns:
            print('  !', x)
    if infos:
        print(f'INFO {len(infos)} 条（非缺陷，仅提示需快念）：')
        for x in infos:
            print('  i', x)
    if not fails and not warns:
        print('  六道闸门全过（0 FAIL 0 WARN）')
    print(f'\n汇总：FAIL={len(fails)}  WARN={len(warns)}  INFO={len(infos)}  '
          f'素材形态={mode}（闸门6B）')
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
