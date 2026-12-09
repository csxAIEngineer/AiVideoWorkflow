# 路线包 × 技能单元 数据结构（route-pack-skill-schema）

状态：**P0 已落地（数据 + 解析器 + 测试），尚未接线**。目标是把「模型身份」从散落的字符串判据，收敛成三个可注册的实体 + 一个纯解析函数。

P0 产物：`config/route_packs.json`（base + 4 包，顶层含 `roots` 三根表，见 §12.1）、`pack_resolver.py`（仓库根）（零项目依赖）、`AI/skills/manju-laoli-skill/*/SKILL.json`（14 份）、`scripts/gen_pack_skill_index.py` + 生成物 [pack-skill-index.md](schema/pack-skill-index.md)、字段说明 [route_packs.schema.md](schema/route_packs.schema.md)、overlay `references/happywan-adapter.md`、测试 `tests/test_{pack_resolver,route_packs,skill_manifests}.py`。（本文不锁这些文件的行数——P2 接线期间天天在动，锁了就是等着过期。）

等价性与绿度：`wan3-30` 与现网 `slice_context.resolve_files(model="h3")` 在**全轴矩阵**（6 stage × 4 track × 4 combat × 4 source × 2 previs × task）下集合相等、顺序仅在 `prepend/replace` 命中处允许差异；`lint()` 里**结构性红项 0**（8 条缺口已登记、0 未登记、0 过期），但当前 `lint()` 实际返回 **124 条**——全是 `stale_number`：它已从"告警"升级为**与红项同表返回**（`_lint_packing` 同级的 stale 扫描），测试侧靠显式过滤 `stale_number` 才判绿（`tests/test_route_packs.py:489`）。按 §13.7 的定位，这 124 条是**待删除的冲突文案清单**，不是待槽化清单；清零 = P2.5 的准入门，也就是 `lint()` 不再需要过滤。全量后端 `scripts/run_tests.sh --only backend` 绿（通过数随接线变动，不在此锁数）。**task 轴同样已实测等价**：4 包 × 4 task = 16 次比对**逐位相等**，stage 侧 768 轴组合**集合与顺序双 0 差异**，且 task 装配里没有 stage 边原文混入（判据与原因见 §11 第 23、24 条、§12.1）。

术语先行（避免撞名）：

- **技能门（SkillModule）**：本文指"门类"，一个可独立挂载的写作/质检能力单元，如 `sd-feed-engine`。**与机检门无关**。
- **校验器（Validator）**：机检侧的可执行判据（现 `validate_prompt.py --model` 那套），由 pack 选择，不叫 gate。
- **路线包（RoutePack）**：产品可选项。用户在前端选的是它，不是模型名。

---

## 1. 四条不变式

1. **模型名不出现在逻辑里。** 任何 py/md 不允许 `if model == "..."`；只允许读 pack 解析出的**能力位与槽值**。
2. **挂载是数据，不是分支。** 现在 [slice_context.py:106](../AI/skills/manju-laoli-skill/short-drama-director/scripts/slice_context.py#L106) 里 6 条 ad-hoc `if` 必须等价改写为边表条目。
3. **数值单源。** 数字只有三个来源：pack 的 `limits`/`caps`、`packing` 的切分偏好，以及 `derive_pack_facts(pack_id, total_seconds)` 的派生层（§13）。skill 原文里出现的数字只能是槽位（`{{unit_max_seconds}}`），渲染后残留占位符 = fail closed。**向模型交代事实的默认载体是能力卡 `render_capability_card(pack_id, total_seconds, stage)`，不是逐处挖 `{{slot}}`**——挖槽是把同一个数字抄进十几份原文，能力卡是一处生成、全阶段注入（§13.7）。
4. **可反查。** 由 pack 内嵌的 bindings 构建反向索引（skill → packs），进 lint 与影响面报告；一条 skill 改动波及哪些路线必须算得出来。

---

## 2. 实体与关系

```
Axis（轴）        stage P0–P5 · track 1–4 · source 1–4 · combat none|R1|R2|R3 · previs · client basic|pro|mini
                          │ 选择
RoutePack ──── has ────► Binding ◀──── belongs ──── SkillModule
 ①身份+能力+协议          ②N:N 边               ③原文清单+槽声明
                         （每条边带 selector / order / mode / slot 覆写）
```

关系是 **N:N**：一个 `sd-feed-engine` 被 4 条路线分别以不同顺序、不同槽值挂载；一条路线挂 12+ 个技能门。边的存在就是耦合的**唯一合法容身处**。

物理布局（与仓库现有习惯一致：数据进 `config/`，元数据与实体同目录）：

| 文件 | 内容 | 谁写 |
|---|---|---|
| `AI/skills/**/SKILL.json` | SkillModule manifest（与 `SKILL.md` 同目录，照 Pro 的 `plugin.json` 惯例） | 技能作者 |
| `config/route_packs.json` | RoutePack（含各自 bindings） | 产品/后端 |
| `config/video_catalog.json` | 协议层：platforms / models / profiles / routes（**不动结构，只加条目**） | 后端 |
| `docs/schema/pack-skill-index.md` | 反查索引，由脚本渲染 | 生成物 |

`video_catalog` 的 four-table 结构本来就是对的（`platforms/models/profiles/routes` 互不存对方，[video_catalog.py:1-12](../AI/qwen_api/video_catalog.py#L1-L12)），pack 的 `protocol` 段只存对它键名的引用，不复制值。

---

## 3. SkillModule manifest（技能门自述）

放在技能目录里，只声明**自己能提供什么、需要什么、有哪些原文**，绝不出现模型名。

```jsonc
// AI/skills/manju-laoli-skill/sd-feed-engine/SKILL.json
{
  "id": "sd-feed-engine",
  "title": "P4 封装与闸门",
  "stage_affinity": ["P4"],                 // 天然归属的阶段，非强制
  "provides": {                             // 供解析器判配的标签
    "shells": ["wan7"],                     // 覆盖哪些产出壳（复数）：wan7 | h3_en4 | seedance7 | none
    "discipline": ["feed", "gate-check"]
  },
  "requires": {                             // 需要路线满足的条件（谓词复用 gate_policy DSL）
    "unit_max_seconds": { "gte": 4 },       // 太短的路线不配谈封装
    "continuity.first_frame": { "eq": true } // 只允许 caps/limits 里的真能力位；派生量写在这里 = lint 红（§4 硬规则）
  },
  "slots": {                                // 本文需要被路线填数的位置
    "unit_max_seconds": { "type": "int",   "from": "limits.unit_seconds[1]" },
    "unit_min_seconds": { "type": "int" },
    "ref_image_max":    { "type": "int" },
    "char_soft":        { "type": "int", "default": 1900 },
    "char_hard":        { "type": "int", "default": 2000 }
  },
  "files": {                                // 可被边选中的原文片段（替代硬编码清单）
    "core":     "sd-feed-engine/SKILL.md",  // 字符串 = 壳中立
    "gates":    "sd-feed-engine/references/feed-mode-and-gates.md",
    "mapping":  "sd-feed-engine/references/asset-mapping-and-rules.md",
    "manual":   { "path": "sd-qc-engine/references/machine-check-manual.md",
                  "shells": ["seedance7", "h3_en4"] }   // 对象 = 只在列出的壳下成立
  },
  "tests": ["tests/test_feed_packing_plan.py"]   // 照 extensibility.CAPABILITIES 的自检惯例
}
```

要点：

- **壳的归属在原文级，不在门级**（实测教训：门级标注一次就产生 42 条误报缺口，因为打戏/解说/海外这类**纪律门**本身不产壳，只是正文里举了某个壳的例子）。规则：`files` 的值写字符串即"壳中立"；写成 `{"path":…, "shells":[…]}` 才表示"只在列出的壳下成立"。gap 判定只看后者——被 binding 选中的壳专属原文若不含 `pack.caps.shell`，lint 报 `shell_gap`，**除非该 (pack, skill, stage, file) 已登记进 `pack.gaps`**。
  - 门级 `provides.shells` 保留但降级为**描述性字段**（给 UI 与文档看"这门覆盖哪些壳"），不参与缺口判定。
  - 判据一句话：**内容换个壳还成立 → 字符串 + 槽；只在某个壳下成立 → 对象带 `shells`。少标优于多标**——漏标会让原文在无判据的路线上被当成有效纪律注入，多标则制造噪声。
  - 为什么不直接 `PackError`：`sd-qc-engine` 的机检手册确实对 `wan7` 零覆盖（万相稿在 [end/gates.py:243-246](../end/gates.py#L243-L246) 走噪声分支后直接 `return 0`），而今天它照样挂在万相路线的 P5 上。P0 要求行为等价，硬失败会让第一期就红。改成"未登记即红、已登记可见"，既不动行为，又把静默降级变成可查询的数据。`requires` 里的数值/caps 谓词仍然是硬失败。
- **adapter 不是门，不进 N:N 边。** 模型专属的差异文档（`wan-adapter.md`、`happywan-adapter.md`）天然是某条路线私有的，写成 binding 的 `overlay` 路径即可；N:N 边只承载**可被多条路线共享的纪律**。这条边界是防止"每条路线复制一份技能"的关键。
- `requires` 用现成的谓词词汇（`in/gt/lt/exists/not`，[gate_policy.py:26-41](../end/gate_policy.py#L26-L41)），不发明新 DSL。
- `slots.from` 是可选糖衣：写了就表示该槽必须从 pack 的该路径取，lint 会核对路径存在。

---

## 4. RoutePack（路线包）

```jsonc
// config/route_packs.json → packs[] 之一
{
  "id": "happywan-45",
  "version": 3,
  "status": "new",                    // new | active | deprecated | removed
  "label": { "zh": "一次成片 · 45秒", "desc": "整片一条出，24fps，最多70个参考" },
  "alias_of": null,                   // legacy 映射用：{"h3": "wan3-30"}
  "clients": ["basic", "pro"],        // 出现在哪些端（Basic 前端选模型靠这个）
  "tier": "paid",                     // 套餐闸门（目前仓库没有分层，字段先占位）
  "gaps": [],                         // 已登记的已知缺口（某阶段其实没有该壳判据等）；未登记的缺口 → lint 红

  "limits": {                         // ① 数值能力：唯一被下游读的数字源
    "unit_seconds": [2, 45], "smart_duration": true,   // 单段区间；段目标不写死，见派生层
    "ref": { "image": 50, "video": 10, "audio": 10,
             "video_total_s": 45, "audio_total_s": 45,
             "video_file_mb": 200, "video_fps_min": 24, "audio_file_mb": 15 },
    "resolutions": ["480P","720P","1080P"],
    "ratios": ["21:9","16:9","9:16","adaptive"],
    "fps": 24, "char_budget": [1900, 2000]
  },

  "caps": {                           // ② 开关能力：取代所有字符串猜测
    "shell": "wan7",                  // 本路线要求的产出壳；须被所挂技能的 provides.shells 覆盖
    "frames_vs_reference_mutex": true,
    "continuity": { "extend": "protocol_extend",   // none | tail_hint | protocol_extend
                    "reference_video": true, "first_frame": true },
    "tail_source": "return_last_frame",            // ffmpeg_extract | return_last_frame
    "subtitle_anchor": "shot",        // unit | shot
    "render_allowed": true, "deliver_prompts_only": false,
    "style_lock_required": true, "skeleton_gate_required": true
  },

  "packing": {                        // ③ 打包裁决契约（§13）：谁能定切点、失败往哪退
    "prefer": "fewest_units",         // fewest_units | fill_target | short_cuts —— 次级排序，硬门在前
    "decider": "model",               // model | dp        —— 划分的裁决权归属
    "fallback": "dp",                 // dp | none         —— 四道门用满返修后往哪退（没有 clamp/静默重切这一档）
    "max_repair": { "fast": 1, "refine": 3 },   // 按端分档：fast ≤ fast-stage-revise.budget.model，refine ≤ REPAIR_LIMIT（§13.8）
    "escalate_to": "storyboard",      // storyboard | feed | none —— 兜底也造不出合法划分时退回的阶段
    "target_override": null           // null | 正整数秒，且 ≤ unit_seconds[1]：某路线故意给尾段留接缝余量时才写
  },

  "protocol": {                       // ④ 怎么发：只引用 catalog 键
    "platform": "bailian", "model": "happywan-prime",
    "profiles": { "preview": "preview-480", "generate": "generate-720" }
  },

  "validator": {                      // ⑤ 机检档：数据入参，不再 --model h3
    "key": "wan7", "cli": "validate_prompt.py",
    "args": { "min_seconds": "{{limits.unit_seconds[0]}}", "max_seconds": "{{limits.unit_seconds[1]}}",
              "ref_image_max": "{{limits.ref.image}}", "shell": "{{validator.key}}" }
  },

  "ui": {                             // ⑥ Basic 前端渲染这个包
    "total_presets": [30, 45],        // 成片总时长预设（不设上界，300 合法；>unit_max 只 hint）
    "ref_slots": { "image": 20, "video": 3, "audio": 2 },
    "price_hint": "720P 0.9元/秒", "badge": "高速"
  },
  "cost": { "per_second": { "480P": 0.45, "720P": 0.9, "1080P": 1.8 }, "counts_input_video": true },

  "bindings": [ /* 见 §5 */ ]
}
```

**pack 不表达的东西**（守住这条才不会 N×M）：赛道 `track`、素材来源 `source`、动作档 `combat`、静帧后端 `stills`、旁白 `tts`。它们各自是独立轴或独立 route 域。

**硬规则：派生量禁止进 pack。** `caps.seam_gate`、`caps.unit_is_film`、`limits.pack_target`、`ui.duration_presets` 四个字段已从数据里删除，改由 `derive_pack_facts(pack_id, total_seconds)` 现算（输出键清单见 [route_packs.schema.md](schema/route_packs.schema.md) §7）。理由：路线在立项锁死，成片总时长也在立项锁死（`locks.duration_seconds`，[locks.py:460-466](../locks.py#L460-L466) 先问时长、[:467-473](../locks.py#L467-L473) 才问段缝），所以「要不要段缝、能不能一次成片、至少几段、尾段几秒」全是 `(pack_id, total_seconds)` 的纯函数。写死必然与现网冲突：`wan3-30` 原先写 `seam_gate: "multi"`，而 [locks.py:257-262](../locks.py#L257-L262) 的 `seam_needed` 对 30 秒项目算 `30/30 = 1` → **压根不该弹段缝锁**。派生量残留 = lint 红（§8 规则 4b）。

---

## 5. Binding（N:N 的边）

写在所属 pack 里（产品视角一次提交说清一条路线），由 lint 建反向索引。

```jsonc
"bindings": [
  // 5.1 基础挂载：模型无关的纪律照单全收
  { "skill": "sd-script-engine",     "files": ["core"],        "order": 10 },
  { "skill": "sd-storyboard-engine", "files": ["core", "camera", "economy"], "order": 20 },

  // 5.2 等价于现在 slice_context 的「P4 收缩 + wan-adapter 前置」
  { "skill": "sd-feed-engine", "files": ["core"], "mode": "replace",
    "when": { "stage": "P4" }, "order": 30, "slots": { "char_hard": 2600, "ref_image_max": 50 } },
  // 路线专属差异文档：不占 skill 键，直接挂 overlay（见 §3 要点第二条）
  { "overlay": ["short-drama-director/references/happywan-adapter.md"],
    "mode": "prepend", "when": { "stage": ["P4","P5"] }, "order": 29 },

  // 5.3 与路线无关但带轴的边（track/source/combat 同一套机制）
  { "skill": "sd-jieshuo-engine", "when": { "track": "3", "stage": ["P0","P1","P3","P4","P5"] } },
  { "skill": "sd-combat-engine",  "when": { "combat": "R2", "stage": ["P3","P4"] } },
  { "skill": "sd-recon-engine",   "when": { "source": ["3","4"], "stage": ["P0","P1"] } }
]
```

字段语义：

| 字段 | 含义 | 解决现状哪条 |
|---|---|---|
| `when` | 轴谓词，缺省=全轴生效 | 替掉 `resolve_files` 里的 6 个 `if` |
| `mode` | `append`（默认）/ `prepend` / `replace` / `skip` | `replace` = 现在 h3 时把 P4 清单整表收缩（[slice_context.py:108-111](../AI/skills/manju-laoli-skill/short-drama-director/scripts/slice_context.py#L108-L111)）；`prepend` = `files.insert(0, wan-adapter)`（[:134-137](../AI/skills/manju-laoli-skill/short-drama-director/scripts/slice_context.py#L134-L137)）；`skip` = 显式下线 |
| `files` | 选该技能的哪几份原文（键来自 `SKILL.json.files`） | 替掉写死的路径清单 |
| `order` | 装配序，稳定去重 | 现在的"去重保序" |
| `slots` | 该包对该技能的槽覆写（优先级最高） | 让同一技能在不同路线填不同数 |
| `overlay` | 该包对该技能的补充原文（只写差异，不许复制纪律） | 取代 499 行 `model-adapters.md` 式堆积 |
| `packing` | **pack 级、不是边级**（本节表里唯一一条 pack 字段，列在这里是为了写清它与边的边界）：`prefer fewest_units\|fill_target\|short_cuts` · `decider model\|dp` · `fallback dp\|none` · `max_repair {fast,refine}` · `escalate_to storyboard\|feed\|none` · `target_override null\|正整数秒`。枚举与缺省见 [route_packs.schema.md](schema/route_packs.schema.md) §2.3 | [plan.py:147](../Agents/workers/feed/plan.py#L147) 的 DP 先算 groups + [:159](../Agents/workers/feed/plan.py#L159) 对模型说「duration 已经算好……不要自己另分组」——裁决权归属从此是数据 |

`packing` 六个键都是必填（缺任一 = 红）；不许被 binding 覆写，也不许出现在 `binding.slots` 里：四道门是**程序逻辑**（§13），能声明的只有"次级排序偏好 / 谁裁决 / 退到哪 / 修几次 / 升级给谁 / 段目标是否留余量"六件事。把门本身做成数据，等于把 `if` 从 py 搬进 json，违反 §1 第 2 条。

**`decider`/`fallback` 的组合口径（lead 定案）**：

| `decider` | `fallback` | 判定 | 为什么 |
|---|---|---|---|
| `model` | `dp` | ✓ 默认 | 模型划段，DP 只在四道门用满返修后当 L3 旁路（§13） |
| `model` | `none` | ✓ 合法 | 这条路线**不配算术兜底**：L2 用满即由 L3 直接 escalate（走 `escalate_to`），留痕照写。代码已允许——`decider=model` 时 `fallback` 只限取值域 `dp\|none`（[pack_resolver.py 的 `_lint_packing`](../pack_resolver.py)） |
| `dp` | `none` | ✓ 例外 | 只给即将下线的包用（`minih3-15`）：老算法就是主路径，没有可退的旁路 |
| `dp` | `dp` | ✗ 红（**当前 lint 未落，P2 待补**） | **自己兜自己**——主路径与兜底同源，L3 永不可达；违规时同一份错误结果既算采纳又算兜底，看板上的 `dp_fallback` 成了假留痕 |

`fallback` 取值域里没有 `clamp` / 静默重切这一档：把切分失败的兜底藏进数据值，等于给静默降级再添一条路（本仓库老毛病）。

**槽值优先级**：`binding.slots` > `pack.slots` > `skill.slots[*].default` > **报错**（无默认即 fail closed，与 `load_project_model_call_limit` 的 fail-closed 口径一致，[gate_policy.py:119-143](../end/gate_policy.py#L119-L143)）。P0 实施时补了一条：`skill.slots[*].from` 路径取值插在 `pack.slots` 之后、`default` 之前——否则 `from` 只是注释，"数值单源"这条不变式无人执行。

**缺口登记的主键是 `(pack, stage, file)`，不是门。** `gaps[*].skill` 只作可读性字段，且**必须等于 `gaps[*].file` 的路径首段**（`SKILL_ROOT` 一门一目录，路径首段就是唯一归属）。理由：overlay 边不带 skill，若按"哪条边挂上来的"定归属，同一份原文会得到不同门名，登记就无法稳定命中——P0 实施时正是这里含混，写测试的人试了三种形态才让 lint 归零。现在 lint 直接判红两种情况：`skill` 与路径首段不符、`skill`/`file` 缺失（**不许用 `file: "*"` 兜整门**，那等于把原文级粒度退回门级）。

---

## 6. 解析算法（纯函数，可测可快照）

```
resolve_pack(pack_id) -> RuntimePack

1. 载 pack + 继承链（inherits: "base-30" 可省重复）
2. 载入全部 SKILL.json，建 requires/provides 索引
3. 按 client 过滤 bindings；对每条边求 when(axes) → 命中集合
4. 按 (order, mode) 装配：replace 吞掉同 stage 已有项，prepend 置首，append 追加
5. 去重保序 → [(skill_id, [rel_path, ...], slots)]
6. requires 匹配：任一技能的条件不被 pack.limits/caps（或派生的 facts.*）满足 → 抛 PackError（装不上，不静默降级）
7. 渲染槽：把 slots 注入文本占位符；残留 {{...}} → PackError
8. digest = sha256(pack.version, bindings, skill manifest hashes)

derive_pack_facts(pack_id, total_seconds) -> dict      // 派生层：§4 硬规则删掉的那四个字段的唯一产地
render_capability_card(pack_id, total_seconds, stage) -> str   // 由上式渲染一段事实，从 P1 起注入（§13.7）
```

`derive_pack_facts` 只接 `(pack_id, total_seconds)`，**不接 locks 对象**——接了就把项目依赖灌进零依赖解析器（纪律 1）。`total_seconds` 缺失或非法**不抛错**，返回保守值（`seam_gate="unknown"`、`unit_is_film=False`、`min_units=None`、`tail_seconds=None`、`pack_target=unit_max`）：`lint()` 与 `render_index()` 必须在**无项目上下文**下也渲染得出能力卡（lint 就在按 `total ∈ {None, 45, 60}` 抽样，[`CARD_SAMPLE_TOTALS`](../pack_resolver.py)），抛错会让数据自检整块失效。真正需要精确 total 的是 P2 的写稿调用，那时它必然来自已锁的 `locks.duration_seconds`（[locks.py:460-466](../locks.py#L460-L466)）。

落点：新建 `pack_resolver.py`（仓库根），签名与 `resolve_files(stage, track, combat, model, source, previs)` 对齐（老参数经 `alias_of` 翻译），使 `slice_context.py` 与 `registry.py:363 load_skill_pack` / `:559 suite_files` 可以先内部切换、外部不变。

两条实现纪律（不遵守就会在第二期返工）：

1. **零项目依赖**：`pack_resolver.py` 只用标准库，不 import `end`、不 import `locks`、不 import `AI.*`。仓库有条硬边界——AI 不得 import end（`end/locks.py` 之所以只是 root `locks.py` 的 shim，见 [end/locks.py:1-9](../end/locks.py#L1-L9)）。解析器被 AI / end / root locks / scripts / tests 五处引用，任何一条边成环都会把 P1 的切换堵死。反过来，`locks.py` 后续要读能力表时按 `resolve_slots` 的返回值取（**派生量走 `derive_pack_facts`**，槽表只转发 `seam_gate` 一个键），不反向 import。
2. **`inherits` 是浅合并**：`bindings` 追加在父包之后（同 `order` 子包靠后），`limits/caps/ui/validator/packing` 逐键覆盖，`status/clients/alias_of` 不继承。父包用 `"status": "base"` 标记，不出现在任何端的可选列表里。这条决定了 `base` 能不能真的省掉 4 份重复边表——省不掉就说明轴拆得不对。

快照进项目（照 Pro 的 `VideoTaskIdentity` 提交时锁源码的思路）：

```jsonc
// locks.json
{ "route": { "pack": "happywan-45", "version": 3, "digest": "..." } }
// run_state.submit_leases[step]  // 已有结构，加两字段
{ "pack": "happywan-45", "digest": "...", "unit_seconds": [2,45], "continuity": "protocol_extend" }
// run_state.packing  // 打包裁决留痕，L3 兜底必须落在这里（§13.6；命名以 schema 文档 §7.1 为准）
{ "source": "model", "repairs_used": 0, "reason": "" }   // source ∈ {model, dp_fallback}
```

好处：项目在飞时改 pack 不影响已提交任务；老项目可按 `digest` 复现当时的挂载表（回归与"为什么这条片子是这样写的"都能答）。

---

## 7. 现有 6 条规则 → 边表等价映射

| 现状代码 | 新结构 |
|---|---|
| `STAGE_FILES[stage]`（[:23-74](../AI/skills/manju-laoli-skill/short-drama-director/scripts/slice_context.py#L23-L74)） | pack 内 `when.stage` 的基础边集（或 `inherits: "base"` 提供） |
| `model=="h3" && stage=="P4"` → 收缩成 1 份 | `{ "skill":"sd-feed-engine", "mode":"replace", "when":{"stage":"P4"} }` |
| `model=="h3" && stage in (P4,P5)` → `insert(0, wan-adapter.md)` | `{ "overlay":["short-drama-director/references/wan-adapter.md"], "mode":"prepend", "when":{"stage":["P4","P5"]} }`（adapter 不是门，见 §3 要点） |
| `source in (3,4)` → recon；`track 2/3` → overseas/jieshuo；`combat R1/R2/R3` | 同机制的轴谓词边（技能侧零改动） |
| `previs` → 追加一份 | `{ "skill":"sd-storyboard-engine", "files":["previs"], "when":{"previs":true} }` |
| CLI `--model choices=["2.5","2.0","h3"]`（[:322](../AI/skills/manju-laoli-skill/short-drama-director/scripts/slice_context.py#L322)） | `--pack <id>`，兼容层把老值经 `alias_of` 翻译 |

同理替换掉的判据（各归其位，不再比字符串）：

| 判据 | 换成 |
|---|---|
| [server.py:2119](../end/server.py#L2119) / [rerun.py:421](../end/rerun.py#L421) `model not in ("","h3")` → 不出片 | `caps.render_allowed` / `caps.deliver_prompts_only` |
| [locks.py:16,254](../locks.py#L254) 三套 30 | `limits.unit_seconds` + `derive_pack_facts` 的 `pack_target`，`min()` 硬顶删除（`pack_target` 不再是数据字段） |
| [plan.py:147](../Agents/workers/feed/plan.py#L147) DP 先算 groups、[:159](../Agents/workers/feed/plan.py#L159) 让模型照抄 duration | pack 的 `packing` 块（§13）：`decider:"model"` 出切点 + 程序四道门校验；DP 降为 `fallback` |
| [prompts.py:385-391](../end/render/prompts.py#L385-L391) 裸 30/15 决策树 | `caps.continuity` + `limits` 入参化 |
| [prompts.py:421,532-534](../end/render/prompts.py#L421) `"wan3" in blob` | `caps.*` 布尔位 |
| [seam_ledger.py:22](../end/seam_ledger.py#L22) / [prompts.py:22](../end/render/prompts.py#L22) 等 4 处 `=9` | **不能直接换成 `limits.ref.image`**：那四处与 `reference_id_cap()`（[seam_ledger.py:294-298](../end/seam_ledger.py#L294-L298)）合起来是"现网有效值 8"这条链，而卡值 50 是厂商天花板。换单源只换到**同一个有效值出处**（`reference_id_cap()` 读一处常量），抬到 50 属 §11 第 19 条的素材链路改造 |
| [registry.py:441](../AI/skills/registry.py#L441) / [stage_runner.py:1556](../end/stage_runner.py#L1556) 选壳 | `skill.provides.shell` 与 pack 匹配结果 |
| [Agents/checks.py:179](../Agents/checks.py#L179) / [stage_gates.py:471](../end/stage_gates.py#L471) `=="h3"` 才附加硬门 | `caps.style_lock_required` / `skeleton_gate_required` |
| [gates.py:272](../end/gates.py#L272) `validator_model` | `pack.validator.key` + `validator.args` |

---

## 8. Lint 与验收

自检器扩现有模式（[extensibility.py:126-139](../extensibility.py#L126-L139) 的 `validate_capabilities`：reference + tests + subcode 三查），新增：

1. 每条 `binding.skill` 必须存在；`files` 键必须能在 manifest 里解析到真实文件 → **杜绝再来一次 32 处悬空 `h3-adapter.md` 引用**。
2. `skill.requires` 的数值/caps 谓词不被 `pack.limits/caps` 满足 → 报错（该路线挂不起这技能），**硬失败**。
2b. binding 选中的**壳专属原文**（`files` 对象形态且带 `shells`）不含 `pack.caps.shell` → 报 `shell_gap`，除非该 (pack, stage, file) 已登记在 `pack.gaps` 里。门级 `provides.shells` 不参与此判定（只做展示）。已登记的缺口打印但不失败——这是 P0 与现状等价的必要出口（`sd-qc-engine` 的机检手册对 `wan7` 零覆盖就是第一条），同时防止新路线静默挂空判据。**判定必须在装配级**（`replace` 会收缩掉 base 的清单，按声明扫会误报）。
2c. `files` 的对象形态必须含 `path` 且该路径在磁盘存在，`shells` 必须是壳枚举内的数组，否则 lint 红。
2d. **缺口登记主键 `(pack, stage, file)`**：`gaps.skill` 必须等于 `gaps.file` 的路径首段，`file` 不许省略或写 `*`（见 §5）。不符 = 红——写错门名会造成"登记了却没消缺口"的假绿。
2e. `stale_number`：逐包把装配后的正文扫一遍，凡是写死了与本包 `limits` 冲突的数字（段时长 30/15、参考图 9、字数 1900/2000 等）就报。**现状不是"告警"，而是与红项同表返回**：`lint()` 当前的 124 条全部来自这里，结构性红项为 0，测试侧靠 `"stale_number" not in p` 过滤才判绿（`tests/test_route_packs.py:489`；条目由 `stale_number_items` / `stale_number_lines` 生成）。当前 **124 条**（happywan-45 35 / seedance-prompts 45 / wan3-30 25 / minih3-15 19，涉及 67 个 包×原文 组合）。**定位（§13.7）：这是「待删除的冲突文案清单」，不是「待槽化清单」**——事实改由能力卡一处注入后，这些句子该删而不是逐个挖 `{{slot}}`；同一句话既进卡又留原文，就是让模型读到两个可能不一致的数字。清零 = P2.5 准入门（= `lint()` 无需过滤）。
3. `pack.protocol.model` 的 `duration_*` 与 `pack.limits.unit_seconds` 必须同源；不一致直接失败（这是当前最容易静默出错的一对，只改一边会分别表现为"提交抛错"与"45 被拆成 30+15"）。**P3 起这条互校默认开**：`lint()` 的 `check_catalog` 缺省就是 `True`（判点 [`_lint_catalog`](../pack_resolver.py)，清单见 [route_packs.schema.md](schema/route_packs.schema.md) §9 规则 11），四条键逐包校——`protocol.platform` ∈ `catalog.platforms`、`protocol.model` ∈ `catalog.models`、该 model 的 `duration_min/max` == 包 `limits.unit_seconds`、`protocol.profiles.*` 的每个档名 ∈ `catalog.profiles`。P0 那条 xfail 哨兵（`happywan-prime` 未注册）随 catalog 补齐与默认化一起退场；catalog 不在盘上的打包形态显式传 `check_catalog=False`，那是**逃生门而不是默认**。
4. `validator.args.max_seconds == limits.unit_seconds[1]`。原来的 `ui.duration_presets ⊆ limits.unit_seconds` 随字段删除作废，新判据在 4c。
4b. **派生量残留 = 红**：**数据里**出现 `caps.seam_gate`、`caps.unit_is_film`、`limits.pack_target`、`ui.duration_presets` 四个键（含 `pack.slots` / `binding.slots` 里的同名槽）即红——它们只允许由 `derive_pack_facts` 现出（§4 硬规则、[route_packs.schema.md](schema/route_packs.schema.md) §7）。**但引用是合法的**：`skill.requires` 与 `slots[*].from` 可以写 `facts.seam_gate` 或裸别名 `seam_gate`，派生层与 `packing` 一起挂在合并态的 `facts` 命名空间尾部，取值走同一个 `_lookup`（[`_pack_facts`](../pack_resolver.py)）；删掉的旧路径 `caps.seam_gate` 也因此自动兜到派生值，不必为它写特例分支。
4c. **`ui.total_presets` 是成片总时长预设，不设上界**：300 秒的预设合法（5 分钟片子就是要它），也不要求包含 `unit_max`。只有两条判据：不是正整数、或小于 `limits.unit_seconds[0]` → **红**（一段都装不下）；大于 `limits.unit_seconds[1]` → **只 hint**，意思是"选这档必然多段"（红在 [`_lint_limits`](../pack_resolver.py)，hint 在 [`lint_hints`](../pack_resolver.py)）。
4d. **`packing` 契约**（§5 的组合表 + [route_packs.schema.md](schema/route_packs.schema.md) §2.3）：每条包（含 `base`）必给该块且**六个键齐**；`prefer`/`decider`/`fallback`/`escalate_to` 越枚举即红；`max_repair` 必须是 `{fast, refine}` 两个 `0..5` 的整数，`fast` 大于 `config/gate_policy.json` 里 `fast-stage-revise.budget.model`（现 1）、`refine` 大于 `stage_runner.REPAIR_LIMIT`（现 3）即红——**是"不得超过"，不是"必须等于"**（`minih3-15` 用 `{0,0}` 表示这条下线路线不给自动返修，直接退回分镜）。组合口径按 §5 定案：`model+dp`、`model+none`（**合法** = 不配算术兜底，L2 用满即 L3 直接 escalate）、`dp+none` 三型合法；`dp+dp` **红（自己兜自己，留痕造假）**；`decider="model"` 而 `caps.frames_vs_reference_mutex` 不为 `true` 也**红**——互斥是客户端全局硬拒（[AI/qwen_api/video.py:347-348](../AI/qwen_api/video.py#L347-L348) 对所有平台生效，另见 [end/seam_ledger.py:1087-1088](../end/seam_ledger.py#L1087-L1088) 与 `_first_frame()`），声明成 `false` 会让 G3 比生产还松、放过今天直接 FAIL 的段缝账。两条均已落进 `_lint_packing` 并由测试反向钉住（`L⑦`/`L⑧`）。
4e. **能力卡自检**：`render_capability_card(pack_id, total_seconds, stage)` 在 `total ∈ {None, 45, 60}` 抽样下逐条包渲染一遍，产物出现模型名（沿用规则 7 的禁词表）或残留 `{{` / `}}` → 红；**渲染本身抛 `PackError` 也算红**（说明无项目上下文时卡渲染不出来）。判点 [`_lint_capability_cards`](../pack_resolver.py)。
4f. **`packing.target_override` 只能收紧、不能放宽**：写了值就必须 `≤ limits.unit_seconds[1]`；`> unit_seconds[1]` → **红**（段目标不可能超过硬上限，写出来是骗模型的假额度）。非 `null` 时还必须是正整数秒（[`_lint_packing`](../pack_resolver.py)，**已实现**）。
5. `status: "deprecated"` 的包不得出现在 `clients` 的新项目默认集里。
6. 反查索引 `skill → packs` 渲染进 `docs/schema/pack-skill-index.md`，测试断言与数据同步（改 config 忘记重跑生成脚本会直接红——P0 实施中已抓到一次）。
7. 逻辑层禁词：`r'"h3"|wan3|MiniMax|Seedance'` 出现在 `end/`、`Agents/` 的 py 里即红（白名单：alias 翻译层 + 兼容常量）；`SKILL.json` 侧同样禁，但**路径值豁免**（§11 第 4 条），且**任何槽值里不许出现模型名**（防止把耦合从 `if` 搬进数据值）。

**两个验收用例**

- 加：新增 `happywan-std-45` 只允许改 `config/route_packs.json` 一段 + 一份 overlay md + `video_catalog` 一条 model；`git diff` 里出现新 `if` 即判失败。
- 删：下线 `minih3-15`（OmniRef）只允许删 pack 条目 + 其 overlay + 其测试；出现逻辑文件改动即判 pack 化未完成。

---

## 9. Day-1 实例（4 包 × 14 门）

| pack | shell | unit | ref | `packing`（`decider`+`fallback` / `prefer`） | render | 状态 |
|---|---|---|---|---|---|---|
| `happywan-45` | wan7 | 2–45 | 50/10/10 | `model` + `dp` / `fewest_units` | ✓ | 待接 |
| `wan3-30` | wan7 | 2–30 (or -1) | 9/5/5 | `model` + `dp` / `fill_target` | ✓ | = 今天的 `h3` |
| `minih3-15` | **h3_en4** | 4–15 | 9/1/1 | `dp` + `none` / `short_cuts`（不参与改造，`max_repair {0,0}`、`escalate_to none`） | ✓ | deprecated（待删） |
| `seedance-prompts` | seedance7 | 30 / 15 | n/a | `model` + `dp` / `fill_target` | ✗ | 只交付提示词 |

`ref` 那一列是**厂商天花板**，不是现网有效值：参考图现网恒 8 条（`reference_id_cap()`），分辨率现网恒走参数档 `480P`，画幅只锁 3 种（§11 第 19、20 条，schema §7.1）。

段缝不再是这张表的一列：`seam_gate` 是派生量（§4 硬规则），同一个包在 30 秒项目上派生出 `none`、在 60 秒项目上派生出 `multi`。

`minih3-15` 的三个价值：**它是 `shell: h3_en4` 与 `continuity.extend: none` 的唯一活体反例**——留着它，这两个轴不会退化成恒真死字段；它也是 `packing.decider:"dp"` 的唯一持有者，让"DP 是兜底"这件事保持可证伪（有包真在用 DP 当主路径，才谈得上别的包把它摘出去）。这也是它现在不该被删的技术理由（业务上已经决定后续单独立项删）。

---

## 10. 分期

| 期 | 内容 | 行为变化 |
|---|---|---|
| P0 | 建 schema + `SKILL.json`（14 份）+ `route_packs.json`（5 包，含 `base`）+ `pack_resolver.py` + lint；**只读不切** | 无 |
| P1 | `slice_context.resolve_files` / `registry.load_skill_pack` / `:559 suite_files` 内部切 resolver；CLI 加 `--pack`；转录 `LOCK_FILES`/`SCRIPT_FILES`/`BOARD_FILES` 三张静态清单成 `task` 轴边。**路径根与转录数据都已落**（§12.1 / §11 第 21–24 条：顶层 `roots`、base 的 7 条 `task` 边含 `@host/…` overlay 边、`stage` 缺省改 `None` + task-only 模式、`to_suite_refs()` 翻译层；等价实测 16 次 task 比对逐位相等 + 768 组 stage 轴 0 差异），P1 剩下的就是**现网那三处接线本身** + §12 第 2–4 条（死链清理、`check_catalog` 留 P3、三个接线点一起切）。守 §11 第 23 条纪律（还欠两条 lint 红）与第 24 条"一门多边＝逐位相等" | 无（等价改写） |
| P2 | **划分裁决权迁移**（§13）：程序侧换判据 `render_allowed`、`validator`、`limits.ref`、`caps.continuity`，删 `pack_limit` 的 `min()` 与 5 处 `pack_limit()` 漏传 locks；打包侧上**四道硬门 + 四级出口**（§13.5/§13.6），DP 从默认路径摘掉转 `packing.fallback`，`minih3-15` 显式 `decider:"dp"` 不参与改造。**显式约束：S4（单元参考图条数）这一步只做报错化（不砍尾、不静默），不许把 `ref_image_max` 接进 `limits.ref.image`**——现网 `reference_id_cap()` 恒 8，卡值是 50，接线顺序错了就是把 8 一步抬到 50（§11 第 19 条、schema §7.1、[p2-packing-migration.md](p2-packing-migration.md) §9 R11）。**前置：`pack_resolver` 目前生产零调用方，能力卡是 0→1 接线；"文案与测试同步"必须排在"放开路线"之前**（§13.1） | 小，需 `run_tests.sh --only backend` 全绿 |
| **P2.5** | **能力卡注入 + 删除冲突 prose**（准入门：`stale_number` 124 条逐条**删净**，不是逐个挖 `{{slot}}`）。`render_capability_card(pack_id, total_seconds, stage)` 从 P1 剧本阶段起注入；`wan-adapter.md:35` 那句「万相单段时长 2–30 秒」这类与 `[2,45]` 冲突的写法属被删对象——它是 `happywan-45` 唯一的壳本体来源，删干净之前 45s 不许上 | 无（只改注入文本） |
| P3 | 上 `happywan-45`：catalog 补 `happywan-prime` 条目 + 平台（业务空间专属域名/region/key）+ `video.packs.list` RPC | 新能力 |
| P4 | 剩余 md 文案卫生（死链、归档引用、改名） | 无逻辑 |
| P5 | 独立 PR 删 `minih3-15`（含 `platforms.omniref`、`profiles.minimax`、`MINIMAX_H3_BASE_URL`）；静帧 `MINIMAX_API_KEY` 域不动 | 下线 |

分期里三条不可调换的依赖：

1. **P1 先于 P2**——先让挂载等价，再动判据，否则出问题无法归因。
2. **能力卡注入先于裁决权移交**：`render_capability_card` 是 P2 的前置半步，必须先落。模型拿不到"本路线单段上下限、至少几段、尾段几秒、哪些 seam 可切"这四件事实，就没有裁决依据；把一个没有数字的 prompt 交给模型再要求它过四道门，得到的只是三轮无意义的返修（现状 P1/P2 的 prompt 完全不提上限，P3 也只教格式不给数，[storyboard_contract.py:45-59](../storyboard_contract.py#L45-L59)）。所以执行顺序是 **P2.5 的前半（注入能力卡）→ P2（四道门 + 裁决移交）→ P2.5 的后半（删冲突 prose）**；2.5 这个编号只是历史位，内容已重述。
3. **P2.5 先于 P3**——否则 45s 路线一边挂 2–30 的壳、一边无壳可挂。

---

## 11. 已拍口径（P0 实施期定，含改动理由）

1. **pack 粒度 = 模型 × 玩法**，不按端再乘；端差异走 `clients` + `ui` + 追问表。已按此落 5 个包（`base` 不可选）。
2. **改造顺序**：P0–P2 只做 program slot（代码读 `limits/caps` + 派生层）；**向模型交代事实的载体提前成 P2.5 的能力卡，且 `stale_number` 清零是 P3 的准入门**。理由：`wan-adapter.md:35` 写死「2–30 秒」，而它是 `happywan-45` 唯一的壳本体来源——先上 45s 会一边无壳可写、一边写错上限，且全程无报错。
3. **`seedance-prompts` 暂留"一包两档"**（2.5=30s、2.0=15s 放在 `limits.*_variants`）。**`variants` 本身是反模式**——它是把 `if` 搬进数据值，P2 前必须消除：或拆成 `seedance-30`/`seedance-15` 两包，或整包下线。去留仍未决（见下）。
4. **路径值豁免模型名禁令**：`SKILL.json.files.*.path` 里出现 `wan-adapter.md` 这类文件名不算耦合（它不参与任何判定），改名属 P4 文案卫生。禁令覆盖 `id/title/provides/requires/slots` 与所有槽值——**槽值里出现模型名就是伪解耦**，测试 `test_i` 有断言。
5. **`alias_of` 必须覆盖 `locks.py:16 SEGMENT_LIMITS` 的全部旧值**：`h3`/`""`/`wan3`/`wan` → `wan3-30`，`2.5`/`2.0` → `seedance-prompts`。缺一项，`pack_for_locks()` 在历史项目上抛 `PackError`（P0 实施中漏了 `wan3`/`wan`，被测试抓到后已补）。**P3 补上另一半：`alias_of` 不再是唯一入口**——`locks.clip_limit` / `pack_limit` / `segment_limit` / `route_unit_max` 的查表序是「先 `pack_index()`（身份本身就是 pack id → 直接按包）→ 再 `alias_of` 翻译 → 都不中才落 fallback」，所以 `happywan-45` / `minih3-15` 这种**没有 `alias_of` 条目**的新路线写进 `locks.model` 或 `locks.route` 也拿得到自己的数（实测 45 / 15，旧行为恒回默认格 30）。旧锁值族一格没动（`tests/test_ws1_equivalence.py::PRE_LIMITS` 与 `tests/test_p3_packid.py` 两头钉），打错的 `happywan` 仍然不被"就近"翻译成某条包。`minih3-15` 的 `packing.decider="dp"` 语义没改，但它读的窗从此是包自己的 15（`group_shot_durations([5]×8)` → `[10,15,15]`；旧行为 `clip_limit=30` → `[20,20]`）。
6. **P1 不收窄挂载**：manifest 侧建议 wan7/h3_en4 路线只挂 R1 的 6 个键、解说只挂 core+formulas——这会让 P1 不再与现状等价，出问题无法归因。收窄属 P4 的内容修订，跟着 `stale_number` 清单一起做。
7. **缺口判定锁死在装配级**：`shell_gap` 读 `resolve_files()` 的实际结果，不遍历 bindings（P4 的 `replace` 会收缩掉 base 的清单，按声明扫会误报 3 条）。理由已写进 `config/route_packs.json` 的 `_comment` 第 10 条，防后人改回去。
8. **派生量不进 pack**（§4 硬规则、§13.2）：`caps.seam_gate` / `caps.unit_is_film` / `limits.pack_target` / `ui.duration_presets` 四条字段从数据里删除，由 `derive_pack_facts(pack_id, total_seconds)` 现算。触发点是实测冲突：`wan3-30` 写 `seam_gate:"multi"`，而 [locks.py:257-262](../locks.py#L257-L262) 对 30 秒项目算 `30/30 = 1`，本就不该弹段缝锁。
9. **单元划分的裁决权归写稿模型，DP 降为 `status:"fallback"`**（§13.3、§13.6）。`fallback` 与 `deprecated` 是两件事：前者是留在默认路径外的应急件（要留、要测、要留痕），后者是待删旧件；`minih3-15` 用 `deprecated` + `decider:"dp"`，因为它即将下线，不值得为它改算法。
10. **模型只输出切点，不输出秒数**（§13.4）。秒数由程序 sum，模型永不碰算术 → 账必然平。现状 [plan.py:230-253](../Agents/workers/feed/plan.py#L230-L253) 的 `correct_unit_durations` 已经把模型写的 duration 覆写成程序 `sum()` 出来的值，等于早就承认"模型写的秒数不算数"，只是没把这条写成契约。
11. **`prefer` 只做次级排序，硬门在前**，并且它是 `packing.prefer` 的一个枚举而不是新字段：`fewest_units`（happywan-45「别切」）| `fill_target`（wan3-30 / seedance-prompts）| `short_cuts`（minih3-15）。DP 的 cost 对 `target_max` 是**双向平方罚**（[feed_format.py:530-544](../end/stages/feed_format.py#L530-L544)），它偏好"均衡"而不是"填满"：60 秒、shot=[8,7,10,9,6,5,9,6] 在 45 上限下算出 **34+26**（cost 482）而不是 45+15（cost 900）。新方案里"填满"只能当同硬门下的次级排序，不许反过来让均衡性挤掉合法切点；`target_min=8` 是**死参数**（签名 [feed_format.py:485](../end/stages/feed_format.py#L485) 收下，cost 里从不用）。
12. **四级出口 + 三处留痕**（§13.6）：`run_state.packing.source ∈ {model, dp_fallback}`、看板/交付页提示、回传契约带该字段（[http_transport.py:631-648](../end/http_transport.py#L631-L648)）。**L4 不是失败，是退回正确的阶段**：返修对象是 **P3 分镜**（`packing.escalate_to:"storyboard"`），因为拆镜权在分镜层（[storyboard_skeleton.py:160](../Agents/workers/storyboard_skeleton.py#L160) 的 `_split_overlong_shots`，def 在 [:97](../Agents/workers/storyboard_skeleton.py#L97)）；**只有连分镜都无法拆**（剧情就是不可断的一镜）才 `paused` 等人。该函数今天拆镜时顺带打标（[:123](../Agents/workers/storyboard_skeleton.py#L123)）、把对白挪到最后一个子镜（[:119-121](../Agents/workers/storyboard_skeleton.py#L119-L121)）、重排镜号（[:125-126](../Agents/workers/storyboard_skeleton.py#L125-L126)）而**全程不留记录**——拆镜本身没错，错在静默；P2 起命中即写 `packing.reason`。
13. **两条预算不许混，且返修预算按端分档**：写作返修 `packing.max_repair = {fast: 1, refine: 3}`（fast 对齐 `fast-stage-revise.budget.model = 1`，refine 对齐 `REPAIR_LIMIT = 3`，[stage_runner.py:1352](../end/stage_runner.py#L1352)）≠ 渲染重试 `MAX_ATTEMPTS = 5`（[render_loop.py:131](../end/render_loop.py#L131)）。前者数"让模型重写几遍"，后者数"往平台重投几次"。**`REPAIR_LIMIT = 3` 在 Basic 是纸面数字**：它在 fast 也被读（返修底座 fast/refine 共用、不读 `project.mode`，[stage_runner.py:1353](../end/stage_runner.py#L1353)、[:2946-2950](../end/stage_runner.py#L2946-L2950)），但闸门只发得出一次返修，超了落 `fast-stage-error`。
14. **新增这次划分调用目前不进 B3**（§13.8）：`model_calls_total` 只在 `mode == "fast"` 且 directive 带 `rpc` 时 +1（[gate_policy.py:706-711](../end/gate_policy.py#L706-L711)，上限 60 见 `config/gate_policy.json:2`、读法 [:119-143](../end/gate_policy.py#L119-L143)），封装链的调用发生在 worker 内部、不是一次 RPC 派发。要么在派发处显式纳入计数，要么在文档与看板承认"B3 感知不到封装链的调用增长"并靠 `max_repair` 设界——**不许装作没这回事**。DP 兜底两种口径下都不耗调用（纯函数）。
15. **60s 落在 45 优势区之外**：一次成片的甜点区是**总时长 31–45s**（> 30 才甩开旧路线的两段拼接，≤ 45 才谈得上一段出）。45 上限对 60s 只能给 34+26 这种两段，一段出不了；宣传与 `ui.total_presets` 的分档都按这条摆，不要把 60s 写成"一次成片"。
16. **撤销上一轮的"G2 切点禁区"**：`① 末帧定格承接` 不是不可切的位置——`action_continuous` 由 P3 拆镜时程序打标（[storyboard_skeleton.py:123](../Agents/workers/storyboard_skeleton.py#L123)），`needs_first_frame` 正读它批准缝合（[end/seam_ledger.py:395](../end/seam_ledger.py#L395)），它是唯一"该切且必须接续"的位置。G3 只判**接续手段与本路线能力相容**（[Agents/workers/seam.py:62](../Agents/workers/seam.py#L62) 的三情形 + `caps.continuity` / `frames_vs_reference_mutex`）。「单元内不得跨场景」这类约束一并删除：现网允许同场景切换与对话拆分留在同一单元（§13.5）。
17. **派生层对"没有总时长"不抛错**（§13.2、schema §7 约束 1）：`derive_pack_facts` 键固定 8 个（`unit_min`/`unit_max`/`smart_duration`/`pack_target`/`unit_is_film`/`seam_gate`/`min_units`/`tail_seconds`），缺 total 时返回 `seam_gate="unknown"` / `unit_is_film=False` / `min_units=null` / `tail_seconds=null`。因为 `lint()` 与 `render_index()` 必须在无项目上下文下渲染能力卡（抽样 `total ∈ {None,45,60}`）；抛错等于把数据自检炸掉。`pack_target` 取 `target_override ?? min(total, unit_max)`——**不许直接取 `unit_max`**，否则"装满"会诱导模型给 30 秒的片子注水到 45。`tail_seconds` 三段式（`min_units≤1 → null`、整除 → `unit_max`、否则余量），`wan3-30 @ 300 → 30`、`happywan-45 @ 90 → 45`、`wan3-30 @ 95 → 5`。
18. **`ui.total_presets` 不设上界**：300 秒预设合法（5 分钟片子就要它），也不要求含 `unit_max`；只有"非正整数 / 小于 `unit_seconds[0]`"判红，"大于 `unit_seconds[1]`"只 hint（= 必然多段）。相反 `packing.target_override` **只能收紧**：`> limits.unit_seconds[1]` 判红——段目标超硬上限是给模型许假额度。
19. **`limits.ref.image` 抬到 50 的前置是素材链路改造，不是 pack 改数**：现网有效值恒 **8**——`reference_id_cap() = min(MAX_SHOT_REFERENCES=8, H3_MAX_REFERENCE_IMAGES=9)`（[end/seam_ledger.py:294-298](../end/seam_ledger.py#L294-L298)、[end/workflow_from_spec.py:13](../end/workflow_from_spec.py#L13)），一次上传也限 8 张（[end/intake.py:12](../end/intake.py#L12)、[end/asset_io.py:241-242](../end/asset_io.py#L241-L242)、[front/app.js:70](../front/app.js#L70)），与 pack 写的 50 毫无关系。**三堵体积墙并存，别拿一堵论证另一堵可绕**：单图 8 MiB（[end/server.py:149](../end/server.py#L149)）、立项 Web RPC ≈93 MB（[:150-152](../end/server.py#L150-L152)，本质是"按 8 张"算的预算）、**进程间 JSON-RPC 8 MB 超限 413**（[Agents/server.py:18](../Agents/server.py#L18) 判点 `:91-93`、[AI/server.py:14](../AI/server.py#L14) 判点 `:89-91`）。第三堵是关键：**70 个素材位哪怕每条 100 KB，base64 后 ~9 MB，第一跳（End→Agents）就被拒**，外层 93 MB 用不上。所以结论是可执行的一句——**素材只能走外链 URL**；要抬 `ref.image`，改的是"一次 8 张"这条业务墙与外链时效（presign 默认 4h [end/image_store/store.py:944-951](../end/image_store/store.py#L944-L951)、提交 POST 不重试、素材串行逐张落库 [end/asset_io.py:246-248](../end/asset_io.py#L246-L248)），**不是 pack 数字，更不是把 base64 塞进 8 MB 通道**。在此之前 S4 只做报错化（见 §10 的 P2 行、[route_packs.schema.md](schema/route_packs.schema.md) §7.1）。
20. **`limits.*` 一律按"厂商天花板"读**：**有效值 = `min(天花板, 现网约束)`**，一次只接一个字段并补对偶测试。除 `ref.image` 外已核实两处同样毛病——`resolutions` 写 `["480P","720P","1080P"]` 而实际发出去的是参数档 `480P`（[config/video_catalog.json:47/:50](../config/video_catalog.json#L47)）；`ratios` 写 7 种而立项只锁 `16:9`/`9:16`/`21:9` 三种（[locks.py:11](../locks.py#L11)），卡上写 `4:3` 会让模型照着做产品做不到的事。`minih3-15.resolutions = ["768P"]` 更不是像素档：它是 OmniRef 的标签档，不传宽高时 `16:9` 实际是 `832×480`（[README.md:55](../README.md#L55)）——"天花板"这个命名不能望文生义。同病还有两处（`ref.audio` 现网**没有发布通道** ⇒ 有效值 0；`limits.fps` / `poll_interval_s` / `result_url_ttl_h` 在提交链路里**零消费点**——真正发出的只有 `resolution`，[config/video_catalog.json:45](../config/video_catalog.json#L45) 与各 profile 键集），外加一个读法陷阱：`ratios` 那一列三种来源混着写（`16:9`/`9:16`/`21:9` 走 `locks.ASPECTS`，`adaptive` 走客户端，`4:3`/`1:1`/`3:4` 是纯菜单）。三行对照表、这些附加项与接线前置见 [route_packs.schema.md](schema/route_packs.schema.md) §7.1。
21. **P1 路径根定案 = 顶层 `roots` + `@root/`，不是文件搬家**：`suite` / `host` / `skills` 三根逐字取自 [registry.py:9-11](../AI/skills/registry.py#L9-L11)；裸路径恒相对 `roots.suite`（14 份 manifest 与全部现网 config 路径零改动），`@<root>/<rel>` 显式跨根，裸 `host/…` 只作遗留别名并进 hint，未知根 / 绝对路径 / `..` 逃逸 / `@/x` / `@host`（无斜杠）一律 `PackError`。**`resolve_files()` 返回数据里的规范形原样、不展平**（`@host/意图分析.md` 就是它出清单的样子）；现网 [`_suite_path`](../AI/skills/registry.py#L713-L716) 与 [`_cohort_engine`](../AI/skills/registry.py#L647-L652) 只认 `host/` 前缀，所以**接 registry 必须套 `to_suite_refs()`**（`@host/x.md`→`host/x.md`、`@suite/…`→裸路径、遗留 `host/…` 原样、别的根不猜）——翻译是显式一层，既不改返回形态，也不去动现网那条隐式规则。新增 `ROOTS` / `split_ref` / `ref_path` / `ref_exists` 与 `to_suite_refs` / `to_display_refs`，`SKILL_ROOT` 保留（= `roots.suite`）。规则全文、三套拼法对照表、两个同名目录的警告见 §12.1，数据字段见 [route_packs.schema.md](schema/route_packs.schema.md) §1.1 / §8。
22. **`@host/` 两份稿走 `overlay`，不新建第 15 个门**：`意图分析.md` / `意图补充.md` 是**对话侧稿**——`drill_system_prompt`（[registry.py:81-82](../AI/skills/registry.py#L81-L82)）拿 `_host(name)` 直读它们当追问底座，它们**不产投喂壳、没有 `requires`/`slots` 可言**。塞成门就得给它编一套恒真 `provides.shells` + 空 `requires`，让 N:N 边表多出一个**只被 `task:"lock"` 命中的假门**：反查索引、`skill_dirs()` 的"一门一目录"、缺口主键的"路径首段即归属"三处一起变脏（§3 那条"adapter 不是门"是同一个道理）。`overlay` 已经够用：`lint()` 校存在性，overlay 条目还按路径反查继承 `shells` 标注，壳隔离不会因不带 `skill` 而失效。⚠️ **`成稿.md` 不在 `LOCK_FILES` 里**（只被 `template_files` 用作 chat 清单），因此**既不挂 base 边、也不挂 `task:"lock"` 边**——这条差异是现状事实，**不是漏挂**：转录 LOCK 的 6 条就只转 6 条，别顺手把 HOST 目录下第三份文件也带进来（它写的是 Image-Node / 四格 / 上传图参考那套**交付口径**，与立项锁无关，混进锁稿等于给追问阶段注入一份写稿规则）。
23. **`task` 轴的命中纪律（硬规则）**：带 `when:{task:…}` 的边**绝不允许在 stage 装配里命中**。机理：`resolve_files(pack_id, stage=…)` 会把 task 从 stage 反推出来填进轴集（`P2→asset`、`P3→storyboard`、`P4→feed`、`P5→qc`，`P0/P1` 落空串），所以只有 `lock`/`script`/`board`/`route` 这四个**反推不出来的**任务名能被显式 `task=` 命中。一旦有人把 `asset`/`storyboard`/`feed`/`qc` 写进 `when.task`，或同一条 `when` 里 `stage` 与 `task` 并存，这条边就会随 P2–P5 的 stage 调用命中，**三张静态清单的原文（含 `@host/` 两份对话侧稿）混进 P0–P5 的挂载表**——它不报错，只让线上提示词多读两份锁稿，P1 的"P0 等价"判据当场作废。三条执行要求：**(a) lint 红**——`when.task` 取值 ∈ `asset|storyboard|feed|qc` → 红（那是 stage 轴的活，写成 task 是绕路 + 埋雷）；同一条 `when` 里 `stage` 与 `task` 并存 → 红（两个轴指同一维度，数组值时必然漏挂/漏装）。**现状 0 条违规**：base 已有 7 条 task 边（`route`×1、`lock`×2、`script`×3、`board`×1），**全部不带 `stage`**。**(b) 测试正向钉住（比较必须用 list，不是 set）**——`resolve_files(pid, stage=<P0..P5>)` 的结果不得含任何 `task:"lock"|"script"|"board"|"route"` 边带来的原文（实测 `task="lock"` 与 `stage="P4"` 的交集为空）；`to_suite_refs(resolve_files(pid, task="lock"))` **逐条等于** `list(registry.LOCK_FILES)`，`script`/`board`/`route` 同理（见 §11 第 24 条为什么"逐条"是硬要求）。**(c) 装配入口已定形（本轮落定）**——`resolve_files` 的 `stage` 缺省由 `"P4"` 改成 **`None`**：只给 `task ∈ STAGELESS_TASKS`（`lock|script|board|route`）= **task-only 模式**，任何带 stage 谓词的边都不命中（连没写 stage 的全 stage 边也不给），装出来就是那张清单本身；给了 `stage` = stage 装配；两个都显式给 = 混合装配（现网无此形态，P1 不许用）；**两个都不给才落 `P3`，这是历史兼容位，P1 接线后应移除**，调用方一律显式写 `stage=` 或 `task=`。
24. **一门多边（本轮定案，写成语义不是妥协）**：`binding` 是**挂载片段**，不是"每个门一条"。同一个 `skill` 在同一 `task`/`stage` 下可以出现多条边，相互次序由 `order` 决定；**顺序有语义**——现网 `_cohort_engine` 按路径前缀分调用批次（`host/` 与门名决定 cohort），清单顺序也决定提示词里段落的先后。**所以等价验收的标准是逐位相等（list），不是集合相等。** 触发这条的事实：`registry.SCRIPT_FILES:416-420` 的顺序是 `formal-script → dialogue-naturalization → **dialogue-doctor-7d** → roundtable-review`，`short-drama-director` 那份**夹在** `sd-script-engine` 两条之间，"一门一边"根本做不到逐位复现，base 于是把 `script` 拆成三条边（`order` 82/83/84，同门出现两次）。**反面案例**：若坚持"一门一边"而把 `script` 退化成集合比较，`dialogue-doctor-7d` 会落到 `roundtable-review` 之后——对话医生那段从"台词拟人化之前"变成"之后"，装配语义变了，而 lint 与集合断言都不会红。写法边界：去重仍按路径保序（§4 第 5 步），多条边只负责**交错顺序**，不负责重复挂载；`mode:replace|skip` 的门级作用域不受影响（同门多边时按边的 `order` 依次生效）。数据字段见 [route_packs.schema.md](schema/route_packs.schema.md) §3、装配见 §4。作用域别混：`replace` 仍是**按 stage 整表收缩**（不看门），`skip` 仍是**按门撤销**——同门多条边时它会撤掉该门已装配的**全部**边，不是只撤最后一条。

## 12. P1 入口清单（第 1 条已解，2–4 仍是前置）

1. **【已解 · 定案】P1 路径根 = 顶层 `roots` + `@root/` 语法**，不再是待解前置。事实侧：`registry.LOCK_FILES` 的前两项 `host/意图分析.md`、`host/意图补充.md`（[registry.py:402-409](../AI/skills/registry.py#L402-L409)，条目在 :403/:404）实体**不在 `SKILL_ROOT` 下**，在 `AI/skills/short-drama-director/host/`；现网靠一条**隐式规则**兜住——裸路径以 `host/` 开头 → `HOST`，否则 → `SUITE`（判点在 [`_suite_path`](../AI/skills/registry.py#L713-L716) 与 [`_cohort_engine`](../AI/skills/registry.py#L647-L652) 的 `:649`）。定案就是**把这条隐式规则写成数据**：文件不搬家、14 份 `SKILL.json` 与 config 里全部路径零改动（"改路径约定"与"把文件搬家"两条都动现网，均已排除）。规则六条 + 三套拼法对照表 + 两个同名目录的坑见下面 **§12.1**；取舍理由见 §11 第 21–24 条；数据字段与 lint 判点见 [route_packs.schema.md](schema/route_packs.schema.md) §1.1 / §3 / §9 规则 18–20。**LOCK 6 / SCRIPT 4 / BOARD 1 三张清单连同这条前置都已经落进数据**（base 的 7 条 `task` 边，逐位复现，见 §12.1 末与 schema §10）——本条只剩"现网三处接线"这一件实事（第 4 条）。
2. 活体 md 里 4 处指向已归档 `h3-adapter.md` 的死链（`sd-qc-engine` 等）与 `narration-vo-script.md:3/9/133`、`sd-overseas §八` 的死链：**base 未引用它们**（不在 slice_context 清单内），但正文里是"★权威"字样——P4 文案修订要一并清，否则能力卡注入后仍留悬空指向。
3. **【已解 · P3 默认开】catalog 互校不再是可选开关**：`bailian` / `happywan-prime` / `preview-480` / `generate-720` 已注册进 `config/video_catalog.json`，`lint()` 的 `check_catalog` 缺省改成 `True`（判点 [`_lint_catalog`](../pack_resolver.py)，清单见 [route_packs.schema.md](schema/route_packs.schema.md) §9 规则 11）。`False` 只留给"catalog 不在盘上"的打包形态——默认口径下缺文件是**点名红项**（原文 `lint(check_catalog=True): 缺 config/video_catalog.json`，前缀串是既有文案，没随默认值改写），不是静默跳过。反向证据（`tests/test_p3_packid.py::LintCatalogByDefaultTest`）：临时删掉 catalog 的 `models["happywan-prime"]` → 默认 `lint()` 报 `happywan-45: protocol.model='happywan-prime' 未注册进 config/video_catalog.json`；删两个 profile → 报 `protocol.profiles.preview='preview-480' 未注册` / `…generate='generate-720' 未注册`；删 platform → 报 `protocol.platform='bailian' 未注册…`；反向只改包（`wan3-30.limits.unit_seconds=[2,25]`）→ 报 `catalog wan3.0-video.duration_max=30 与 limits.unit_seconds=[2, 25] 不同源`。真实数据在默认口径下 0 红（含结构红与 `stale_number`）。
4. 接线点是三个，不是一个：`slice_context.resolve_files`、`registry.load_skill_pack:363`、`registry.suite_files:559`（外加 `parse_route:211` 的模型兜底与 `_feed_merge_shape:436` 的壳选择）。只切第一个等于只解一半。

### 12.1 路径根定案：`roots` 与 `@root/` 语法（第 1 条的正文）

`config/route_packs.json` 顶层新增一块，与 `version` / `packs` 平级：

```jsonc
"roots": {
  "suite":  "AI/skills/manju-laoli-skill",          // = pack_resolver.SKILL_ROOT = registry.SUITE
  "host":   "AI/skills/short-drama-director/host",  // = registry.HOST
  "skills": "AI/skills"                             // = registry.SKILLS（只为对照表与排错写得全）
}
```

三个根逐字对齐 [registry.py:9-11](../AI/skills/registry.py#L9-L11)（`SKILLS` / `SUITE` / `HOST`），值不许另行发明。根值一律写**仓库根相对的 POSIX 路径**，禁绝对路径与 `..`。`roots` 整块缺失或某项形状坏时解析器**回落内置三根、不在导入期抛**（一颗坏数据不该带崩解析器），形状问题由 lint 的 roots 段点名——这样老数据与测试夹具不必同步（[route_packs.schema.md](schema/route_packs.schema.md) §9 规则 18）。

| # | 规则 | 为什么 |
|---|---|---|
| 1 | **裸路径（无 `@`）= `roots.suite` 相对**。14 份 `SKILL.json` 与 config 里现有全部路径**零改动** | P0 已按这一条写完，并被 `lint()` + 反查索引验过；全量改写成 `@suite/` 是纯噪声 |
| 2 | **`@<root>/<rel>` = 显式跨根**，`<root>` 必须是 `roots` 的键；**未知根名 → `PackError`** | 跨根这件事写进字面量，读 config 的人不必再去 registry 里挖 `host/` 的隐式规则 |
| 3 | **裸 `host/...` 只作遗留别名**，等价 `@host/...`（对齐 registry 的隐式规则）；`lint_hints` 提示改规范形，**新写的边不许再用裸形** | 现网唯一一条跨根清单就是 `LOCK_FILES` 那两项；硬切会让 P1 的等价验证失去对照 |
| 4 | **绝对路径 / `..` 逃逸 / `@/x`（空根名）/ `@host`（根名后无斜杠）→ `PackError`** | fail closed。`@host` 无斜杠是最典型的误写（把根名当目录名），猜出来的挂载点比报错贵得多 |
| 5 | **`resolve_files()` 返回规范形原样、不展平**：`@host/意图分析.md` 出清单还是 `@host/意图分析.md`；**接 registry 必须套 `to_suite_refs()`**（→ `host/意图分析.md`），给人看/给索引用 `to_display_refs()`（→ `AI/skills/…`） | 现网 `_suite_path` 只认 `host/` 前缀。把翻译做成显式一层，而不是改返回形态：规范形是 lint 反查与索引落点的依据，改了就丢根；反过来去让 `_suite_path` 认 `@root/` 属于动现网，已排除 |
| 6 | **新增 API：`ROOTS` / `split_ref` / `ref_path` / `ref_exists` + 翻译入口 `to_suite_refs` / `to_display_refs`；`SKILL_ROOT` 保留**（恒等于 `roots.suite`，向后兼容） | 跨根判定与"翻译成现网形态"各只留一处实现。连带判点：`lint()` 的"原文悬空"必须走 `ref_exists`（**已落**，此前按 `SKILL_ROOT` 拼盘会把 `@host/…` 误报悬空，别退回），`roots` 表自身形状由 [`roots_problems`](../pack_resolver.py) 点名 |

**落地状态与实测（本轮定案后复跑过）**：`roots` 三键（[config/route_packs.json:4-9](../config/route_packs.json#L4-L9)）、base 上转录 LOCK/SCRIPT/BOARD/route 的 **7 条 `task` 边**、`roots_problems` 的形状红、裸 `host/` 别名 hint、悬空判点走 `ref_exists`、`to_suite_refs` / `to_display_refs` 两个翻译入口、`stage` 缺省改 `None` + **task-only 装配模式** —— 全部已落。等价性实测：**4 包 × 4 task = 16 次比对逐位相等**（本文复验把 `base` 也算进去，5×4=20 次同样逐位相等）；**stage 侧 768 轴组合（6×4×4×4×2）集合与顺序双 0 差异**；task 装配里没有 stage 边原文混入（实测 `resolve_files(pack, task="lock")` ∩ `resolve_files(pack, stage="P4")` = ∅，5 条包全中）。`roots` 也已进反查索引的 §0 与引用列；`成稿.md` 依然没被挂上（§11 第 22 条）✓。

**还欠三件，都在 P1 收口**：① §11 第 23 条 (a) 的两条 lint 红**未落**（`when.task ∈ asset|storyboard|feed|qc`、`stage` 与 `task` 并存）——结构性互斥已经保证"不写歪就不漏"，这两条是防写歪的第二道；② `stage` 与 `task` 都不给的 **P3 回落是历史兼容位**，接线后删，调用方一律显式写 `stage=` 或 `task=`；③ **只有 `resolve_files` 改了缺省**——`resolve_slots` 与 `render_capability_card` 的 `stage` 缺省**仍是 `"P4"`**，P1 接槽表时必须显式传 `stage=`，别以为改了（schema §8 已标注这处不对称）。

**同一个实体文件在仓库里有三套拼法**（改 config / 读 registry / 读 chat 侧时最容易串行；行号已复验）：

| 实体文件 | registry 挂载写法 | config 规范写法（本条定案） | api/chat 写法 |
|---|---|---|---|
| `AI/skills/short-drama-director/host/意图分析.md` | `host/意图分析.md`（`LOCK_FILES` 首项，[registry.py:403](../AI/skills/registry.py#L403)） | `@host/意图分析.md`（出清单同形；接 registry 经 `to_suite_refs()` → `host/…`） | `short-drama-director/host/意图分析.md`（[:52](../AI/skills/registry.py#L52)，**相对 SKILLS**） |
| `AI/skills/short-drama-director/host/意图补充.md` | `host/意图补充.md`（`LOCK_FILES` 次项，[:404](../AI/skills/registry.py#L404)） | `@host/意图补充.md` → 同上 | 同上（[:53](../AI/skills/registry.py#L53)） |
| `AI/skills/short-drama-director/host/成稿.md` | **不在 `LOCK_FILES`** → 无挂载写法 | **不写进边表**（§11 第 22 条） | 同上（[:54](../AI/skills/registry.py#L54)） |
| `AI/skills/manju-laoli-skill/**`（14 份门原文 + 三条 overlay） | 裸路径（相对 SUITE） | 裸路径，**不变**（规则 1） | — |

第三套**不参与 resolver**：[`template_files`](../AI/skills/registry.py#L50-L55) 返回的是相对 **SKILLS** 的三条字符串，出口是 [`AI/api.py:64-65`](../AI/api.py#L64-L65) 的 `templates.files` RPC，读者 [front/studio/chat.py:30-40](../front/studio/chat.py#L30-L40) 只把它当聊天侧的模版文件清单**打印**，从不送进 `resolve_files` / `_suite_path`。所以它是"展示用的另一份真相"：**改 config 改不到它，P1 接线也不动它**——但别拿它当 config 的写法参照，它相对的是 SKILLS 而不是 suite。（代码里还有第四种触达，不进这张表：[`drill_system_prompt`](../AI/skills/registry.py#L81-L82) 经 `_host(name)` 用**裸文件名**直读 HOST 两份稿，绕过一切清单——§11 第 22 条说这两份是"对话侧稿"，这就是实证。）

> ⚠️ **两个同名目录，是这条定案最容易读错的地方**：
> · `AI/skills/short-drama-director/` —— 里面**只有 `host/`**（三份 md：`意图分析.md` / `意图补充.md` / `成稿.md`）。它是 registry 的 **HOST 根**，**不是技能门**，没有 `SKILL.json`。
> · `AI/skills/manju-laoli-skill/short-drama-director/` —— 套装内的**总控门**（`SKILL.md` + `SKILL.json` + `references/` + `scripts/`，14 份 manifest 之一，也是 `_DIRECTOR_FILE` 的归属）。现网 config 三条 **adapter** overlay（`wan-adapter.md` / `happywan-adapter.md` / `model-adapters.md`）挂的全是**这个**目录下的原文；唯一一条跨根 overlay 是 base 的 `task:"lock"` 边（`@host/意图分析.md`、`@host/意图补充.md`）。
> 两者首段同名、根不同：裸路径 `short-drama-director/references/…` = 后者，`host/…` = 前者。**"裸路径恒相对 suite"这条规则（1）就是把两种拼法分开的唯一依据**——写边的人只要记住"首段 `short-drama-director/` 落在套装里，跨出套装一律加 `@`"。


---

## 13. P2 打包裁决方案（单元划分：从 DP 到写稿模型）

一句话：**程序不再替模型分组，模型不再替程序算数**。模型只交切点，四道硬门判合法，DP 退成兜底，兜底也造不出来才找人。

### 13.1 前置事实：这是 0→1 接线，"文案与测试同步"必须排在"放开路线"之前

`pack_resolver.py`（仓库根） 今天在生产代码里**零调用方**——全仓只有 `tests/test_{pack_resolver,route_packs,skill_manifests}.py` 与 `scripts/gen_pack_skill_index.py` 读它（生产侧 `slice_context.py` / `registry.py` / `end/*` 都不读，见本文开头"P0 只新增不接线"）。所以"能力卡注入"不是改接线，是**接上第一根线**：接上之前 pack 里的数字影响不到线上一个字，接上之后才谈得上"路线事实进提示词"。

由此得出一条排期约束：`happywan-45` 一生效、45 秒进入分组，**全仓写死 30 的断言与提示词文案会集体翻红**——P4 的 prose「每段尽量凑满 30 秒……单镜最长 30 秒」（[plan.py:156-157](../Agents/workers/feed/plan.py#L156-L157)）、P4 的裸 `pack_limit()` 恒 30（[stage_runner.py:1414](../end/stage_runner.py#L1414)）、段缝指令里的「因单场超过 30 秒拆开」（[Agents/workers/seam.py:62](../Agents/workers/seam.py#L62)），外加 `stale_number` 那 124 条。因此 PR 序列里**"文案与测试同步"排在"放开路线"之前**，不能反过来靠集体翻红来发现漏改。逐点清单（41 个消费点 / 9 处静默降级 / 16 个测试文件 / 6 步 PR）见 [docs/p2-packing-migration.md](p2-packing-migration.md)，本节不重复它。

### 13.2 派生量：段缝 / 一次成片 / 段数 / 尾段秒数不进 pack

路线在立项锁死，成片总时长也在立项锁死（`locks.duration_seconds`：[locks.py:460-466](../locks.py#L460-L466) 先问时长，[:467-473](../locks.py#L467-L473) 才问段缝）。「要不要段缝、能不能一次成片、至少几段、尾段几秒」因此全是 `(pack_id, total_seconds)` 的纯函数，写进数据就一定会与现网漂：

| 派生键 | 算法 | 取代的写死值 | 现网同算的出处 |
|---|---|---|---|
| `unit_min` / `unit_max` | 透传 `limits.unit_seconds[0]` / `[1]`（让调用方少读一次包） | — | — |
| `smart_duration` | 透传 `limits.smart_duration`（是否支持 `-1`） | — | — |
| `pack_target` | `packing.target_override` 优先，否则 `min(total_seconds, unit_max)`；两者皆无才落 `unit_max` | `limits.pack_target` | [locks.py:247-254](../locks.py#L247-L254) `pack_limit` 的 `min()` 硬顶（删除对象） |
| `unit_is_film` | `total ≤ unit_max`；无 total → `False` | `caps.unit_is_film` | — |
| `seam_gate` | `none`（`total ≤ unit_max`）/ `multi`（更长）/ `unknown`（无 total） | `caps.seam_gate` | [locks.py:257-262](../locks.py#L257-L262) `seam_needed` 同式（`duration_seconds / segment_limit > 1`） |
| `min_units` | `ceil(total / unit_max)`；无 total → `null` | — | — |
| `tail_seconds` | 见下式；`min_units ≤ 1` → `null` | — | [end/render/prompts.py:385-391](../end/render/prompts.py#L385-L391) 的裸 30/15 决策树 |

**尾段秒数的公式必须是三段**（实现在 [`_facts_of`](../pack_resolver.py)）：

```
tail = None                                min_units ∈ {null, 1}   —— 一段就装完，不存在"尾段"
     = unit_max                            total % unit_max == 0   —— 整除时最后一段也是满段，不是 0
     = total − unit_max × (min_units − 1)  否则
```

三个实例：`happywan-45 @ 60 → 15`（45+15）；`happywan-45 @ 90 → 45`（45+45，整除，尾段是满段）；`wan3-30 @ 95 → 5`（30+30+30+5，**尾段短到该重排**——派生层照实写进能力卡，重排是模型与复核的活，不是把数字改成好看）。

两条口径的理由必须记住，否则下一个人又会"顺手简化"：
- **`pack_target` 不能直接取 `unit_max`**：30 秒的片子在 45 上限的路线上，目标段长就是 30。取 45 会让"装满"这个偏好去诱导模型给一支 30 秒的片子注水到 45——那正是本轮要消灭的 DP 病灶（13.3）。
- **不能写成 `tail = total − unit_max`**：那是"两段方案"的特例，`wan3-30 @ 300` 会给出 270（正确答案 30），`wan3-30 @ 95` 会给出 65（正确答案 5）。

`seam_gate` 的枚举是 `none | single | multi | unknown`：`single` 是历史保留值（现网段缝问题只有"弹 / 不弹"两态，且答案本身是多选，[locks.py:467-473](../locks.py#L467-L473)），当前派生不出来；`unknown` 只在**没有成片总时长**时出现——**不许猜，也不许退回旧常量**，因为 `lint()` / `render_index()` 要在无项目上下文下渲染能力卡（抽样 `total ∈ {None, 45, 60}`）。`tail_seconds` 这个名字取自现网已有的输出字段——[end/render/prompts.py:385-391](../end/render/prompts.py#L385-L391) 已经在算 `{"tail_seconds": min(15, 30 - seconds)}`，只是把 30/15 写死在代码里。

**实测冲突（本轮改判的起点）**：`wan3-30` 原写 `seam_gate:"multi"` + `pack_target:30`，而 `seam_needed` 对 30 秒项目算 `30/30 = 1` → 段缝锁根本不该弹。同一个包在 30s 项目派生 `none` + `pack_target=30`；45 上限的路线在 60s 项目派生 `multi` + `min_units=2` + `tail_seconds=15`。

### 13.3 现状：裁决权在 DP，模型只是誊写

链路：[plan.py:147](../Agents/workers/feed/plan.py#L147) `packing_groups(state)` → [Agents/workers/feed/common.py:193-207](../Agents/workers/feed/common.py#L193-L207) → `end/stages/feed_format.py` 的 `group_shot_durations`（[:480-514](../end/stages/feed_format.py#L480-L514)）→ `_pack_shot_durations`（[:517-566](../end/stages/feed_format.py#L517-L566)）。算完再对模型说：**「这些单元的 duration 已经算好，按这个写，不要自己另分组」**（[:159](../Agents/workers/feed/plan.py#L159)），骨架里连"不要自己发明切点"都写明了（[:124-126](../Agents/workers/feed/plan.py#L124-L126)）。模型的活是誊写。

DP 的 `cost`（[:530-544](../end/stages/feed_format.py#L530-L544)）只有三条罚项，外加两条可行性判定：

- 罚①：`total < minimum` → `1000 + (minimum − total)`；
- 罚②③：`total` 与 `target_max` 的偏差**双向平方**——超过记 `(total − target_max)²`，没超过记 `(target_max − total)²`（注释写着 "Prefer filling up to the pack target"，实际偏好的是**均衡**，见 13.9）；
- 可行性：`total > merge_limit` 返回 `None`（这段不许合并，[:537-538](../end/stages/feed_format.py#L537-L538)，且 `merge_limit` 缺省就等于 `target_max`，[:504-505](../end/stages/feed_format.py#L504-L505)）；**单镜超 `limit` 记 0 分**（[:534-536](../end/stages/feed_format.py#L534-L536)）——DP 会心安理得地吐出一个超长单元，把拆镜甩给调用方，这正是"cost 不是门"的破口。

三条已知缺陷：

1. **`target_min=8` 是死参数**：签名收下（[:485](../end/stages/feed_format.py#L485)）、一路传到 `_pack_shot_durations`（[:517](../end/stages/feed_format.py#L517)），`cost` 里从不使用。
2. **它不看戏**：cost 的输入只有秒数数组，切在第 4 镜后还是第 6 镜后取决于哪对数字更均衡，与台词是否说完、场景是否换无关；段缝锁 `d_lock` 也不在它眼里——docstring 自己承认 **"D-lock marks are not available yet, so they do not split a unit"**（[:497-498](../end/stages/feed_format.py#L497-L498)）。
3. **程序已经不信模型写的秒数**：`correct_unit_durations`（[plan.py:230-253](../Agents/workers/feed/plan.py#L230-L253)）把每段 duration 覆写成程序 `sum()` 的值。既然覆写早就存在，就该把它写成契约，而不是继续一边让模型抄、一边回头改。

### 13.4 模型输出契约：只交切点，不交秒数

```
单元1: 镜头 1-4
切点理由: 场景 A→B（夜·天台 → 晨·教室）
单元2: 镜头 5-8
切点理由: 这句台词说完，人物离场
```

- 区间形式沿用现成写法 `镜头 %s-%s`（[plan.py:168](../Agents/workers/feed/plan.py#L168)），镜号即 P3 的 `S01`/`S02`（[storyboard_contract.py:50](../storyboard_contract.py#L50)）。
- **秒数、duration、时间码一律由程序 sum 回来**：模型永不碰算术，账必然平（`sum(group)` 的落点见 [plan.py:138](../Agents/workers/feed/plan.py#L138)、覆写见 [:230-253](../Agents/workers/feed/plan.py#L230-L253)）。模型写出秒数即按格式违规，计入一次返修。
- **切点理由不是装饰**：它是 L2 简报、L3 看板提示、L4 给人看的唯一可读凭据。缺理由属**格式红**（不在四道门里，但同样消耗一次 `max_repair`）。
- 划分是 P4 的第一步，先于单元正文；正文仍以现有 `feed` 字段提交，不新增 RPC。

### 13.5 四道硬门（程序判，全过才采纳）

| 门 | 判据 | 事实来源 | 出处与现状差距 |
|---|---|---|---|
| **G1 时长窗** | 每单元 `Σ ∈ [limits.unit_seconds[0], limits.unit_seconds[1]]`；段目标 `derive.pack_target` 只用于排序，不缩窗 | `limits.unit_seconds` + 派生层 | 今天只是 cost 里的软罚（[feed_format.py:539-544](../end/stages/feed_format.py#L539-L544)），且单镜超 `limit` 记 0 分（[:534-536](../end/stages/feed_format.py#L534-L536)）——DP 会心安理得吐出一个超长单元，不构成门 |
| **G2 覆盖完整且顺序不变** | shot 无遗漏、无重复、**不乱序**：区间严格递增、首尾相接、正好覆盖 P3 全部正时长镜。顺序错 = 时码全乱（时间码是程序按 rows 顺序累加出来的） | P3 分镜镜号序列 | 现只由 prose 要求（[plan.py:124-126](../Agents/workers/feed/plan.py#L124-L126)），无程序判据；"正时长镜头"的取数口径见 [Agents/workers/feed/skeleton.py:107](../Agents/workers/feed/skeleton.py#L107)、[common.py:193-207](../Agents/workers/feed/common.py#L193-L207) |
| **G3 接续手段合法** | 每个切点声明 `SEAM_OPTIONS` 之一（[locks.py:27](../locks.py#L27)），且与本路线 `caps.continuity` / `caps.frames_vs_reference_mutex` 相容：不支持 `extend` 的路线不许声明"延长"；声明首帧接续即放弃这一发的参考位 | `SEAM_OPTIONS` + `caps.continuity.extend` + `caps.frames_vs_reference_mutex` | 规则早就写给模型了：**只有三种情形允许 first_frame 接续——① 连贯动作被拆开（`action_continuous`）② 一镜到底（`oner`）③ 单场超过路线上限被拆开**；其余切点一律用参考素材锁角色一致性（[Agents/workers/seam.py:62](../Agents/workers/seam.py#L62)，程序侧判据 `needs_first_frame` [end/seam_ledger.py:382-398](../end/seam_ledger.py#L382-L398)）。同一条链上已有的机检硬门：`视频延长只能配 ①`（[:1083](../end/seam_ledger.py#L1083)）、`首帧不能再带参考图`（[:1088](../end/seam_ledger.py#L1088)）、`② 不能写定格`（[:1148](../end/seam_ledger.py#L1148)） |
| **G4 对白不跨单元截断** | 一句台词不许跨单元截断：台词所在镜整体落在同一单元 | `storyboard_spoken_lines` / `spoken_lines_for_units`（[plan.py:148](../Agents/workers/feed/plan.py#L148)、[:583-599](../Agents/workers/feed/plan.py#L583-L599)） | 至今无人判。反证：P3 拆超长镜时是把对白**整体挪到最后一个子镜**（[storyboard_skeleton.py:119-121](../Agents/workers/storyboard_skeleton.py#L119-L121)），说明跨段台词一直靠"删掉一半"收拾 |

**两处明确不作门**（写成门会死人）：

1. **「`① 末帧定格承接` 处不可切」是错的，本轮撤销**。`action_continuous` 是 P3 把超长镜拆开时**由程序亲手打的标**（[storyboard_skeleton.py:123](../Agents/workers/storyboard_skeleton.py#L123) `child["action_continuous"] = True`），而缝合审批正读它（[end/seam_ledger.py:395](../end/seam_ledger.py#L395) → `needs_first_frame` 返回 `True`）。它是**唯一"该切且必须接续"的位置**，是 G3 的合法答案而不是禁区。当禁区的后果见 13.6 的死锁反例。
2. **「单元内不得跨场景」这类约束一并删掉**。现网允许同场景切换与对话拆分留在同一单元——[Agents/workers/seam.py:62](../Agents/workers/seam.py#L62) 把"对话拆分、剧情连续、同场景切换"归为离散镜头走 reference，正是"同一场内部可以自成一整段"的口径；跨场景也不是必须切的理由，它只构成一个**更好的切点理由**（13.4 的样例）。

四道门是**程序逻辑**，写在 `end/`，不进 pack、也不进 binding（§5 末：`packing` 只声明谁裁决/退到哪/修几次/升级给谁）。全过 → 采纳，落 `run_state.packing.source = "model"`。

### 13.6 四级出口

```
L1  模型划分 → 四道门全过 ──► 采纳（packing.source="model"）→ 继续写单元正文
        │ 任一门红
        ▼
L2  返修，上限 = packing.max_repair 按端分档 {fast:1, refine:3}（13.8）
    简报走 compose_repair_brief（extensibility.py:36-50），三件必带：
      ① 哪道门红；② 哪一刀（单元序号 + 边界镜号）；③ 实测值（该单元 Σ、上下限、可切位清单）
        │ 用满仍未过
        ▼
L3  DP 旁路（packing.fallback="dp"）→ 继续出片，三处留痕缺一不可：
      1) run_state.packing.source="dp_fallback" + reason（红在哪道门、哪一刀）+ repairs_used
         —— 三键命名以 schema 文档 §7.1 为准：{source, repairs_used, reason}
      2) 看板 / 交付页显示「本段由兜底算法划分，建议复核」
      3) 回传 Pro 的契约带上该字段（end/http_transport.py:631-648：unit_index → 封装单元 → 分镜 id 这条映射）
        │ DP 也造不出合法划分
        ▼
L4  escalate 回 P3 分镜（packing.escalate_to="storyboard"）；连分镜都拆不开 → paused 等人
```

**L4 不是失败，是把问题退回给正确的阶段。** 走到 L4 的可解情形只有一类：**某场戏/某个镜头在当前 `unit_max` 下装不下**——该由分镜层拆镜或挪台词，而不是把封装稿打回去重写（段数与上下限不会因为重写正文就变合法）。拆镜权本来就在分镜层：[storyboard_skeleton.py:160](../Agents/workers/storyboard_skeleton.py#L160) 的 `_split_overlong_shots`（def 在 [:97](../Agents/workers/storyboard_skeleton.py#L97)）干的就是这件事。**只有连分镜都无法拆**（剧情就是一镜不可断）**才 `paused` 等人**，且返修对象仍是 P3，附 `packing.reason` 说明哪一刀无处可下。

**为什么 G3 不能写成「承接处不可切」（死锁反例，本轮撤销那条的实证）**：40 秒的一场连续戏，路线 `unit_max = 30`。G1 要求至少两段 → 必须在这场戏内部下刀；而"这场戏内部"唯一的合法边界就是被拆开的那个连续动作处，若按旧写法把它列为禁区，则 **G1 ∧ G3 无可行划分** → L1 恒红、L2 恒耗尽、L3 的 DP 不看 `d_lock` 也交不回带接续手段的账 → 恒 L4。字面实现即死锁：一条 40 秒的单场戏永远出不来片。新 G3 反过来承认它——切在连续动作处 + 声明 `① 末帧定格承接`（`action_continuous` 已由 P3 打标、`needs_first_frame` 已批准缝合）是**正解**；真无处可切的（不可断的一镜）才退回 P3。

**要点名的一处静默**：现状 P3 拆超长镜时，除了打标（[storyboard_skeleton.py:123](../Agents/workers/storyboard_skeleton.py#L123)）还会把对白整体挪到最后一个子镜（[:119-121](../Agents/workers/storyboard_skeleton.py#L119-L121)）、重排镜号（[:125-126](../Agents/workers/storyboard_skeleton.py#L125-L126)），全程不留记录。拆镜这件事本身是对的（那是分镜层的职权），**错在静默**：上游剧本"写了一个装不下的镜头"因此从不显形。P2 迁移期保留该函数的现网行为，但**命中即写 `packing.reason`，不许静默**。

### 13.7 能力卡：一次注入取代逐处挖 `{{slot}}`

`render_capability_card(pack_id, total_seconds, stage)` 从 **P1 剧本阶段起**注入（P1/P2/P3/P4 都带；P5 机检直接读 pack）。**卡上的数字只有三个来源：`limits`（能力上限）、`derive_pack_facts`（派生量）、`packing`（切分偏好）**——不是 `resolve_slots`。`resolve_slots` 只是把派生值转发给写作侧，而且**只转发 `seam_gate` 一个键**（[`DERIVED_SLOT_NAMES`](../pack_resolver.py)）：槽表形状一改，现网读槽的代码就得猜哪些键是新来的。一处生成：

```
【本路线封装事实】happywan-45 · 成片 60s
单段上下限 2–45 秒 · 段目标 45 秒
至少 2 段 · 尾段（前段填满时）15 秒 · 一次成片：否
段缝：锁 ①②③④（取 locks.seams）；每刀必须声明用哪一种
first_frame 只给三种情形：连贯动作被拆开 / 一镜到底 / 单场超上限被拆开；其余切点用参考素材锁一致性
本路线 continuity.extend = protocol_extend；首帧与参考图互斥 → 声明首帧即放弃该发参考位
参考素材：图 ≤50 · 视频 ≤10 · 音频 ≤10
正文字数：软 2800 / 硬 3000
```

**卡上那些数是厂商天花板，不是现网能拿到的量**：上面那行的「图 ≤50」对应现网有效值 **8**（`reference_id_cap()` 恒 8），分辨率现网恒走参数档 `480P`，画幅只锁 3 种（§11 第 19、20 条、[route_packs.schema.md](schema/route_packs.schema.md) §7.1）。而且**素材只能走外链 URL**：进程间 JSON-RPC 有 8 MB 硬墙、超限直接 413（[Agents/server.py:18](../Agents/server.py#L18) 判点 `:91-93`、[AI/server.py:14](../AI/server.py#L14) 判点 `:89-91`），70 个素材位哪怕每条 100 KB，base64 后 ~9 MB 就在第一跳被拒——外层 Web RPC 的 ≈93 MB（[end/server.py:150-152](../end/server.py#L150-L152)) 用不上。所以 P2 阶段能力卡只做"写给模型看的说明书"，**不许有代码拿卡值当行为上限**；真要接线，一次只接一个字段并补对偶测试（"卡说 X、行为给 Y"必须能被测出来）。

要治的现状：

| 阶段 | 今天怎么说 | 出处 |
|---|---|---|
| P1 剧本 / P2 资产 | 完全不提单段上限 | [stage_runner.py:1392](../end/stage_runner.py#L1392)、[:1393-1395](../end/stage_runner.py#L1393-L1395) |
| P3 分镜 | 只教格式（"时长必须是这一镜写出的整数秒"），无单段口径 | [storyboard_contract.py:45-59](../storyboard_contract.py#L45-L59) |
| P4（Seedance 分支） | 唯一一句「单段不超过该模型上限」**不给数** | [stage_runner.py:1424](../end/stage_runner.py#L1424) |
| P4（万相分支） | 第一次给数，给的是裸 `pack_limit()` → **恒 30**（`min(30, clip_limit())`） | [stage_runner.py:1414](../end/stage_runner.py#L1414)、[locks.py:247-254](../locks.py#L247-L254) |
| P4 简报 | prose 里写死「每段尽量凑满 30 秒……单镜最长 30 秒」 | [plan.py:156-157](../Agents/workers/feed/plan.py#L156-L157) |
| P3 段缝 | 三种 first_frame 接续情形写对了语义，但把上限写死成「单场超过 30 秒」 | [seam.py:62](../Agents/workers/seam.py#L62) |

规则：卡内**不许出现模型名**、**不许残留未渲染的 `{{...}}`**（lint 红，§8 规则 4e）。同一个数字不许既进卡又留在原文句子里——`stale_number` 那 124 条因此**从"待槽化清单"改判为"待删除的冲突文案清单"**；逐处挖 `{{slot}}` 只留给能力卡覆盖不到的正文。

**卡与指令行不许各说各话（P3 已落）**：卡是"一处生成、全阶段注入"，可注入的那句话本身也带秒数（万相壳的「最后一刀不超过 N 秒」），所以**注入点必须把两侧对账**——`end/stage_runner.py` 的 `effective_unit_max()` 只读 `locks.route_unit_max(身份, 本片总时长)` 一个来源（不再 `min(锁值档, 包口径)` 两源取小），`_with_capability_card()` 注入前调 `assert_card_matches_instruction()`，指令行的秒数 ≠ 同 total 下卡里的 `unit_max` 就抛 `RouteNumberConflict`，宁可这一稿发不出去。这条断言是 P3 的防回归核心：上一轮的洞正是「能力卡按包写 45、指令行按 `clip_limit` 的默认格写 30」，两侧都自称有出处，而模型只能读到两个数。锁值收窄（`seedance-prompts` 的 `2.0` = 15）不算打架——同节的收窄补注就是生效值，`card_unit_max()` 取补注那个数。反向证据（把 `effective_unit_max` 打回 30 就必须抛）钉在 `tests/test_p3_packid.py::InstructionCardAgreementTest`。

### 13.8 两条预算，按端分档

| 预算 | Basic（fast） | Pro（refine） | 数的是什么 | 出处 |
|---|---|---|---|---|
| L2 写作返修 `packing.max_repair` | **1** | **3** | 封装稿能被自动重写几遍 | fast：`config/gate_policy.json` 的 `fast-stage-revise.budget.model = 1`（`when.current` 含 `feed`，用满落 `fast-stage-error`）；refine：`REPAIR_LIMIT = 3`（[stage_runner.py:1352](../end/stage_runner.py#L1352)） |
| 渲染重试 | 5 | 5 | 往平台重投几次（瞬时错误重连） | [end/render_loop.py:131](../end/render_loop.py#L131) `MAX_ATTEMPTS`；[end/comfy_loop.py:31](../end/comfy_loop.py#L31) 同值 |
| 项目级模型调用（B3） | 60 | 不读 | 流水线派发的推进类 RPC 次数 | `config/gate_policy.json:2`；读法 [gate_policy.py:119-143](../end/gate_policy.py#L119-L143)、计数 [:704-711](../end/gate_policy.py#L704-L711) |

三条必须写清的事实：

1. **`REPAIR_LIMIT = 3` 在 Basic 是纸面数字。** 3 在 fast 也会被读——返修底座 fast/refine 共用、不读 `project.mode`（[stage_runner.py:1353](../end/stage_runner.py#L1353)、[:1359](../end/stage_runner.py#L1359)），上限判定在 [:2946-2950](../end/stage_runner.py#L2946-L2950)；但项目级闸门只发得出 **1 次** `根据建议修改`（`fast-stage-revise.budget.model = 1`，超了直接 error 卡）。所以 `max_repair` 按端分档不是发明第三条预算，是把已有的两档如实写成数据。
2. **既有矛盾（不是本轮引入，只留档）**：fast 那 34 条规则里 27 条带 `budget.model`，合计 **72 > `project_model_call_limit` 60**。两套计数各管各的——规则级 `counts[rule_id]` 与项目级 `model_calls_total`（[gate_policy.py:690-711](../end/gate_policy.py#L690-L711)）——后果是项目在若干条规则各自用满之前就先撞 B3 顶。
3. **新增的这次划分调用目前不进 B3。** `model_calls_total` 只在 `mode == "fast"` 且 directive 带 `rpc` 时才 +1（[gate_policy.py:706-711](../end/gate_policy.py#L706-L711)），而封装链的 LLM 调用发生在 worker 内部、不是一次 RPC 派发 → **B3 现在感知不到它**。二选一，不许含糊：① 在派发处显式纳入计数（每轮划分/返修各 +1，fast 最坏 `1 + 1 = 2`）；② 在文档与看板承认"B3 感知不到封装链的调用增长"，并用 `max_repair` 给封装链单独设界。**L3 的 DP 旁路两种口径下都不计**（纯函数、零调用）。预算耗尽时按现口径收敛到有界错误卡（`_ceiling_error_directive`，[:707-708](../end/gate_policy.py#L707-L708)），**不许为省调用跳过四道门**。
4. 还有一层夹在中间，别以为只有两条：一次派发**内部**的 worker 环自带 `DEFAULT_MAX_ATTEMPTS = 3`（[Agents/worker.py:12](../Agents/worker.py#L12)，`budget_exhausted` 读 `state["max_attempts"]`）。所以封装链实际受三层夹：环内 3 次 → 门外 `max_repair`（fast 1 / refine 3）→ 项目级 B3 60（且不含这条链）。逐层口径与后果见 [docs/p2-packing-migration.md §7.1](p2-packing-migration.md)，本节不重复。

### 13.9 实测：DP 为什么把 60 秒切成 34+26

输入 60 秒、镜头时长 `[8, 7, 10, 9, 6, 5, 9, 6]`（前缀和 8/15/25/34/40/45/54/60）：

| 段上限 | DP 输出 | 段秒数 |
|---|---|---|
| 45 | 2 段（镜头 1–4 / 5–8） | **34 + 26**（总 cost 482） |
| 30 | 3 段（镜头 1–2 / 3–5 / 6–8） | 15 + 25 + 20（总 cost 350） |

上限 45 时逐刀枚举，两段方案的 cost 是 `(45−a)² + (45−(60−a))²`：

| 切在哪 | 两段秒数 | cost |
|---|---|---|
| 镜头 4 后 | 34 + 26 | 121 + 361 = **482** ← 最小 |
| 镜头 3 后 | 25 + 35 | 400 + 100 = 500 |
| 镜头 5 后 | 40 + 20 | 25 + 625 = 650 |
| **镜头 6 后** | **45 + 15** | 0 + 900 = **900** |

平方项让"两段都偏离目标"比"一段正中目标、一段很短"便宜（482 < 900）——**双向平方罚偏好均衡，不偏好填满**，尽管注释写着 "Prefer filling up to the pack target"。同一组在 30 上限下得 3 段是因为 `merge_limit = target_max = 30`，任何 >30 的区间在 cost 里直接返回 `None`（[:537-538](../end/stages/feed_format.py#L537-L538)），只剩"全在 30 以内 + 尽量接近 30"；`15+25+20` 与 `25+15+20` 同分 350，DP 取先找到的那个（比较用严格小于，[:554](../end/stages/feed_format.py#L554)）。

结论直接决定新分工：**"填满"只能当同一硬门下的次级排序（prefer），硬门必须在前**——否则会出现上面这种"数字很漂亮、刀落在台词中间"的划分；而"切在哪一镜之后"这件事只有读过戏的模型能答。DP 留在 L3 兜底，是因为它至少保证数值合法。

---

## 14. 立项必须显式选路线（P3 决策）

`route_pack` 从「可选参数」升成「新项目必选」。理由不是体验偏好，而是一条一致性：
本仓库一路在消灭"没给就替你猜"的静默推断——画幅不默认竖屏、`pending_question` 的
no inferred default、`clip_limit` 不再拿默认格冒充路线上限。路线决定段数、画幅、
参考配额、字数预算、出片与否，**不选就发出去**等于让服务端替用户决定这五件事。

三条边界，缺一条就会变成新的坑：

1. **单包端自动选**（`packs.length === 1`）。"必选"的判据是「多包才强制点」；
   给只有一个选项的端强加一次交互，是把一致性换成了仪式。
2. **读取兼容 ≠ 写入放行**。194 份历史 `locks.json` 只有 `""` 与 `h3`，读取时继续按
   默认包解释（不追溯、不报错），但新建绝不替你猜。这两条必须是分开的代码路径——
   合并成一条就会变成"为了兼容老项目而放弃必选"。
3. **表读不到时 create 一并失败**，不回落默认包。前端同样按住发送。
   服务端硬、前端软，等于契约只在文档里成立。

错误面用机器可读标记 `data.code = "ROUTE_PACK_REQUIRED"`，不用文案匹配——
否则改一句中文就把前端的门禁打穿。

实现落点：`end/server.py` 的 `route_pack_required_error()` / `rpc_create_project`；
`front/index.html` 发送区 `#minimax-video` + `#route-hint`；`front/app.js`
`routeGateState()` / `syncComposer()` / `startBrief()`；契约 §2.14；
测试 `tests/test_route_required.py`。

遗留：`app.js?v=N` 这个缓存戳被 7 个测试文件按字面钉住，每次改前端都要穷尽搜一遍
（本轮第一次就漏了两个文件，靠全量跑才暴露）。应当收敛成单一断言或从 index.html 反查。

---

## 15. P3 端到端验证结果（2026-12-09，实测两个项目）

用户跑了两个项目，现象是「HappyWan 卡机检，Wan 3.0 不卡」。实测下来**根因与路线无关**，
但暴露了三个真缺陷。证据：`data/web_projects/e2dd8f5027f8`（`route=happywan-45`，45 秒，9:16，停在 P1）
与 `data/web_projects/74ac448e7c78`（`route=wan3-30`，30 秒，走完 P0–P4）。

### F1 · 卡住的那条机检是「对白说话人 vs 出场名单」，而且它在振荡

`debug/trace/0003.json`（V1）与 `0004.json`（V3）的失败项分别是：

```
对白说话人「角色名」未出现在 EP001-SC01 的出场名单里     ← V1
对白说话人「主角」  未出现在 EP001-SC01 的出场名单里     ← V3
```

V1 里模型把说话人写成 `角色名（O.S.）`、出场名单含「主角」；V3 它改说话人为 `主角（O.S.）`、
出场名单改成「巨型水果群、木箱障碍、第一人称操作手」——**两边各改一次，永远对不上**。

> **归因更正（p35-f1 复核 trace 后）——我上一版写错了。**
> 我写的是「机检 vs 只读锁」互斥；实测 **V2 已经通过机检**，把它推回失败的是**语义审查**：
> `[阻断] 幽灵角色` 要求删掉 `出场` 里的「主角」，删完就撞上机检的"说话人必须在出场名单里"。
> 证据：`debug/trace/0003/input/prompts[6]` 原文「机检已过。语义审查未通过」，
> 以及 `_内部_/剧本过程.md:1-8`。第二轮 4 个节点稿里有 3 份自洽，
> 汇总节点恰好挑走会导致 FAIL 的那一份（`0004` partial2 与最终 V5 相似度 0.999）。

真正的判据在 `Agents/workers/script_skeleton.py:638`（函数 `script_skeleton_failures:563`）：

- 说话人 = 台词行冒号左侧**剥掉全部括号**（`:181`）→ `主角（O.S.）` 被剥成 `主角`；
- 出场名单 = 该场第一条 `出场：` 按 `、,，;；/` 裸切、**不剥括号**（`:158`）；
- 匹配是 `speaker in names` **精确等值**（`:197-198`）；
- `旁白 / VO / 画外音 / 内心` 在 `:81/:184` **整条豁免**，但具名画外音不豁免——
  实测把 `主角（画外音）` 写进出场名单**仍然 FAIL**（名单侧不剥、说话人侧剥，两边永远对不上）；
- 这条检查是**裸文案无码**，只在 `end/stage_gates.py:352` 组装时才被套上 `SCRIPT-STRUCT` 壳。

所以「只读块」是**放大器而不是闸门**：`出场` 在机检里读的就是稿子自己那一行。
真正的死结是**两个审查方对同一格有相反要求且互不知情**——机检要求「说话人 ∈ 出场」，
语义审查要求「出场里不许有没出场的角色」，而 `end/script_review.py:262-279`
对这层依赖零认知。

与路线无关，已量化：全仓 13 个命中该检查的项目里 **12 个是没有 route 的老项目**；
wan3-30 那个项目没命中只是样本假象（10 个项目里 9 个没有剧本稿，有效样本 n=1，
且全片只有 `旁白（VO）`，而 VO 是豁免的）。**触发变量是"稿里有没有具名画外音说话人"。**

三案与代价（详见 [p35-scaffold-repair-deadlock.md](p35-scaffold-repair-deadlock.md)）：

| 案 | 做法 | 必改既有测试 | 备注 |
|---|---|---|---|
| A | 机检承认画外音：说话人侧不再剥括号，或具名 `（O.S.）` 走豁免 | **0**（需补断言 2 条） | 已实测让两份卡死稿归零，`女主角：` 锚点用例仍拦得住 |
| B | `出场` 必须登记画外音角色，返修时放开这一格 | **11** | 另 `test_asset_skeleton` 20 条需复核 |
| C | 骨架生成时就校验「说话人集合 ⊆ 出场集合」 | **1** | 冲突消灭在产出前，但要求审查方也认这条 |

**归属：独立 P3.5**。但有两条必须前置进 P2 的骨架/修复交接，否则 A/B 都会换个方向继续 ping-pong：

1. **`SLOT_CONTRACT` 落地**：`script_skeleton.py:44` 已声明哪格是 `fill`（填写槽），
   但**全仓零消费者**。填写槽 vs 只读锁必须"一处声明、两处消费"（骨架与返修简报都读它），
   不能到返修时靠措辞猜。
2. **审查口径补依赖**：`end/script_review.py:262-279` 要认识「出场 ⊇ 说话人」这条依赖，
   否则语义审查会继续要求删掉机检需要的东西。

### F2 · 能力卡没进 P1 剧本，也没进返修（P2.5 收尾项）

按 trace 统计「本路线能力」出现次数：

| 项目 | P0 | P1 剧本 | P2 资产 | P3 分镜 | P4 封装 | P3 分镜（返修） |
|---|---|---|---|---|---|---|
| wan3-30 | 0 | **0** | 1 | 8 | 3 | **0** |
| happywan-45 | 0 | **0** | — | — | — | — |

两个原因，都是接线漏了分支：

- P1 剧本走 `_script_brief()`（`end/stage_runner.py:2111`），而 `_with_capability_card`
  只挂在 `stage_instruction` 的 storyboard / feed / `_INSTRUCTION` 三个分支上（:1604/:1620/:1623）。
- 返修简报另走一条拼装路径，同样不经过 `stage_instruction`。
  **返修时模型看不到路线事实**，于是它只能凭上一稿的措辞猜——这正是 F1 振荡能持续的原因。

### F3 · 简报里写着「出镜：MiniMax H3」，与所选路线无关

`locks.py:1162` 的 `model_line = "出镜：MiniMax H3"` 是 legacy 标签翻译（`h3` → MiniMax H3），
两个项目、每一阶段的简报都带它。后果不是难看，是**模型真的照做**：happywan 项目的
`_内部_/路线.md` 里写着「严格沿用已锁定的只读参数（…**MiniMax H3模型**…）」。
锁已经翻译成包了，简报还在喊旧厂商名——这是"模型名当判据"迁移完之后剩下的最后一类泄漏：
**标签泄漏**。出镜锁现在必须显示包 `label` + 单段上限。
