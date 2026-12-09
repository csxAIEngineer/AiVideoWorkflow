#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
slice_context.py · 动态原文切片器（Phase Context Slicer · 非手写摘要！）
设计动机：
  全包 140 份 Markdown 合计 2.46MB。若一次性塞进上下文，大模型必然发生「中间注意力坍塌（Lost in the Middle）」。
  而此前删除「运行态微核 agent-system-core.md」是因为手写摘要不随原文同步。
  本脚本直接从**权威原文**按「当前阶段 P0~P5 + 赛道 1~4 + 打戏档 R1~R3 + 模型版本 2.5/2.0/h3 + 素材形态 M0~M2」
  动态解析必读文件，以完整章节分页输出原文与 coverage/未加载范围；不预填已读回执。
  装配权在仓库根 pack_resolver.py（P1 接线）：本文件只是 CLI/报告壳，
  切片规则来自 config/route_packs.json + 各门 SKILL.json；旧的硬编码实现保留为
  _resolve_files_legacy，只当 golden 基线，**不做运行时兜底**（读不到 pack 表 /
  roots 缺失 / resolver 抛错 / 结果与基线不等价 → 一律抛异常）。
用法：
  python3 scripts/slice_context.py --stage P3 --track 1 --combat R1 --model 2.5 --mode M1
  python3 scripts/slice_context.py --stage P4 --pack happywan-45 --estimate
  python3 scripts/slice_context.py --self-test
"""
import argparse
import importlib.util
import os
import re
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = os.path.dirname(SCRIPT_DIR)
SUITE_DIR = os.path.dirname(BASE_DIR)          # AI/skills/manju-laoli-skill
SKILLS_DIR = os.path.dirname(SUITE_DIR)        # AI/skills
REPO_DIR = os.path.dirname(os.path.dirname(SKILLS_DIR))   # 仓库根

STAGE_FILES = {
    "P0": [
        "short-drama-director/references/track-routing.md",
        "short-drama-director/references/asset-first-pipeline.md",
        "short-drama-director/references/asset-delivery-modes.md",
        "short-drama-director/references/aspect-ratio-adaptation.md",
        "sd-decision-engine/SKILL.md",
        "sd-decision-engine/references/context-mapping.md",
        "sd-decision-engine/references/emotion-anchor-table.md",
        "sd-decision-engine/references/forbidden-zone-whitelist.md",
    ],
    "P1": [
        "sd-script-engine/SKILL.md",
        "sd-script-engine/references/six-stage-pipeline.md",
        "sd-script-engine/references/dialogue-naturalization.md",
        "short-drama-director/references/dialogue-doctor-7d.md",
    ],
    "P2": [
        "sd-asset-engine/SKILL.md",
        "sd-asset-engine/references/three-list-extraction.md",
        "sd-asset-engine/references/scene-grid-template.md",
        "sd-asset-engine/references/character-portrait-templates.md",
        "sd-asset-engine/references/prop-template.md",
        "short-drama-director/references/asset-spatial-ledger.md",
        "short-drama-director/references/asset-delivery-modes.md",
    ],
    "P3": [
        "short-drama-director/references/acting-direction.md",
        "short-drama-director/references/blocking-direction.md",
        "sd-storyboard-engine/SKILL.md",
        "sd-storyboard-engine/references/short-drama-camera-system.md",
        "sd-storyboard-engine/references/shot-economy-and-acting.md",
        "sd-storyboard-engine/references/storyboard-sheet-template.md",
        "sd-storyboard-engine/references/plot-deduction-grid.md",
    ],
    "P4": [
        "sd-feed-engine/SKILL.md",
        "sd-feed-engine/references/feed-mode-and-gates.md",
        "sd-feed-engine/references/asset-mapping-and-rules.md",
        "short-drama-director/references/model-adapters.md",
        "short-drama-director/references/segment-splicing.md",
        "short-drama-director/references/prompt-feeding-checklist.md",
    ],
    "P5": [
        "sd-qc-engine/SKILL.md",
        "sd-qc-engine/references/machine-check-manual.md",
        "sd-qc-engine/references/continuity-ledger.md",
        "short-drama-director/references/quality-gate-review.md",
        "short-drama-director/references/storyboard-board-lite.md",
    ],
}

COMBAT_FILES = {
    "R1": [
        "sd-real-engine/SKILL.md",
        "sd-real-engine/references/r1-combat-core.md",
        "sd-real-engine/references/kinetic-chain-11.md",
        "sd-real-engine/references/defense-evasion-rules.md",
        "sd-real-engine/references/impact-physics.md",
        "sd-real-engine/references/camera-action-specs.md",
        "sd-real-engine/references/render-adapters.md",
    ],
    "R2": [
        "sd-combat-engine/SKILL.md",
        "sd-combat-engine/references/combat-iron-laws.md",
        "sd-combat-engine/references/combat-construction.md",
        "sd-combat-engine/references/eight-sentence-masters.md",
        "sd-combat-engine/references/combat-intensity-guardrails.md",
        "sd-combat-engine/references/combat-rhythm-and-load-guardrails.md",
        "sd-combat-engine/references/tier-and-finisher-system.md",
    ],
    "R3": [
        "sd-xuanhuan-engine/SKILL.md",
        "sd-xuanhuan-engine/references/core-combat-laws.md",
        "sd-xuanhuan-engine/references/xuanhuan-elements-vfx.md",
        "sd-xuanhuan-engine/references/grand-scale-domains.md",
        "sd-xuanhuan-engine/references/camera-specs-15modes.md",
        "sd-combat-engine/references/combat-intensity-guardrails.md",
        "sd-combat-engine/references/combat-rhythm-and-load-guardrails.md",
    ],
}


def _resolve_files_legacy(stage, track="1", combat="none", model="2.5", source="1", previs=False):
    """P1 golden 基线（接线前的硬编码装配），P2 末删除，**不作为运行时兜底**。

    逻辑一字未改，只为回归测试留一个逐位对照的基准：新的 ``resolve_files`` 与它不等价时
    应当抛异常点名，而不是悄悄退回这里（退回 = 接线永远验收不了）。
    """
    files = list(STAGE_FILES.get(stage.upper(), STAGE_FILES["P3"]))
    if model.lower() == "h3" and stage.upper() == "P4":
        # Wan packing keeps the engine skill and the adapter only.
        # Duration, shot skeleton, asset lines, and D-lock are program-owned.
        files = ["sd-feed-engine/SKILL.md"]
    if source in ("3", "4") and stage.upper() in ("P0", "P1"):
        files.extend([
            "sd-recon-engine/SKILL.md",
            "sd-recon-engine/references/source-ladder.md",
            "sd-recon-engine/references/recon-evidence.md",
            "sd-recon-engine/references/intel-card.md",
        ])
    if track == "2" and stage.upper() in ("P0", "P1", "P4"):
        files.extend([
            "sd-overseas-engine/SKILL.md",
            "sd-overseas-engine/references/language-contract.md",
            "sd-overseas-engine/references/north-american-english.md",
        ])
    elif track == "3" and stage.upper() in ("P0", "P1", "P3", "P4", "P5"):
        files.extend([
            "sd-jieshuo-engine/SKILL.md",
            "sd-jieshuo-engine/references/narration-vo-script.md",
            "sd-jieshuo-engine/references/history-visual-style.md",
            "sd-jieshuo-engine/references/explainer-formulas.md",
        ])
    if stage.upper() in ("P3", "P4") and combat.upper() in COMBAT_FILES:
        files.extend(COMBAT_FILES[combat.upper()])
    if model.lower() == "h3" and stage.upper() in ("P4", "P5"):
        # Live locks still say h3, but video is Wan 3.0. Lead feed and
        # independent QC with the Wan adapter, not the H3 English shell.
        files.insert(0, "short-drama-director/references/wan-adapter.md")
    if previs:
        files.append("sd-storyboard-engine/references/p45-previs-storyboard.md")
    # 去重保序
    seen = set()
    out = []
    for f in files:
        if f not in seen:
            seen.add(f)
            out.append(f)
    return out


# ============================================================ P1 接线：装配权在 pack_resolver
# 本文件从「自己拼清单」退化成 CLI/报告壳：阶段/赛道/打戏档/来源/预演这些轴怎么装配，
# 由仓库根 pack_resolver.py 读 config/route_packs.json + 各门 SKILL.json 决定。
# 这里只留三件事：model→pack 的映射、规范形→现网形态（裸 sd-x/…）的翻译、fail loud 的自检。
# 任何一步读不到 / 装不出 / 与基线不等价都直接抛，**绝不回落 _resolve_files_legacy**。

# 两种入口都要能用：registry._slice_module() 按文件路径加载本模块，python3 scripts/… 当脚本跑。
# 所以 by-path 加载 pack_resolver（不 import AI.skills 命名空间包，那种写法依赖 CWD）。
PACK_RESOLVER_PATH = os.path.join(REPO_DIR, "pack_resolver.py")   # 根级真身，与 root locks.py 同型
PACKS_CONFIG_PATH = os.path.join(REPO_DIR, "config", "route_packs.json")
# CLI --model 的旧锁值三档（对外兼容面，顺序 = --model 的 choices）：值域来自 pack 表的
# alias_of，只是把它裁到 CLI 认得的三档；自检读这张表，别在文件里再抄一遍模型名。
MODEL_CHOICES = ["2.5", "2.0", "h3"]   # choices=["2.5", "2.0", "h3"]
_PACK_RESOLVER = None
_PACK_RESOLVER_ALIAS = "slice_context_pack_resolver"   # 名字被别人的 pack_resolver 占了时用这个


def _pack_resolver():
    """懒加载 + 缓存仓库根 ``pack_resolver.py``；读不到就抛（不回落旧实现）。"""
    global _PACK_RESOLVER
    if _PACK_RESOLVER is not None:
        return _PACK_RESOLVER
    path = os.path.realpath(PACK_RESOLVER_PATH)
    if not os.path.isfile(path):
        raise RuntimeError("缺少仓库根 pack_resolver.py（%s）" % PACK_RESOLVER_PATH)
    for name in ("pack_resolver", _PACK_RESOLVER_ALIAS):
        cached = sys.modules.get(name)
        if cached is not None and os.path.realpath(str(getattr(cached, "__file__", ""))) == path:
            _PACK_RESOLVER = cached
            return cached
    name = "pack_resolver" if "pack_resolver" not in sys.modules else _PACK_RESOLVER_ALIAS
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError("缺少仓库根 pack_resolver.py（%s）" % PACK_RESOLVER_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module          # @dataclass + `from __future__ import annotations` 要靠 sys.modules 解析类型名
    try:
        spec.loader.exec_module(module)
    except BaseException:
        if sys.modules.get(name) is module:
            del sys.modules[name]
        raise
    _PACK_RESOLVER = module
    return module


# 只用于报错提示（不参与装配）：这几个写法是 task 名不是阶段，调用方该先反推成 P 码。
# 出处：AI/skills/registry.py 的 suite_files（asset→P2…qc→P5）与 end/stage_runner.py:1325 的 _STAGE_CODE。
_TASK_STAGE_HINT = {"ASSET": "P2", "STORYBOARD": "P3", "FEED": "P4", "QC": "P5",
                    "SCRIPT": "P1", "RECON": "P1", "SEAM": "P3"}


def _stage_axis(stage, track="1", combat="none", source="1", previs=False):
    """阶段轴归一（与旧实现的 ``stage.upper()`` 同形）。未知阶段一律抛，不静默落 P3。

    旧实现这里是 ``STAGE_FILES.get(stage.upper(), STAGE_FILES["P3"])``：简报头部把阶段写歪
    （``阶段：asset``、``阶段：P7``）就悄悄换成一整套别的原文继续跑，而且判据用的是原始
    ``stage.upper()``，顺带把赛道/解说/打戏/来源这些轴边一起吞掉。装配权交给 resolver 后
    只剩「按数据装配」一条路，没有猜 P3 的余地——resolver 那个「stage 与 task 都不给才落 P3」
    是历史兼容位（设计稿 §11 第 23 条 (c)：接线后应移除），不是给坏输入兜底的。
    """
    key = str(stage).upper()
    if key not in STAGE_FILES:
        hint = ""
        if key in _TASK_STAGE_HINT:
            hint = "；这种写法是 task 名，该由调用方先反推阶段（%s → %s）" % (
                str(stage).strip().lower(), _TASK_STAGE_HINT[key])
        raise RuntimeError("未知阶段 %r：切片只认 %s（旧实现在这里静默落 P3 并吞掉轴边，"
                           "接线后不再猜；轴 track=%s combat=%s source=%s previs=%s%s）"
                           % (stage, " ".join(sorted(STAGE_FILES)), track, combat, source, previs, hint))
    return key


def pack_for_model(model):
    """旧模型锁值（h3 / 2.5 / 2.0 / 空串）→ pack id；认不出来让 ``PackError`` 冒上去。"""
    return _pack_resolver().pack_for_locks({"model": str(model or "").strip().lower()})


def model_for_pack(pack):
    """反向找 CLI 认得的旧标签（续页回显用）：这条路线在本 CLI 里怎么打字才装得出同一份清单。

    只在 CLI 给了 ``--pack`` 时用；找不到（happywan-45 / minih3-15 这类没有 legacy 标签的包）
    就回显 ``--pack`` 本身。**不拿它当兜底**——找不到标签不代表可以换一条路线。
    """
    for label in MODEL_CHOICES:
        try:
            if pack_for_model(label) == str(pack):
                return label
        except Exception:                       # noqa: BLE001  某档锁值没进 pack 表：跳过这一档继续找
            continue
    return ""


def _selectable_pack(pack):
    """装配入口的守门：空 id / 未知 id / ``status=base`` 的继承底座都不可选（都不兜默认路线）。

    ``pack_resolver._resolve_records`` 的守卫写成 ``status=base and pack_id != "base"``（继承链
    要能读底座数据），于是外部入口直接选 base 就绕过了「底座不可选」：拿到的是没有 replace/
    prepend 边的裸清单，现网表现正是「换路线不报错、少挂原文」。消费侧这一道必须自己挡。
    """
    pid = str(pack or "").strip()
    if not pid:
        raise RuntimeError("缺 pack id：--pack 是空串，也不兜默认路线")
    pr = _pack_resolver()
    declared = pr.pack_index().get(pid)
    if declared is None:
        raise RuntimeError("未知 pack：%s（config/route_packs.json 的 pack id 是 %s；"
                           "旧锁值请走 --model 或 pack_for_locks）"
                           % (pid, " ".join(sorted(pr.pack_index()))))
    if str(declared.get("status") or "") == "base":
        raise RuntimeError("pack %s 是 status=base 的继承底座，不可被选（会丢子包的 replace/prepend 边）" % pid)
    return pid


def resolve_files_from_pack(pack, stage, track="1", combat="none", source="1", previs=False):
    """按路线包装配，返回现网形态的裸路径清单（与接线前逐字相同，无 ``@`` 前缀）。"""
    pr = _pack_resolver()
    refs = pr.resolve_files(_selectable_pack(pack),
                            stage=_stage_axis(stage, track, combat, source, previs),
                            track=track, combat=combat, source=source, previs=previs)
    return pr.to_suite_refs(refs)


def resolve_files(stage, track="1", combat="none", model="2.5", source="1", previs=False,
                  pack=None):
    """该阶段要读的原文清单（去重保序）。装配见 ``pack_resolver.resolve_files``。

    公开签名与位置参数顺序与接线前完全一致：``registry.py:370/:574`` 用关键字调用，
    ``scripts/test_slice_stability.py`` 用 ``resolve_files(stage, source=…, previs=True)``
    与 ``resolve_files('P0')``，两条路都不能破。
    """
    # `pack` 是 P3 补的第二处反推暗渠：这里过去只有 `model`（legacy 锁值）一个入口，
    # 而 happywan-45 / minih3-15 没有 alias_of，它们的锁是 model="h3" + route.pack=包 id。
    # 于是 registry 虽然已经能解析出正确的包，stage 装配却仍按 "h3" 翻成 wan3-30 ——
    # happywan-adapter.md 这条 overlay 边**从来没被加载过**。
    # 公开签名与位置参数顺序一字未动（`scripts/test_slice_stability.py` 与 registry
    # 的关键字调用都不破），新参数只在末尾加。
    identity = str(pack or "").strip()
    return resolve_files_from_pack(identity or pack_for_model(model),
                                   stage, track, combat, source, previs)


def chapter_pages(raw_lines, line_budget=40):
    """按最外层正文标题分章；预算是软限，不拆章节、代码围栏或表格。"""
    if line_budget < 1:
        raise ValueError("--lines 必须为正整数")
    headings = []
    fence = None
    frontmatter = bool(raw_lines and raw_lines[0] == "---")
    for i, line in enumerate(raw_lines):
        if frontmatter:
            if i and line == "---":
                frontmatter = False
            continue
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if marker:
            token, suffix = marker.groups()
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence) and not suffix.strip():
                fence = None
            continue
        if fence is None:
            heading = re.match(r"^(#{1,6})\s+", line)
            if heading:
                headings.append((i, len(heading[1])))
    # 单一文档标题归入前言；多个一级标题则各自成章。
    if headings and headings[0][1] == 1 and sum(level == 1 for _, level in headings) == 1:
        headings = headings[1:]
    level = min((level for _, level in headings), default=0)
    starts = sorted({0, *(i for i, depth in headings if depth == level)})
    boundaries = starts + [len(raw_lines)]
    pages = []
    for start, end in zip(boundaries, boundaries[1:]):
        if start == end:
            continue
        if pages and end - pages[-1][0] <= line_budget:
            pages[-1] = (pages[-1][0], end)
        else:
            pages.append((start, end))
    return pages


def mounted_files(stage, track="1", combat="none", model="2.5", source="1", previs=False, pack=None):
    """CLI 的装配入口：``--pack`` 给了就用它，否则由 ``--model`` 映射到路线包。

    不给 pack 时走 ``resolve_files``（模块级名字，测试可以 patch 掉它当假清单）。
    """
    if pack is not None:
        return resolve_files_from_pack(pack, stage, track, combat, source, previs)
    return resolve_files(stage, track, combat, model, source, previs)


def build_slice(stage, track="1", combat="none", model="2.5", mode="M1", max_lines_per_file=45,
                source="1", previs=False, page=1, pack=None):
    if page < 1 or max_lines_per_file < 1:
        raise ValueError("--page 与 --lines 必须为正整数")
    files = mounted_files(stage, track, combat, model, source, previs, pack)
    records = []
    for rel in files:
        full_p = os.path.join(SUITE_DIR, rel)
        if not os.path.isfile(full_p):
            records.append((rel, None, []))
            continue
        with open(full_p, encoding="utf-8") as handle:
            raw = handle.read().splitlines()
        records.append((rel, raw, chapter_pages(raw, max_lines_per_file)))
    page_count = max((len(pages) for _, _, pages in records), default=0)
    if page > max(1, page_count):
        raise ValueError(f"页码越界：本次路由共 {page_count} 页")
    lines = [
        f"# {stage.upper()} 阶段完整章节原文分页 · 第 {page}/{max(1, page_count)} 页",
        f"> 素材形态：{mode}；来源：{source}；预演：{'启用' if previs else '未启用'}",
        "> coverage 仅表示本次实际输出范围，不代表已读或已执行。未加载内容须续页读取。",
        "> 不记录历史阅读状态；前页也不自动算已读。回执须由执行者实际阅读后填写，不能直接粘贴为已读证明。",
        "",
        "## coverage / 未加载清单",
    ]
    bodies = []
    for rel, raw, pages in records:
        if raw is None:
            lines.append(f"- `{rel}`：coverage=0；缺失；未加载=全文（无法确定行数）")
            continue
        selected = pages[page - 1] if page <= len(pages) else None
        start, end = selected or (0, 0)
        unread = []
        if start:
            unread.append(f"L1-L{start}")
        if end < len(raw):
            unread.append(f"L{end + 1}-L{len(raw)}")
        span = f"L{start + 1}-L{end}" if selected else "无"
        lines.append(f"- `{rel}`：coverage={end - start}/{len(raw)} 行；本页范围={span}；"
                     f"文件页数={len(pages)}；未加载={'、'.join(unread) or '无'}")
        if selected:
            bodies.extend([f"\n## 原文 `{rel}` · {span}", *raw[start:end]])
    # 续页命令必须「照着跑就拿到同一份清单」：--pack 生效时回显 CLI 里等价的那档 --model
    # （等价 = pack_for_locks 译到同一个包），没有等价标签的包才回显 --pack。
    # 否则给用户一条 --model 2.5 --pack wan3-30 自相矛盾的命令。
    if pack is None:
        route_flag = "--model %s" % model
    else:
        label = model_for_pack(pack)
        route_flag = "--model %s" % label if label else "--pack %s" % pack
    command = (f"python scripts/slice_context.py --stage {stage.upper()} --track {track}"
               f" --combat {combat} {route_flag} --mode {mode} --source {source}"
               f" --lines {max_lines_per_file}" + (" --previs" if previs else ""))
    lines.append(f"\n续页：`{command} --page {page + 1}`" if page < page_count
                 else "\n已到最后一页；这不代表此前页已读，按 --page N 回读未加载范围。")
    return "\n".join(lines + bodies)


# 各阶段「每集」经验产出字数（报账默认值 · 用户可用 --chars-per-episode 覆盖）
STAGE_OUTPUT_CHARS = {
    "P0": 2000,   # 立项基准表
    "P1": 4500,   # 一集剧本正文
    "P2": 6000,   # 一集所需资产提示词（角色/场景/道具）
    "P3": 12000,  # 一集分镜（镜数 × 每镜字段）
    "P4": 11000,  # 一集投喂稿（分组 + 七段式）
    "P5": 3000,   # 一集质检卡
}
BATCH_TOKEN_LIMIT = 8000  # 预算铁律第 3 条：单批输出上限


def estimate_tokens(text):
    """保守估算 token 数（不追求精确，只用于报账）：CJK ≈ 1.05 token/字，其余 ≈ 3.6 字符/token。"""
    cjk = 0
    for ch in text:
        o = ord(ch)
        if 0x4E00 <= o <= 0x9FFF or 0x3000 <= o <= 0x303F or 0xFF00 <= o <= 0xFFEF:
            cjk += 1
    return int(cjk * 1.05 + (len(text) - cjk) / 3.6)


def build_estimate(stage, track="1", combat="none", model="2.5", mode="M1",
                   lines=40, episodes=1, chars_per_episode=0, source="1", previs=False, page=1,
                   pack=None):
    """预算报账：输入侧真实占用 + 输出侧应切几批（预算铁律第 1 条）。"""
    files = mounted_files(stage, track, combat, model, source, previs, pack)
    slice_tok = estimate_tokens(build_slice(stage, track, combat, model, mode, lines, source,
                                            previs, page, pack))
    full_tok = 0
    for rel in files:
        fp = os.path.join(SUITE_DIR, rel)
        if os.path.isfile(fp):
            with open(fp, encoding="utf-8") as handle:
                full_tok += estimate_tokens(handle.read())

    stg = stage.upper()
    per_ep_chars = chars_per_episode or STAGE_OUTPUT_CHARS.get(stg, 6000)
    per_ep_tok = int(per_ep_chars * 1.05)
    per_ep_batches = max(1, -(-per_ep_tok // BATCH_TOKEN_LIMIT))
    total_tok = per_ep_tok * episodes
    total_batches = per_ep_batches * episodes
    hard_cut = max(1, -(-total_tok // BATCH_TOKEN_LIMIT))

    out = [
        "=" * 58,
        f"💰 预算报账 · {stg} 阶段（预算铁律第 1 条 · 禁止心算）",
        "=" * 58,
        f"必读权威文件      : {len(files)} 份（已按赛道/打戏档/模型/素材形态解析）",
        f"切片后输入        : ≈ {slice_tok:,} token   ← 当前页输出估算，不是全文已读证明",
        f"若通读本阶段全文  : ≈ {full_tok:,} token   ← 可分章节续页通读，仅作预算对照（{full_tok // max(slice_tok,1)}× 倍）",
        "",
        f"预计产出          : {episodes} 集 × {per_ep_chars:,} 字 = {episodes * per_ep_chars:,} 字"
        f" ≈ {total_tok:,} token",
        f"单批上限          : {BATCH_TOKEN_LIMIT:,} token（≈ {int(BATCH_TOKEN_LIMIT / 1.05):,} 汉字）",
        f"按 token 硬切      : {hard_cut} 批 ← ⛔ 仅参考，硬切会劈开整场戏",
        f"按结构切（推荐）   : 每集 ≈ {per_ep_tok:,} token → 每集拆 {per_ep_batches} 批"
        f" → 共 {total_batches} 批（集/场边界切）",
        "",
        "确认策略          : ① 自动续跑（默认，仅 P1/P2/P3/P4 阶段门停）",
        "                    ② 逐批确认（长剧集精修时选）",
        "                    强制停：超预算 1.5 倍 / 机检 FAIL / 需拍板岔路",
        "=" * 58,
    ]
    return "\n".join(out)


def check_wiring():
    """接线前置自检（fail loud）：resolver 在位、pack 表可读、roots 三目录可读、model 映射装得出清单。"""
    pr = _pack_resolver()
    if not os.path.isfile(PACKS_CONFIG_PATH):
        raise RuntimeError("缺少 config/route_packs.json（%s）" % PACKS_CONFIG_PATH)
    try:
        packs = pr.load_packs()["packs"]
    except Exception as exc:                       # PackError 等在数据坏时炸出来，点名而不静默
        raise RuntimeError("config/route_packs.json 读不动：%s" % exc)
    if not packs:
        raise RuntimeError("config/route_packs.json 的 packs 为空")
    roots = getattr(pr, "ROOTS", None)
    if not isinstance(roots, dict) or not roots:
        raise RuntimeError("pack_resolver.ROOTS 为空（roots 表没落进 config 或解析失败）")
    for name in sorted(roots):
        target = str(roots[name])
        if not os.path.isdir(target):
            raise RuntimeError("roots.%s=%s 不是可读目录" % (name, target))
    for model in MODEL_CHOICES:                    # CLI --model 的三档旧锁值
        pack = pack_for_model(model)
        if not resolve_files_from_pack(pack, "P4"):
            raise RuntimeError("pack %s（model=%s）装配出空清单" % (pack, model))
        label = model_for_pack(pack)               # 续页回显用的等价标签
        if not label or pack_for_model(label) != pack:
            raise RuntimeError("pack %s（model=%s）没有能装出同一份清单的 CLI 标签（回显=%r）"
                               % (pack, model, label))
    for bogus in ("", "no-such-pack", "base"):     # 坏包名必须在入口炸，不兜默认路线
        try:
            resolve_files_from_pack(bogus, "P4")
        except Exception:                          # noqa: BLE001  期望：抛
            continue
        raise RuntimeError("pack %r 没被入口挡下来" % bogus)
    return len(roots), len(packs)


def check_baseline_matrix():
    """抽样逐位对照 golden 基线：不等价就抛，绝不退回旧实现（旧实现不是兜底）。"""
    bad = []
    checked = 0
    for stage in sorted(STAGE_FILES):
        for track in ("1", "2", "3", "4"):
            for combat in ("none", "R1", "R2", "R3"):
                for source in ("1", "3"):
                    for previs in (False, True):
                        for model in (MODEL_CHOICES[0], MODEL_CHOICES[-1]):   # 一非 h3 档 + h3 档（旧实现只分这两类）
                            checked += 1
                            baseline = _resolve_files_legacy(stage, track, combat, model, source, previs)
                            packed = resolve_files(stage, track, combat, model, source, previs)
                            if packed != baseline:
                                bad.append("stage=%s track=%s combat=%s source=%s previs=%s model=%s"
                                           % (stage, track, combat, source, previs, model))
    if bad:
        raise RuntimeError("接线与 golden 基线不等价（%d/%d 例，前 3：%s）"
                           % (len(bad), checked, " | ".join(bad[:3])))
    return checked


def self_test():
    roots, packs = check_wiring()
    for stg in ("P0", "P1", "P2", "P3", "P4", "P5"):
        out = build_slice(stg, track="1", combat="R1" if stg == "P3" else "none", max_lines_per_file=10)
        assert "coverage / 未加载清单" in out and "；缺失；" not in out, f"{stg} slice failed"
        assert "> 已读子库：" not in out, f"{stg} 虚假已读"
    est = build_estimate("P3", track="1", combat="R1", episodes=10)
    assert "预算报账" in est and "按结构切" in est, "estimate failed"
    checked = check_baseline_matrix()
    print("[+] slice_context self-test PASSED（slice 6/6 + estimate 1/1 + 接线 roots %d/packs %d + 基线 %d 例逐位）"
          % (roots, packs, checked))
    return 0


def main():
    ap = argparse.ArgumentParser(description="漫剧老李 V7.4.26 动态原文切片器")
    ap.add_argument("--stage", default="P3", choices=["P0", "P1", "P2", "P3", "P4", "P5", "p0", "p1", "p2", "p3", "p4", "p5"])
    ap.add_argument("--track", default="1", choices=["1", "2", "3", "4"])
    ap.add_argument("--combat", default="none", choices=["none", "R1", "R2", "R3", "r1", "r2", "r3"])
    ap.add_argument("--model", default="2.5", choices=["2.5", "2.0", "h3"])
    ap.add_argument("--pack", default=None, help="路线包 id（config/route_packs.json）；缺省由 --model 映射")
    ap.add_argument("--mode", default="M1", choices=["M0", "M1", "M2"])
    ap.add_argument("--lines", type=int, default=40, help="每文件每页软行数预算；完整章节可超限，不截断")
    ap.add_argument("--page", type=int, default=1, help="读取第 N 页；不自动累计已读状态")
    ap.add_argument("--source", default="1", choices=["1", "2", "3", "4"], help="素材来源锁")
    ap.add_argument("--previs", action="store_true", help="加载 P4.5 预演故事板权威原文")
    ap.add_argument("--estimate", action="store_true", help="预算报账模式：算输入占用与应切批数（预算铁律第 1 条）")
    ap.add_argument("--episodes", type=int, default=1, help="预计集数（配合 --estimate）")
    ap.add_argument("--chars-per-episode", type=int, default=0, help="每集预计产出字数（0=用阶段经验值）")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        sys.exit(self_test())
    if args.lines < 1 or args.page < 1 or args.episodes < 1 or args.chars_per_episode < 0:
        ap.error("lines/page/episodes 必须为正整数，chars-per-episode 不得为负")
    pack = str(args.pack).strip() if args.pack is not None else None
    if args.pack is not None and not pack:
        ap.error("--pack 不能为空（要么不给，交给 --model 映射）")
    if pack is None and args.model is None:
        ap.error("--model 与 --pack 至少给一个")
    try:
        if args.estimate:
            print(build_estimate(args.stage, args.track, args.combat, args.model, args.mode,
                                 args.lines, args.episodes, args.chars_per_episode,
                                 args.source, args.previs, args.page, pack))
        else:
            print(build_slice(args.stage, args.track, args.combat, args.model, args.mode,
                              args.lines, args.source, args.previs, args.page, pack))
    except ValueError as exc:
        ap.error(str(exc))


if __name__ == "__main__":
    main()
