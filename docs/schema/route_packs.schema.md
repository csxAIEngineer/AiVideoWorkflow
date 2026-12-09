# `config/route_packs.json` 字段说明（机器可读口径 · P0）

设计稿：[route-pack-skill-schema.md](../route-pack-skill-schema.md)（本文只冻结「数据字段 + 解析契约」，取舍与分期看设计稿；打包裁决看 §13）。
打包链的逐点迁移清单在 [p2-packing-migration.md](../p2-packing-migration.md)（41 个消费点 / 9 处静默降级 / 16 个测试文件 / 6 步 PR 序列）——本文不重复它，只定义数据。
解析实现：`pack_resolver.py`（仓库根）（零项目依赖）。反查产物：`docs/schema/pack-skill-index.md`
（由 `scripts/gen_pack_skill_index.py` 生成，`lint()` 断言它与数据一致）。

P0 边界：**只新增不接线**。`slice_context.py` / `registry.py` / `end/*` 不读本文描述的数据，行为零变化。

---

## 0. 不变式（数据侧必须守住）

1. 模型名不出现在逻辑里 —— 逻辑只读 pack 解析出的 `caps.*` 布尔位与槽值。
2. 挂载是数据不是分支 —— 一条边 = `(pack, skill, when, order, mode)`。
3. 数值单源 —— 槽值只来自 pack（`limits`/`caps`/`slots`）与派生层（`derive_pack_facts`）；`{{...}}` 残留 = fail closed。
4. 可反查 —— `binding` 建 `skill → packs` 反向索引，进 lint 与影响面报告。
5. 缺口显式化 —— 挂上了但壳不匹配的原文必须登记进 `pack.gaps`，未登记 = lint 红。
6. **派生量不进 pack** —— 随成片总时长（`locks.duration_seconds`）取不同值的事实一律不写字段：`seam_gate`、`unit_is_film`、`pack_target` 走 §7 现算，`ui` 只留 `total_presets`（§2.4）。残留 = 红（§9 规则 12）。

---

## 1. 顶层

| 键 | 类型 | 必需 | 含义 |
|---|---|---|---|
| `_comment` | str | 否 | 仓库惯例的说明键；解析时以 `_` 前缀整体剔除，不参与 digest |
| `version` | int | 是 | 文件版本（非单包版本） |
| `packs` | `[pack]` | 是 | 路线包数组；`id` 唯一 |
| `roots` | obj | 否 | **路径根表**（§1.1）。缺省用内置三根，值与 `AI/skills/registry.py:9-11` 一致；裸路径恒相对 `roots.suite` |

### 1.1 `roots` 与 `@root/` 语法（P1 路径根，已定案）

```jsonc
// config/route_packs.json（与 version / packs 平级）
"roots": {
  "suite":  "AI/skills/manju-laoli-skill",          // = SKILL_ROOT = registry.SUITE
  "host":   "AI/skills/short-drama-director/host",  // = registry.HOST
  "skills": "AI/skills"                             // = registry.SKILLS
}
```

| 键 | 必需 | 指向 | 谁在用 |
|---|---|---|---|
| `suite` | 否（内置回落） | `AI/skills/manju-laoli-skill/` —— 14 份 `SKILL.json` 的门根 | **裸路径的基准**：`files` / `overlay` / manifest 的 `files[*].path` 全部相对它 |
| `host` | 否 | `AI/skills/short-drama-director/host/` —— 对话侧稿（`意图分析.md` / `意图补充.md` / `成稿.md`） | `task:"lock"` 边的两条 overlay（`@host/…`） |
| `skills` | 否 | `AI/skills/` —— registry 自己的 `SKILLS` | **边表不引用它**；它只为"三套拼法对照表"与排错写得全 |

三条都是**仓库根相对的 POSIX 路径字符串**。config 已经写入这三键；**整块缺失时回落内置三根、不报错**（`_roots_table` 对坏项也是丢掉那一项并回落，不在导入期抛——一颗坏数据不该带崩整个解析器，形状问题交给 `lint()` 的 roots 段点名，§9 规则 18）。

**语法四条规则**（红 = `PackError` 或 `lint()` 红项；hint 走 `lint_hints`）：

| # | 写法 | 判定 | 说明 |
|---|---|---|---|
| 1 | `sd-real-engine/SKILL.md`、`short-drama-director/references/wan-adapter.md` | ✓ 裸路径 = `roots.suite` 相对 | 现有 14 份 `SKILL.json` 与全部 config 路径**零改动**，这是 P0 已验过的形状 |
| 2 | `@host/意图分析.md`、`@suite/…`、`@skills/…` | ✓ `@<root>/<rel>` = 显式跨根；**未知根名（`@docs/…`）→ `PackError`** | 跨根写进字面量，读的人不必再去 registry 挖 `host/` 的隐式规则 |
| 3 | `host/意图分析.md` | ✓ 但**只作遗留别名** ≡ `@host/意图分析.md`；`lint_hints` 出提示叫新边改规范形 | 对齐 [registry.py:649](../../AI/skills/registry.py#L649)/[:713-716](../../AI/skills/registry.py#L713-L716) 的隐式规则（`host/` 前缀 → HOST，否则 → SUITE）。新写的边**不许用裸形** |
| 4 | `/abs/x.md`、`../outside.md`、`@/x.md`（空根名）、`@host`（根名后无斜杠） | ✗ **`PackError`** | fail closed。`@host` 无斜杠是典型误写（把根名当目录名），猜出来的挂载点比报错贵 |

装配侧还有三条（不在语法表里，但同属这条定案）：

* **`resolve_files()` 返回**数据里的**规范形原样**（含 `@host/…`），不展平成绝对路径。给现网消费方翻译是**显式的一步**：接 `registry.suite_files()` 必须套 [`to_suite_refs`](../../pack_resolver.py)（`@host/x.md` → `host/x.md`、`@suite/…` → 裸、裸路径与遗留 `host/…` 原样、其它根原样带前缀返回**不猜**）；给人看、给索引渲染用 [`to_display_refs`](../../pack_resolver.py)（→ `AI/skills/…` 仓内相对路径）。**不要改 `resolve_files` 的返回形态**——规范形是 lint 反查与索引落点的基础，`_suite_path` 那一侧的兼容性由翻译层承担（见 §8 新增两行）。验收式不变：`to_suite_refs(resolve_files(pack, task="lock"))` 逐条等于 `list(registry.LOCK_FILES)`。
* 新增 `ROOTS` / `split_ref` / `ref_path` / `ref_exists`（外加读盘 helper `ref_text`）与两个翻译入口 `to_suite_refs` / `to_display_refs`（§8、§8.1），`SKILL_ROOT` 保留不动。`lint()` 的"原文悬空"判点已走 `ref_exists`（此前按 `SKILL_ROOT` 拼盘，会把 `@host/…` 误报悬空；§9 规则 18）。
* **"只按 task 装配"的入口已落**：`stage` 缺省改成 `None`，只给 `task=lock|script|board|route` 即进 **task-only 模式**，任何带 stage 谓词的边都不命中（§3、§8）；`stage` 与 `task` 都不给才落 `P3`，那是**历史兼容位、P1 接线后应移除**。

**同一个实体文件的三套拼法**（同一个字节，三种写法；改错一根就挂空）：

| 实体文件 | registry 挂载写法 | 本文件（config）规范写法 | api/chat 写法 |
|---|---|---|---|
| `AI/skills/short-drama-director/host/意图分析.md` | `host/意图分析.md`（`LOCK_FILES` 首项，[registry.py:403](../../AI/skills/registry.py#L403)） | `@host/意图分析.md`；出清单**同形**，接 registry 时经 `to_suite_refs()` 翻成 `host/意图分析.md` | `short-drama-director/host/意图分析.md`（[:52](../../AI/skills/registry.py#L52)，相对 **SKILLS**） |
| `…/host/意图补充.md` | `host/意图补充.md`（[:404](../../AI/skills/registry.py#L404)） | `@host/意图补充.md` → `host/意图补充.md` | 同上（[:53](../../AI/skills/registry.py#L53)） |
| `…/host/成稿.md` | **不在 `LOCK_FILES`** | **不写进边表**（只被 chat 用，设计稿 §11 第 22 条） | 同上（[:54](../../AI/skills/registry.py#L54)） |
| `AI/skills/manju-laoli-skill/**`（14 门原文 + 三条 overlay） | 裸路径（相对 SUITE） | 裸路径，**不变**（规则 1） | — |

第三套**不参与 resolver**：[`template_files`](../../AI/skills/registry.py#L50-L55) 返回相对 **SKILLS** 的三条字符串，出口 [`AI/api.py:64-65`](../../AI/api.py#L64-L65) 的 `templates.files`，读者 `front/studio/chat.py:30-40` 只打印、不送进 `resolve_files` / `_suite_path`。**改 config 改不到它，P1 接线也不动它**——别拿它当本文件的写法参照。（第四种触达不进表：[`drill_system_prompt`](../../AI/skills/registry.py#L81-L82) 经 `_host(name)` 用裸文件名直读 HOST 两份稿。）

> ⚠️ **两个同名目录**：`AI/skills/short-drama-director/` 里**只有 `host/`**（HOST 根，**不是门**，无 `SKILL.json`）；`AI/skills/manju-laoli-skill/short-drama-director/` 是套装内的**总控门**（`SKILL.md` + `SKILL.json` + `references/` + `scripts/`，14 份 manifest 之一）。首段同名、根不同：裸路径 `short-drama-director/references/…` 指**后者**（现网三条 overlay 全是这种），`host/…` 指**前者**。规则 1「裸路径恒相对 suite」是这两者唯一的分界。

## 2. pack

| 字段 | 类型 | 缺省 | 语义 |
|---|---|---|---|
| `id` | str | 必填 | 路线包标识（`--pack <id>`） |
| `version` | int | 0 | 进 `digest()`；改包必 bump |
| `status` | `base\|new\|active\|deprecated\|removed` | 必填 | `base` = 只供 `inherits`，不可被选（`resolve_*` 直接抛）；`removed` 不得留 `clients` |
| `inherits` | str\|null | null | 父包 id。成环 / 指向未知包 → `PackError` |
| `label` | `{zh, desc}` | `{}` | `deprecated` 包必须写 `label.desc`（留着的技术理由） |
| `alias_of` | `{旧锁值: pack_id}` | `{}` | 兼容层，`pack_for_locks()` 消费。旧值 `h3`/`""` → `wan3-30`；`2.5`/`2.0` → `seedance-prompts`。**它只是"旧标签怎么落到包上"，不是"哪些包可被读到"**：P3 起 `locks.clip_limit` / `pack_limit` / `segment_limit` / `route_unit_max` 先查 `pack_index()`（身份直接是 pack id 就按包），再走 `alias_of`，都不中才落 fallback——所以没有 `alias_of` 条目的 `happywan-45` / `minih3-15` 也拿得到自己的 45 / 15，不再恒回默认格 30 |
| `clients` | `[basic\|pro\|mini]` | `[]` | 出现在哪些端 |
| `tier` | str | "" | 套餐闸门占位（仓库暂无分层） |
| `limits` | obj | `{}` | ① 数值能力，唯一数字源（见 §2.1） |
| `caps` | obj | `{}` | ② 开关能力，取代字符串猜测（见 §2.2） |
| `packing` | obj | — | ③ 打包裁决契约（§2.3）。**每条包必填且六键齐**（`base` 给默认，子包覆写 `prefer`）；段缝/一次成片/段目标一类的事实不在这里，走派生层（§7） |
| `protocol` | obj\|null | `{}` | ④ 只引用 `config/video_catalog.json` 的键名；`null` = 该路线无出片协议 |
| `validator` | obj | `{}` | ⑤ 机检档：`key`（壳名）+ `cli` + `args`（值可为 `{{点路径}}` 模板） |
| `ui` | obj | `{}` | ⑥ Basic 端渲染数据；`total_presets` 是**成片总时长预设**（§2.4），不再是单段候选值 |
| `cost` | obj | `{}` | 单价与计费口径 |
| `slots` | obj | `{}` | 路线级槽值，优先级低于 `binding.slots`、高于 manifest 的 `from`/`default` |
| `bindings` | `[binding]` | `[]` | N:N 的边（§3） |
| `gaps` | `[gap]` | `[]` | 已登记的覆盖缺口（§6） |

### 2.1 `limits`（数值能力）

`unit_seconds [min,max]`（唯一时长口径 = **单段**上下限）· `smart_duration`（是否支持 `-1`）·
`ref{image,video,audio,video_total_s,audio_total_s,video_file_mb,video_fps_min,video_fps_max,audio_file_mb}` ·
`resolutions[]` · `ratios[]` · `fps` · `char_budget[min,max]` · `prompt_max_chars` ·
以及路线私有糖衣 `duration_variants` / `ref_image_variants` / `char_variants`（旧锁值分档，P2 消费）。
`lint` 要求非 `base` 包必须有 `unit_seconds`，且 `validator.args.min/max_seconds` 与之同源。

**`pack_target` 已删除**（原「段目标秒数」）：它等于 `packing.target_override ?? min(total_seconds, unit_seconds[1])`，而 `total_seconds` 是立项锁、不是路线属性——写死必然与 [locks.py:257-262](../../locks.py#L257-L262) 的 `seam_needed` 打架。要就读 §7 的派生键。数据键残留 = lint 红（§9 规则 12）。

**`limits.*` 全部是厂商天花板，不是现网有效值**：`ref.image` 现网恒 8（`reference_id_cap()`）、`resolutions` 现网只发 480P（catalog 参数档）、`ratios` 现网只锁 3 种（`locks.ASPECTS`）。读卡化之前一律按 §7.1 的表与规则处理。

### 2.2 `caps`（开关能力）

`shell`（本路线要的产出壳，与 `validator.key` 同值；**原文级壳匹配读它**）·
`subtitle_anchor unit|shot` ·
`tail_source ffmpeg_extract|return_last_frame` · `continuity{extend none|tail_hint|protocol_extend, reference_video, first_frame}` ·
`frames_vs_reference_mutex` · `render_allowed` · `deliver_prompts_only` ·
`style_lock_required` · `skeleton_gate_required`。

**`seam_gate none|single|multi` 与 `unit_is_film` 已删除**：两者都是 `(pack_id, total_seconds)` 的纯函数（§7）。原 `wan3-30` 写 `seam_gate:"multi"`，而 30 秒项目按 `seam_needed` 算 `30/30 = 1` → 段缝锁不该弹，写死即与现网冲突。残留 = lint 红（§9 规则 12）。`caps` 也不许再新增"随总时长变"的键：判据一句话——**同一个 pack 在不同 `duration_seconds` 下取值不同的，一律属派生层**。

### 2.3 `packing`（打包裁决契约）

单元划分（哪些镜头合成一段）由谁裁决、违规往哪退，是数据；**怎么判合法是程序逻辑**（四道门写在 `end/`，设计稿 [route-pack-skill-schema.md](../route-pack-skill-schema.md) §13）。

| 键 | 类型 | 缺省 | 取值域 / 语义 |
|---|---|---|---|
| `prefer` | str | 必填 | `fewest_units` \| `fill_target` \| `short_cuts`。**只做次级排序**：四道门先筛掉非法划分，`prefer` 只在合法解里挑口味（`happywan-45` = `fewest_units`「别切」，`wan3-30`/`seedance-prompts` = `fill_target`，`minih3-15` = `short_cuts`）。它**不是门**，写硬了就退化成 DP 的老毛病（设计稿 §13.9 实测） |
| `decider` | str | 必填 | `model` \| `dp`。`model` = 写稿模型只交切点（`单元N: 镜头 a-b` + `切点理由`），秒数由程序 sum；`dp` = 继续用现算法，不参与改造 |
| `fallback` | str | 必填 | `dp` \| `none`。四道门用满返修后的退路；`dp` 走现成的 `_pack_shot_durations`（[end/stages/feed_format.py:517-566](../../end/stages/feed_format.py#L517-L566)），纯函数、**不耗模型调用**。**没有 `clamp` / 静默重切这一档**：把切分失败的兜底藏进数据值就是再添一条静默降级 |
| `max_repair` | obj `{fast,refine}` | `{1, 3}` | L2 的返修轮次上限，**按端分档**，每档 `0..5` 的整数、**不得超过现网给得出额度**：`fast ≤ config/gate_policy.json` 的 `fast-stage-revise.budget.model`（现 1，超了直接 `fast-stage-error`），`refine ≤` [stage_runner.py:1352](../../end/stage_runner.py#L1352) 的 `REPAIR_LIMIT`（现 3）——**`REPAIR_LIMIT = 3` 在 Basic 是纸面数字**。写成标量就是给 Basic 一个兑现不了的预算。`minih3-15` 用 `{0,0}`：下线路线不给自动返修，直接退回分镜。它是**写作返修**预算，与渲染重试 `MAX_ATTEMPTS = 5`（[render_loop.py:131](../../end/render_loop.py#L131)）是两条账 |
| `escalate_to` | str | 必填 | `storyboard` \| `feed` \| `none`。兜底也造不出合法划分时**退回给正确的阶段**：默认 `storyboard`（拆镜权在分镜层，`_split_overlong_shots`：[storyboard_skeleton.py:97](../../Agents/workers/storyboard_skeleton.py#L97)、调用点 [:160](../../Agents/workers/storyboard_skeleton.py#L160)），不是把封装稿打回去；`none` 表示该路线不再自动推进、直接 `paused` 等人 |
| `target_override` | null \| int | `null` | 段目标秒数的人工覆写，用途是**某路线故意留余量**（例如给尾段留接缝余量）。**只能 ≤ `limits.unit_seconds[1]`**：目标不可能超过硬上限，写大了是骗模型的假额度。为空时派生层取 `min(total_seconds, unit_max)`（§7） |

校验规则（§9 规则 12、13）：

1. **每条包（含 `base`）必给 `packing`，六个键齐**（[`PACKING_KEYS`](../../pack_resolver.py)）；这六键之外不许新增——门参数是程序常量，不是路线差异。
2. 组合口径（lead 定案）：
   * `decider:"model"` + `fallback:"dp"` —— ✓ 默认：模型裁决，DP 作 L3 算术兜底。
   * `decider:"model"` + `fallback:"none"` —— ✓ **合法**：这条路线不配算术兜底，L2 用满即 **L3 直接 escalate**（走 `escalate_to`），留痕照写。代码也已允许（[pack_resolver.py 的 `_lint_packing`](../../pack_resolver.py) 只在 `decider=model` 时把 `fallback` 限在 `dp|none`）。
   * `decider:"dp"` + `fallback:"none"` —— ✓ 例外：只给不参与改造的路线（`minih3-15`）。
   * `decider:"dp"` + `fallback:"dp"` —— ✗ **红（自己兜自己）**：主路径与兜底同源，L3 永不可达，`dp_fallback` 这个留痕值成了假账（已落 `_lint_packing`，测试 `L⑦` 反向钉住）。
   * `fallback` 的取值域只有 `dp|none`：**没有 `clamp` / 静默重切这一档**——把切分失败的兜底藏进数据值，等于给静默降级再添一条路。
3. `target_override` 必须是 `null` 或正整数秒，且 **`> limits.unit_seconds[1]` 判红**（[`_lint_packing`](../../pack_resolver.py)）。
4. `packing` 不许被 binding 覆写，也不许出现在 `binding.slots` 里。
5. `inherits` 下 `packing` 逐键浅合并，子覆盖父（§4 第 2 条）；`base` 给的默认是 `{prefer: fill_target, decider: model, fallback: dp, max_repair: {fast:1, refine:3}, escalate_to: storyboard, target_override: null}`，子包通常只覆写 `prefer`。
6. 四道门（G1 时长窗 / G2 覆盖完整且顺序不变 / G3 接续手段合法 / G4 对白不跨单元）本身**不是数据**，这里无可声明项；尤其**没有**"某处不可切"与"单元内不得跨场景"这类字段——`① 末帧定格承接` 的位置是 G3 的合法答案（`action_continuous` 由 [storyboard_skeleton.py:123](../../Agents/workers/storyboard_skeleton.py#L123) 打标、[seam_ledger.py:395](../../end/seam_ledger.py#L395) 审批），设计稿 §13.5 已撤销旧口径。

### 2.4 `ui`（Basic 端渲染）

`total_presets[int]` = **成片总时长预设**（立项时 `locks.duration_seconds` 的候选档位），**不是单段上限**；`ref_slots{image,video,audio}` · `price_hint` · `badge`。

* 旧字段 `duration_presets`（单段候选秒数）**已删除**——它把"选路线"和"选段长"混成一个控件，且段长该由派生层给。现网前端的三个时长按钮（10/30/60）本来就是总片长（`front/app.js:1434-1438` 的 `DURATION_PRESETS`），改名只是把名字对上语义。
* **不设上界，也不要求包含 `unit_max`**：300 秒的预设合法（5 分钟片子就是要它）。判据只有两条——不是正整数、或小于 `limits.unit_seconds[0]` → **红**（一段都装不下）；大于 `limits.unit_seconds[1]` → **只 hint**，含义是"选这档必然多段"（红 [`_lint_limits`](../../pack_resolver.py)，hint 在 `lint_hints` [`lint_hints`](../../pack_resolver.py)）。

## 3. binding（边）

| 字段 | 类型 | 缺省 | 语义 |
|---|---|---|---|
| `skill` | str | 必填* | 技能门目录名（`SKILL_ROOT/<skill>/`）。*仅 overlay 专属边可省略（修订 2：adapter 不是门） |
| `files` | `[str]` | **不写 = 该门 manifest 的全部原文** | 条目含 `/` 或以 `.md` 结尾 → 字面相对路径（P0 写法，裸 = `roots.suite`，跨根写 `@root/…`，见 §1.1）；否则按 `SKILL.json.files` 的键解析。`[]` = 只出 overlay |
| `overlay` | `[str]` | `[]` | 路线专属补充原文（路径形状同 §1.1：裸 = suite，跨根 = `@host/…`），不属于任何门，不参与壳匹配（但按路径反查继承 `shells` 标注） |
| `mode` | `append\|prepend\|replace\|skip` | `append` | 见 §4 |
| `when` | obj | 全轴生效 | 轴谓词；值可为标量（eq）或数组（命中即真）；未知轴 → `PackError`；轴值拼错 → lint 红 |
| `order` | int | 0 | 装配序，小者先；同 `order` 时父包在前、子包在后 |
| `slots` | obj | `{}` | 该边对该门的槽覆写，**最高优先级** |

**一门多边（这是语义，不是妥协）**：`binding` 是**挂载片段**，不是"每个门一条"。同一个 `skill` 可以在同一
`task`/`stage` 下出现多条边，相互次序由 `order` 决定。**顺序有语义**：现网 [`_cohort_engine`](../../AI/skills/registry.py#L647-L652)
按路径前缀给原文分调用批次（`host/` 与门名决定 cohort），清单顺序也决定提示词里段落的先后。所以**等价验收的标准是逐位相等（list），不是集合相等**。
落地样本：`registry.SCRIPT_FILES:416-420` 的顺序是 `formal-script → dialogue-naturalization → **dialogue-doctor-7d** → roundtable-review`，
`short-drama-director` 那份**夹在** `sd-script-engine` 两条之间——base 因此把它拆成三条边（`order` 82 / 83 / 84，同门出现两次）。
**反面案例**：若坚持"一门一边"而把 `script` 退化成集合比较，`dialogue-doctor-7d` 就会落到 `roundtable-review` 之后，
"对话医生"那段从**台词拟人化之前**变成**之后**——装配语义变了，而 lint 与集合断言**都不会红**。这就是为什么比较必须写成 list。

轴取值域：`stage ∈ P0..P5`、`track ∈ 1..4`、`source ∈ 1..4`、`combat ∈ none|R1|R2|R3`、
`previs ∈ bool`、`client ∈ basic|pro|mini`、`task ∈ lock|script|board|route|asset|storyboard|feed|qc`。
`task` 缺省由 stage 反推（P2→asset、P3→storyboard、P4→feed、P5→qc；P0/P1 无 task），
非 stage 任务（`lock`/`script`/`board`/`route`）必须显式传 `task=`。

**`task` 命中纪律（硬规则，理由见设计稿 §11 第 23 条）**：带 `when:{task:…}` 的边不得被 stage 装配命中，
且两种装配模式在 resolver 里**互斥**（判据 [`STAGELESS_TASKS`](../../pack_resolver.py) = `lock|script|board|route`）：

* **stage 装配**（给了 `stage`）：走阶段/轴边；`when:{task:…}` 的边只在显式 `task=` 相等时命中，
  所以不带 `task` 的 stage 调用装不出任何清单原文（实测 `resolve_files(pack, task="lock")` 与
  `resolve_files(pack, stage="P4")` **交集为空**，5 条包全中）。
* **task-only**（只给 `task` 且它 ∈ `STAGELESS_TASKS`、不给 `stage`）：**任何带 stage 谓词的边都不命中**，
  连没写 `stage` 的"全 stage 边"也不给（判点：装配时跳过 `when` 里没有 `task` 的边）——装出来的就是那张静态清单本身。
* 两个都显式给（`stage="P0", task="lock"`）= **混合装配**，现网没有这种形态，P1 接线不许用；写测试也别拿它当等价对象。
* 两个都不给 → 落 `P3`：这是**历史兼容位**（对齐 `slice_context.py:107` 的 `.get(..., P3)` 兜底），
  **P1 接线后应移除**，调用方一律显式写 `stage=` 或 `task=`。

lint 侧还欠两条红（§9 规则 20，**待落**）：`when.task` 取 `asset|storyboard|feed|qc`（该边会与 stage 反推值同真）
→ 红；同一条 `when` 里 `stage` 与 `task` 并存 → 红。**现状 0 条违规**：base 现有 7 条 task 边
（lock×2、script×3、board×1、route×1），全部不带 `stage`。

## 4. 装配语义

1. 沿 `inherits` 链取有效 bindings（父在前），按 `(order, 继承深度, 声明序)` 稳定排序。
2. `limits/caps/packing/ui/validator/slots/cost/protocol` **浅合并**，子覆盖父；`status/clients/version/alias_of/tier` 取子声明值。
3. 逐边求 `when(axes)`，命中才参与装配。
4. `mode`：`append` 追加；`prepend` 插入到「已 prepend 组」之后（多条 prepend 保持声明序，整体在清单最前）；
   `replace` **先丢弃同 stage 已装配项**再追加；`skip` 撤掉该门已装配项且不新增（显式下线）。
5. 展平 → 按路径去重保序（首次出现的位置胜出）。**同一门的多条边按 `order` 交错后的先后，就是清单的先后**（§3「一门多边」）：这一步只去掉**重复引用**，不重排、不按门归组。
6. `requires` 求值（§5.2）；`status=base` 跳过并记 lint 提示。
7. 槽渲染（§5.3）。

`stage` 不在 `P0..P5` 时按现状口径落 `P3`（对齐 `slice_context.py:107` 的 `.get(..., STAGE_FILES["P3"])`）。

## 5. manifest 侧（`AI/skills/**/SKILL.json`，由技能作者维护，P0 不属本包文件）

### 5.1 `files` 两种形态

```jsonc
"files": {
  "core":    "sd-real-engine/SKILL.md",                                   // 字符串 = 壳中立
  "render":  { "path": "sd-real-engine/references/render-adapters.md",
               "shells": ["seedance7"] }                                  // 壳专属原文
}
```

`resolve_files()` 两种形态都返回纯路径；**只有原文级 `shells` 参与判缺**，
门级 `provides.shells` 仅描述（缺失/`[]`/与文件级不一致都不报错）。

### 5.2 `requires`（谓词复用 `end/gate_policy.py` 词汇）

`eq` / `in` / `gt` / `gte` / `lt` / `lte` / `exists` / `not`；未知 op fail closed。
事实名解析顺序：`limits.*` / `caps.*` / `slots.*` / `validator.*` 的点路径 → 展平别名
（`unit_seconds[1]` → `unit_max_seconds`，`unit_seconds[0]` → `unit_min_seconds`，
`ref.image|video|audio` → `ref_image_max|ref_video_max|ref_audio_max`）→ `smart_duration`、
`shell`（= `caps.shell` 或 `validator.key`）。事实名完全取不到 → `PackError`（不静默降级）。
**派生键不是数据键，但是合法事实名**：`seam_gate` / `unit_is_film` / `pack_target` / `min_units` / `tail_seconds` / `unit_min` / `unit_max` / `smart_duration` 由 `derive_pack_facts` 现算后挂进合并态的 `facts` 命名空间（[`_pack_facts`](../../pack_resolver.py)），所以 `requires` 与 `slots[*].from` 可以写 `facts.seam_gate` 或裸别名 `seam_gate`；被删掉的旧数据路径 `caps.seam_gate` 也因此自动兜到派生值，`_lookup` 里没有特例分支。**反过来不行**：把这四个名字当**数据**写进 `caps`/`limits`/`ui`/`slots` = 红（§9 规则 12）。

### 5.3 槽优先级

`binding.slots` > `pack.slots` > `manifest.slots[k].from`（真解析，点路径 + 下标）
> `manifest.slots[k].default` > `PackError`。
`pack.slots[k]` 与该门 `from` 同时存在且不同值 → lint 红（数值单源失守）。

## 6. `gaps`（已登记的覆盖缺口）

```jsonc
"gaps": [{ "skill": "sd-qc-engine",                                       // 必须 == file 的路径首段
           "file": "sd-qc-engine/references/machine-check-manual.md",     // 必填：原文级粒度
           "stage": "P5",                                               // 标量 | 数组 | 省略 = 全阶段
           "kind": "shell_uncovered",
           "note": "万相稿当前无机检判据：end/gates.py:243-246 噪声分支后直接 return 0；P0 保持等价挂载，缺口待补" }]
```

**主键是 `(pack, stage, file)`**（lead 定契约，P0 实施时因含糊导致测试三种写法才归零）：

- `skill` 只作可读性，**必须等于 `file` 首段**；不符或缺失 → `lint` 红（`gaps.skill=… 与 gaps.file 的归属门 … 不符` / `gaps 缺 skill 或 file`）。写错门名会"登记了却没消缺口"，看起来绿、实际静默，所以判红而不是忽略。
- `file` 不允许 `*` 或省略：那等于把原文级粒度退回门级，正是 P0 造成 42 条误报的老路。
- 归属门的判定与"哪条边挂上来的"无关：overlay 边不带 skill，但 `wan-adapter.md` 的归属永远是 `short-drama-director`（路径首段）。

- 未登记的原文级壳不匹配 → `lint()` 报 `shell_gap` 红。
- 已登记 → 不算失败，进 `docs/schema/pack-skill-index.md` §4 表与 `gap_report()["registered"]`。
- 登记了但当前没命中（如 manifest 尚未补 `shells` 标注）→ 只进 `lint_hints()`，不判红。

## 7. 派生层：`derive_pack_facts(pack_id, total_seconds)`

**这一节是字段清单，不是可选说明。** `caps`/`limits`/`ui` 里删掉的派生量在这里重新有名字；不写下来，下一个人还会往 pack 里塞常量（§0 不变式 6）。实现是解析器里的 [`_facts_of`](../../pack_resolver.py)，**键固定 8 个、顺序稳定**。

纯函数，住在 `pack_resolver.py`（仓库根），与其它入口同样**零项目依赖**：只接 `(pack_id, total_seconds)`，**不接 locks 对象**——接了就把 `end`/root 依赖灌进解析器。

| 输出键 | 类型 | 算法 | 取代的原 pack 字段 |
|---|---|---|---|
| `unit_min` | int\|null | 透传 `limits.unit_seconds[0]` | —（让调用方少读一次包） |
| `unit_max` | int\|null | 透传 `limits.unit_seconds[1]` | — |
| `smart_duration` | bool | 透传 `limits.smart_duration`（是否支持 `-1`） | — |
| `pack_target` | int\|null | `packing.target_override` 优先；否则 `min(total_seconds, unit_max)`；两者皆无才 `unit_max` | `limits.pack_target` |
| `unit_is_film` | bool | `total ≤ unit_max`；无 total → `False` | `caps.unit_is_film` |
| `seam_gate` | `none\|single\|multi\|unknown` | `total ≤ unit_max → none`，更长 → `multi`，无 total → `unknown` | `caps.seam_gate` |
| `min_units` | int\|null | `ceil(total / unit_max)`；无 total → `null` | —（原来无处可查） |
| `tail_seconds` | int\|null | `min_units ∈ {null,1}` → `null`；`total % unit_max == 0` → `unit_max`（整除时尾段是满段）；否则 `total − unit_max × (min_units − 1)` | —（原来散在 [end/render/prompts.py:385-391](../../end/render/prompts.py#L385-L391) 的裸 30/15 决策树里） |

三个实例（`tail_seconds`）：`happywan-45 @ 60 → 15`；`happywan-45 @ 90 → 45`（45+45，整除 → 满段）；`wan3-30 @ 95 → 5`（30+30+30+5，尾段短到该重排——如实写出来，别把数字改成好看）。

四条约束：

1. **`total_seconds` 缺失或 ≤ 0 照常返回，不抛 `PackError`**（D3）。凡依赖总时长的项都给保守值：`seam_gate="unknown"`、`unit_is_film=False`、`min_units=null`、`tail_seconds=null`，`pack_target` 落 `unit_max`。理由：`lint()` 与 `render_index()` 必须在**没有项目上下文**时也能渲染能力卡——lint 的抽样就是 `total ∈ {None, 45, 60}`（`CARD_SAMPLE_TOTALS`，[`CARD_SAMPLE_TOTALS`](../../pack_resolver.py)），在这儿抛错等于把数据自检整块炸掉。真正需要精确 total 的是 P2 的写稿调用，那时它必然来自已锁的 `locks.duration_seconds`（[locks.py:460-466](../../locks.py#L460-L466)）。
2. **`pack_target` 不许直接取 `unit_max`**：30 秒的片子在 45 上限的路线上目标段长就是 30。取 45 会让"装满"去诱导模型给一支 30 秒的片子注水——那正是本轮要消灭的 DP 病灶（设计稿 §13.9 实测）。`target_override` 是人工留余量用的，且只能收紧不能放宽（§2.3）。
3. `seam_gate` 的 `single` 是当前派生不出的历史保留值：现网只有"弹 / 不弹"两态，答案本身是多选（`kind:"multi"`，[locks.py:467-473](../../locks.py#L467-L473)）。判据与 [locks.py:257-262](../../locks.py#L257-L262) 的 `seam_needed` 同式（`total / segment_limit > 1`）——30 秒项目算 `30/30 = 1`，**不弹段缝锁**，所以 `wan3-30` 原先写死的 `"multi"` 是错的。
4. 派生层是**只读**的：任何写 `locks.json` / `run_state` 的代码不许把派生值回灌进 pack 或锁里，否则"派生量残留"这条 lint 白判。槽表**只转发 `seam_gate` 一个键**（[`DERIVED_SLOT_NAMES`](../../pack_resolver.py)）——形状一改，现网读槽的代码就得猜哪些键是新来的。

`render_capability_card(pack_id, total_seconds, stage)` 返回一段事实文本（设计稿 [§13.7](../route-pack-skill-schema.md)），数字**只来自三处**：`limits`、`derive_pack_facts`、`packing`（见 [`render_capability_card`](../../pack_resolver.py) 的自述）——**不是从 `resolve_slots` 取**，后者只是写作侧的转发口。从 P1 剧本阶段起注入 P1/P2/P3/P4；产物里出现模型名或未渲染的 `{{...}}` → lint 红（§9 规则 14）。

### 7.1 厂商天花板 vs 现网有效值（读卡前必读）

**`limits.*` 一律按"厂商天花板"读，不是"现网能拿到的值"。** 三个已核实的落差：

| 字段 | pack 里的天花板 | 现网有效值 | 有效值出处 | 接线前置 |
|---|---|---|---|---|
| `ref.image` | `happywan-45` = **50**（其余包 9） | **恒 8**，与 pack 无关 | `reference_id_cap() = min(MAX_SHOT_REFERENCES=8, H3_MAX_REFERENCE_IMAGES=9)`（[seam_ledger.py:294-298](../../end/seam_ledger.py#L294-L298)、[workflow_from_spec.py:13](../../end/workflow_from_spec.py#L13)、[seam_ledger.py:22](../../end/seam_ledger.py#L22)）；一次上传同样限 8 张（[end/intake.py:12](../../end/intake.py#L12)、[end/asset_io.py:241-242](../../end/asset_io.py#L241-L242)、[front/app.js:70](../../front/app.js#L70)） | 素材链路整条改造：一次上传限 8 张、音频无发布通道、外链时效与进程间体积墙（见下方三堵墙）；顺序见 [p2-packing-migration.md §9 R11](../p2-packing-migration.md) |
| `resolutions` | `["480P","720P","1080P"]`（happywan-45、wan3-30） | **480P**：真正发出去的是参数档，不是 `limits` | `profiles.preview.resolution` / `profiles.generate.resolution` 都是 `480P`（[config/video_catalog.json:47](../../config/video_catalog.json#L47)、[:50](../../config/video_catalog.json#L50)），`minimax` 档才是 `768P`（[:53](../../config/video_catalog.json#L53)） | 要么改 profile，要么把 profile 也读卡化；卡上写"支持 1080P"是厂商事实，不是我们能交付的 |
| `ratios` | happywan-45 列 **7** 个（含 `4:3`/`1:1`/`3:4`），wan3-30 也多了个 `1:1` | **3 种**：`16:9`/`9:16`/`21:9` | [locks.py:11](../../locks.py#L11) `ASPECTS`，立项就只让锁这三种（[:453-458](../../locks.py#L453-L458)），别的画幅根本进不了流程 | 扩 `ASPECTS` 与前端画幅控件；在此之前**卡上不许出现 `4:3`/`1:1`/`3:4`**——模型会照着它写分镜 |

`minih3-15.resolutions = ["768P"]` 要如实注明：那是 OmniRef 的**标签档**，不是 768p 像素档——不传宽高时 `16:9` 实际画成 `832×480`（[README.md:55](../../README.md#L55)）。这条正好说明"厂商天花板"不能望文生义：字段值可能是能力上限、可能是标签、也可能是菜单项，读法各不相同。

同一类毛病还有三处，先记在这里，别等到接线时才发现是空字段：

- **`ref.audio`（happywan-45 = 10、wan3-30 = 5）现网有效值是 0**：素材库的后缀白名单只有图片与视频（[end/image_store/store.py:17-18](../../end/image_store/store.py#L17-L18)），**没有音频发布通道**——卡上的音频条数是厂商说法，写进提示词只会让模型引用一个落不了地的素材位。
- **`limits.fps`（24 / 30）与 `limits.poll_interval_s` / `result_url_ttl_h` 在提交链路里没有消费点**：真正发出去的参数档只有 `resolution`（外加 `watermark`/`preset`），见 [config/video_catalog.json:45](../../config/video_catalog.json#L45) 的 `_comment` 与各 profile 的键集。它们目前只是文档值。
- **`ratios` 这一列不能整列照抄**：`16:9`/`9:16`/`21:9` 走 [locks.ASPECTS](../../locks.py#L11)，`adaptive` **不在 ASPECTS 里但确实在用**（带图时客户端把画幅写成 `adaptive`，[config/video_catalog.json:45](../../config/video_catalog.json#L45) 的 `_comment`），其余（`4:3`/`1:1`/`3:4`）是纯厂商菜单。

**统一规则**：`limits.*` 按厂商天花板读，**有效值 = `min(天花板, 现网约束)`**。把卡值直接接进行为之前，必须先改造对应链路；**一次只接一个字段，并补对偶测试**（"卡说 X、行为给 Y"要能被测出来，而不是靠人肉对账）。

`ref.image` 从 8 抬到 50 之前，先把**三堵并存的体积墙**分清楚，别拿其中一堵去论证另一堵可以绕过：

| # | 墙 | 数值 | 位置 |
|---|---|---|---|
| 1 | 单张素材图 | **8 MiB** | [end/server.py:149](../../end/server.py#L149) `MAX_ASSET_IMAGE_BYTES` |
| 2 | 立项/带素材的 **Web RPC** 体积 | ≈**93 MB**（`MAX_CREATE_BYTES = 8 张 × 8 MiB + 1 MB` 再 base64 放大） | [end/server.py:150-152](../../end/server.py#L150-L152)——按"一次 8 张"设计出来的预算 |
| 3 | **End→Agents→AI 的进程间 JSON-RPC 体** | **8 MB，超限直接 413** | [Agents/server.py:18](../../Agents/server.py#L18) + 判点 `:91-93`、[AI/server.py:14](../../AI/server.py#L14) + 判点 `:89-91` |

第 3 堵是关键：它是"把参考素材改成 base64 内联"这条路**唯一的硬墙**——70 个素材位哪怕每条 100 KB，base64 后 ~9 MB，**第一跳（End→Agents）就被 413 拒掉**，外层那 93 MB 根本用不上。

**可执行结论**：**素材只能走外链 URL**（`store.save` 返回的 presign 地址）。`ref.image` 抬到 50 之前要改的是「一次上传 8 张」这条业务墙（[end/intake.py:12](../../end/intake.py#L12)、[end/asset_io.py:241-242](../../end/asset_io.py#L241-L242)、[front/app.js:70](../../front/app.js#L70)、[end/seam_ledger.py:294-298](../../end/seam_ledger.py#L294-L298)）与**外链时效**（presign 默认 4h，[end/image_store/store.py:944-951](../../end/image_store/store.py#L944-L951)；提交 POST 不重试），**不是 pack 里的数字，更不是把 base64 塞进 8 MB 的进程间通道**。素材当前还是**串行逐张落库**（`for … files` 每张一次 `store.save`，[end/asset_io.py:246-248](../../end/asset_io.py#L246-L248)），条数一抬就是线性放大的提交耗时。

**运行时留痕命名以本文档为准**：`run_state.packing = { source, repairs_used, reason }`，`source ∈ {model, dp_fallback}`，`reason` 写清红在哪道门、哪一刀。这三键是 L3 三处留痕的第一处（看板/交付页与回传契约读同一份），迁移文档已按此对齐。

## 8. 公开 API（`pack_resolver.py`（仓库根），签名冻结）

| 函数 | 返回 | 备注 |
|---|---|---|
| `load_packs(path=None)` | dict | `{"_comment", "version", "packs"}` |
| `pack_index(path=None)` | dict | `{pack_id: 声明态 pack}`；重复 id → `PackError` |
| `load_manifests(root=None)` | dict | `{skill_id: manifest}`，缺文件跳过 |
| `resolve_pack(pack_id, path=None)` | `RuntimePack` | 继承已合并；字段 `id,version,status,clients,tier,limits,caps,packing,protocol,validator,ui,cost,bindings,digest,gaps,facts`（`facts` = 无 total 时的派生态，§7） |
| `resolve_files(pack_id, stage=None, track="1", source="1", combat="none", previs=False, client="pro", path=None, task=None)` | `[str]` | 去重保序，返回**数据里的规范形原样**（`@host/意图分析.md`；裸 = `roots.suite`），**不展平**。`stage` 缺省已从 `"P4"` 改为 **`None`**（task-only 装配必需）：① 给 `stage` → **stage 装配**（按 stage 反推 task：P2→asset、P3→storyboard、P4→feed、P5→qc）；② 只给 `task ∈ lock\|script\|board\|route` → **task-only**，任何 stage 谓词边都不出现（等价 `registry.suite_files` 的四条非 stage 路径）；③ 都不给 → 落 **P3**，历史兼容位、P1 接线后应移除。判据见 §3 命中纪律 |
| `to_suite_refs(paths)` | `[str]` | 规范形 → **现网 `_suite_path()` 能直接吃的形态**：`@host/x.md`→`host/x.md`、`@suite/x.md`→`x.md`、裸路径与遗留 `host/x.md` 原样、其它根**原样带前缀返回（不猜）**。**接 registry 必须走这一步**，别改 `resolve_files` 的返回形态 |
| `to_display_refs(paths)` | `[str]` | 引用 → 仓内相对路径（`AI/skills/…`），给人看、给反查索引渲染；坏形态原样返回，不参与装配判定 |
| `resolve_slots(pack_id, stage="P4", path=None, task=None)` | dict | 见 §5.3；派生值里**只有 `seam_gate` 进槽表**（§7 约束 4）。**不对称要记**：本函数与 `render_capability_card` 的 `stage` 缺省**仍是 `"P4"`**（只有 `resolve_files` 改成了 `None`），P1 接线时槽表调用方一律显式传 `stage=` |
| `derive_pack_facts(pack_id, total_seconds=None, path=None)` | dict | §7 的 **8 个键**，顺序稳定；`total_seconds` 缺失/≤0 **不抛**，依赖总时长的项给保守值 |
| `render_capability_card(pack_id, total_seconds=None, stage="P4", path=None)` | str | 数字只来自 `limits` + `derive_pack_facts` + `packing`；无模型名、无残留占位符、缺 total 时相关句子整条不写 |
| `pack_for_locks(locks)` | str | 旧锁值 → pack id（走 `alias_of`，可传 dict 的 `route.pack`/`pack`/`model`）。**给数请走 locks 侧的对偶入口 `locks.route_unit_max(pack_id_or_lock, total_seconds)`**：它接同一个身份（pack id 与旧锁值平级、`route.pack` 优先），返回该路线该总时长下的有效单段上限，认不出路线给 `0`（不拿兜底常数冒充路线上限）；`end/stage_runner.effective_unit_max` 只读它 |
| `reverse_index(path=None)` | dict | `{skill_id: [pack_id,...]}`，含继承来的边 |
| `lint(path=None)` | `[str]` | 空 = 通过；额外 kwarg：`check_catalog`（**默认 `True`** = catalog 互校在默认口径里就查，`False` 只留给 catalog 不在盘上的打包形态；§9 规则 11）、`index_check` |
| `render_index(path=None)` | str | `docs/schema/pack-skill-index.md` 全文 |
| `digest(pack)` | str | `sha256(version+bindings+limits+caps)`，`sort_keys` 规范化；`_` 前缀键剔除（[`digest`](../../pack_resolver.py)）。**已知口子：`packing` 不在 digest 输入里**——改裁决契约不翻摘要，而 `locks.json.route.digest` 是快照复现的抓手（设计稿 §6），要么把 `packing` 并入摘要输入，要么在 §6 说明"digest 不复现裁决口径"；现状是前者未做、也无人写明，别当它不存在 |
| `gap_report(path=None)` / `lint_hints(path=None)` | dict / list | 缺口与提示，不进 lint 失败清单 |

### 8.1 P1 追加：路径根 API（语法见 §1.1，红项见 §9 规则 18/19）

| 名字 | 返回 | 备注 |
|---|---|---|
| `ROOTS` | dict | `{根键: 目录}` → 绝对 `Path`。config 的 `roots` 覆盖内置值；**内置三根 = `AI/skills/registry.py:9-11` 的 `SUITE`/`HOST`/`SKILLS`**。整块缺失或某项形状坏 → 回落内置（**不抛**，根表在导入期求值，一颗坏数据不该带崩整个解析器），形状问题由 `lint()` 的 roots 段点名；`suite` 恒在（裸路径必须有落点）。值按**仓库根**拼绝对路径 |
| `split_ref(ref)` | `(root_name, rel)` | 纯语法切分、**不查根表**（查表在 `ref_path`）。`@<root>/<rel>` → 该根；裸 `host/…` → `("host", "…")` 遗留别名；其余裸路径 → `("suite", rel)`。未知根名在**这一步之后**才报（`ref_path` 查不到根 → `PackError`）；绝对路径 / `..` 逃逸 / `@/x` 空根名 / `@host` 无斜杠 / 空串 → `PackError`（§1.1 规则 2/4） |
| `ref_path(ref)` | `Path` | 按根拼成盘上路径。**只用于读盘与查存在性**，绝不当作 `resolve_files()` 的返回元素，也不直接喂给现网——`_suite_path` 吃的是 `host/X.md` 这种字面量，翻译走 `to_suite_refs()`（§1.1、§8） |
| `STAGELESS_TASKS` | tuple | `("lock","script","board","route")`：task-only 装配的判据，正是 `registry.suite_files()` 里那四条**直接返回静态清单、完全不走 stage** 的分支（`asset\|storyboard\|feed\|qc` 才反推 stage）。改这张表等于改"哪些任务不带阶段"，与现网同步 |
| `ref_exists(ref)` | bool | 存在性判点：非法形 / 未知根 / 缺文件一律 **`False` 而不是抛**，这样拼错的根名会显示成一条"原文悬空"、不会打断整轮 `lint()`。`lint()` 的悬空判点已改走它（连同 `ref_text` 读盘）——**别退回 `SKILL_ROOT / rel` 拼盘**，那样 `@host/…` 会重新被误报悬空（§9 规则 18） |
| `ref_text(ref)` | str\|None | 按根读原文（裸 = `roots.suite`，`@host/…` = `roots.host`）。`lint()` 的槽占位符扫描与反查索引的存在性列都走它，所以 `@host/意图分析.md` 里的正文也参与 `{{...}}` 校验（§9 规则 9） |
| `SKILL_ROOT` | `Path` | **保留不动**（向后兼容）：恒等于 `ROOTS["suite"]`。本文其余地方"相对 `SKILL_ROOT`"的说法全部照旧成立 |

## 9. lint 清单（当前实现）

1. pack 字段合法性：`id` 唯一、`version` 整数、`status` 取值域、`clients` 取值域、非 `base` 才有 `status=base` 限制。
2. `inherits` 目标存在、不成环；`alias_of` 目标存在、不指向 `deprecated`。
3. `binding.skill` 是真实门目录；`files` 键在 manifest 里存在；字面路径属于该门 `manifest.files`；原文/overlay 路径不悬空。
4. `when` 的轴名与轴值都在取值域内（拼错 = 静默不命中，故判红）。
5. `mode` 合法、`order` 为整数。
6. `ui.ref_slots ≤ limits.ref`；`validator.args.min/max_seconds` 与 `unit_seconds` 同源。（原 `ui.duration_presets ⊆ limits.unit_seconds` 随字段删除作废，新判据见 13。）
7. 每个 `stage` 都装得出非空清单；`requires` 与槽渲染不抛（`base` 除外）。
8. 原文级壳缺口必须登记（§6）。
9. md 正文的 `{{slot}}` 占位符都要有槽来源（P0 实测 0 处命中）。
10. `docs/schema/pack-skill-index.md` 与数据一致（过期即红）。
11. **`check_catalog` 默认 `True`（P3 起不再"可选开"）**：逐包校四条键——`protocol.platform` ∈ `catalog.platforms`、`protocol.model` ∈ `catalog.models`、该 model 的 `duration_min/max` 与包 `limits.unit_seconds` **同源**（`[0]↔duration_min`、`[1]↔duration_max`）、`protocol.profiles.*` 的每个档名 ∈ `catalog.profiles`。这一条是"只改一边"老病的唯一闸口：只改 catalog → 包还按旧上界打包（45 被拆成 30+15），只改包 → 提交被 API 拒。判点 [`_lint_catalog`](../../pack_resolver.py)。**`check_catalog=False` 是留给"catalog 不在盘上"的打包形态的显式逃生门**（不是默认）：默认口径下 catalog 缺失 = 一条红项 `缺 config/video_catalog.json`，绝不静默放行。真实数据现状：默认口径 0 红（`bailian` / `happywan-prime` / `preview-480` / `generate-720` 已注册），反向证据（删任一条键必须逐条点名）钉在 `tests/test_p3_packid.py::LintCatalogByDefaultTest`。
12. **派生量残留 = 红**：**数据键** `caps.seam_gate`、`caps.unit_is_film`、`limits.pack_target`、`ui.duration_presets` 出现即红（[`REMOVED_DERIVED_FIELDS`](../../pack_resolver.py)），扫 pack 正文与 `pack.slots`。唯一的产地是 `derive_pack_facts`（§7）。**引用不算残留**：`requires` / `slots[*].from` 写 `facts.seam_gate` 或裸别名 `seam_gate` 是正路（§5.2）。
13. **`packing` 契约**（§2.3）：每条包（含 `base`）必给该块、**六个键齐**（`prefer`/`decider`/`fallback`/`max_repair`/`escalate_to`/`target_override`）；`prefer ∈ {fewest_units, fill_target, short_cuts}`、`decider ∈ {model, dp}`、`fallback ∈ {dp, none}`、`escalate_to ∈ {storyboard, feed, none}`，越枚举红；`decider=model` 时 `fallback` 越域红（`none` 合法 = 无算术兜底、L3 直接 escalate）；`max_repair` 必须是 `{fast, refine}` 两个 `0..5` 的整数，`fast > fast-stage-revise.budget.model`（现 1）或 `refine > REPAIR_LIMIT`（现 3）红（"不得超过"，不是"必须等于"）。**`dp + dp` 红（自己兜自己）与 `decider=model` 但 `caps.frames_vs_reference_mutex ≠ true` 红（互斥是客户端全局硬拒，见 [AI/qwen_api/video.py:347-348](../../AI/qwen_api/video.py#L347-L348)）均已落 `_lint_packing`**，由测试 `L⑦`/`L⑧` 反向钉住（§2.3 规则 2）。
14. **能力卡自检**：每条**可选**包 × `total ∈ {None, 45, 60}` 渲染一遍（[`_lint_capability_cards`](../../pack_resolver.py)），产物含模型名（沿用设计稿 §8 规则 7 的禁词表）或残留 `{{` / `}}` 即红；**渲染抛 `PackError` 同样红**——卡必须在无项目上下文下渲染得出，所以 `derive_pack_facts` 对缺 total 的情形是**返回保守值而不是抛错**（§7 约束 1），不许把渲染路径炸掉。
15. hint 而非红：`ui.total_presets` 里大于 `limits.unit_seconds[1]` 的档位（"选这档必然多段"）。红的是非正整数与小于 `limits.unit_seconds[0]` 的档位；**不设上界、不要求含 `unit_max`**（§2.4）。
16. **`packing.target_override` 只能收紧**：`> limits.unit_seconds[1]` → **红**（段目标不可能超过硬上限，写出来是给模型许假额度）；非 `null` 时必须是正整数秒（[`_lint_packing`](../../pack_resolver.py)）。
17. **`stale_number` 与红项同表返回**：装配正文里写死的数字与本包 `limits` 打架即进 `lint()` 结果（条目由 `stale_number_items` / `stale_number_lines` 生成）。当前 124 条全部来自这一项（happywan-45 35 / seedance-prompts 45 / wan3-30 25 / minih3-15 19，涉及 67 个包×原文），结构性红项 0；测试侧目前显式过滤它（`tests/test_route_packs.py:489`）。它是设计稿 §13.7 的**待删除冲突文案清单**，清零 = P2.5 准入门 = 不再需要过滤。
18. **路径根：未知根与逃逸 → 红**（语法见 §1.1；**已落**，判点见 [`roots_problems`](../../pack_resolver.py) 与 [`split_ref`](../../pack_resolver.py)）。`roots` 表形状：某项非字符串/空、含 `..`、写绝对路径、指向不存在的目录、默认根 `suite` 漂离 `SKILL_ROOT` → 红（表坏时解析期只静默丢掉那一项并回落内置，只有这里能点名，否则现象是"凭空悬空"）。引用形状：未知根（`@docs/x.md`）、`@/x.md`（空根名）、`@host`（无斜杠）、绝对路径、含 `..` → `PackError`，逐包装配时收成红项。规则 3 的"原文悬空"判点已改走 `ref_exists`/`ref_text`，**不许退回 `SKILL_ROOT / rel` 拼盘**（退回即把 `@host/意图分析.md` 误报悬空）。
19. **裸 `host/…` 遗留别名 → hint，不是红**（**已落**，在 [`lint_hints`](../../pack_resolver.py) 的 legacy 段）。别名与 `@host/…` 等价（§1.1 规则 3），为的是让 `LOCK_FILES` 转录后还能逐条对照现状；hint 叫新边改规范形、便于以后把别名整块删掉。**红的是**别名之外的裸跨根（如裸 `short-drama-director/host/…`——那是相对 suite 的另一个目录，见 §1.1 的同名目录警告）。
20. **`task` 命中纪律 → 红**（**lint 待落**，理由见设计稿 §11 第 23 条）：`when.task` 的取值落在 stage 可反推的四个名字 `asset|storyboard|feed|qc` 里 → 红；同一条 `when` 里 `stage` 与 `task` 并存 → 红（两个轴指同一维度）。**结构性互斥已落**（task-only 装配跳过不带 `task` 的边，判据 `STAGELESS_TASKS`，见 §3），这两条红是防"数据写歪后静默失效"的第二道。**现状 0 条违规**（base 7 条 task 边全不带 `stage`），可以直接开红。测试侧对偶断言（stage 装配结果不含 task 边原文；`to_suite_refs(resolve_files(pack, task=X))` **逐条等于**对应静态清单——是 list 比较不是 set 比较）见设计稿 §11 第 23、24 条。

## 10. P1 转录（数据已落）

`registry.suite_files`（`AI/skills/registry.py:559`）的三张静态清单 + route 那条，已落成 base 的 **7 条 `task` 边**：
`route` 1 条（order 75）、`lock` 2 条（80 = `@host/` overlay 边、81 = `sd-decision-engine`）、`script` 3 条
（82 `sd-script-engine` / 83 `short-drama-director` / 84 `sd-script-engine`）、`board` 1 条（85）。
LOCK 6 / SCRIPT 4 / BOARD 1 **逐位复现**——`script` 之所以是三条边，是因为 `dialogue-doctor-7d` 夹在
`sd-script-engine` 两条之间（§3「一门多边」）。

**路径归属已定案（§1.1）**：host 两份稿在 config 里写 `@host/意图分析.md`；`resolve_files()` 出清单是**规范形**，
接 registry 时经 `to_suite_refs()` 翻成现网的 `host/…`（§8）；裸 `host/…` 只作遗留别名（§9 规则 19 的 hint）。
`host/成稿.md` 不在 `LOCK_FILES`、只被 chat 侧的 `template_files` 用，因此**不进边表**——现状事实，不是漏挂
（设计稿 §11 第 22 条）。转录守 §3 与 §9 规则 20 的 `task` 命中纪律。

**等价实测**（详述见设计稿 §12.1）：4 包 × 4 task = **16 次比对逐位相等**（本文复验把 `base` 也算进去，5×4=20 次同样逐位相等）；
stage 侧 **768 轴组合**（6 stage × 4 track × 4 source × 4 combat × 2 previs）**集合与顺序双 0 差异**；task 装配里没有任何
stage 边原文混入（`resolve_files(pack, task="lock")` 与 `resolve_files(pack, stage="P4")` 交集为空）。
`roots` 表落在 `config/route_packs.json:4-9`，反查索引的 §0（roots）与 §3（引用列）随之重跑；`lint()` 结构性红 0
（`stale_number` 那 124 条是待删文案清单，另算，见 §9 规则 17）。
