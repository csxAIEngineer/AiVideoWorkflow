"""案例 §7.5 / §10.2 第 2 项回归：幂等立项两条加固（nonce 持久化＋指纹内容 hash）。

离线（不碰服务器／不部署／不改 data/）：把 front/app.js 的 startBrief..sendText 切片进
node vm 跑（风格同 tests/test_case_create_idempotency.py；node 不可用则 skip），
用假 sessionStorage 模拟同 tab 整页刷新：
  - 刷新恢复：失败提交后整页刷新不丢 pending 键，同稿重试复用同一 nonce；
  - 成功清除：立项成功即删存储条目，刷新后同内容也是新意图、换新键；
  - 不可用回落：无 sessionStorage／读写抛错／属性访问抛错三种情形都静默回落内存态，
    页面内去重与 busy(sending) 复位不受影响，不多弹 alert；
  - 换内容换键：失败重试窗口内换「同名同旁述不同内容」的图必须换新键；
    同名同内容（新 File 对象、同字节）复用旧键——hash 认内容不认对象；
  - 跨 tab 不去重（sessionStorage 天然 per-tab）；损坏／越界条目被忽略并清理；
  - 被钉字面量不动：route_pack / client / mode 接线、nonce helpers（含新 helper）
    留在 startBrief 与 sendText 之间的切片里；不引入 crypto.randomUUID / crypto.subtle
    （现网纯 HTTP 非安全上下文）。
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "front" / "app.js"


def _run_node(script, *args):
    if shutil.which("node") is None:
        pytest.skip("node 不可用")
    result = subprocess.run(["node", "-e", script, *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise AssertionError(result.stderr or result.stdout or "node failed")
    return json.loads(result.stdout)


def test_pinned_literals_and_slice_placement():
    """被钉字面量与切片位置：加固不许动接线，新 helper 必须留在 vm 切片内。"""
    app = APP.read_text(encoding="utf-8")
    # tests/test_p3_ui.py / tests/test_basic_page.js 同钉的接线字面量。
    assert 'route_pack: selectedRoutePackId()' in app
    assert "client: RPC_CLIENT" in app
    assert 'mode: "fast"' in app
    assert "if (!selectedRoutePackId()) {" in app
    # nonce 状态与全部 helpers（含本次新增）必须在 startBrief..sendText 切片里。
    start = app.index("async function startBrief(text) {")
    end = app.index("async function sendText(text) {")
    block = app[start:end]
    for needle in (
        "let pendingCreateNonce",
        "let pendingCreateFingerprint",
        "function newCreateNonce()",
        "function createContentHash(",
        "function pendingCreateStorage()",
        "function savePendingCreate()",
        "function restorePendingCreate()",
        "restorePendingCreate();",
        'const PENDING_CREATE_STORAGE_KEY = "aivideo.create.pending"',
    ):
        assert needle in block, "切片内缺少：" + needle
    # 存储键沿用项目前缀约定（同 aivideo.canvas.* / aivideo.scriptRevision.pending.*）。
    assert '"aivideo.create.pending"' in block
    # 现网非安全上下文：不许调用这两个 API（注释里提及名字不算，钉的是调用/成员访问形状）。
    assert "crypto.randomUUID(" not in app
    assert "crypto.subtle." not in app
    # nonce 生成器形状不变（时间戳 36 进制＋两段随机，web- 前缀）。
    assert 'return "web-" + Date.now().toString(36)' in block


def test_nonce_hardening_node_slice():
    report = _run_node(r"""
    const fs = require("fs");
    const vm = require("vm");
    const assert = require("assert");
    const src = fs.readFileSync(process.argv[1], "utf8");
    const start = src.indexOf("async function startBrief(text) {");
    const end = src.indexOf("async function sendText(text) {");
    assert.ok(start >= 0 && end > start, "startBrief block not found");
    const BLOCK = src.slice(start, end);
    const KEY = "aivideo.create.pending";
    const out = [];
    const ok = (name, cond) => out.push({ name: name, ok: !!cond });

    function fakeStorage() {
      const map = new Map();
      return {
        getItem(k) { return map.has(k) ? map.get(k) : null; },
        setItem(k, v) { map.set(k, String(v)); },
        removeItem(k) { map.delete(k); },
        _map: map,
      };
    }
    function throwingStorage() {
      const boom = () => { throw new Error("SecurityError: storage denied"); };
      return { getItem: boom, setItem: boom, removeItem: boom };
    }
    // 一张图：file.content 是「字节」的替身，fileToBase64 桩用 node Buffer 做真 base64，
    // 与真实 FileReader 一样是内容的确定性编码。
    const material = (content) => ({
      id: "m1",
      file: { name: "u1.png", content: content },
      narration: "旁述一",
    });

    // 一个「页面」＝一次全新 vm 上下文（整页刷新）；storage 跨上下文共享＝同 tab。
    function makePage(storage, opts) {
      const options = opts || {};
      const calls = [];
      const alerts = [];
      const state = { failCreate: !!options.failCreate };
      const context = {
        Object, Array, JSON, String, Number, Boolean, Math, Promise, Date,
        RPC_CLIENT: "basic",
        sending: false, current: null, draftMaterials: [],
        briefEl: null, debugEl: null, debugPromptEl: null, debugIntentEl: null,
        soundtrackEl: null, hookEl: null,
        captureComposerSend: () => ({ text: options.brief || "同一份 brief", ids: options.ids || [] }),
        selectedRoutePackId: () => "pack-a",
        selectedModel: () => "m", selectedTemplate: () => "",
        syncComposer: () => {}, syncRouteNote: () => {},
        routeGateState: () => ({ blocked: false }),
        resetRouteChoice: () => {}, isRouteRequiredError: () => false,
        draftMaterialRecord: (item) => ({
          filename: (item && item.file && item.file.name) || "",
          narration: (item && item.narration) || "",
        }),
        fileToBase64: async (file) => Buffer.from(String((file && file.content) || ""), "utf8").toString("base64"),
        clearDraftMaterials() { context.draftMaterials = []; },
        adoptProject: () => {},
        redirectIfAuthError: () => false,
        alert: (message) => alerts.push(message),
        rpc: async (method, params) => {
          calls.push([method, params]);
          if (method === "projects.create" && state.failCreate) {
            const error = new Error("连接中断：请求超时");
            error.rpcKnown = false; error.rpcTimeout = true; error.code = 0;
            throw error;
          }
          return { id: "p-new" };
        },
      };
      if (storage) context.sessionStorage = storage;
      vm.createContext(context);
      vm.runInContext(BLOCK, context);
      return {
        context: context, calls: calls, alerts: alerts, state: state,
        createCalls: () => calls.filter((row) => row[0] === "projects.create"),
        nonces: () => calls.filter((row) => row[0] === "projects.create").map((row) => row[1].client_nonce),
      };
    }

    (async () => {
    // ① 刷新恢复＋成功清除（§10.2-2 核心场景）。
    const storage = fakeStorage();
    const page1 = makePage(storage, { ids: ["m1"], failCreate: true });
    page1.context.draftMaterials = [material("image-bytes-v1")];
    await page1.context.startBrief("同一份 brief");
    ok("fail-persists-pending", storage._map.has(KEY) && page1.nonces()[0].length > 0);
    ok("fail-resets-sending", page1.context.sending === false && page1.alerts.length === 1);
    const saved = JSON.parse(storage._map.get(KEY));
    ok("saved-shape", saved.nonce === page1.nonces()[0]
      && typeof saved.fingerprint === "string" && saved.fingerprint.length > 0);
    // 同 tab「整页刷新」：全新上下文、共享同一份 storage；素材是新对象、同内容。
    const page2 = makePage(storage, { ids: ["m1"] });
    page2.context.draftMaterials = [material("image-bytes-v1")];
    await page2.context.startBrief("同一份 brief");
    ok("refresh-restores-nonce", page2.nonces()[0] === page1.nonces()[0]);
    ok("success-clears-storage", !storage._map.has(KEY));
    ok("success-resets-sending", page2.context.sending === false && page2.alerts.length === 0);
    // 成功之后再刷新：同内容也是新意图，不许被旧键去重。
    const page3 = makePage(storage, { ids: ["m1"] });
    page3.context.draftMaterials = [material("image-bytes-v1")];
    await page3.context.startBrief("同一份 brief");
    ok("after-success-new-nonce", page3.nonces()[0] !== page2.nonces()[0]);

    // ② 换内容换键／同名同内容复用（§7.5 边界，失败重试窗口内）。
    const win = makePage(fakeStorage(), { ids: ["m1"], failCreate: true });
    win.context.draftMaterials = [material("image-bytes-v1")];
    await win.context.startBrief("同一份 brief");
    const n1 = win.nonces()[0];
    // 同名（u1.png）同旁述、不同内容 → 必须换新键。
    win.context.draftMaterials = [material("image-bytes-v2")];
    await win.context.startBrief("同一份 brief");
    const n2 = win.nonces()[1];
    ok("content-change-new-nonce", n2 !== n1);
    // 换回 v2 内容的新 File 对象（同字节）→ 指纹没变，复用。
    win.context.draftMaterials = [material("image-bytes-v2")];
    await win.context.startBrief("同一份 brief");
    ok("same-content-reuses-nonce", win.nonces()[2] === n2);
    // 键变化确实来自内容维：两次 create 的 filename/narration 完全一致。
    const rows = win.createCalls().map((row) => row[1].materials[0]);
    ok("same-name-narration", rows[0].filename === rows[1].filename
      && rows[0].narration === rows[1].narration && rows[0].filename === "u1.png");
    // hash 只进指纹，不进 create 载荷：素材行形状不变。
    ok("wire-shape-kept", Object.keys(rows[0]).sort().join(",") === "data_base64,filename,narration");
    ok("nonce-shape", win.nonces().every((n) => /^web-/.test(n) && n.length <= 128));
    // 跨刷新换内容：失败(v1) → 刷新 → 换 v2 重试，同样必须换键。
    const storeX = fakeStorage();
    const x1 = makePage(storeX, { ids: ["m1"], failCreate: true });
    x1.context.draftMaterials = [material("image-bytes-v1")];
    await x1.context.startBrief("同一份 brief");
    const x2 = makePage(storeX, { ids: ["m1"], failCreate: true });
    x2.context.draftMaterials = [material("image-bytes-v2")];
    await x2.context.startBrief("同一份 brief");
    ok("refresh-content-change-new-nonce", x2.nonces()[0] !== x1.nonces()[0]);

    // ③ hash 函数本体：确定性、敏感性、FNV-1a 32 标准向量、长度前缀。
    const h = win.context.createContentHash;
    ok("hash-deterministic", h("abc") === h("abc"));
    ok("hash-sensitive", h("abc") !== h("abd") && h("abc") !== h("abc "));
    ok("fnv1a-vectors", h("") === "0:811c9dc5" && h("a") === "1:e40c292c" && h("foobar") === "6:bf9cf968");
    ok("hash-length-prefix", h("abc").indexOf("3:") === 0 && h("").indexOf("0:") === 0);
    ok("hash-null-safe", h(null) === h("") && h(undefined) === h(""));

    // ④ 不可用回落 a：没有 sessionStorage（vm 切片／极老浏览器）——流程照旧、页内去重仍在。
    const noStore = makePage(null, { failCreate: true });
    await noStore.context.startBrief("b");
    noStore.state.failCreate = false;
    await noStore.context.startBrief("b");
    ok("absent-storage-retry-reuse", noStore.nonces()[0] === noStore.nonces()[1]);
    ok("absent-storage-no-extra-alert", noStore.alerts.length === 1 && noStore.context.sending === false);

    // ④b 不可用回落 b：读写抛错（隐私模式／配额）——静默回落，不多弹 alert。
    const throwStore = makePage(throwingStorage(), { failCreate: true });
    await throwStore.context.startBrief("b");
    throwStore.state.failCreate = false;
    await throwStore.context.startBrief("b");
    ok("throwing-storage-fallback", throwStore.nonces()[0] === throwStore.nonces()[1]
      && throwStore.alerts.length === 1 && throwStore.context.sending === false);

    // ④c 不可用回落 c：属性访问本身抛错（Safari 隐私模式的 sessionStorage getter）。
    // vm 的 sandbox 拦截器会吞掉抛错 getter，改用函数作用域 TDZ 构造「标识符求值即抛」：
    // 浏览器里是 SecurityError，这里是 ReferenceError，走同一条 catch。
    const tdzCtx = { Object, JSON, String, Number, Math, Promise };
    vm.createContext(tdzCtx);
    vm.runInContext(`
    function pageScope() {
      ${BLOCK}
      return { probe: pendingCreateStorage(), save: (savePendingCreate(), "ok"), restore: (restorePendingCreate(), "ok") };
      let sessionStorage; // 永不执行：函数作用域 TDZ
    }
    var tdzResult = pageScope();
    `, tdzCtx);
    ok("access-throws-fallback", tdzCtx.tdzResult.probe === null
      && tdzCtx.tdzResult.save === "ok" && tdzCtx.tdzResult.restore === "ok");

    // ⑤ 跨 tab 不去重：两份 storage＝两个 tab，同稿各拿各的键。
    const a1 = makePage(fakeStorage(), { failCreate: true });
    await a1.context.startBrief("b");
    const b1 = makePage(fakeStorage(), {});
    await b1.context.startBrief("b");
    ok("cross-tab-not-deduped", b1.nonces()[0] !== a1.nonces()[0]);

    // ⑥ 损坏／越界条目：忽略并清理，换新键，不崩不毒化。
    const corruptCases = [
      "not-json",
      "null",
      JSON.stringify({ nonce: 123, fingerprint: "f" }),
      JSON.stringify({ nonce: "", fingerprint: "f" }),
      JSON.stringify({ nonce: "x".repeat(129), fingerprint: "f" }),
      JSON.stringify({ nonce: "web-ok", fingerprint: "" }),
      JSON.stringify({ nonce: "web-ok" }),
    ];
    let corruptOk = true;
    for (const raw of corruptCases) {
      const store = fakeStorage();
      store.setItem(KEY, raw);
      const page = makePage(store, { failCreate: true });
      await page.context.startBrief("b");
      const nonce = page.nonces()[0];
      if (!/^web-/.test(nonce) || nonce.length > 128) corruptOk = false;
      if (page.alerts.length !== 1 || page.context.sending !== false) corruptOk = false;
      const after = store._map.has(KEY) ? JSON.parse(store._map.get(KEY)) : null;
      if (!after || after.nonce !== nonce) corruptOk = false; // 坏条目已被新键覆盖
    }
    ok("corrupt-entries-ignored", corruptOk);

    // ⑦ 无素材路径语义不回归（与 test_case_create_idempotency 同口径）。
    const plain = makePage(fakeStorage(), { failCreate: true });
    await plain.context.startBrief("稿一");
    plain.state.failCreate = false;
    await plain.context.startBrief("稿一");
    ok("plain-retry-reuse", plain.nonces()[0] === plain.nonces()[1]);
    await plain.context.startBrief("稿二");
    ok("plain-change-new", plain.nonces()[2] !== plain.nonces()[1]);
    await plain.context.startBrief("稿二");
    ok("plain-success-reset", plain.nonces()[3] !== plain.nonces()[2]);
    const params = plain.createCalls()[1][1];
    ok("plain-wiring-kept", params.route_pack === "pack-a" && params.client === "basic"
      && params.mode === "fast" && params.client_nonce === plain.nonces()[1]
      && plain.context.sending === false);

    process.stdout.write(JSON.stringify(out));
    })().catch((error) => { console.error(error); process.exit(1); });
    """, str(APP))
    assert [] == [row for row in report if not row["ok"]], report
    # 场景覆盖防回归：每条加固场景都要有具名断言（防止 node 脚本被悄悄删断言）。
    names = {row["name"] for row in report}
    required = {
        "fail-persists-pending", "saved-shape", "fail-resets-sending",
        "refresh-restores-nonce", "success-clears-storage", "after-success-new-nonce",
        "content-change-new-nonce", "same-content-reuses-nonce", "refresh-content-change-new-nonce",
        "same-name-narration", "wire-shape-kept", "nonce-shape",
        "hash-deterministic", "hash-sensitive", "fnv1a-vectors",
        "absent-storage-retry-reuse", "throwing-storage-fallback", "access-throws-fallback",
        "cross-tab-not-deduped", "corrupt-entries-ignored",
        "plain-retry-reuse", "plain-change-new", "plain-success-reset", "plain-wiring-kept",
    }
    assert required <= names, "缺少场景：%s" % sorted(required - names)