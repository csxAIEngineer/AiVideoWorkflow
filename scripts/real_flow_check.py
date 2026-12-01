#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SK-03 裁剪后真实流程验证 harness（验证工程师专用，不改任何生产代码）。

用真实模型跑「剧本→资产→分镜→封装」完整流程，止于 feed，绝不进 render/出图/出片。
驱动方式与 end/server.run_project_gated + answer_gate 相同：
    execute() → auto_gate_action() → (规则修补) → accept_pipeline() → 下一阶段
剧本门按人工「继续」处理：confirm_script()（可疑项按「接受可疑项并继续」记录）。

用法：
    python3 scripts/real_flow_check.py                 # 跑全部 3 个主流程案例
    python3 scripts/real_flow_check.py --projects 58a8ad3c2c77
    python3 scripts/real_flow_check.py --preflight     # 只测真实连通
    python3 scripts/real_flow_check.py --ab 58a8ad3c2c77:storyboard
        # 针对性 A/B：用 b0285bc（SK-03 前）的技能包重跑该阶段一次
    python3 scripts/real_flow_check.py --stage 58a8ad3c2c77:asset
        # 当前包（修复后 registry）单阶段重跑一次，记录首检结果；不加载 prepack
    python3 scripts/real_flow_check.py --stage 823e80c34eb9:feed
        # 真实事故回归（对白被压缩误判，9dfb7da/8d0f288）：前置剧本/资产/分镜
        # 直接取 data/web_projects/823e80c34eb9 磁盘真实成稿（disk_seed），
        # 真实模型重跑 feed 一次，记录对白覆盖机检明细。不进默认全量跑。

产物：output/real-flow-check/<pid>/
    <stage>.md          每阶段最终成稿副本
    metrics.json        每阶段机检/字符数/调用数/结构指标
    debug/trace/*.json  完整 prompt 轨迹（AIVIDEO_DEBUG_TRACE=1）
    history-<stage>.md  历史成稿副本（对照用）
    summary.json        汇总

纪律：只读 data/ 原件（sqlite ro / 文件复制）；临时项目全部在 output/ 下；
harness 进程的 DB 全局重绑到 output/real-flow-check/_harness_state/，
并清空 AIVIDEO_PG_DSN，确保任何 DB 副作用都落在隔离区。
"""

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / "output" / "real-flow-check"
STATE = OUT / "_harness_state"
PREPACK = OUT / "_prepack"          # b0285bc 技能树（A/B 用）
PREPACK_COMMIT = "b0285bc"

STAGES = ("script", "asset", "storyboard", "feed")
DRAFT_FILE = {
    "script": "剧本.md",
    "asset": "assets.md",
    "storyboard": "分镜.md",
    "feed": "feed.md",
}
HISTORY = {
    "58a8ad3c2c77": {"script": ROOT / "data/web_projects/58a8ad3c2c77/_内部_/剧本.md"},
    "962f81776136": {"script": ROOT / "data/web_projects/962f81776136/_内部_/剧本.md"},
    "93874d8761e6": {
        "storyboard": ROOT / "data/web_projects/93874d8761e6/_内部_/分镜.md",
        "script": None,  # 历史剧本在 spec.json 里，下面单独取
    },
}


# ---------------------------------------------------------------- env / 隔离
def setup_env(port):
    os.environ["AIVIDEO_AI_URL"] = "http://127.0.0.1:%s" % port
    os.environ["AIVIDEO_AI_AUTOSTART"] = "1"
    os.environ["AIVIDEO_DEBUG_TRACE"] = "1"
    os.environ["AGENTS_RPC_QUIET"] = "1"
    # harness 进程绝不连生产 PG。置一个 truthy 空白值：load_dotenv(override=False)
    # 会保留它，而 pg_store.dsn().strip() 得到空串 → SQLite 隔离区。
    os.environ["AIVIDEO_PG_DSN"] = " "


setup_env(8799)  # 默认端口，main 里按参数再设一次

import end.db as db  # noqa: E402

db.DB_PATH = STATE / "aivideo.db"
db.DATA = STATE / "web_projects"

from end import render_loop  # noqa: E402
from end import server as end_server  # noqa: E402  （只用 _rule_repair，folder 参数化）
from end.ai_client import (  # noqa: E402
    ask_text,
    load_skill_pack as rpc_load_pack,
    write as ai_write,
)
from end.script_review import confirm_script  # noqa: E402
from end.stage_gates import auto_gate_action  # noqa: E402
from end.stage_runner import (  # noqa: E402
    REPAIR_LIMIT,
    accept_pipeline,
    carried_text,
    check_stage,
    execute,
    initial_pipeline,
    stages_for,
)
import locks as locks_mod  # noqa: E402

end_server.DATA = db.DATA

# 计量包装：只计数，不改行为。
RPC_COUNTS = {}
_orig_post = None


def install_rpc_counter():
    global _orig_post
    from end import ai_client

    _orig_post = ai_client._post

    def counted(url, method, params, timeout):
        RPC_COUNTS[method] = RPC_COUNTS.get(method, 0) + 1
        return _orig_post(url, method, params, timeout)

    ai_client._post = counted


# ---------------------------------------------------------------- 案例构造
def ro_conn():
    return sqlite3.connect("file:%s?mode=ro" % (ROOT / "data" / "aivideo.db"), uri=True)


def db_brief(pid):
    con = ro_conn()
    try:
        row = con.execute("SELECT brief FROM projects WHERE id=?", (pid,)).fetchone()
        return str(row[0]) if row else ""
    finally:
        con.close()


def base_locks(**over):
    locks = locks_mod.blank_locks()
    locks.update({
        "track": "1",
        "source": "1",
        "model": "h3",
        "aspect": "16:9",
        "combat": "none",
        "material_mode": "M1",
    })
    locks.update(over)
    return locks


def build_cases():
    cases = []

    # 案例 1：凝视（真实 brief + 真实 locks + 上传读图 intake；打戏 R2 锁）
    pid = "58a8ad3c2c77"
    src = ROOT / "data/web_projects" / pid
    locks = json.loads((src / "locks.json").read_text(encoding="utf-8"))
    cases.append({
        "pid": pid,
        "label": "凝视（猫特写 10s，R2 锁，M2 上传素材）",
        "brief": db_brief(pid),
        "locks": locks,
        "intake_src": src / "intake.json",
        "history": HISTORY[pid],
    })

    # 案例 2：发丝救援/眼睛先下班（brief 由历史成稿前提反推；locks 按历史路线.md）
    pid = "962f81776136"
    cases.append({
        "pid": pid,
        "label": "眼睛先下班（深夜加班 60s，滴眼液救援，非打戏）",
        "brief": (
            "发丝救援：深夜加班的女生三天没洗头，乌发油塌贴脸，眼睛干涩发红仍不停改稿。"
            "男主一直站在门口，走上前轻轻合上她的笔记本，把海露滴眼液塞进她手心，"
            "替她做了个决定：今晚，眼睛先下班。她仰头滴下一滴，红血丝被冲淡，"
            "眼睛水润清亮，卸下防备地笑了。"
        ),
        "locks": base_locks(
            duration_seconds=60,
            seams=["1", "2", "3", "4"],
            style="2D中式水墨 · 淡雅留白 · 克制冷调",
            style_look="2D中式水墨 · 淡雅留白 · 克制冷调",
        ),
        "intake_src": None,
        "history": HISTORY[pid],
    })

    # 案例 3：红白喜事（brief 由历史剧本/分镜反推；120s 契约婚姻复仇，非打戏 track1）
    pid = "93874d8761e6"
    cases.append({
        "pid": pid,
        "label": "红白喜事（契约婚姻 120s，婚礼猝死+遗产反转，非打戏）",
        "brief": (
            "红白喜事：沈棠与病重的顾深契约结婚，各取所需。民政局领证时顾深压抑着剧烈咳嗽，"
            "顾母在玻璃隔断外审视沈棠。喜宴上亲戚嘲讽这婚撑不过三天，堂哥逼酒催生，"
            "沈棠按住顾深颤抖的手腕替他挡酒，婚纱侧袋里露出一角泛黄的儿童照片。"
            "宣誓台上司仪念到「直到死亡将我们分开」，顾深倒地身亡，红酒溅白婚纱。"
            "律师当场宣布：婚前特别授权协议及遗嘱补充条款生效，顾氏全部遗产由合法妻子沈棠继承。"
            "顾母和堂哥才发现这是一场精心设计的局。阴影里一个瘦小的孩子轻声喊「妈妈」，"
            "沈棠猛地一僵——画面黑屏。"
        ),
        "locks": base_locks(
            duration_seconds=120,
            seams=["1", "2", "3", "4"],
            style="电影感写实 · 高对比布光 · 冷峻克制",
            style_look="电影感写实 · 高对比布光 · 冷峻克制",
        ),
        "intake_src": None,
        "history": HISTORY[pid],
    })

    # 案例 4：真实事故项目 823e80c34eb9（对白被压缩误判回归，9dfb7da/8d0f288）。
    # 主库无此 pid（projects 表查无），brief 由磁盘 剧本.md/路线.md 反推（同案例 2/3 法）。
    # disk_seed：--stage 重跑时前置成稿/spec/locks 取真实项目磁盘原件（只读复制），
    # 保证回归输入恒为事故现场；stage_only：不进默认全量跑，避免多余真实调用。
    pid = "823e80c34eb9"
    src = ROOT / "data/web_projects" / pid
    cases.append({
        "pid": pid,
        "label": "从容时刻·舒缓凝胶（真实事故 60s：对白压缩误判回归，磁盘成稿 feed 重跑）",
        "brief": db_brief(pid) or (
            "从容时刻·舒缓凝胶：敏感肌女生面部泛红起皮、干痒，在社交场合焦虑自卑。"
            "教室小组展示上她声音发颤、说不下去，同学关切询问，她只能尴尬遮挡；"
            "夜晚朋友聚会合影时她侧脸躲镜头，慌乱掏出闲置已久的旧面霜胡乱涂抹，"
            "厚重质地反而让皮肤更不适。清晨浴室镜前她终于醒悟——不能再凑合了，"
            "把旧面霜扔进垃圾桶，拿出一支设计简约的舒缓凝胶，将透明啫喱轻轻点涂在泛红处。"
            "此后皮肤状态稳定透亮，她自信走在阳光斑驳的街道，在咖啡馆与新朋友融洽交谈，"
            "最后面对镜头自然微笑：普通生活可以随性，但状态不能将就。"
        ),
        "locks": json.loads((src / "locks.json").read_text(encoding="utf-8")),
        "intake_src": None,
        "history": {
            "script": src / "_内部_" / "剧本.md",
            "storyboard": src / "_内部_" / "分镜.md",
            "feed": src / "_内部_" / "feed.md",
        },
        "disk_seed": src,
        "stage_only": True,
    })

    # 案例 5：风景片/无角色宣传片（真实事故 2f666ecb4f77「丝路新通」）。
    # 全片 出场：无、仅旁白 VO。A' 应让资产骨架=场景卡并通过资产机检；
    # B 的剧本门 cast 一致性不应对意图性无角色误拦。进默认全量跑。
    pid = "2f666ecb4f77"
    cases.append({
        "pid": pid,
        "label": "丝路新通·风景宣传片（无角色 60s：A'/B 根因修复回归）",
        "brief": (
            "开篇以明亮清晰的高空卫星视角俯瞰中国西北，一条金色光带从兰州向西北延伸，"
            "逐渐过渡为古代驼队剪影。短镜头切换：驼队剪影溶解为祁连雪水汇聚的河流，"
            "水流冲刷出河西走廊农田，玉米种子在明亮光线下空中缓慢悬浮旋转。农田纹理切换为"
            "光伏板矩阵与风机阵列，电流汇聚成蓝色光河向东流动。蓝色光流进入庆阳数据中心，"
            "聚焦机柜指示灯规律脉冲。画面裂解为发光字符（Token）粒子放射飞向世界地图，"
            "三条光路（种子、电、Token）与古丝路轨迹重叠。最后光带收束为巨大汉字「通」，"
            "淡出回归开头驼队剪影与光带叠化。整体明亮、主体明确、转场干净。"
        ),
        "locks": base_locks(
            duration_seconds=60,
            seams=["1", "2", "3", "4"],
            style="极高饱和色块 · 对称构图 · 大红/靛青对比 · 民艺纹样",
            style_look="极高饱和色块 · 对称构图 · 大红/靛青对比 · 民艺纹样",
        ),
        "intake_src": None,
        "history": {"script": ROOT / "tests" / "fixtures" / "silvroad_2f666ecb4f77_no_cast.md"},
    })
    return cases


def seed_disk_project(case, folder):
    """disk_seed 案例：把真实项目磁盘原件复制到隔离主目录（只读 data/）。

    前置成稿（剧本/资产/分镜）、spec.json、locks.json、分镜契约标记全部取事故
    现场原件，使 --stage 重跑的输入与活项目当时完全一致。每次重跑都刷新，
    回归不依赖此前是否跑过主流程。
    """
    src = Path(case["disk_seed"])
    folder = Path(folder)
    (folder / "_内部_").mkdir(parents=True, exist_ok=True)
    for stage in ("script", "asset", "storyboard"):
        draft = src / "_内部_" / DRAFT_FILE[stage]
        if draft.is_file():
            shutil.copyfile(draft, folder / "_内部_" / DRAFT_FILE[stage])
    for name in ("spec.json", "locks.json"):
        if (src / name).is_file():
            shutil.copyfile(src / name, folder / name)
    from storyboard_contract import MARKER

    marker = src / "_内部_" / MARKER
    if marker.is_file():
        shutil.copyfile(marker, folder / "_内部_" / MARKER)


def setup_project(case, model, suffix=""):
    pid = case["pid"] + suffix
    folder = OUT / pid
    (folder / "_内部_").mkdir(parents=True, exist_ok=True)
    locks_mod.write_locks(folder, case["locks"])
    if not (folder / "spec.json").is_file():
        (folder / "spec.json").write_text("{}\n", encoding="utf-8")
    if case.get("intake_src") and Path(case["intake_src"]).is_file():
        shutil.copyfile(case["intake_src"], folder / "intake.json")
    # 历史成稿副本（只读对照）
    for stage, path in (case.get("history") or {}).items():
        if path and Path(path).is_file():
            shutil.copyfile(path, folder / ("history-%s.md" % stage))
    if case["pid"] == "93874d8761e6" and not suffix:
        spec = json.loads((ROOT / "data/web_projects/93874d8761e6/spec.json").read_text(encoding="utf-8"))
        (folder / "history-script.md").write_text(str(spec.get("script") or ""), encoding="utf-8")
    # 暂停 gate：is_running(pid)=False → execute 内的 _announce_write_stage 不写 DB。
    render_loop.gate_for(pid).pause("real-flow-check harness")
    project = {
        "id": pid,
        "brief": case["brief"],
        "model": model,
        "template": "short-drama-director",
        "title": "",
        "messages": [],
        "progress": {"pipeline": initial_pipeline("feed"), "debug_llm": False},
    }
    return project, folder


# ---------------------------------------------------------------- 结构指标
def script_metrics(text):
    text = str(text or "")
    scenes = re.findall(r"(?m)^##\s*EP\d+-SC\d+", text)
    return {
        "chars": len(text),
        "scenes": len(scenes),
        "has_duration_target": bool(re.search(r"DURATION_TARGET", text)),
        "has_aspect": bool(re.search(r"ASPECT_RATIO", text)),
        "has_end_mark": "本集结束" in text,
        "dialogue_lines": len(re.findall(r"(?m)^[^\n（▲【]{1,12}[：:]", text)),
    }


def asset_metrics(text, folder, locks):
    from Agents.workers.asset_skeleton import asset_skeleton

    text = str(text or "")
    blocks = re.findall(r"(?m)^#{2,6}\s*\*{0,2}\s*图\s*(\d+)", text)
    script = (Path(folder) / "_内部_" / "剧本.md").read_text(encoding="utf-8") if (Path(folder) / "_内部_" / "剧本.md").is_file() else ""
    skeleton = asset_skeleton({"script": script, "locks": locks or {}})
    return {
        "chars": len(text),
        "blocks": len(blocks),
        "skeleton_slots": len(skeleton.get("assets") or []),
        "grid_blocks": text.count("九宫格"),
        "scene_lock_sentence": ("仅允许摄影机移动。" in text) or ("允许按子区域切换机位与视角。" in text),
    }


def storyboard_metrics(text):
    text = str(text or "")
    shots = re.findall(r"(?m)^##\s*S\d+", text)
    durations = [int(x) for x in re.findall(r"(?m)^时长[：:]\s*(\d+)", text)]
    return {
        "chars": len(text),
        "shots": len(shots),
        "duration_sum": sum(durations),
        "duration_lines": len(durations),
        "action_lines": len(re.findall(r"(?m)^动作[：:]", text)),
        "camera_lines": len(re.findall(r"(?m)^景别机位[：:]", text)),
        "asset_lines": len(re.findall(r"(?m)^资产[：:]", text)),
    }


def feed_metrics(text, locks):
    from end.stages.feed_format import _feed_units, _unit_declared_seconds

    text = str(text or "")
    units = _feed_units(text)
    declared = [_unit_declared_seconds(u) for u in units]
    fields = ("总体描述:", "参考素材引用:", "分镜:", "台词:", "音效 / BGM:", "风格 / 情绪:", "负向清单:")
    return {
        "chars": len(text),
        "units": len(units),
        "declared_seconds": [d for d in declared if d is not None],
        "declared_sum": sum(d for d in declared if d is not None),
        "fields_present": {f: text.count(f) for f in fields},
        "shot_ranges": len(re.findall(r"分镜\d+（\d{2}:\d{2}\.\d{3}-\d{2}:\d{2}\.\d{3}）", text)),
        "no_shot_at_syntax": ("[Shot " not in text),
    }


def stage_metrics(folder, stage, locks):
    path = Path(folder) / "_内部_" / DRAFT_FILE[stage]
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    if stage == "script":
        return script_metrics(text)
    if stage == "asset":
        return asset_metrics(text, folder, locks)
    if stage == "storyboard":
        return storyboard_metrics(text)
    return feed_metrics(text, locks)


# ---------------------------------------------------------------- trace 计量
def trace_records(folder):
    directory = Path(folder) / "debug" / "trace"
    rows = []
    if directory.is_dir():
        for path in sorted(directory.glob("*.json")):
            if not path.stem.isdigit():
                continue
            try:
                rows.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                pass
    return rows


def latest_trace(folder, stage, seen_ids):
    rows = [r for r in trace_records(folder) if r.get("stage") == stage and r.get("id") not in seen_ids]
    if not rows:
        return None
    return rows[-1]


def trace_stats(record):
    if not record:
        return {"trace_id": "", "traced_calls": 0, "traced_input_chars": 0}
    prompts = (record.get("input") or {}).get("prompts") or []
    return {
        "trace_id": record.get("id"),
        "traced_calls": len(prompts),
        "traced_input_chars": sum(len(str(p)) for p in prompts),
        "trace_error": record.get("error") or "",
    }


def mount_files(stage, mount_header_text):
    """本阶段实际挂载的技能文件（与生产同一解析器，只读计量）。"""
    from AI.skills.registry import pack_cohorts, parse_route, suite_files

    task = {"script": "script", "asset": "asset", "storyboard": "storyboard", "feed": "feed"}.get(stage)
    if not task:
        return {}
    code = {"script": "P1", "asset": "P2", "storyboard": "P3", "feed": "P4"}[stage]
    try:
        files = suite_files(task, str(mount_header_text or ""))
        return {
            "route": parse_route(mount_header_text, code),
            "files": files,
            "file_count": len(files),
            "cohorts": len(pack_cohorts(files)),
        }
    except Exception as error:
        return {"mount_error": str(error)}


# ---------------------------------------------------------------- 主驱动
def run_project(case, model, write_model, load_pack, max_chain=40):
    project, folder = setup_project(case, model)
    pid = project["id"]
    locks = locks_mod.read_locks(folder)
    pipeline = project["progress"]["pipeline"]
    records = []
    seen_trace = set()
    extra_script_rewrites = 0
    extra_storyboard_rewrites = 0
    stopped_reason = ""
    t_project = time.time()

    print("\n==== %s %s ====" % (pid, case["label"]), flush=True)
    for step in range(max_chain):
        project["progress"]["pipeline"] = pipeline
        current = pipeline.get("current") or ""
        t0 = time.time()
        try:
            outcome = execute(project, folder, locks, write_model=write_model, load_pack=load_pack)
        except Exception as error:
            traceback.print_exc()
            records.append({"step": step, "stage": current, "fatal": str(error), "elapsed": round(time.time() - t0, 1)})
            stopped_reason = "execute 异常：%s" % error
            break
        elapsed = round(time.time() - t0, 1)
        spec = outcome.get("spec")
        if isinstance(spec, dict):
            (folder / "spec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
        progress = outcome.get("progress") or {}
        pipeline = dict(progress.get("pipeline") or pipeline)
        stage = outcome.get("used_stage") or pipeline.get("current") or current
        passed = bool(pipeline.get("passed"))
        report = str(pipeline.get("report") or "")
        rec = {
            "step": step,
            "stage": stage,
            "elapsed": elapsed,
            "passed": passed,
            "report": report[:2000],
            "terminal": outcome.get("terminal"),
            "semantic_status": pipeline.get("semantic_status", ""),
            "repairs": pipeline.get("repairs", 0),
            "worker_exhausted": bool(pipeline.get("worker_exhausted")),
        }
        tr = latest_trace(folder, stage, seen_trace)
        if tr:
            seen_trace.add(tr.get("id"))
        rec.update(trace_stats(tr))
        rec["mount"] = outcome.get("mount") or ""
        if stage in STAGES:
            rec["mount_info"] = mount_files(stage, rec["mount"])
            rec["metrics"] = stage_metrics(folder, stage, locks)
            draft = folder / "_内部_" / DRAFT_FILE[stage]
            if draft.is_file():
                shutil.copyfile(draft, folder / ("%s.md" % stage))
        records.append(rec)
        print("[%s] step=%d stage=%s passed=%s calls=%s chars=%s %.1fs %s" % (
            pid, step, stage, passed, rec.get("traced_calls"),
            (rec.get("metrics") or {}).get("chars"), elapsed,
            ("report=" + report[:160].replace("\n", " | ")) if report else ""), flush=True)

        if outcome.get("terminal") == "ready":
            stopped_reason = "ready（不应在 feed 前出现）"
            break

        # feed 门通过即止于 feed（不进 seam/finish/render）。
        if stage == "feed" and passed:
            stopped_reason = "feed 门通过，止于 feed"
            break

        action = auto_gate_action(outcome)

        # 剧本门：人工「继续」。
        if stage == "script" and action == "stop":
            if passed:
                accept_suspects = pipeline.get("semantic_status") == "suspect"
                ok, reason = confirm_script(folder, accept_suspects=accept_suspects, brief=project["brief"])
                rec["human_confirm"] = {"ok": ok, "reason": reason, "accept_suspects": accept_suspects}
                if ok:
                    pipeline, _step = accept_pipeline(pipeline, locks, folder=folder, brief=project["brief"])
                    continue
                if extra_script_rewrites < 1:
                    extra_script_rewrites += 1
                    pipeline["action"] = "rewrite"
                    pipeline["repair"] = reason
                    pipeline["passed"] = False
                    continue
                stopped_reason = "剧本语义审查未过且重写预算用尽：%s" % reason
                break
            # 机检/语义失败停在剧本门：限一次重写。
            if extra_script_rewrites < 1:
                extra_script_rewrites += 1
                pipeline["action"] = "rewrite"
                pipeline["repair"] = report or pipeline.get("repair") or "机检没过"
                pipeline["passed"] = False
                continue
            stopped_reason = "剧本门失败：%s" % report[:300]
            break

        if action == "advance":
            pipeline, _step = accept_pipeline(pipeline, locks, folder=folder, brief=project["brief"])
            if pipeline.get("action") == "wait":
                stopped_reason = "accept_pipeline 拒绝进入下游：%s" % pipeline.get("report")
                break
            continue

        if action == "retry_write":
            pipeline["auto_retries"] = int(pipeline.get("auto_retries") or 0) + 1
            pipeline["action"] = "write"
            pipeline["retry_write"] = False
            pipeline["passed"] = True
            pipeline["repair"] = ""
            pipeline["report"] = ""
            pipeline["check"] = ""
            pipeline["repairs"] = 0
            continue

        if action == "rewrite":
            ruled = end_server._rule_repair(project, folder, locks, pipeline)
            if ruled is not None:
                pipeline = ruled
                if pipeline.get("passed"):
                    pipeline, _step = accept_pipeline(pipeline, locks, folder=folder, brief=project["brief"])
                    continue
            if str(pipeline.get("check") or "") == "machine":
                pipeline["machine_repairs"] = int(pipeline.get("machine_repairs") or 0) + 1
                pipeline["repairs"] = 0
            pipeline["action"] = "rewrite"
            pipeline["repair"] = pipeline.get("report") or pipeline.get("repair") or ""
            pipeline["check"] = ""
            pipeline["retry_write"] = False
            pipeline.pop("repair_choices", None)
            pipeline.pop("repair_round", None)
            continue

        # action == "stop"
        if stage == "storyboard" and not passed and extra_storyboard_rewrites < 1:
            extra_storyboard_rewrites += 1
            pipeline["action"] = "rewrite"
            pipeline["repair"] = report
            pipeline["passed"] = False
            pipeline["repairs"] = 0
            pipeline["machine_repairs"] = 0
            pipeline.pop("worker_exhausted", None)
            continue
        stopped_reason = "阶段 %s 停在门上（auto_gate_action=stop）：%s" % (stage, report[:300])
        break
    else:
        stopped_reason = "链步数达到上限 %d" % max_chain

    # 最终机检复核 + 结构指标 + 历史对照
    final = {}
    for stage in STAGES:
        draft = folder / "_内部_" / DRAFT_FILE[stage]
        if not draft.is_file():
            continue
        passed, report = check_stage(folder, stage, locks, "")
        metrics = stage_metrics(folder, stage, locks)
        entry = {"final_check_passed": passed, "final_check_report": report[:2000], "metrics": metrics}
        hist = folder / ("history-%s.md" % stage)
        if hist.is_file():
            htext = hist.read_text(encoding="utf-8")
            if stage == "script":
                entry["history_metrics"] = script_metrics(htext)
            elif stage == "storyboard":
                entry["history_metrics"] = storyboard_metrics(htext)
        final[stage] = entry
        # 最终成稿副本
        shutil.copyfile(draft, folder / ("%s.md" % stage))

    summary = {
        "pid": pid,
        "label": case["label"],
        "brief": case["brief"],
        "locks": locks,
        "model": model,
        "folder": str(folder),
        "stopped_reason": stopped_reason,
        "project_elapsed": round(time.time() - t_project, 1),
        "rpc_counts": dict(RPC_COUNTS),
        "steps": records,
        "final": final,
    }
    (folder / "metrics.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("==== %s 结束：%s（%.1fs）====" % (pid, stopped_reason, summary["project_elapsed"]), flush=True)
    return summary


# ---------------------------------------------------------------- A/B（裁剪前包）
def materialize_prepack():
    """git show b0285bc:<path> 逐文件取出 SK-03 前技能树（只读 git 操作）。"""
    if (PREPACK / ".done").is_file():
        return
    listing = subprocess.run(
        ["git", "-c", "core.quotepath=off", "ls-tree", "-r", PREPACK_COMMIT, "--name-only", "--", "AI/skills"],
        cwd=str(ROOT), capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    n = 0
    for rel in listing:
        if not rel.strip():
            continue
        blob = subprocess.run(
            ["git", "show", "%s:%s" % (PREPACK_COMMIT, rel)],
            cwd=str(ROOT), capture_output=True, check=True,
        ).stdout
        dest = PREPACK / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(blob)
        n += 1
    (PREPACK / ".done").write_text("%d files from %s\n" % (n, PREPACK_COMMIT), encoding="utf-8")
    print("prepack materialized: %d files" % n, flush=True)


class PrepackRegistry:
    """把 registry 的 SUITE/HOST 指到裁剪前树，并清缓存；退出时还原。"""

    def __init__(self):
        from AI.skills import registry

        self.registry = registry
        self.saved = (registry.SUITE, registry.HOST, registry._SLICE,
                      dict(registry._ORIGINAL_CACHE), registry._DIRECTOR_TEXT, registry._MERGE_DIRECTOR)

    def __enter__(self):
        r = self.registry
        r.SUITE = PREPACK / "AI/skills/manju-laoli-skill"
        r.HOST = PREPACK / "AI/skills/short-drama-director/host"
        r._SLICE = None
        r._ORIGINAL_CACHE.clear()
        r._DIRECTOR_TEXT = ""
        r._MERGE_DIRECTOR = ""
        return r

    def __exit__(self, *exc):
        r = self.registry
        r.SUITE, r.HOST, r._SLICE, cache, r._DIRECTOR_TEXT, r._MERGE_DIRECTOR = self.saved
        r._ORIGINAL_CACHE.clear()
        r._ORIGINAL_CACHE.update(cache)
        return False


def local_write_factory(model):
    """A/B 用进程内 write：与 AI.api.write 同路由（asset→P2 loop，其余→layout.write）。"""
    from AI.agent.layout import AgentLayout
    from AI.qwen_api.graph import bind_trace_prompts

    layout = AgentLayout()

    def write(brief, skill_pack, debug_dir=None, model=None, template=None, trace_prompts=None, job_id=""):
        from AI.skills.registry import suite_task_for

        model = model or None
        if suite_task_for(brief) == "asset":
            from Agents.machine_check import check_asset_draft
            from Agents.text import complete_text
            from Agents.workers.asset import run_p2_asset_loop

            def complete(role, messages):
                return complete_text(role, messages, model=model, trace_path=str(trace_prompts or ""))

            result = run_p2_asset_loop(
                brief, skill_pack=skill_pack, model=model, complete=complete,
                checker=lambda text, min_blocks: check_asset_draft(text, min_blocks=min_blocks),
            )
            return {
                "image_prompts": result.get("image_prompts") or result.get("draft") or "",
                "partials": [],
                "p2": {"status": result.get("status"), "passed": bool(result.get("passed"))},
            }
        with bind_trace_prompts(str(trace_prompts or "")):
            return layout.write(brief, skill_pack, debug_dir=debug_dir, model=model, template=template, job_id=job_id)

    return write


def run_ab(pid, stage, model, max_chain=12):
    """用裁剪前包重跑单个阶段一次（隔离归因）。前置成稿取主跑磁盘稿。"""
    materialize_prepack()
    cases = {c["pid"]: c for c in build_cases()}
    case = cases[pid]
    main_folder = OUT / pid
    if not main_folder.is_dir():
        raise SystemExit("先跑主流程再 A/B：%s 不存在" % main_folder)
    ab_case = dict(case)
    project, folder = setup_project(ab_case, model, suffix="-ab-%s" % stage)
    # 复制前置阶段成稿与 spec
    order = list(STAGES)
    idx = order.index(stage)
    for prev in order[:idx]:
        src = main_folder / "_内部_" / DRAFT_FILE[prev]
        if src.is_file():
            shutil.copyfile(src, folder / "_内部_" / DRAFT_FILE[prev])
    if (main_folder / "spec.json").is_file():
        spec = json.loads((main_folder / "spec.json").read_text(encoding="utf-8"))
        # 去掉本阶段及下游字段，保留前置
        drop = {"script": ("script", "internal", "title"), "asset": ("image_prompts", "assets"),
                "storyboard": ("storyboard", "previs", "shots", "storyboard_contract", "storyboard_hold"),
                "feed": ("feed", "feed_units", "shots")}
        for s in order[idx:]:
            for key in drop.get(s, ()):
                spec.pop(key, None)
        (folder / "spec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    locks = locks_mod.read_locks(folder)
    accepted = order[:idx] if idx else ["recon"]  # recon 占位避免再跑赛道分流
    pipeline = initial_pipeline("feed")
    pipeline.update({"accepted": accepted, "current": stage, "action": "write", "passed": True})
    project["progress"]["pipeline"] = pipeline

    from AI.skills import registry as local_registry

    def local_load_pack(template=None, context="", stage_code="P4"):
        return local_registry.load_skill_pack(template, context, stage_code)

    write_model = local_write_factory(model)
    records = []
    seen_trace = set()
    with PrepackRegistry():
        t0 = time.time()
        try:
            outcome = execute(project, folder, locks, write_model=write_model, load_pack=local_load_pack)
        except Exception as error:
            traceback.print_exc()
            records.append({"stage": stage, "fatal": str(error)})
            outcome = None
        elapsed = round(time.time() - t0, 1)
        if outcome is not None:
            spec = outcome.get("spec")
            if isinstance(spec, dict):
                (folder / "spec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
            progress = outcome.get("progress") or {}
            pipeline = dict(progress.get("pipeline") or {})
            passed = bool(pipeline.get("passed"))
            report = str(pipeline.get("report") or "")
            tr = latest_trace(folder, stage, seen_trace)
            rec = {"stage": stage, "elapsed": elapsed, "passed": passed, "report": report[:2000]}
            rec.update(trace_stats(tr))
            rec["mount"] = outcome.get("mount") or ""
            rec["mount_info"] = mount_files(stage, rec["mount"])
            rec["metrics"] = stage_metrics(folder, stage, locks)
            records.append(rec)
            draft = folder / "_内部_" / DRAFT_FILE[stage]
            if draft.is_file():
                shutil.copyfile(draft, folder / ("%s.md" % stage))
                shutil.copyfile(draft, main_folder / ("%s-ab.md" % stage))
            print("[AB %s:%s] passed=%s calls=%s %.1fs %s" % (
                pid, stage, passed, rec.get("traced_calls"), elapsed, report[:200].replace("\n", " | ")), flush=True)
    summary = {
        "pid": pid, "stage": stage, "pack": PREPACK_COMMIT,
        "folder": str(folder), "steps": records,
        "rpc_counts": dict(RPC_COUNTS),
    }
    (folder / "metrics.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


# ---------------------------------------------------------------- 当前包单阶段重跑（修复确认）
def audit_asset_format(folder):
    """只读抽查：资产成稿机械格式行在位 + 模型创意行保留。

    对照 asset-raw-model.md（write 返回的模型原稿，程序补丁前）：
    - 每块按「种类：」行判型，核对机检要求的机械格式行；
    - 原稿创意行必须逐行保留（允许已知程序变换：音色速览→≤8 词音色速览、
      九宫格跨图引用括号删除）；新增行单独列出供人工归因。
    """
    from end.stage_runner import _CROSS_REF_PARENS, _PROP_FIELDS, _asset_pieces

    folder = Path(folder)
    draft = folder / "_内部_" / "assets.md"
    final_text = draft.read_text(encoding="utf-8") if draft.is_file() else ""
    raw_path = folder / "asset-raw-model.md"
    raw_text = raw_path.read_text(encoding="utf-8") if raw_path.is_file() else ""
    raw_pieces = {num: body for num, body in _asset_pieces(raw_text)}
    rows = []
    for number, body in _asset_pieces(final_text):
        lines = body.splitlines()
        title = lines[0] if lines else ""
        kind = ""
        for line in lines:
            if line.startswith("种类："):
                kind = line.split("：", 1)[1].strip()
                break
        if not kind:
            for marker, name in (("（角色）", "角色"), ("（道具）", "道具"),
                                 ("（九宫格）", "九宫格"), ("（母版）", "场景母版")):
                if marker in title:
                    kind = name
                    break
        compact = body.replace(" ", "")
        checks = {
            "16:9": bool(re.search(r"16\s*[:：]\s*9", body)),
            "全图共4格": bool(re.search(r"全图共\s*4\s*格", body)),
            "声纹": "声纹" in body,
            "道具设定图": "道具设定图" in body,
            "PROP_FIELDS": all(f.replace(" ", "") in compact for f in _PROP_FIELDS),
            "全图共9格": bool(re.search(r"全图共\s*9\s*格", body)),
        }
        if kind == "角色":
            required = ("16:9", "全图共4格", "声纹")
        elif kind == "道具":
            required = ("16:9", "全图共4格", "道具设定图", "PROP_FIELDS")
        elif kind == "九宫格":
            required = ("16:9", "全图共9格")
        else:
            required = ("16:9",)
        missing = [k for k in required if not checks[k]]
        raw_body = raw_pieces.get(number, "")
        final_lines = {l.strip() for l in body.splitlines() if l.strip()}
        raw_lines = {l.strip() for l in raw_body.splitlines() if l.strip()}
        dropped = []
        for line in sorted(raw_lines):
            if line in final_lines:
                continue
            if line.replace("音色速览", "≤8 词音色速览", 1) in final_lines:
                continue
            if _CROSS_REF_PARENS.sub("", line).strip() in final_lines:
                continue
            dropped.append(line)
        rows.append({
            "figure": number,
            "title": title,
            "kind": kind,
            "required_missing": missing,
            "checks": checks,
            "creative_lines_dropped": dropped,
            "lines_added": sorted(final_lines - raw_lines),
        })
    return {
        "blocks": len(rows),
        "raw_draft_available": bool(raw_text.strip()),
        "all_required_present": all(not r["required_missing"] for r in rows),
        "creative_preserved": all(not r["creative_lines_dropped"] for r in rows),
        "rows": rows,
    }


def trace_role_counts(record):
    prompts = ((record or {}).get("input") or {}).get("prompts") or []
    return {
        "generator_prompts": sum(1 for p in prompts if "你是 P2 资产提示词的生成员" in str(p)),
        "critic_prompts": sum(1 for p in prompts if "你是 P2 资产提示词的审查员" in str(p)),
    }


def _head_short():
    """当前 HEAD 短哈希（只读 git），给 metrics 的 pack 标签用。"""
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(ROOT), capture_output=True, text=True, check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _feed_dialogue_lines(feed_text):
    """每个封装单元「台词:」栏的原文行（到下一字段头为止）。"""
    from end.stages.feed_format import _feed_units

    other_fields = ("总体描述:", "参考素材引用:", "分镜:", "音效 / BGM:", "风格 / 情绪:", "负向清单:")
    rows = []
    for index, unit in enumerate(_feed_units(str(feed_text or "")), 1):
        collected = []
        active = False
        for line in unit.splitlines():
            stripped = line.strip()
            if stripped.startswith("台词:") or stripped.startswith("台词："):
                active = True
                rest = re.split(r"[:：]", stripped, 1)[-1].strip()
                if rest:
                    collected.append(rest)
                continue
            if not active:
                continue
            if (
                any(stripped.startswith(f) for f in other_fields)
                or stripped.startswith("资产：")
                or stripped.startswith("duration")
            ):
                active = False
                continue
            if stripped:
                collected.append(stripped)
        rows.append({"unit": index, "dialogue_lines": collected})
    return rows


def audit_feed_dialogue(folder, locks):
    """对白覆盖机检明细（只读）：逐句记录精确/本体匹配，复算 feed_duration_failures。

    与生产 check_stage('feed') 同源：feed 先归一 \" 转义；空标记「无」由
    storyboard_spoken_lines 跳过。covered=exact or body；body_only 即修复
    容忍的说话人格式差异（女生：X vs 女生说："X"）。
    """
    from end.stages.feed_format import (
        _UNIT_HEAD_LINE,
        _spoken_utterance,
        feed_duration_failures,
        storyboard_spoken_lines,
    )

    folder = Path(folder)
    feed = (folder / "_内部_" / "feed.md").read_text(encoding="utf-8") if (folder / "_内部_" / "feed.md").is_file() else ""
    board = (folder / "_内部_" / "分镜.md").read_text(encoding="utf-8") if (folder / "_内部_" / "分镜.md").is_file() else ""
    spec = {}
    if (folder / "spec.json").is_file():
        try:
            spec = json.loads((folder / "spec.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            spec = {}
    feed_norm = feed.replace('\\"', '"')
    has_heads = bool(_UNIT_HEAD_LINE.search(feed))
    rows = []
    for spoken in storyboard_spoken_lines(board):
        utterance = _spoken_utterance(spoken)
        exact = spoken in feed_norm
        body = bool(utterance) and utterance in feed_norm
        rows.append({
            "spoken": spoken,
            "utterance": utterance,
            "exact_match": exact,
            "body_match": body,
            "covered": exact or body,
        })
    errors = feed_duration_failures(feed, board, spec.get("shots"), locks=locks) if has_heads else []
    empty_markers = sum(
        1 for line in board.splitlines()
        if re.match(r"^(?:对白|旁白)\s*[:：]\s*(?:无|无。|无台词|无对白)\s*$", line.strip())
    )
    return {
        "feed_has_unit_heads": has_heads,
        "storyboard_spoken_count": len(rows),
        "empty_markers_skipped": empty_markers,
        "all_covered": all(r["covered"] for r in rows),
        "covered_by_body_only": [r["spoken"] for r in rows if r["covered"] and not r["exact_match"]],
        "missing": [r["spoken"] for r in rows if not r["covered"]],
        "spoken_rows": rows,
        "feed_dialogue": _feed_dialogue_lines(feed),
        "duration_failures": errors,
        "dialogue_compression_errors": [e for e in errors if e.startswith("对白被压缩")],
    }


def feed_debug_stats(folder):
    """debug/feed-debug.jsonl 的真实调用计量（生成侧 specialist/director 每节点一条）。

    critic 调用不在此日志里；真实模型总调用数看 rpc_counts['text.complete']。
    """
    path = Path(folder) / "debug" / "feed-debug.jsonl"
    if not path.is_file():
        return {"available": False}
    attempts = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        calls = rec.get("calls") or []
        attempts.append({
            "attempt": rec.get("attempt"),
            "repair": rec.get("repair"),
            "calls": len(calls),
            "roles": [c.get("role") for c in calls],
            "skills": [c.get("skill") for c in calls],
            "input_tokens": sum(int(c.get("input_tokens") or 0) for c in calls),
            "output_tokens": sum(int(c.get("output_tokens") or 0) for c in calls),
            "finish_reasons": [c.get("finish_reason") for c in calls],
            "machine_errors": rec.get("machine_errors") or "",
            "error": rec.get("error") or "",
        })
    return {
        "available": True,
        "attempts": attempts,
        "generator_side_calls": sum(a["calls"] for a in attempts),
    }


def run_stage(pid, stage, model):
    """当前包（修复后 registry）单阶段重跑一次。镜像 run_ab 的前置成稿复制与
    pipeline setup，但不加载 prepack。只跑该阶段一次 execute，记录首检结果；
    绝不进入下游阶段，绝不触发出图/出片。"""
    cases = {c["pid"]: c for c in build_cases()}
    if pid not in cases:
        raise SystemExit("未知案例：%s" % pid)
    case = cases[pid]
    main_folder = OUT / pid
    if case.get("disk_seed"):
        # 真实事故回归：前置成稿恒取磁盘真实原件，不依赖主流程跑过没有。
        seed_disk_project(case, main_folder)
    elif not main_folder.is_dir():
        raise SystemExit("先跑主流程再重跑：%s 不存在" % main_folder)
    project, folder = setup_project(dict(case), model, suffix="-confirm-%s" % stage)
    # 复制前置阶段成稿与 spec（与 run_ab 相同，控制变量）
    order = list(STAGES)
    idx = order.index(stage)
    for prev in order[:idx]:
        src = main_folder / "_内部_" / DRAFT_FILE[prev]
        if src.is_file():
            shutil.copyfile(src, folder / "_内部_" / DRAFT_FILE[prev])
    if (main_folder / "spec.json").is_file():
        spec = json.loads((main_folder / "spec.json").read_text(encoding="utf-8"))
        drop = {"script": ("script", "internal", "title"), "asset": ("image_prompts", "assets"),
                "storyboard": ("storyboard", "previs", "shots", "storyboard_contract", "storyboard_hold"),
                "feed": ("feed", "feed_units", "shots")}
        if case.get("disk_seed") and stage == "feed":
            # 事故回归：保留真实 spec.shots（含对白/时长），与活项目事故时状态一致；
            # 只清 feed/feed_units，强制真实模型重新封装。
            drop["feed"] = ("feed", "feed_units")
        for s in order[idx:]:
            for key in drop.get(s, ()):
                spec.pop(key, None)
        (folder / "spec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    locks = locks_mod.read_locks(folder)
    accepted = order[:idx] if idx else ["recon"]
    pipeline = initial_pipeline("feed")
    pipeline.update({"accepted": accepted, "current": stage, "action": "write", "passed": True})
    project["progress"]["pipeline"] = pipeline

    from AI.skills import registry as local_registry

    def local_load_pack(template=None, context="", stage_code="P4"):
        return local_registry.load_skill_pack(template, context, stage_code)

    base_write = local_write_factory(model)
    raw_writes = []

    def write_capture(brief, skill_pack, **kwargs):
        result = base_write(brief, skill_pack, **kwargs)
        try:
            raw_writes.append(json.loads(json.dumps(result, ensure_ascii=False, default=str)))
        except (TypeError, ValueError):
            raw_writes.append({"_capture_error": "result not JSON-serializable"})
        return result

    # 复跑卫生：confirm 目录可能留着上一次运行的本阶段成稿与 debug 计量。
    # 清掉它们，避免 prior_draft 带旧稿（_extract_feed_source 的兜底上下文）、
    # feed-debug.jsonl / trace 跨运行累计。只动 harness 自己的临时目录。
    stale_draft = folder / "_内部_" / DRAFT_FILE[stage]
    if stale_draft.is_file():
        stale_draft.unlink()
    stale_debug = folder / "debug"
    if stale_debug.is_dir():
        shutil.rmtree(stale_debug)
    for name in ("%s.md" % stage, "%s-raw-model.md" % stage):
        stale = folder / name
        if stale.is_file():
            stale.unlink()

    print("\n==== CONFIRM %s:%s（当前包）====" % (pid, stage), flush=True)
    records = []
    seen_trace = set()
    t0 = time.time()
    outcome = None
    try:
        outcome = execute(project, folder, locks, write_model=write_capture, load_pack=local_load_pack)
    except Exception as error:
        traceback.print_exc()
        records.append({"stage": stage, "fatal": str(error), "elapsed": round(time.time() - t0, 1)})
    elapsed = round(time.time() - t0, 1)
    if outcome is not None:
        spec = outcome.get("spec")
        if isinstance(spec, dict):
            (folder / "spec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
        progress = outcome.get("progress") or {}
        pipeline = dict(progress.get("pipeline") or {})
        passed = bool(pipeline.get("passed"))
        report = str(pipeline.get("report") or "")
        tr = latest_trace(folder, stage, seen_trace)
        if tr:
            seen_trace.add(tr.get("id"))
        rec = {
            "stage": stage,
            "elapsed": elapsed,
            "first_check_passed": passed,
            "first_check_report": report,
            "repairs": int(pipeline.get("repairs") or 0),
            "machine_repairs": int(pipeline.get("machine_repairs") or 0),
            "rule_repairs": int(pipeline.get("rule_repairs") or 0),
            "check": str(pipeline.get("check") or ""),
            "semantic_status": pipeline.get("semantic_status", ""),
            "worker_exhausted": bool(pipeline.get("worker_exhausted")),
            "retry_write": bool(pipeline.get("retry_write")),
            "terminal": outcome.get("terminal"),
        }
        rec.update(trace_stats(tr))
        rec.update(trace_role_counts(tr))
        rec["mount"] = outcome.get("mount") or ""
        rec["mount_info"] = mount_files(stage, rec["mount"])
        rec["metrics"] = stage_metrics(folder, stage, locks)
        action = auto_gate_action(outcome)
        rec["gate_action"] = action
        # rewrite 门在生产里会先走 _rule_repair；advance 表示无需任何事后修补。
        rec["rule_repair_needed"] = action == "rewrite"
        if raw_writes:
            raw = raw_writes[-1]
            raw_text = str(raw.get("image_prompts") or raw.get("draft") or raw.get("feed") or "")
            (folder / ("%s-raw-model.md" % stage)).write_text(raw_text, encoding="utf-8")
            rec["p2"] = raw.get("p2") or {}
        if passed and action == "advance":
            nxt, _step = accept_pipeline(pipeline, locks, folder=folder, brief=project["brief"])
            rec["accept_next_stage"] = nxt.get("current")
            rec["accept_action"] = nxt.get("action")
            rec["accept_repairs_reset"] = int(nxt.get("repairs") or 0)
        draft = folder / "_内部_" / DRAFT_FILE[stage]
        if draft.is_file():
            shutil.copyfile(draft, folder / ("%s.md" % stage))
            fpassed, freport = check_stage(folder, stage, locks, "")
            rec["final_check_passed"] = fpassed
            rec["final_check_report"] = freport
        records.append(rec)
        print("[CONFIRM %s:%s] first_check=%s gate=%s repairs=%s machine_repairs=%s calls=%s %.1fs %s" % (
            pid, stage, "PASS" if passed else "FAIL", action,
            rec["repairs"], rec["machine_repairs"], rec.get("traced_calls"), elapsed,
            ("report=" + report[:200].replace("\n", " | ")) if report else ""), flush=True)
    summary = {
        "pid": pid,
        "stage": stage,
        "pack": "current@%s" % _head_short(),
        "model": model,
        "folder": str(folder),
        "steps": records,
        "rpc_counts": dict(RPC_COUNTS),
    }
    if stage == "asset":
        summary["format_audit"] = audit_asset_format(folder)
    if stage == "feed":
        summary["dialogue_audit"] = audit_feed_dialogue(folder, locks)
        summary["feed_debug"] = feed_debug_stats(folder)
    (folder / "metrics.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


# ---------------------------------------------------------------- main
def preflight(model):
    t0 = time.time()
    text = ask_text([{"role": "user", "content": "只回复两个字：正常"}], model=model, timeout=90, max_output_tokens=20)
    print("preflight ask_text -> %r (%.1fs)" % (text, time.time() - t0), flush=True)
    if not str(text or "").strip():
        raise SystemExit("真实连通失败：空回复")
    return {"ok": True, "reply": str(text), "elapsed": round(time.time() - t0, 1)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--projects", default="", help="逗号分隔 pid，默认全部")
    parser.add_argument("--port", type=int, default=8799, help="专用 AI RPC 端口（避免复用旧进程）")
    parser.add_argument("--preflight", action="store_true", help="只测真实连通")
    parser.add_argument("--ab", default="", help="pid:stage 针对性 A/B（裁剪前包重跑一次）")
    parser.add_argument("--stage", default="", help="pid:stage 当前包单阶段重跑（修复确认，不加载 prepack）")
    parser.add_argument("--max-chain", type=int, default=40)
    args = parser.parse_args()

    setup_env(args.port)
    install_rpc_counter()
    OUT.mkdir(parents=True, exist_ok=True)
    STATE.mkdir(parents=True, exist_ok=True)

    # 模型从配置解析，不写死；尊重 AIVIDEO_TEXT_MODEL 覆盖。
    from Agents.text import resolved_model
    from AI.script import normalize_model

    model = resolved_model(None) or normalize_model(None)
    print("model(config): %s" % model, flush=True)
    print("AI RPC: %s" % os.environ["AIVIDEO_AI_URL"], flush=True)

    pre = preflight(model)
    if args.preflight:
        print(json.dumps(pre, ensure_ascii=False))
        return

    if args.ab:
        pid, _, stage = args.ab.partition(":")
        if stage not in STAGES:
            raise SystemExit("--ab 阶段必须是 %s" % (STAGES,))
        summary = run_ab(pid, stage, model, max_chain=args.max_chain)
        print(json.dumps({"ab": summary}, ensure_ascii=False, indent=2))
        return

    if args.stage:
        pid, _, stage = args.stage.partition(":")
        if stage not in STAGES:
            raise SystemExit("--stage 阶段必须是 %s" % (STAGES,))
        summary = run_stage(pid, stage, model)
        print(json.dumps({"stage_confirm": summary}, ensure_ascii=False, indent=2))
        return

    wanted = [p.strip() for p in args.projects.split(",") if p.strip()]
    # stage_only 案例（真实事故回归）只在显式 --projects/--stage 时跑，不进默认全量。
    cases = [
        c for c in build_cases()
        if (not wanted or c["pid"] in wanted) and (wanted or not c.get("stage_only"))
    ]
    summaries = []
    for case in cases:
        try:
            summaries.append(run_project(case, model, ai_write, rpc_load_pack, max_chain=args.max_chain))
        except Exception as error:
            traceback.print_exc()
            summaries.append({"pid": case["pid"], "fatal": str(error)})
    total = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "model": model,
        "preflight": pre,
        "rpc_counts_total": dict(RPC_COUNTS),
        "projects": summaries,
    }
    (OUT / "summary.json").write_text(json.dumps(total, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n==== 汇总 ====", flush=True)
    for s in summaries:
        finals = s.get("final") or {}
        line = " | ".join("%s:%s" % (st, "PASS" if finals.get(st, {}).get("final_check_passed") else ("FAIL" if st in finals else "-")) for st in STAGES)
        print("%s  %s  (%.1fs)  %s" % (s.get("pid"), line, s.get("project_elapsed", 0), s.get("stopped_reason", s.get("fatal", ""))), flush=True)
    print("summary: %s" % (OUT / "summary.json"), flush=True)


if __name__ == "__main__":
    main()