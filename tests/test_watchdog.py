"""渲染看门狗：轮询的总时限从路线包来，超时**停牌**但不丢任务号。

实测事实（已写进 config/route_packs.json 的 runtime 注释，这里只按它断言）：
happywan-prime @480P 真发两发 = 5 秒成片 92 秒完成、45 秒成片 260 秒完成；
官方约束 = 并发 5、排队上限 500、查询接口 RPS 20、任务号 24 小时过期。

七条验收各自的落点：
① ``TimeoutCase.test_timeout_keeps_task_id_and_continues_the_same_task``
② ``TimeoutCase.test_pending_running_blind_are_three_different_texts``
③ ``TimeoutCase.test_timeout_does_not_resubmit``
④ ``PackCase.test_limit_comes_from_the_pack_not_a_constant``
⑤ ``FallbackCase.test_unreadable_pack_falls_back_and_warns_exactly_once``
⑥ ``ThrottleCase``（两条：计入时限 / 答上来就什么都没发生）
⑦ ``LocalStepCase.test_route_without_the_field_behaves_like_before``

不联网、不起子进程、不真等：秒表与 sleeper 都是注入的假钟（``clock=`` / ``sleeper=``），
所以 300 秒的时限在测试里是 30 次循环，跑完不到一秒。
"""

import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from AI.qwen_api.client import QwenError
import end.render_loop as rl
from end.render_loop import (
    RenderContext,
    blank_step,
    gate_for,
    load_run_state,
    route_query_rps,
    route_render_wait,
    save_run_state,
)


def setUpModule():
    from tests.offline_guard import install

    install()


def tearDownModule():
    from tests.offline_guard import uninstall

    uninstall()


class Task(object):
    """run_remote 只读这几个属性，这里就给这几个（与 end.remote.RemoteTask 同形）。"""

    def __init__(self, task_id, status, url="", poll_url=""):
        self.id = task_id
        self.status = status
        self.url = url
        self.poll_url = poll_url
        self.platform = ""
        self.error = ""
        self.usage = {}
        self.tail_frame_url = ""
        self.revised_prompt = ""


class FakeVendor(object):
    """接了活但**不回结果**的厂商：任务号照给，状态一直停在 ``status``。

    ``throttle=n`` → 前 n 次查询抛 429 / Throttling 族（AI/qwen_api/client.py 上一轮已经
    把它分类成 retryable 的那种形状）。这里刻意只提交一次：断言"超时不重发"要靠它。
    """

    def __init__(self, status="pending", throttle=0):
        self.status = status
        self.throttle = throttle
        self.submits = []
        self.polls = []
        self.downloads = []

    def submit(self, key):
        self.submits.append(key)
        return Task("vid-1", "submitted", poll_url="https://api.example/poll/vid-1")

    def poll(self, task_id):
        self.polls.append(task_id)
        if self.throttle > 0:
            self.throttle -= 1
            raise QwenError(
                "千问返回 429：Requests throttling triggered.",
                429,
                '{"code":"Throttling.RateQuota","message":"Requests throttling triggered."}',
            )
        return Task(task_id, self.status, poll_url="https://api.example/poll/vid-1")

    def download(self, task, path):
        self.downloads.append(task.id)
        Path(path).write_bytes(b"mp4")
        return task.url


def second_pause(state):
    step = (state.get("steps") or {}).get("S01") or {}
    return int(step.get("wait_windows") or 0) >= 2


def spin(predicate, limit=2000):
    """等条件成立（worker 线程在动，主线程只是别抢跑）。"""
    for _ in range(limit):
        if predicate():
            return True
        time.sleep(0.002)
    return predicate()


class WatchdogCase(unittest.TestCase):
    BUDGET = 300
    INTERVAL = 10

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        (self.work / "outputs" / "clips").mkdir(parents=True, exist_ok=True)
        (self.work / "outputs" / "images").mkdir(parents=True, exist_ok=True)
        self.pid = "wd-" + uuid.uuid4().hex[:12]
        self.now = [0.0]
        self.threads = []
        rl.reset_query_gate()
        rl.reset_watch_warning()

    def tearDown(self):
        rl.request_stop(self.pid)
        gate_for(self.pid).resume()
        for thread in self.threads:
            thread.join(5)
        rl.forget_project(self.pid)
        rl.reset_query_gate()
        rl.reset_watch_warning()
        self.tmp.cleanup()

    def context(self, budget=None, folder=None):
        return RenderContext(
            folder or self.work,
            project_id=self.pid if folder is None else (self.pid + "-x"),
            sleeper=self._sleep,
            clock=lambda: self.now[0],
            render_max_wait_s=self.BUDGET if budget is None else budget,
        )

    def _sleep(self, seconds):
        self.now[0] += max(0.0, float(seconds))

    def start(self, ctx, vendor, step_id="S01", kind="video", interval=None, pid=None):
        box = {"error": None}

        def runner():
            try:
                ctx.run_remote(
                    step_id,
                    kind,
                    "镜1",
                    "videos" if kind == "video" else "images",
                    vendor.submit,
                    vendor.poll,
                    vendor.download,
                    self.INTERVAL if interval is None else interval,
                    1,
                    1,
                )
            except rl.RenderCancelled:
                box["error"] = "cancelled"
            except BaseException as error:                  # noqa: BLE001
                box["error"] = error

        thread = threading.Thread(target=runner)
        thread.start()
        self.threads.append(thread)
        return thread, box

    def blocked_gate(self, pid=None):
        return gate_for(pid or self.pid)

    def wait_pause(self, thread, pid=None):
        self.assertTrue(self.blocked_gate(pid).blocked.wait(10), "看门狗没有把这一发停在这儿")
        return load_run_state(self.work)

    def release_and_stop(self, thread, pid=None):
        """收尾：停牌点上放行一下再停掉 worker（测试不假装能走到下载那一步）。"""
        rl.request_stop(pid or self.pid)
        gate_for(pid or self.pid).resume()
        thread.join(10)
        self.assertFalse(thread.is_alive())


class TimeoutCase(WatchdogCase):
    def test_timeout_keeps_task_id_and_continues_the_same_task(self):
        """①：超时触发，而任务号 / 查询地址 / 已等秒数 / 最后状态全都留在 run_state。"""
        ctx = self.context()
        vendor = FakeVendor(status="pending")
        thread, _box = self.start(ctx, vendor)
        state = self.wait_pause(thread)
        step = state["steps"]["S01"]

        self.assertTrue(state["paused"])
        self.assertEqual(state["paused_by"], "watchdog", "停牌不是失败：paused_by 必须分开写")
        self.assertEqual(step["status"], "paused")
        self.assertEqual(step["remote_task_id"], "vid-1", "丢了任务号 = 把 24 小时内的续跑扔了")
        self.assertEqual(step["poll_url"], "https://api.example/poll/vid-1")
        self.assertTrue(step["idempotency_key"], "幂等键也必须留着")
        self.assertGreaterEqual(step["waited_seconds"], self.BUDGET)
        self.assertEqual(step["wait_limit_s"], self.BUDGET)
        self.assertEqual(step["vendor_status"], "pending")
        self.assertEqual(step["wait_state"], "queue")
        self.assertEqual(step["wait_subcode"], "EXT-WAIT-01")
        self.assertEqual(step["resume_action"], "poll_only")
        self.assertTrue(step["wait_timed_out"])
        self.assertTrue(step["waiting_since"], "墙上时间：从什么时候开始卡的")
        self.assertGreaterEqual(step["poll_count"], self.BUDGET // self.INTERVAL)

        # 「能续跑」不是口号：放行之后查的还是同一个任务号。
        before = len(vendor.polls)
        gate_for(self.pid).resume()
        self.assertTrue(spin(lambda: len(vendor.polls) > before), "放行后应接着查这一发")
        self.assertEqual(set(vendor.polls), set(["vid-1"]))
        self.assertEqual(len(vendor.submits), 1)
        self.release_and_stop(thread)

    def test_timeout_does_not_resubmit(self):
        """③：整条超时路径只提交一次；停牌两次也一样（重发就是再计一次费）。"""
        ctx = self.context()
        vendor = FakeVendor(status="running")
        thread, _box = self.start(ctx, vendor)
        state = self.wait_pause(thread)
        self.assertEqual(len(vendor.submits), 1)
        gate_for(self.pid).resume()
        # 第二次停牌：等**账目**变，不等 blocked 事件（放行那一下事件位可能还没清干净）。
        self.assertTrue(spin(lambda: second_pause(load_run_state(self.work))), "再等一轮该再停一次牌")
        state = load_run_state(self.work)
        self.assertEqual(len(vendor.submits), 1, "看门狗把超时当失败→自动重发，就是这条断言")
        self.assertEqual(vendor.polls.count("vid-1"), len(vendor.polls))
        self.assertEqual(state["steps"]["S01"]["remote_task_id"], "vid-1")
        self.release_and_stop(thread)

    def test_pending_running_blind_are_three_different_texts(self):
        """②：排队 / 在跑但慢 / 厂商没回状态 —— 三句话三条码，因为该做的动作不同。"""
        found = {}
        threads = []
        for status in ("pending", "running", ""):
            tmp = tempfile.TemporaryDirectory()
            work = Path(tmp.name)
            (work / "outputs").mkdir(parents=True, exist_ok=True)
            pid = "wd-" + uuid.uuid4().hex[:12]
            now = [0.0]
            ctx = RenderContext(
                work,
                project_id=pid,
                sleeper=lambda seconds: now.__setitem__(0, now[0] + max(0.0, float(seconds))),
                clock=lambda: now[0],
                render_max_wait_s=120,
            )
            vendor = FakeVendor(status=status)
            thread, _box = self.start(ctx, vendor, pid=pid)
            self.assertTrue(gate_for(pid).blocked.wait(10))
            state = load_run_state(work)
            found[status] = (str(state["pause_reason"]), state["steps"]["S01"]["wait_subcode"])
            rl.request_stop(pid)
            gate_for(pid).resume()
            thread.join(5)
            rl.forget_project(pid)
            tmp.cleanup()

        queue_text, queue_code = found["pending"]
        running_text, running_code = found["running"]
        blind_text, blind_code = found[""]
        self.assertEqual([queue_code, running_code, blind_code],
                         ["EXT-WAIT-01", "EXT-WAIT-02", "EXT-WAIT-03"])
        self.assertNotEqual(queue_text, running_text)
        self.assertNotEqual(running_text, blind_text)
        self.assertNotEqual(queue_text, blind_text)

        self.assertIn("厂商还在排队", queue_text)
        self.assertIn("排队上限 500", queue_text)
        self.assertIn("不是你的片子有问题", queue_text)
        self.assertIn("不重新提交、不再计一次费", queue_text)

        self.assertIn("厂商说在渲染，但比实测慢得多", running_text)
        self.assertIn("260 秒", running_text, "慢的那句要给实测参照，否则用户无从判断是不是真卡了")
        self.assertIn("不要改提示词或参数重发", running_text)

        self.assertIn("厂商一直没回状态", blind_text)
        self.assertIn("是我们读不到它", blind_text)
        self.assertIn("查询链路", blind_text)

        for text in (queue_text, running_text, blind_text):
            self.assertIn("vid-1", text, "三句都得把任务号念出来")
            self.assertIn("已等", text)
            self.assertIn("查询", text)

    def test_poll_cap_pauses_even_with_a_frozen_clock(self):
        """时钟被冻住的进程（挂起的机器、被 patch 的 monotonic）也不许无限转圈。"""
        ctx = self.context()
        ctx._clock = lambda: 0.0
        ctx.sleeper = lambda _seconds: None
        vendor = FakeVendor(status="queued")
        thread, _box = self.start(ctx, vendor)
        with patch.object(rl, "WATCH_MAX_POLLS", 40):
            self.assertTrue(gate_for(self.pid).blocked.wait(20), "查询次数触顶也必须停牌")
        step = load_run_state(self.work)["steps"]["S01"]
        self.assertGreaterEqual(step["poll_count"], 40)
        self.assertEqual(step["remote_task_id"], "vid-1")
        self.release_and_stop(thread)

    def test_waiting_is_audible(self):
        """要求 3：状态没变也要能看出"第几次查询 / 已等多久"，页面不能一个字不动。"""
        messages = []
        ctx = self.context()
        ctx.on_progress = lambda payload: messages.append(payload["message"])
        vendor = FakeVendor(status="pending")
        thread, _box = self.start(ctx, vendor)
        state = self.wait_pause(thread)
        beats = [line for line in messages if "还在等厂商" in line]
        self.assertGreaterEqual(len(beats), self.BUDGET // rl.WATCH_HEARTBEAT_S - 1)
        self.assertIn("第 ", beats[0])
        self.assertIn("秒", beats[0])
        self.assertIn("排队出片", beats[0], "厂商状态要说人话（复用既有的 remote_status_text）")
        step = state["steps"]["S01"]
        self.assertEqual(step["poll_count"], len(vendor.polls))
        self.assertGreaterEqual(step["waited_seconds"], self.BUDGET)
        self.release_and_stop(thread)

    def test_loop_asks_the_rate_gate_before_every_query(self):
        """RPS 这条事实真的接在轮询上：每次发查询前都过一次闸（不是只写在注释里）。"""
        tmp = tempfile.TemporaryDirectory()
        work = Path(tmp.name)
        (work / "outputs").mkdir(parents=True, exist_ok=True)
        pid = "wd-" + uuid.uuid4().hex[:12]
        now = [0.0]
        ctx = RenderContext(
            work, project_id=pid, locks={"model": "happywan-45"},
            sleeper=lambda seconds: now.__setitem__(0, now[0] + max(0.0, float(seconds))),
            clock=lambda: now[0],
        )
        self.assertEqual(ctx.poll_rate(), 10.0, "官方 20 RPS ÷ POLL_RPS_HEADROOM=2")
        seen = []
        events = []          # 有序日志：闸与查询写进同一条序列，比长度掩盖真相
        original = rl.RenderContext.poll_slot
        thread = None
        try:
            def gated(self):
                events.append(("gate", threading.get_ident()))
                seen.append(1)
                return original(self)

            with patch.object(rl.RenderContext, "poll_slot", gated):
                vendor = FakeVendor(status="pending")
                real_poll = vendor.poll

                def counted_poll(task_id, *a, **kw):
                    events.append(("poll", threading.get_ident()))
                    return real_poll(task_id, *a, **kw)

                vendor.poll = counted_poll
                thread, _box = self.start(ctx, vendor, pid=pid)
                self.assertTrue(spin(lambda: len(vendor.polls) >= 3))
                # **停机必须在 patch 还生效时做完。** 否则线程收尾时的那一次 poll 会记进
                # events，而 `poll_slot` 的类补丁已经撤掉、不会记 gate —— 断言就会看到
                # 一条"没闸的查询"。实测复现过：5 次闸 / 6 次查询，末尾 poll、poll 相邻，
                # 且全部来自同一个线程（不是并发）。
                rl.request_stop(pid)
                gate_for(pid).resume()
                thread.join(5)
        finally:
            rl.request_stop(pid)
            gate_for(pid).resume()
            if thread is not None:
                thread.join(5)
            rl.forget_project(pid)
            tmp.cleanup()
        # 断言前必须先证明线程真的停了。批量跑时 CPU 紧张，`join(5)` 可能超时返回，
        # 而线程还在往 `vendor.polls` 里追加——那时比两个长度读到的是**不同时刻**的快照，
        # 报出来的是"计数不符"，掩盖的其实是"没停干净"（实测这条在并发批次里红过一次、
        # 单跑三次全绿，就是这个形状）。
        self.assertFalse(thread.is_alive(), "线程没在 5 秒内退出：先查停机，再谈计数")
        # 断言**顺序**而不是总数：批量跑时出现过 5 次闸 / 6 次查询，
        # 只比长度告诉我"少了一次"，却指不出是哪一次；序列断言直接点名。
        # 这条测试的原始目的就是说谎检测——注释写着"每次查询前过闸"，代码必须真的做到。
        gates, polls = len(seen), len(vendor.polls)
        unguarded = []
        for index, event in enumerate(events):
            kind = event[0] if isinstance(event, tuple) else event
            prev = events[index - 1] if index else None
            prev_kind = prev[0] if isinstance(prev, tuple) else prev
            if kind == "poll" and (index == 0 or prev_kind != "gate"):
                unguarded.append(index)
        self.assertEqual([], unguarded,
                         "有查询没先过一次闸（序列位置 %s）：%s｜合计 %s 次闸 / %s 次查询"
                         % (unguarded, events[:40], gates, polls))

    def test_task_shelf_life_comes_from_the_pack_too(self):
        """任务号保质期用的是包里的 ``limits.result_url_ttl_h``；没登记就不编一个 24 出来。"""
        self.assertEqual(rl.route_result_ttl_hours(locks={"model": "happywan-45"}), 24.0)
        self.assertIsNone(rl.route_result_ttl_hours(locks={"model": "wan3-30"}))

        for model, wants_text in (("happywan-45", True), ("wan3-30", False)):
            tmp = tempfile.TemporaryDirectory()
            work = Path(tmp.name)
            (work / "outputs").mkdir(parents=True, exist_ok=True)
            pid = "wd-" + uuid.uuid4().hex[:12]
            now = [0.0]
            ctx = RenderContext(
                work, project_id=pid, locks={"model": model},
                sleeper=lambda seconds: now.__setitem__(0, now[0] + max(0.0, float(seconds))),
                clock=lambda: now[0],
                render_max_wait_s=60,
            )
            vendor = FakeVendor(status="pending")
            thread, _box = self.start(ctx, vendor, pid=pid)
            self.assertTrue(gate_for(pid).blocked.wait(10))
            step = load_run_state(work)["steps"]["S01"]
            if wants_text:
                self.assertAlmostEqual(step["task_expires_at"] - step["waiting_since"], 24 * 3600.0, delta=2)
                self.assertIn("还能查到", load_run_state(work)["pause_reason"])
            else:
                self.assertNotIn("task_expires_at", step, "没登记的路线不许被安上一个保质期")
                self.assertNotIn("还能查到", load_run_state(work)["pause_reason"])
            rl.request_stop(pid)
            gate_for(pid).resume()
            thread.join(5)
            rl.forget_project(pid)
            tmp.cleanup()

    def test_completed_task_never_touches_the_watchdog_copy(self):
        """厂商正常回结果的通路一个字都不改：不该停牌，也不该出现超时文案。"""
        from end.script_review import GenerationBlocked

        ctx = self.context()
        vendor = FakeVendor(status="completed")

        thread, box = self.start(ctx, vendor)
        thread.join(10)
        self.assertFalse(thread.is_alive())
        state = load_run_state(self.work)
        self.assertFalse(state.get("paused"))
        self.assertEqual(state["pause_reason"], "")
        self.assertEqual(len(vendor.submits), 1)
        self.assertEqual(len(vendor.polls), 1)
        # 下载那一步要过审查 lease（测试目录里没有审查记录），所以走到的是结果门而不是看门狗。
        self.assertIsInstance(box["error"], GenerationBlocked)
        self.assertNotIn("已暂停", str(box["error"]))


class PackCase(unittest.TestCase):
    """④：时限是**路线事实**。两条路线两个答案 = 它不是代码里的常数。"""

    def test_limit_comes_from_the_pack_not_a_constant(self):
        measured, measured_source, measured_pack = route_render_wait(locks={"model": "happywan-45"})
        other, other_source, other_pack = route_render_wait(locks={"model": "wan3-30"})
        self.assertEqual((measured_source, other_source), ("pack", "pack"))
        self.assertEqual(measured, 900, "happywan-45：实测 260 秒 ×3.5 圆到 900，见包里的 _comment")
        self.assertEqual(other, 1800, "wan3-30 没实测 → 继承 base 的策略默认档")
        self.assertNotEqual(measured, other, "两条路线同一个答案 = 时限其实还写死在代码里")
        self.assertEqual((measured_pack, other_pack), ("happywan-45", "wan3-30"))
        self.assertEqual(route_render_wait(locks={"model": "h3"})[0], 1800, "旧锁值 2.5/h3 → wan3-30")

    def test_context_resolves_the_limit_of_its_own_locks(self):
        tmp = tempfile.TemporaryDirectory()
        work = Path(tmp.name)
        seen = {}
        for model, want in (("happywan-45", 900.0), ("wan3-30", 1800.0), ("", 1800.0)):
            pid = "wd-" + uuid.uuid4().hex[:12]
            ctx = RenderContext(work, project_id=pid, locks={"model": model})
            seen[model] = (ctx.render_max_wait_s, ctx.wait_limit_source)
            rl.forget_project(pid)
        tmp.cleanup()
        self.assertEqual(seen["happywan-45"], (900.0, "pack"))
        self.assertEqual(seen["wan3-30"], (1800.0, "pack"))
        self.assertEqual(seen[""][1], "pack")

    def test_query_rps_is_a_declared_fact_not_an_assumption(self):
        """查询频率同规：登记了才上闸；没登记返回 0 = 不加闸，不拿猜的数字拦自己的请求。"""
        self.assertEqual(route_query_rps(locks={"model": "happywan-45"}), 20)
        self.assertEqual(route_query_rps(locks={"model": "wan3-30"}), 0)

    def test_rate_gate_paces_the_process_not_the_thread(self):
        """RPS 20 折半 = 10 次/秒：同一把闸上瞬时挤 12 次查询，第 2 次起就要排队等。"""
        gate = rl.QueryRateGate()
        delays = [gate.reserve("happywan-45", 10.0, 0.0) for _index in range(12)]
        self.assertEqual(delays[0], 0.0)
        self.assertGreater(delays[1], 0.0)
        self.assertAlmostEqual(delays[11], 1.1, places=6)
        # 钟在走 = 不用等：闸只压"同一瞬间的并发查询"，不压正常的 10 秒轮询节奏。
        self.assertEqual(gate.reserve("happywan-45", 10.0, 99.0), 0.0)
        self.assertEqual(rl.QueryRateGate().reserve("other-route", 10.0, 0.0), 0.0,
                         "闸按包分开：一条路线堵不住另一条")
        self.assertEqual(rl.QueryRateGate().reserve("any", 0, 0.0), 0.0, "没登记 RPS = 不加闸")


class FallbackCase(unittest.TestCase):
    """⑤：包读不到 → 显式 fallback + 一次性 WARNING（默认值不许冒充路线事实）。"""

    def test_unreadable_pack_falls_back_and_warns_exactly_once(self):
        tmp = tempfile.TemporaryDirectory()
        work = Path(tmp.name)
        pid = "wd-" + uuid.uuid4().hex[:12]
        rl.reset_watch_warning()
        original = rl._runtime_block

        def broken(locks=None, pack_id=None):
            return {}, "", "测试：config/route_packs.json 不在盘上"

        rl._runtime_block = broken
        try:
            with self.assertLogs("end.render_loop", level="WARNING") as box:
                first = route_render_wait(locks={"model": "happywan-45"})
                second = route_render_wait(locks={"model": "happywan-45"})
                ctx = RenderContext(work, project_id=pid, locks={"model": "happywan-45"})
                third = (ctx.render_max_wait_s, ctx.wait_limit_source)
        finally:
            rl._runtime_block = original
            rl.forget_project(pid)
            tmp.cleanup()
        self.assertEqual(first[1], "fallback")
        self.assertEqual(first[0], second[0], float(rl.RENDER_WAIT_FALLBACK_S))
        self.assertEqual(third, (float(rl.RENDER_WAIT_FALLBACK_S), "fallback"))
        fired = [line for line in box.output if "渲染看门狗读不到路线事实" in line]
        self.assertEqual(len(fired), 1, "只报一次：每次调用都刷同一条等于没有这条纪律")
        self.assertIn("不是路线事实", fired[0])
        self.assertTrue(rl.watch_warning_armed().get("wait"))

    def test_pack_without_runtime_block_is_the_same_explicit_fallback(self):
        """包在、但这条包没登记 runtime（别的平台 / 老包表）：同样显式降级，不静默。"""
        rl.reset_watch_warning()
        original = rl._runtime_block
        rl._runtime_block = lambda locks=None, pack_id=None: ({}, "other-platform", "")
        try:
            seconds, source, pack = route_render_wait()
        finally:
            rl._runtime_block = original
        self.assertEqual((source, pack), ("fallback", "other-platform"))
        self.assertEqual(seconds, float(rl.RENDER_WAIT_FALLBACK_S))
        self.assertEqual(len(watch_warnings()), 1)


class ThrottleCase(WatchdogCase):
    """⑥：限流的退避**计入总时限**，但一次都不算成失败。"""

    def test_throttle_backoff_counts_into_the_limit_but_is_not_a_failure(self):
        ctx = self.context()
        vendor = FakeVendor(status="pending", throttle=3)
        thread, _box = self.start(ctx, vendor)
        state = self.wait_pause(thread)
        step = state["steps"]["S01"]

        self.assertEqual(step["throttle_count"], 3)
        self.assertEqual(step["attempts"], 1, "限流不许烧重试额度——那格是留给网络错误的")
        self.assertNotEqual(step["status"], "failed")
        self.assertEqual(state["paused_by"], "watchdog")
        self.assertEqual(step["remote_task_id"], "vid-1")
        self.assertEqual(len(vendor.submits), 1, "限流期间绝不重发提交")
        self.assertIn("厂商在限流", state["pause_reason"])
        self.assertIn("不是你的片子有问题", state["pause_reason"])
        self.assertIn("没有算成失败", state["pause_reason"])
        # 三次退避 = 2+4+6 秒：这些秒数**算进**了 300 秒，所以查询次数比纯轮询少。
        self.assertGreaterEqual(step["waited_seconds"], self.BUDGET)
        self.assertLess(step["poll_count"], self.BUDGET // self.INTERVAL + 3)
        self.assertEqual(step["wait_subcode"], "EXT-WAIT-01", "停在排队：超时条码还是排队那条，限流是注脚")
        self.release_and_stop(thread)

    def test_throttle_then_an_answer_changes_nothing(self):
        """限流两次之后答上来了：既不停牌也不失败，账目留着给排障看。"""
        ctx = self.context()
        vendor = FakeVendor(status="pending", throttle=2)
        thread, _box = self.start(ctx, vendor)
        self.assertTrue(spin(lambda: len(vendor.polls) >= 3), "查询该继续下去")
        state = load_run_state(self.work)
        step = state["steps"]["S01"]
        self.assertEqual(step["throttle_count"], 2)
        self.assertEqual(step["wait_subcode"], "EXT-WAIT-04", "限流那条码要真的有人写")
        self.assertFalse(state.get("paused"), "还在厂商的正常等待里，不该停牌")
        self.assertNotEqual(step["status"], "failed")
        self.assertEqual(state["pause_reason"], "")
        self.release_and_stop(thread)

    def test_throttle_recognised_from_category_status_and_words(self):
        self.assertTrue(rl.is_throttle_error(QwenError("千问返回 429：x", 429, "{}")))
        self.assertTrue(rl.is_throttle_error(QwenError("x", 400, '{"code":"Throttling.RateQuota"}')))
        self.assertTrue(rl.is_throttle_error(RuntimeError("接口返回 429：Requests throttling triggered")))
        self.assertFalse(rl.is_throttle_error(QwenError("千问账号欠费", 402, '{"code":"Arrearage"}')))
        self.assertFalse(rl.is_throttle_error(RuntimeError("生图超过 600 秒，没有自动重试")))


class LocalStepCase(WatchdogCase):
    """本机那几步（拼接 / 声轨 / 字幕）也受同一条总时限约束；⑦：没这个字段的路线行为不变。"""

    def test_local_step_watchdog_pauses_without_a_task_id(self):
        state = load_run_state(self.work)
        state["steps"]["join"] = dict(blank_step("join"), status="pending",
                                      waited_seconds=self.BUDGET * 3, wait_windows=0)
        save_run_state(self.work, state)
        ctx = self.context()
        box = {"error": None}

        def runner():
            try:
                ctx.run_join([])
            except rl.RenderCancelled:
                box["error"] = "cancelled"
            except BaseException as error:              # noqa: BLE001
                box["error"] = error

        thread = threading.Thread(target=runner)
        thread.start()
        self.threads.append(thread)
        self.assertTrue(gate_for(self.pid).blocked.wait(10), "本机那几步也得有停点")
        after = load_run_state(self.work)
        step = after["steps"]["join"]
        self.assertEqual(after["paused_by"], "watchdog")
        self.assertEqual(step["wait_subcode"], "EXT-WAIT-05")
        self.assertEqual(step["resume_action"], "rerun_local")
        self.assertIn("拼接成片", after["pause_reason"])
        self.assertIn("不发厂商任务", after["pause_reason"])
        self.assertIn("不再计费", after["pause_reason"])
        self.release_and_stop(thread)

    def test_route_without_the_field_behaves_like_before(self):
        """没有这个字段的路线：正常等待期间不停牌、不失败，行为与改动前一致。"""
        original = rl._runtime_block
        rl._runtime_block = lambda locks=None, pack_id=None: ({}, "other-platform", "")
        try:
            ctx = RenderContext(
                self.work,
                project_id=self.pid,
                sleeper=self._sleep,
                clock=lambda: self.now[0],
            )
        finally:
            rl._runtime_block = original
        self.assertEqual(ctx.wait_limit_source, "fallback")
        self.assertEqual(ctx.render_max_wait_s, float(rl.RENDER_WAIT_FALLBACK_S))
        vendor = FakeVendor(status="pending")
        thread, _box = self.start(ctx, vendor)
        self.assertTrue(spin(lambda: len(vendor.polls) >= 5), "查询要照常进行")
        state = load_run_state(self.work)
        self.assertFalse(state.get("paused"), "5 次查询就想停牌？没登记时限的路线不该被新拦一道")
        self.assertEqual(state["steps"]["S01"]["wait_limit_source"], "fallback")
        self.assertEqual(state["steps"]["S01"]["status"], "running")
        self.assertEqual(len(vendor.submits), 1)
        self.release_and_stop(thread)

    def test_injected_budget_does_not_pretend_to_be_a_route_fact(self):
        ctx = self.context(budget=60)
        self.assertEqual((ctx.render_max_wait_s, ctx.wait_limit_source), (60.0, "injected"))


class LedgerCase(WatchdogCase):
    def test_a_new_submit_clears_the_previous_wait_ledger(self):
        """换了任务号就重新起算：上一发的秒数不许把这一发的预算提前烧光。"""
        ctx = self.context(budget=100000)
        state = load_run_state(self.work)
        state["steps"]["S01"] = dict(blank_step("video"), status="failed", attempts=0,
                                     waited_seconds=99999, poll_count=1234, wait_windows=3)
        save_run_state(self.work, state)
        vendor = FakeVendor(status="pending")
        thread, _box = self.start(ctx, vendor)
        self.assertTrue(spin(lambda: len(vendor.polls) >= 2))
        step = load_run_state(self.work)["steps"]["S01"]
        self.assertEqual(step.get("wait_windows", 0), 0, "清零 = 删键，不是把 0 写成路线事实")
        self.assertLess(step["waited_seconds"], 100)
        self.assertLess(step["poll_count"], 10)
        self.release_and_stop(thread)


class WatchdogSurfaceCase(unittest.TestCase):
    """四个要求里"必须可观测"的那一半：键名、来源、码，都落在同一份 run_state 形状里。"""

    def test_ledger_keys_are_named_and_pack_derived_values_are_marked(self):
        self.assertIn("waited_seconds", rl.WAIT_LEDGER_KEYS)
        self.assertIn("poll_count", rl.WAIT_LEDGER_KEYS)
        self.assertIn("vendor_status", rl.WAIT_LEDGER_KEYS)
        self.assertIn("wait_limit_source", rl.WAIT_LEDGER_KEYS)
        self.assertEqual(rl.RENDER_WAIT_KEY, "render_max_wait_s")
        self.assertEqual(rl.POLL_RPS_HEADROOM, 2)
        for name in ("RENDER_WAIT_FALLBACK_S", "WATCH_HEARTBEAT_S", "WATCH_MAX_POLLS"):
            self.assertGreater(getattr(rl, name), 0, name)

    def test_gate_policy_does_not_treat_a_watchdog_pause_as_a_render_failure(self):
        """跨模块那条：paused_by=watchdog 必须**不**触发快出的自动 reset（reset 就是重发）。"""
        import json
        import tempfile as _tempfile

        from end.gate_policy import _render_facts

        tmp = _tempfile.TemporaryDirectory()
        folder = Path(tmp.name)
        (folder / "run_state.json").write_text(
            json.dumps({"paused": True, "paused_by": "watchdog", "current_step": "S01",
                        "steps": {"S01": {"remote_task_id": "vid-1", "epoch": 0}}},
                       ensure_ascii=False),
            encoding="utf-8",
        )
        self.assertEqual(_render_facts({"status": "paused"}, folder)[0], False)
        tmp.cleanup()

    def test_subcodes_are_registered_in_the_existing_shape(self):
        from extensibility import SUBCODES, validate_capabilities

        for code in ("EXT-WAIT-01", "EXT-WAIT-02", "EXT-WAIT-03", "EXT-WAIT-04", "EXT-WAIT-05"):
            self.assertIn(code, SUBCODES, code)
            self.assertEqual(sorted(SUBCODES[code]), ["desc", "owner"], code)
            self.assertTrue(SUBCODES[code]["owner"], code)
            self.assertTrue(SUBCODES[code]["desc"], code)
        for code in rl.WATCH_SUBCODES.values():
            self.assertIn(code, SUBCODES)
        self.assertIn(rl._LOCAL_WAIT_SUBCODE, SUBCODES)
        self.assertEqual(validate_capabilities(), [])

    def test_runtime_block_lints_clean_and_rejects_unknown_keys(self):
        import pack_resolver as pr

        self.assertEqual(pr.lint(), [])
        self.assertIn("runtime", pr.MERGE_KEYS)
        self.assertEqual(pr.resolve_pack("happywan-45").runtime.get("render_max_wait_s"), 900)
        self.assertEqual(pr.resolve_pack("wan3-30").runtime.get("render_max_wait_s"), 1800)
        problems = []
        pr._lint_runtime("x", {"runtime": {"max_wait_s": 900}}, problems)
        self.assertTrue(problems, "拼错的键名必须判红：否则它静默落回 base 默认档")
        problems = []
        pr._lint_runtime("x", {"runtime": {"render_max_wait_s": 30}}, problems)
        self.assertTrue(problems, "比一次排队抖动还短的时限只会把正常任务判成超时")
        problems = []
        pr._lint_runtime("x", {"runtime": {"render_max_wait_s": 900, "query_rps": 20}}, problems)
        self.assertEqual(problems, [])

    def test_wait_limit_is_declared_not_derived(self):
        """等待秒数对单段秒数不成正比（92/5 ≠ 260/45）→ 它是登记值，不进派生层。"""
        import pack_resolver as pr

        self.assertNotIn("render_max_wait_s", pr.DERIVED_KEYS)
        facts = pr.derive_pack_facts("happywan-45", 60)
        self.assertNotIn("render_max_wait_s", facts)
        self.assertEqual(pr.lint(), [])


def watch_warnings():
    return rl.watch_warning_armed()


if __name__ == "__main__":
    unittest.main()


class ExpiredTaskResumeTest(unittest.TestCase):
    """重启续跑的最后一道闸：任务号过了厂商 24h 查询期，不许自动去碰它。

    这条防的是**重复计费**：过期任务查不到 → `on_remote_failure` 清任务号 → 重发 → 再计一次费。
    看门狗刻意不清任务号（那是已付费的证据），但"不清"必须配"过期别自动续"。
    """

    def test_a_no_expiry_field_is_the_old_behavior(self):
        import time
        from end.render_loop import expired_task_reason

        self.assertEqual("", expired_task_reason({"steps": {"S01": {"remote_task_id": "t1"}}}),
                         "老项目没写过这个键，不许因为新字段缺失就把人卡死")

    def test_b_future_expiry_does_not_block(self):
        import time
        from end.render_loop import expired_task_reason

        state = {"steps": {"S01": {"remote_task_id": "t1",
                                   "task_expires_at": time.time() + 3600}}}
        self.assertEqual("", expired_task_reason(state))

    def test_c_expired_task_names_the_money_path(self):
        import time
        from end.render_loop import expired_task_reason

        reason = expired_task_reason({"steps": {"S01": {"remote_task_id": "t1",
                                                        "task_expires_at": time.time() - 10}}})
        self.assertIn("24 小时查询期", reason)
        self.assertIn("再计一次费", reason, "文案必须说清代价，否则用户不知道该不该继续")
        self.assertIn("t1", reason, "任务号要交出来，人可以凭它去厂商侧取件")

    def test_d_task_id_absent_is_never_blocked(self):
        import time
        from end.render_loop import expired_task_reason

        self.assertEqual("", expired_task_reason({"steps": {"S01": {
            "task_expires_at": time.time() - 10}}}))
