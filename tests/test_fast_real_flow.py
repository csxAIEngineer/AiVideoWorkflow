"""本会话真实卡死案例的端到端回归（docs/gate-policy.md §8/§9，案例 1-6）。

每个案例都是一段 **policy.decide 序列**：喂录制的 project/tick 视图（案例6 另加带
run_state.json 的临时目录），断言快出（fast）最终得到

  推进动作（projects.send_message / accept_as_is / render / reset / media_urls）
  或 有界 error，

并且**不出现**「无命中静默停」或「无限 wait_human」。精修（refine）对同一录制视图
必须 wait_human 交人工（设计如此，不是卡死），且两者都不再因机器注记 / 过程日志
漂移而卡在技术 hold（复用 core 的 mode-agnostic 修复：commit 08a80ae / 12082cf /
cf97196 / caa73e2 / 3124e21 / cd71185 / 9934108 / 6159faf）。

离线（tests/offline_guard）：不连 PG、不调模型；end.db 重绑到临时目录。
"""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import end.db as db
from end import gate_policy as g
from end.script_review import (
    clean_brief,
    content_hash,
    row_context_hash,
    story_context,
)

PID = "5695a4053fc5"
BRIEF_CLEAN = "雨夜车站，一只被遗落的茶瓶。"
# 机器注记：画幅标签（end/locks.py 追加）+ 上传素材读图说明（end/materials 追加）。
BRIEF_POLLUTED = (
    BRIEF_CLEAN
    + "\n画幅：9:16\n已上传图素材：图1（读图：白色瓷瓶，瓶身有开片，木桌背景）"
)
SCRIPT_TEXT = "# 第001集｜茶瓶\n\n出场：女主\n\n▲ 女主在雨夜车站取出小茶瓶。\n"
PROCESS_LOG_V1 = "## 立项\n- 读图：白色瓷瓶\n"
PROCESS_LOG_V2 = "## 立项\n- 读图：白色瓷瓶\n## 返修\n- worker 耗尽，自动重试 2 次（新日志）\n"

ADVANCING_RPCS = {
    "projects.send_message",
    "projects.script_revision.accept_as_is",
    "projects.render",
    "projects.reset",
    "projects.pause",
    "projects.resume",
    "projects.media_urls",
}
PROGRESSING_STATUSES = ("drilling", "writing", "building", "rendering")


def setUpModule():
    from tests.offline_guard import install

    install()


def tearDownModule():
    from tests.offline_guard import uninstall

    uninstall()


def view(status="gate", phase="gate_script", current="script", passed=False,
         question_id="script", options=None, brief=BRIEF_CLEAN, pipeline=None,
         has_video=False, **top):
    """录制的 projects.tick 视图（字段形态严格对照 CONTRACT §2.3）。"""
    pipe = {"current": current, "passed": passed}
    pipe.update(pipeline or {})
    out = {
        "status": status,
        "brief": brief,
        "has_video": has_video,
        "progress": {
            "phase": phase,
            "percent": 58,
            "pipeline": pipe,
            "question": {"id": question_id, "options": list(options or [])},
        },
        "option_effects": {},
        "render_recovery": "",
        "generation_hold": "",
        "can_reply": status in ("gate", "drilling")
        or (status == "done" and phase == "prompts_ready"),
    }
    out.update(top)
    return out


class FlowCase(unittest.TestCase):
    """共享底座：临时 DATA/DB + 项目目录 + 剧本/审稿/run_state 写盘小工具。"""

    mode = "fast"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self._old = (db.DATA, db.DB_PATH, db._CONN)
        db.DATA = root / "projects"
        db.DB_PATH = root / "flow.db"
        db._CONN = None
        db.DATA.mkdir()
        self.folder = db.project_dir(PID)
        (self.folder / "_内部_").mkdir(parents=True)

    def tearDown(self):
        conn = db._CONN
        db.DATA, db.DB_PATH, db._CONN = self._old
        if conn is not None and conn is not self._old[2]:
            conn.close()
        self.tmp.cleanup()

    # --- 磁盘侧 -----------------------------------------------------------
    def _script(self, text=SCRIPT_TEXT):
        (self.folder / "_内部_" / "剧本.md").write_text(text, encoding="utf-8")

    def _process_log(self, text):
        (self.folder / "_内部_" / "剧本过程.md").write_text(text, encoding="utf-8")

    def _reviews(self, status="blocked", brief=BRIEF_CLEAN, script=SCRIPT_TEXT):
        """落审稿行：哈希来自**干净**上下文（core 修复后的真实落盘形态）。"""
        ctx = content_hash(story_context(self.folder, brief))
        row = {"script_hash": content_hash(script), "base_context_hash": ctx,
               "context_hash": ctx, "status": status, "reason": "x", "issues": []}
        (self.folder / "reviews.json").write_text(
            json.dumps({"script": row}, ensure_ascii=False), encoding="utf-8")
        return row

    def _run_state(self, paused_by="", step="", epoch=0, step_status="failed", done_steps=()):
        """模拟 end/render_loop.save_run_state 落盘的渲染状态。"""
        steps = {}
        for name in done_steps:
            steps[name] = {"kind": "image", "status": "done", "epoch": 0}
        if step:
            steps[step] = {"kind": "image", "status": step_status, "epoch": epoch}
        state = {
            "phase": "paused" if paused_by else "images",
            "paused": bool(paused_by),
            "pause_reason": ("上游没有返回图片" if paused_by == "failure"
                             else "已暂停" if paused_by == "user" else ""),
            "paused_by": paused_by,
            "current_step": step,
            "steps": steps,
        }
        (self.folder / "run_state.json").write_text(
            json.dumps(state, ensure_ascii=False), encoding="utf-8")
        return state

    # --- decide 序列 ------------------------------------------------------
    def _project(self, v, mode=None, policy=None, has_video=False):
        """落库一行项目；保留上一轮 decide 写回的 policy blob（真实项目就是这样）。"""
        stored = db.read_project(PID) or {}
        stored_policy = ((stored.get("progress") or {}).get("pipeline") or {}).get("policy")
        mode = mode or self.mode
        project = {
            "id": PID, "brief": v.get("brief") or "", "mode": mode,
            "status": v["status"], "messages": [], "events": [], "tasks": [],
            "progress": json.loads(json.dumps(v.get("progress") or {})),
            "created_at": "2026-01-01T00:00:00+08:00", "updated_at": "2026-01-01T00:00:00+08:00",
        }
        if has_video:
            project["video_file"] = "outputs/film.mp4"
        pipeline = project["progress"].setdefault("pipeline", {})
        if policy is not None:
            pipeline["policy"] = policy
        elif stored_policy:
            pipeline["policy"] = stored_policy
        db.write_project(project)
        g.write_mode(self.folder, mode)
        return db.read_project(PID)

    def decide(self, v, mode=None, policy=None, has_video=False):
        project = self._project(v, mode=mode, policy=policy, has_video=has_video)
        return g.decide(project, v, {})

    def settle(self, sequence, mode=None, limit=6):
        """按顺序喂状态：每步 = {"view":…, "run_state":{…}, "files":{name:text}}。"""
        out = []
        for step in sequence[:limit]:
            if step.get("run_state") is not None:
                self._run_state(**step["run_state"])
            for name, text in (step.get("files") or {}).items():
                (self.folder / name).write_text(text, encoding="utf-8")
            out.append(self.decide(step["view"], mode=mode))
        return out

    def policy(self):
        return (db.read_project(PID).get("progress") or {}).get("pipeline", {}).get("policy") or {}

    def counts(self, rule_id):
        return int((self.policy().get("counts") or {}).get(rule_id, 0))

    # --- 通用断言 ---------------------------------------------------------
    def assertAdvancesOrBoundedError(self, directive, case):
        self.assertTrue(directive.get("rule_id"), "%s：%s" % (case, directive))
        self.assertTrue(directive.get("note"), "%s：%s" % (case, directive))
        if directive.get("error"):
            self.assertIsNone(directive["rpc"], case)
            self.assertFalse(directive.get("wait_human"), case)
            return
        self.assertIn(directive.get("rpc"), ADVANCING_RPCS, "%s：%s" % (case, directive))
        self.assertFalse(directive.get("wait_human"), case)

    def assertVisibleHandoff(self, directive, case):
        """唯一允许的不自动动作形态：可见交人工（wait_human），且不带 rpc。"""
        self.assertTrue(directive.get("wait_human"), "%s：%s" % (case, directive))
        self.assertIsNone(directive.get("rpc"), case)

    def assertNoSilentStop(self, v, case):
        """停点（非推进中）绝不允许 match=None 的静默 no-op。"""
        facts = g.normalize(v, {}, self.folder)
        if facts["status"] in PROGRESSING_STATUSES:
            return
        hit = g.match(facts, g.load_table()["fast"])
        self.assertIsNotNone(hit, "%s：无命中行 → 静默停" % case)


# --- 案例 1：画幅 / 读图机器注记不得使确认哈希漂移 ---------------------------

class Case1MachineAnnotationDriftTest(FlowCase):
    def test_machine_annotations_are_not_part_of_the_confirm_context(self):
        self.assertEqual(clean_brief(BRIEF_POLLUTED), clean_brief(BRIEF_CLEAN))
        self.assertEqual(content_hash(story_context(self.folder, BRIEF_POLLUTED)),
                         content_hash(story_context(self.folder, BRIEF_CLEAN)))

    def test_passed_gate_still_advances_with_a_polluted_brief(self):
        """审稿已过 + 被注记污染的 brief：发「继续」推进，而不是走会被 409 的按原稿接受。"""
        self._script()
        self._reviews("passed", brief=BRIEF_CLEAN)
        v = view(passed=True, options=["继续", "精修"], brief=BRIEF_POLLUTED)
        directive = self.decide(v)
        self.assertEqual(directive["rule_id"], "fast-script-continue")
        self.assertEqual(directive["rpc"], "projects.send_message")
        self.assertEqual(directive["params"]["text"], "继续")
        self.assertAdvancesOrBoundedError(directive, "案例1")
        self.assertNoSilentStop(v, "案例1")

    def test_accept_params_still_map_onto_the_recorded_review(self):
        """blocked 稿：accept_as_is 的 text_hash / 上下文基础仍与落盘审稿行一致。"""
        from end.script_repair import official_script

        self._script()
        row = self._reviews("blocked", brief=BRIEF_CLEAN)
        v = view(passed=False, options=["根据建议修改"], brief=BRIEF_POLLUTED)
        directive = self.decide(v)
        self.assertEqual(directive["rule_id"], "fast-script-accept")
        self.assertEqual(directive["rpc"], "projects.script_revision.accept_as_is")
        self.assertEqual(directive["params"]["text_hash"], content_hash(official_script(self.folder)))
        # 未漂移 ⇒ 服务端 _validate 认这次确认（否则 409「确认后正文/上下文已变」→ 案例1 死锁）。
        self.assertEqual(row_context_hash(row),
                         content_hash(story_context(self.folder, BRIEF_POLLUTED)))
        self.assertAdvancesOrBoundedError(directive, "案例1 accept")

    def test_refine_hands_the_same_gate_to_a_human(self):
        self._script()
        self._reviews("passed", brief=BRIEF_CLEAN)
        v = view(passed=True, options=["继续", "精修"], brief=BRIEF_POLLUTED)
        directive = self.decide(v, mode="refine")
        self.assertEqual(directive["rule_id"], "refine-gate-human")
        self.assertVisibleHandoff(directive, "案例1 refine")


# --- 案例 2：剧本过程.md 可变日志不得漂移确认哈希 ----------------------------

class Case2MutableProcessLogTest(FlowCase):
    def test_process_log_is_display_only(self):
        self._script()
        self._process_log(PROCESS_LOG_V1)
        before = content_hash(story_context(self.folder, BRIEF_CLEAN))
        self._process_log(PROCESS_LOG_V2)
        after = content_hash(story_context(self.folder, BRIEF_CLEAN))
        self.assertEqual(before, after, "过程日志追加不得改变确认上下文")
        self.assertNotEqual(
            content_hash(story_context(self.folder, BRIEF_CLEAN, rich=True)), after,
            "rich 只用于审查展示：它确实包含过程日志（说明排除是刻意行为，不是漏读）")

    def test_process_log_growth_does_not_stop_the_gate(self):
        self._script()
        self._process_log(PROCESS_LOG_V1)
        row = self._reviews("blocked")
        self._process_log(PROCESS_LOG_V2)
        v = view(passed=False, options=["根据建议修改"])
        directive = self.decide(v)
        self.assertEqual(directive["rpc"], "projects.script_revision.accept_as_is")
        self.assertEqual(row_context_hash(row), content_hash(story_context(self.folder, BRIEF_CLEAN)))
        self.assertAdvancesOrBoundedError(directive, "案例2")
        self.assertNoSilentStop(v, "案例2")

    def test_refine_still_waits_for_the_human(self):
        self._script()
        self._reviews("blocked")
        self._process_log(PROCESS_LOG_V2)
        directive = self.decide(view(passed=False, options=["根据建议修改"]), mode="refine")
        self.assertVisibleHandoff(directive, "案例2 refine")


# --- 案例 3：技术 hold + question=script 能重新确认（不再死循环） -------------

class Case3TechnicalHoldTest(FlowCase):
    def hold_view(self, options=None):
        return view(status="gate", phase="gate_machine", current="script", passed=False,
                    question_id="script", options=options or ["根据建议修改"],
                    pipeline={"check": "machine", "generation_hold": "technical",
                              "current": "script"},
                    generation_hold="technical", render_recovery="projects.render")

    def test_at_script_gate_accepts_technical_machine_phase(self):
        from end.script_revision import _at_script_gate

        project = self._project(self.hold_view())
        self.assertTrue(_at_script_gate(project), "技术 hold 必须允许重新确认（cf97196）")

    def test_hold_chain_is_bounded_confirm_repair_render_error(self):
        """同一技术 hold：重新确认→返修→尝试出片→有界错误；每步有界，绝不无命中静默。"""
        self._script()
        self._reviews("blocked")
        steps = [
            self.decide(self.hold_view(options=["根据建议修改"])),
            self.decide(self.hold_view(options=["根据建议修改", "接受可疑项并出片"])),
            self.decide(self.hold_view(options=["接受可疑项并出片"])),
            self.decide(self.hold_view(options=["再审一次"])),
        ]
        self.assertEqual(steps[0]["rule_id"], "fast-technical-script-confirm")
        self.assertIn(steps[0]["rpc"], {"projects.script_revision.accept_as_is",
                                       "projects.send_message"})
        self.assertEqual(steps[1]["rule_id"], "fast-technical-repair")
        self.assertEqual(steps[1]["params"]["text"], "根据建议修改")
        self.assertEqual(steps[2]["rule_id"], "fast-technical-render")
        self.assertEqual(steps[2]["rpc"], "projects.render")
        self.assertTrue(steps[3].get("error"), steps[3])
        self.assertEqual(self.counts("fast-technical-script-confirm"), 1)
        self.assertEqual(self.counts("fast-technical-repair"), 1)
        self.assertEqual(self.counts("fast-technical-render"), 1)
        for step in steps:
            self.assertAdvancesOrBoundedError(step, "案例3")

    def test_same_hold_repeat_decide_is_idempotent(self):
        self._script()
        self._reviews("blocked")
        v = self.hold_view()
        first = self.decide(v)
        second = self.decide(v)
        self.assertEqual(first["rule_id"], second["rule_id"])
        self.assertEqual(self.counts("fast-technical-script-confirm"), 1, "同 sig 不重复烧预算")

    def test_refine_hands_the_same_hold_to_a_human(self):
        self._script()
        self._reviews("blocked")
        directive = self.decide(self.hold_view(), mode="refine")
        self.assertEqual(directive["rule_id"], "refine-gate-human")
        self.assertVisibleHandoff(directive, "案例3 refine")


# --- 案例 4：blocked 剧本 → 有界返修 → 接受；错误粘滞幂等 --------------------

class Case4BlockedScriptFlowTest(FlowCase):
    def test_blocked_repairs_once_then_accepts(self):
        self._script()
        self._reviews("blocked")
        steps = self.settle([
            {"view": view(passed=False, options=["根据建议修改"],
                          pipeline={"semantic_status": "blocked", "current": "script"})},
            # 返修后仍 blocked 且预算耗尽（repairs 达 REPAIR_LIMIT）→ 有界接受推进
            {"view": view(passed=False, options=["根据建议修改", "保持原稿"],
                          pipeline={"semantic_status": "blocked", "current": "script",
                                    "repairs": 3})},
        ])
        self.assertEqual(steps[0]["rule_id"], "fast-script-blocked-repair")
        self.assertEqual(steps[0]["rpc"], "projects.send_message")
        self.assertEqual(steps[1]["rule_id"], "fast-script-accept")
        self.assertEqual(steps[1]["rpc"], "projects.script_revision.accept_as_is")
        self.assertEqual(self.counts("fast-script-blocked-repair"), 1, "返修一次为限")
        for step in steps:
            self.assertAdvancesOrBoundedError(step, "案例4")

    def test_asset_gate_exhaustion_ends_in_one_bounded_error(self):
        """耗尽 → 一次返修 → 有界错误卡；同 sig 粘滞幂等（不刷计数/不刷屏）。"""
        exhausted = view(status="gate", phase="gate_asset", current="asset", passed=False,
                         question_id="asset", options=["根据建议修改"],
                         pipeline={"worker_exhausted": True, "current": "asset"})
        first = self.decide(exhausted)
        self.assertEqual(first["rule_id"], "fast-stage-revise")
        self.assertEqual(first["rpc"], "projects.send_message")
        second = self.decide(exhausted, policy={
            "counts": {"fast-stage-revise": 1}, "last_sig": "old",
            "last_rule": "fast-stage-revise", "started_at": time.time()})
        self.assertEqual(second["rule_id"], "fast-stage-error")
        self.assertTrue(second.get("error"))
        sig = g.compute_sig(g.normalize(exhausted, {}, self.folder))
        sticky = {"counts": {"fast-stage-revise": 1, "fast-stage-error": 1}, "last_sig": sig,
                  "last_rule": "fast-stage-error", "started_at": time.time(),
                  "stage": "asset", "stage_started_at": time.time()}
        project = self._project(exhausted, policy=sticky)
        with patch.object(db, "write_project") as writer:
            repeated = g.decide(project, exhausted, {})
            repeated2 = g.decide(project, exhausted, {})
        self.assertEqual(repeated["rule_id"], "fast-stage-error")
        self.assertEqual(repeated2["rule_id"], "fast-stage-error")
        self.assertEqual(writer.call_count, 0, "粘滞错误不得重复写库/刷事件（案例4 错误刷屏）")

    def test_slot_fill_fallback_shares_the_same_row(self):
        """资产分块「补上「…」」本地填槽优先，不烧模型；与常规返修共用兜底。"""
        v = view(status="gate", phase="gate_asset", current="asset", passed=False,
                 question_id="asset_repair_choice",
                 options=["交给模型改这一块", "补上「五官 10 项锁定」"],
                 pipeline={"current": "asset"})
        directive = self.decide(v)
        self.assertEqual(directive["rule_id"], "fast-asset-choice")
        self.assertEqual(directive["params"]["text"], "补上「五官 10 项锁定」")
        self.assertAdvancesOrBoundedError(directive, "案例4 填槽")

    def test_refine_waits_human_at_the_same_gate(self):
        v = view(passed=False, options=["根据建议修改"],
                 pipeline={"semantic_status": "blocked", "current": "script"})
        directive = self.decide(v, mode="refine")
        self.assertVisibleHandoff(directive, "案例4 refine")


# --- 案例 5：writing/building 挂起 → 看门狗 pause→resume，链有界 -------------

class Case5WriteStallTest(FlowCase):
    def stalled_view(self, status="writing", current="asset"):
        return view(status=status, phase=status, current=current, passed=False,
                    question_id="", options=[],
                    pipeline={"current": current, "action": "write", "worker_loop": True})

    def stalled_policy(self, age=400):
        now = time.time()
        return {"stage": "asset", "stage_started_at": now - age, "counts": {},
                "started_at": now - age, "last_sig": "old", "last_rule": ""}

    def test_pause_then_resume_then_bounded_error(self):
        writing = self.stalled_view()
        paused = self.stalled_view(status="paused")
        first = self.decide(writing, policy=self.stalled_policy())
        self.assertEqual(first["rule_id"], "fast-write-stall-pause")
        self.assertEqual(first["rpc"], "projects.pause")
        self.assertTrue(self.policy().get("stall_pause"), "只有看门狗暂停可被自动继续")
        second = self.decide(paused)
        self.assertEqual(second["rule_id"], "fast-write-stall-resume")
        self.assertEqual(second["rpc"], "projects.resume")
        self.assertFalse(self.policy().get("stall_pause"), "resume 后标记清除")
        third = self.decide(writing)
        self.assertTrue(third.get("error"), third)  # 二次卡死：预算尽 → 有界错误卡
        self.assertEqual(self.counts("fast-write-stall-pause"), 1)
        self.assertEqual(self.counts("fast-write-stall-resume"), 1)
        for step in (first, second, third):
            self.assertAdvancesOrBoundedError(step, "案例5")

    def test_fresh_write_is_left_alone(self):
        directive = self.decide(self.stalled_view(), policy=self.stalled_policy(age=10))
        self.assertNotIn(directive.get("rule_id"),
                         ("fast-write-stall-pause", "fast-write-stall-resume"))

    def test_user_pause_is_never_auto_resumed(self):
        """用户手动暂停（无看门狗标记、无渲染失败标记）→ 可见交人工，绝不自动继续。"""
        self._run_state(paused_by="user", step="图1", step_status="paused")
        directive = self.decide(self.stalled_view(status="paused"),
                                policy=self.stalled_policy())
        self.assertNotIn(directive.get("rpc"), ("projects.resume", "projects.reset"))
        self.assertEqual(directive["rule_id"], "fast-unmatched-human")
        self.assertVisibleHandoff(directive, "案例5 用户暂停")

    def test_refine_leaves_a_stalled_write_to_the_human(self):
        """精修不做看门狗自动 pause/resume（设计如此）：无命中 → 可见交人工，不静默。"""
        directive = self.decide(self.stalled_view(), mode="refine", policy=self.stalled_policy())
        self.assertNotIn(directive.get("rpc"), ("projects.pause", "projects.resume"))
        self.assertVisibleHandoff(directive, "案例5 refine")


# --- 案例 6：单步生图/出镜上游瞬时失败 → 有界 reset 重试 → 有界错误卡 --------

class Case6RenderFailureTest(FlowCase):
    def paused_view(self, **over):
        base = dict(status="paused", phase="paused", current="feed", passed=True,
                    question_id="", options=[],
                    pipeline={"current": "feed", "passed": True, "action": "finish"})
        base.update(over)
        return view(**base)

    def test_failure_pause_hits_bounded_reset(self):
        self._run_state(paused_by="failure", step="图1", epoch=0)
        v = self.paused_view()
        directive = self.decide(v)
        self.assertEqual(directive["rule_id"], "fast-render-failed-retry")
        self.assertEqual(directive["rpc"], "projects.reset")
        self.assertEqual(directive["budget_left"], 1)
        self.assertAdvancesOrBoundedError(directive, "案例6 reset")
        self.assertNoSilentStop(v, "案例6")

    def test_two_resets_then_bounded_error_never_unlimited_billing(self):
        v = self.paused_view()
        self._run_state(paused_by="failure", step="图1", epoch=0)
        first = self.decide(v)
        self.assertEqual(first["rpc"], "projects.reset")
        # 客户端执行 projects.reset 后同一步再次失败：reset_current_step 把 epoch +1。
        self._run_state(paused_by="failure", step="图1", epoch=1)
        second = self.decide(v)
        self.assertEqual(second["rule_id"], "fast-render-failed-retry")
        self.assertEqual(second["budget_left"], 0)
        # 第三次失败：预算尽 → 有界错误卡，不再自动重试（避免重复计费）。
        self._run_state(paused_by="failure", step="图1", epoch=2)
        third = self.decide(v)
        self.assertEqual(third["rule_id"], "fast-render-failed-error")
        self.assertTrue(third.get("error"))
        self.assertIsNone(third["rpc"])
        self.assertLessEqual(self.counts("fast-render-failed-retry"), 2)
        with patch.object(db, "write_project") as writer:
            again = g.decide(db.read_project(PID), v, {})
        self.assertEqual(again["rule_id"], "fast-render-failed-error")
        self.assertEqual(writer.call_count, 0, "错误粘滞：不再每轮写库刷事件")

    def test_different_failing_steps_are_separate_stops(self):
        v = self.paused_view()
        self._run_state(paused_by="failure", step="图1", epoch=0)
        self.assertEqual(self.decide(v)["rpc"], "projects.reset")
        self._run_state(paused_by="failure", step="镜1", epoch=0, done_steps=["图1"])
        second = self.decide(v)
        self.assertEqual(second["rule_id"], "fast-render-failed-retry")
        self.assertEqual(second["budget_left"], 0, "不同步各计一次，但总额仍为 2")

    def test_resume_after_success_clears_the_fact(self):
        v = self.paused_view()
        self._run_state(paused_by="failure", step="图1", epoch=0)
        self.decide(v)
        self._run_state(paused_by="", step="镜1", step_status="running", done_steps=["图1"])
        rendering = self.paused_view(status="rendering", phase="videos")
        facts = g.normalize(rendering, {}, self.folder)
        self.assertIs(facts["render_failed"], False)
        self.assertEqual(facts["render_step"], "镜1")

    def test_user_pause_is_never_reset(self):
        self._run_state(paused_by="user", step="图1", step_status="paused")
        v = self.paused_view()
        directive = self.decide(v)
        self.assertIs(g.normalize(v, {}, self.folder)["render_failed"], False)
        self.assertNotIn(directive.get("rpc"), ("projects.reset", "projects.resume"))
        self.assertEqual(directive["rule_id"], "fast-unmatched-human")
        self.assertVisibleHandoff(directive, "案例6 用户暂停")
        self.assertNoSilentStop(v, "案例6 用户暂停")

    def test_finished_film_wins_over_retry(self):
        """已有成片时绝不自动重置重烧：先交付（media_urls）。"""
        self._run_state(paused_by="failure", step="join", epoch=0, done_steps=["图1", "镜1"])
        v = self.paused_view(has_video=True)
        directive = self.decide(v, has_video=True)
        self.assertEqual(directive["rule_id"], "fast-done")
        self.assertEqual(directive["rpc"], "projects.media_urls")

    def test_missing_run_state_is_not_a_render_failure(self):
        v = self.paused_view()
        directive = self.decide(v)
        self.assertIs(g.normalize(v, {}, self.folder)["render_failed"], False)
        self.assertNotEqual(directive.get("rpc"), "projects.reset")

    def test_refine_leaves_the_failure_pause_to_a_human(self):
        self._run_state(paused_by="failure", step="图1", epoch=0)
        directive = self.decide(self.paused_view(), mode="refine")
        self.assertIsNone(directive["rpc"])
        self.assertVisibleHandoff(directive, "案例6 refine")


# --- 模式复核（D）：同一录制视图 fast 推进 / refine 交人工，核心修复共用 -------

class ModeParityTest(FlowCase):
    """案例 1-5 的 core 修复是 mode-agnostic 的：两种模式读到的事实一致，
    fast 自动推进到有界结果，refine 只在门处 wait_human，且都不因注记/日志漂移报错。"""

    RECORDINGS = (
        ("案例1 注记污染", lambda: view(passed=True, options=["继续", "精修"],
                                        brief=BRIEF_POLLUTED)),
        ("案例2 过程日志", lambda: view(passed=False, options=["根据建议修改"])),
        ("案例3 技术 hold", lambda: view(
            status="gate", phase="gate_machine", current="script", passed=False,
            question_id="script", options=["根据建议修改"],
            pipeline={"check": "machine", "generation_hold": "technical", "current": "script"},
            generation_hold="technical", render_recovery="projects.render")),
        ("案例4 blocked 耗尽", lambda: view(
            passed=False, options=["根据建议修改", "保持原稿"],
            pipeline={"semantic_status": "blocked", "current": "script", "repairs": 3})),
        ("案例6 失败暂停", lambda: view(
            status="paused", phase="paused", current="feed", passed=True, question_id="",
            options=[], pipeline={"current": "feed", "passed": True})),
    )

    def _prepare(self):
        self._script()
        self._process_log(PROCESS_LOG_V1)
        self._reviews("blocked", brief=BRIEF_CLEAN)
        self._process_log(PROCESS_LOG_V2)
        self._run_state(paused_by="failure", step="图1", epoch=0)

    def test_same_view_same_facts_both_modes(self):
        self._prepare()
        for name, make in self.RECORDINGS:
            with self.subTest(case=name):
                v = make()
                self.assertEqual(g.normalize(v, {"aspect": "9:16"}, self.folder),
                                 g.normalize(v, {"aspect": "9:16"}, self.folder), name)
                facts = g.normalize(v, {}, self.folder)
                # 机器注记 / 过程日志漂移都不进任何事实：确认上下文基线一致。
                self.assertEqual(content_hash(story_context(self.folder, BRIEF_POLLUTED)),
                                 content_hash(story_context(self.folder, BRIEF_CLEAN)), name)
                self.assertFalse(facts["has_error"], name)

    def test_fast_advances_or_bounds_and_refine_only_hands_off(self):
        self._prepare()
        blank = {"counts": {}, "last_sig": "", "last_rule": ""}
        for name, make in self.RECORDINGS:
            with self.subTest(case=name):
                v = make()
                # 每条录制独立评预算（同一项目会累计上一例的 counts，那是另一段回归的职责）。
                fast = g.decide(self._project(v, mode="fast", policy=dict(blank)), v, {})
                refine = g.decide(self._project(v, mode="refine", policy=dict(blank)), v, {})
                self.assertAdvancesOrBoundedError(fast, name + " fast")
                self.assertFalse(fast.get("error"), "%s：core 修复后不该硬错误" % name)
                self.assertVisibleHandoff(refine, name + " refine")
                self.assertNotEqual(fast["rpc"], refine.get("rpc") or "", name)


# --- 全局底线：fast 永不静默停；refine 只在门处交人工 -----------------------

class NoSilentStopTest(FlowCase):
    def recorded_cases(self):
        return {
            "案例1": view(passed=True, options=["继续", "精修"], brief=BRIEF_POLLUTED),
            "案例2": view(passed=False, options=["根据建议修改"]),
            "案例3": view(status="gate", phase="gate_machine", current="script", passed=False,
                          question_id="script", options=["根据建议修改"],
                          pipeline={"check": "machine", "generation_hold": "technical"},
                          generation_hold="technical"),
            "案例4": view(status="gate", phase="gate_asset", current="asset", passed=False,
                          question_id="asset", options=["根据建议修改"],
                          pipeline={"worker_exhausted": True, "current": "asset"}),
            "案例5-用户暂停": view(status="paused", phase="paused", current="asset",
                                   question_id="", options=[], pipeline={"current": "asset"}),
            "案例6": view(status="paused", phase="paused", current="feed", passed=True,
                          question_id="", options=[],
                          pipeline={"current": "feed", "passed": True}),
            "看门狗暂停": view(status="paused", phase="paused", current="asset",
                               question_id="", options=[], pipeline={"current": "asset"}),
        }

    def test_every_recorded_stop_hits_a_fast_row(self):
        self._run_state(paused_by="failure", step="图1", epoch=0)
        rows = g.load_table()["fast"]
        for name, v in self.recorded_cases().items():
            with self.subTest(case=name):
                facts = g.normalize(v, {}, self.folder)
                hit = g.match(facts, rows)
                self.assertIsNotNone(hit, "%s：match=None 即静默停" % name)
                self.assertTrue(hit.get("note"), name)
                directive = g._build(hit, facts, {"id": PID, "messages": []}, v, {}, self.folder)
                if directive.get("wait_human"):
                    # 交人工是「可见停」：必须带规则名，且绝不夹带自动动作。
                    self.assertIsNone(directive["rpc"], name)
                else:
                    self.assertAdvancesOrBoundedError(directive, name)

    def test_unknown_status_still_never_stops_silently(self):
        v = view(status="totally-new-status", phase="", current="", question_id="", options=[])
        directive = self.decide(v)
        self.assertEqual(directive["rule_id"], "fast-unmatched-human")
        self.assertVisibleHandoff(directive, "未知 status 兜底")

    def test_refine_never_auto_executes_a_stop(self):
        folder = self.folder
        for name, v in {
            "gate": view(passed=True, options=["继续", "精修"]),
            "technical": view(status="gate", phase="gate_machine", question_id="script",
                              options=["根据建议修改"],
                              pipeline={"check": "machine", "generation_hold": "technical"},
                              generation_hold="technical"),
            "error": view(status="error", phase="images", current="", question_id="",
                          options=[], error="boom"),
            "paused": view(status="paused", phase="paused", current="feed", question_id="",
                           options=[], pipeline={"current": "feed"}),
        }.items():
            with self.subTest(case=name):
                facts = g.normalize(v, {}, folder)
                hit = g.match(facts, g.load_table()["refine"])
                directive = self.decide(v, mode="refine")
                self.assertIsNone(directive["rpc"], "%s：%s" % (name, directive))
                self.assertTrue(directive["wait_human"], "%s：%s" % (name, directive))
                if hit is not None:
                    self.assertEqual(directive["rule_id"], hit["id"], name)

    def test_fast_and_refine_differ_on_the_same_recording(self):
        self._script()
        self._reviews("blocked")
        v = view(passed=False, options=["根据建议修改"],
                 pipeline={"semantic_status": "blocked", "current": "script"})
        fast = self.decide(v)
        refine = self.decide(v, mode="refine")
        self.assertEqual(fast["rpc"], "projects.send_message")
        self.assertVisibleHandoff(refine, "同一录制视图 refine")
        self.assertNotEqual(fast["rule_id"], refine["rule_id"])


if __name__ == "__main__":
    unittest.main()
