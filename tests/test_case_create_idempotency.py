"""案例 §7 回归：projects.create 幂等键 + 前端按方法超时。

离线（tests/conftest.py 隔离 .env 的 PG/鉴权；本文件再把 db 指到临时目录）：
  后端——
  - 同 client_nonce 两次 create 只建一个项目且返回同 id（含「首发还在飞」的并发场景）；
  - 不同 nonce 建两个；缺 nonce 完全走旧行为（旧客户端/小程序兼容）；
  - request_id 别名、超长键 400、失败不毒化键、按登录身份隔离、项目已删后同键可再建、
    注册表有界、等待超时 409 且不另建。
  前端（node 切片进 vm，风格同 tests/test_basic_page.js；node 不可用则 skip）——
  - front/rpc.js 按方法超时：create/set_asset_image 放宽到 180s，轮询/轻量方法保持 20s，
    看门狗 abort 语义保留（busy 可复位）；
  - front/app.js startBrief：同稿重试复用同一 client_nonce，内容变化/上次成功则换新键。
"""

import json
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

import end.db as db
import end.server as server
from end.server import RpcError

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "front" / "app.js"
RPC_JS = ROOT / "front" / "rpc.js"

BASE_PARAMS = {"brief": "雨夜的窄缝收纳车", "route_pack": "wan3-30", "client": "basic"}


@pytest.fixture()
def isolated_db(tmp_path):
    """临时 sqlite + 清空幂等注册表（模块级全局，测试间必须互不串键）。"""
    old = (db.DATA, db.DB_PATH, db._CONN)
    db.DATA = tmp_path / "projects"
    db.DB_PATH = tmp_path / "case_create.db"
    db._CONN = None
    db.DATA.mkdir()
    with server._CREATE_NONCE_LOCK:
        server._CREATE_NONCES.clear()
    yield
    conn = db._CONN
    db.DATA, db.DB_PATH, db._CONN = old
    if conn is not None and conn is not old[2]:
        conn.close()
    with server._CREATE_NONCE_LOCK:
        server._CREATE_NONCES.clear()


def _fake_start(project, user_id=None):
    # sqlite 没有 user_id 列（_reject_user_id），离线测试一律不带归属写库。
    db.write_project(project)


def _create(monkeypatch, params, start=None):
    monkeypatch.setattr(server, "start_drill", start or _fake_start)
    monkeypatch.setattr(server, "submit_agent_task", lambda task: True)
    return server.rpc_create_project(dict(BASE_PARAMS, **params))


def _count():
    return len(db.list_projects())


# ---------------------------------------------------------------- 后端：幂等键


def test_same_nonce_creates_one_project(isolated_db, monkeypatch):
    first = _create(monkeypatch, {"client_nonce": "nonce-a"})
    second = _create(monkeypatch, {"client_nonce": "nonce-a"})
    assert first["id"] == second["id"], "同键必须返回已建项目"
    assert _count() == 1, "同键两次 create 只许建一个项目"


def test_different_nonces_create_two_projects(isolated_db, monkeypatch):
    first = _create(monkeypatch, {"client_nonce": "nonce-a"})
    second = _create(monkeypatch, {"client_nonce": "nonce-b"})
    assert first["id"] != second["id"]
    assert _count() == 2


def test_without_nonce_keeps_legacy_behavior(isolated_db, monkeypatch):
    first = _create(monkeypatch, {})
    second = _create(monkeypatch, {})
    assert first["id"] != second["id"], "缺键＝旧客户端：每次各建各的"
    assert _count() == 2
    assert len(server._CREATE_NONCES) == 0, "缺键不该进注册表"


def test_request_id_alias_is_accepted(isolated_db, monkeypatch):
    first = _create(monkeypatch, {"request_id": "req-1"})
    second = _create(monkeypatch, {"request_id": "req-1"})
    assert first["id"] == second["id"]
    assert _count() == 1


def test_overlong_nonce_is_400(isolated_db, monkeypatch):
    with pytest.raises(RpcError) as caught:
        _create(monkeypatch, {"client_nonce": "x" * 129})
    assert caught.value.code == 400
    assert _count() == 0


def test_failed_create_does_not_poison_nonce(isolated_db, monkeypatch):
    bad = dict(BASE_PARAMS, client_nonce="nonce-retry",
               materials=[{"data_base64": "!!!不是base64!!!"}])
    monkeypatch.setattr(server, "start_drill", _fake_start)
    monkeypatch.setattr(server, "submit_agent_task", lambda task: True)
    with pytest.raises(RpcError) as caught:
        server.rpc_create_project(bad)
    assert caught.value.code == 400
    assert _count() == 0
    # 失败不毒化键：同键重试应当真正再建，而不是被一个失败条目卡住。
    view = _create(monkeypatch, {"client_nonce": "nonce-retry"})
    assert view["id"]
    assert _count() == 1


def test_concurrent_same_nonce_returns_same_project(isolated_db, monkeypatch):
    """线上场景：前端 abort 后服务器还在做，用户立刻重试——后来者必须等首发、拿同一个项目。"""
    started = threading.Event()
    release = threading.Event()

    def gated_start(project, user_id=None):
        db.write_project(project)
        started.set()
        assert release.wait(15), "首发被卡住超过 15s，测试自身超时"

    monkeypatch.setattr(server, "start_drill", gated_start)
    monkeypatch.setattr(server, "submit_agent_task", lambda task: True)
    results = {}

    def worker(name):
        try:
            results[name] = server.rpc_create_project(dict(BASE_PARAMS, client_nonce="nonce-race"))
        except BaseException as error:  # noqa: BLE001 - 记录给主线程断言
            results[name] = error

    first = threading.Thread(target=worker, args=("first",))
    first.start()
    assert started.wait(15), "首发没有进入 start_drill"
    second = threading.Thread(target=worker, args=("second",))
    second.start()
    time.sleep(0.2)  # 让后来者注册为 follower 并进入等待
    release.set()
    first.join(15)
    second.join(15)
    assert not first.is_alive() and not second.is_alive()
    assert isinstance(results.get("first"), dict), results.get("first")
    assert isinstance(results.get("second"), dict), results.get("second")
    assert results["first"]["id"] == results["second"]["id"]
    assert _count() == 1, "并发同键只许建一个项目"


def test_follower_wait_timeout_is_409_not_a_second_project(isolated_db, monkeypatch):
    monkeypatch.setattr(server, "_CREATE_NONCE_WAIT_SECONDS", 0.05)
    started = threading.Event()
    release = threading.Event()

    def gated_start(project, user_id=None):
        db.write_project(project)
        started.set()
        assert release.wait(15)

    monkeypatch.setattr(server, "start_drill", gated_start)
    monkeypatch.setattr(server, "submit_agent_task", lambda task: True)
    results = {}

    def owner():
        try:
            results["owner"] = server.rpc_create_project(dict(BASE_PARAMS, client_nonce="nonce-slow"))
        except BaseException as error:  # noqa: BLE001
            results["owner"] = error

    thread = threading.Thread(target=owner)
    thread.start()
    assert started.wait(15)
    with pytest.raises(RpcError) as caught:
        server.rpc_create_project(dict(BASE_PARAMS, client_nonce="nonce-slow"))
    assert caught.value.code == 409, "等不到首发就明确报冲突，绝不另建"
    release.set()
    thread.join(15)
    assert isinstance(results.get("owner"), dict), results.get("owner")
    # 首发做完后，同键再来应当拿到同一个项目。
    again = server.rpc_create_project(dict(BASE_PARAMS, client_nonce="nonce-slow"))
    assert again["id"] == results["owner"]["id"]
    assert _count() == 1


def test_nonce_scoped_by_owner(isolated_db, monkeypatch):
    session = {"user": {"id": 7}}
    monkeypatch.setattr(server, "_auth_active", lambda: True)
    monkeypatch.setattr(server, "_current_session", lambda audience="user": session.get(audience))
    mine = _create(monkeypatch, {"client_nonce": "shared-nonce"})
    session["user"] = {"id": 8}
    theirs = _create(monkeypatch, {"client_nonce": "shared-nonce"})
    assert mine["id"] != theirs["id"], "A 的键不能命中 B 的项目"
    assert _count() == 2
    session["user"] = {"id": 7}
    again = _create(monkeypatch, {"client_nonce": "shared-nonce"})
    assert again["id"] == mine["id"]
    assert _count() == 2


def test_deleted_project_frees_the_nonce(isolated_db, monkeypatch):
    first = _create(monkeypatch, {"client_nonce": "nonce-gone"})
    db.delete_project(first["id"])  # 内部先立 tombstone 再删行/目录
    assert db.read_project(first["id"]) is None
    second = _create(monkeypatch, {"client_nonce": "nonce-gone"})
    assert second["id"] != first["id"], "项目已删：陈旧条目要让位，同键可再建"
    assert _count() == 1


def test_registry_is_bounded(isolated_db, monkeypatch):
    monkeypatch.setattr(server, "_CREATE_NONCE_MAX", 3)
    views = [_create(monkeypatch, {"client_nonce": "bound-%d" % i}) for i in range(5)]
    assert len({view["id"] for view in views}) == 5
    assert len(server._CREATE_NONCES) <= 3, "注册表必须有界"
    latest = _create(monkeypatch, {"client_nonce": "bound-4"})
    assert latest["id"] == views[-1]["id"], "最近的键仍要去重"


# ---------------------------------------------------------------- 前端：node 切片


def _run_node(script, *args):
    if shutil.which("node") is None:
        pytest.skip("node 不可用")
    result = subprocess.run(["node", "-e", script, *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise AssertionError(result.stderr or result.stdout or "node failed")
    return json.loads(result.stdout)


def test_rpc_timeout_is_per_method_and_watchdog_survives():
    report = _run_node(r"""
    const fs = require("fs");
    const vm = require("vm");
    const assert = require("assert");
    const src = fs.readFileSync(process.argv[1], "utf8");
    const out = [];
    (async () => {

    // ① 按方法取超时：大 payload 放宽，轮询/轻量保持短超时。
    const delays = [];
    const slow = {
      JSON, Error, Promise, Object, AbortController,
      setTimeout: (fn, ms) => { delays.push(ms); return 1; },
      clearTimeout: () => {},
      fetch: () => new Promise(() => {}),
    };
    vm.createContext(slow);
    vm.runInContext(src, slow);
    assert.strictEqual(slow.rpcTimeoutMs("projects.create"), 180000);
    assert.strictEqual(slow.rpcTimeoutMs("projects.set_asset_image"), 180000);
    assert.strictEqual(slow.rpcTimeoutMs("projects.tick"), 20000);
    assert.strictEqual(slow.rpcTimeoutMs("projects.get"), 20000);
    assert.strictEqual(slow.rpcTimeoutMs("projects.list"), 20000);
    assert.strictEqual(slow.rpcTimeoutMs("anything.else"), 20000);
    slow.rpc("projects.create", {});
    slow.rpc("projects.tick", {});
    assert.deepStrictEqual(delays, [180000, 20000]);
    out.push({ name: "per-method-delays", ok: true });

    // ② 看门狗保留：到点 abort，抛调用方可复位 busy 的超时错误（原设计意图不变）。
    const fire = {
      JSON, Error, Promise, Object, AbortController,
      setTimeout: (fn) => { fn(); return 1; },
      clearTimeout: () => {},
      fetch: (url, opts) => new Promise((resolve, reject) => {
        if (opts.signal.aborted) { reject(new Error("aborted")); return; }
        opts.signal.addEventListener("abort", () => reject(new Error("aborted")));
      }),
    };
    vm.createContext(fire);
    vm.runInContext(src, fire);
    for (const method of ["projects.create", "projects.tick"]) {
      try {
        await fire.rpc(method, {});
        out.push({ name: "watchdog-" + method, ok: false, why: "expected timeout" });
      } catch (error) {
        out.push({
          name: "watchdog-" + method,
          ok: error.rpcTimeout === true && error.rpcKnown === false && error.code === 0
            && error.message === "连接中断：请求超时",
        });
      }
    }
    process.stdout.write(JSON.stringify(out));
    })().catch((error) => { console.error(error); process.exit(1); });
    """, str(RPC_JS))
    assert [] == [row for row in report if not row["ok"]], report


def test_start_brief_reuses_nonce_for_same_draft_retry():
    app = APP.read_text(encoding="utf-8")
    start = app.index("async function startBrief(text) {")
    end = app.index("async function sendText(text) {")
    block = app[start:end]
    report = _run_node(r"""
    const vm = require("vm");
    const assert = require("assert");
    const out = [];
    const calls = [];
    const alerts = [];
    let failCreate = false;
    (async () => {
    const context = {
      Object, Array, JSON, String, Number, Boolean, Math, Promise, Date,
      RPC_CLIENT: "basic",
      sending: false, current: null, draftMaterials: [],
      briefEl: null, debugEl: null, debugPromptEl: null, debugIntentEl: null,
      soundtrackEl: null, hookEl: null,
      captureComposerSend: () => ({ text: "", ids: [] }),
      selectedRoutePackId: () => "pack-a",
      selectedModel: () => "m", selectedTemplate: () => "",
      syncComposer: () => {}, syncRouteNote: () => {},
      routeGateState: () => ({ blocked: false }),
      resetRouteChoice: () => {}, isRouteRequiredError: () => false,
      draftMaterialRecord: (item) => ({ filename: (item && item.name) || "" }),
      fileToBase64: async () => "",
      clearDraftMaterials: () => {}, adoptProject: () => {},
      redirectIfAuthError: () => false,
      alert: (message) => alerts.push(message),
      rpc: async (method, params) => {
        calls.push([method, params]);
        if (method === "projects.create" && failCreate) {
          const error = new Error("连接中断：请求超时");
          error.rpcKnown = false; error.rpcTimeout = true; error.code = 0;
          throw error;
        }
        return { id: "p-new" };
      },
    };
    vm.createContext(context);
    vm.runInContext(BLOCK, context);
    const nonceOf = (i) => calls[i][1].client_nonce;

    // ① 超时失败后同稿重试：复用同一 nonce（服务端据此返回已建项目）。
    failCreate = true;
    await context.startBrief("同一份 brief");
    failCreate = false;
    await context.startBrief("同一份 brief");
    assert.strictEqual(calls.length, 2);
    assert.ok(typeof nonceOf(0) === "string" && nonceOf(0).length > 0, "create 必须带 client_nonce");
    out.push({ name: "retry-reuses-nonce", ok: nonceOf(0) === nonceOf(1) });

    // ② 内容变了：换新键，不能被上一份草稿的去重挡住。
    await context.startBrief("另一份 brief");
    out.push({ name: "content-change-new-nonce", ok: nonceOf(2) !== nonceOf(1) });

    // ③ 上次已成功：再提交同样内容也是新意图，换新键。
    await context.startBrief("另一份 brief");
    out.push({ name: "success-resets-nonce", ok: nonceOf(3) !== nonceOf(2) });

    // ④ 既有接线不回归：路线/端/mode 照旧，失败那一路 busy(sending) 复位。
    const params = calls[1][1];
    out.push({
      name: "wiring-kept",
      ok: params.route_pack === "pack-a" && params.client === "basic" && params.mode === "fast"
        && context.sending === false && alerts.length === 1,
    });
    process.stdout.write(JSON.stringify(out));
    })().catch((error) => { console.error(error); process.exit(1); });
    """.replace("BLOCK", json.dumps(block)))
    assert [] == [row for row in report if not row["ok"]], report
