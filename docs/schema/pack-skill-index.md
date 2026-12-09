<!-- PACK-SKILL-Index:START（生成物，勿手改 · scripts/gen_pack_skill_index.py）-->

# 路线包 × 技能门 反查索引

数据源 `config/route_packs.json`（version=1，packs=5）· 解析器 `pack_resolver.py`（仓库根） · 设计稿 `docs/route-pack-skill-schema.md`。

P0 期只新增不接线：本文件与 resolver 都不被 `slice_context.py` / `registry.py` / `end/*` 读取，现网行为零变化。

## 0. roots（路径前缀 → 实际目录）

`binding.files` 的字面路径与 `binding.overlay` 一律按顶层 `roots` 表解析，四条规则：

1. **裸路径（不含 `@`）= `roots.suite`** —— 现有 14 份 `SKILL.json` 与本文件里全部路径一个字都不改；
2. **`@<root>/<rel>` = `roots.<root>/<rel>`**；`<root>` 不在表里 → `PackError`（未知根，不静默回落）；
3. **遗留别名**：裸 `host/…` 等价 `@host/…`（照 `AI/skills/registry.py` 里 `_suite_path()` 的隐式规则），不报错，但 `lint_hints()` 出提示建议改写 `@host/` 规范形，便于以后收敛成一种拼法；
4. **拒绝**（`PackError`）：绝对路径、含 `..` 的逃逸、`@/x`（空根名）、`@host`（无斜杠）——`ref_exists()` 也照此抛，不把坏形态洗成一句「文件不存在」。

加这张表的唯一理由：`registry.LOCK_FILES:403-404` 的 `host/意图分析.md`、`host/意图补充.md` 实体在 `AI/skills/short-drama-director/host/`，**不在 `SKILL_ROOT` 下**——单一根表达不了它们，而 P1 转录 LOCK/SCRIPT/BOARD 三张静态清单必须能写下来（设计稿 §12 第 1 条）。

| 根键 | 实际目录（相对仓库根） | 等价 registry 常量 | 用法 |
|---|---|---|---|
| `host` | `AI/skills/short-drama-director/host/` | ``registry.HOST`` | `registry.LOCK_FILES` 的对话侧稿（`意图分析/意图补充/成稿.md`），不是技能门 → 走 overlay |
| `skills` | `AI/skills/` | ``registry.SKILLS`` | 备用：跨门整路径写法（`AI/api.py` 里 `template_files()` 用的 `short-drama-director/host/意图分析.md`） |
| `suite` | `AI/skills/manju-laoli-skill/` | ``registry.SUITE`` | 默认根：裸路径与 14 份 `SKILL.json` 的原文都落这里（`<gate>/…`） |

`resolve_files()` 返回的是**规范形**（含 `@host/` 前缀，自描述、可被 lint 与索引反查）；翻译是显式的一步：接线 `registry` 用 `to_suite_refs()`（`@host/x.md` → `host/x.md`、`@suite/x.md` → 裸路径），要落点给人看用 `to_display_refs()`（→ `AI/skills/...`）。**别改 `resolve_files` 的返回形态**——现网 `_suite_path()` 吃 `host/X.md`，这层差异由消费方翻译，不由解析器猜。

装配模式两条（对齐 `registry.suite_files()`）：只给 `task=lock|script|board|route` 不给 `stage` → **task-only**，只装显式带该 task 的边（`resolve_files("wan3-30", task="lock")` 就等于 `LOCK_FILES` 六条）；给了 `stage`（显式或由 asset/storyboard/feed/qc 反推）→ 阶段装配，task 边只在 `task` 显式相等时命中，所以 P0–P5 的等价矩阵不受这四条边影响。

## 1. skill → packs 反查表

改这份原文会波及哪些路线（含 `inherits` 继承来的边）。

| 技能门 | 路线包 | 边数 | SKILL.json |
|---|---|---|---|
| `sd-asset-engine` | `base`, `happywan-45`, `minih3-15`, `seedance-prompts`, `wan3-30` | 5 | ✓ |
| `sd-combat-engine` | `base`, `happywan-45`, `minih3-15`, `seedance-prompts`, `wan3-30` | 10 | ✓ |
| `sd-decision-engine` | `base`, `happywan-45`, `minih3-15`, `seedance-prompts`, `wan3-30` | 10 | ✓ |
| `sd-feed-engine` | `base`, `happywan-45`, `minih3-15`, `seedance-prompts`, `wan3-30` | 8 | ✓ |
| `sd-jieshuo-engine` | `base`, `happywan-45`, `minih3-15`, `seedance-prompts`, `wan3-30` | 5 | ✓ |
| `sd-overseas-engine` | `base`, `happywan-45`, `minih3-15`, `seedance-prompts`, `wan3-30` | 5 | ✓ |
| `sd-qc-engine` | `base`, `happywan-45`, `minih3-15`, `seedance-prompts`, `wan3-30` | 6 | ✓ |
| `sd-real-engine` | `base`, `happywan-45`, `minih3-15`, `seedance-prompts`, `wan3-30` | 5 | ✓ |
| `sd-recon-engine` | `base`, `happywan-45`, `minih3-15`, `seedance-prompts`, `wan3-30` | 5 | ✓ |
| `sd-route-engine` | `base`, `happywan-45`, `minih3-15`, `seedance-prompts`, `wan3-30` | 5 | ✓ |
| `sd-script-engine` | `base`, `happywan-45`, `minih3-15`, `seedance-prompts`, `wan3-30` | 15 | ✓ |
| `sd-storyboard-engine` | `base`, `happywan-45`, `minih3-15`, `seedance-prompts`, `wan3-30` | 10 | ✓ |
| `sd-xuanhuan-engine` | `base`, `happywan-45`, `minih3-15`, `seedance-prompts`, `wan3-30` | 5 | ✓ |
| `short-drama-director` | `base`, `happywan-45`, `minih3-15`, `seedance-prompts`, `wan3-30` | 40 | ✓ |

## 2. pack → 关键 limits/caps 摘要

| pack | status | clients | 壳(caps.shell) | unit_seconds | ref i/v/a | protocol.model | seam_gate(derive) | continuity.extend | packing(prefer/decider) | render | alias_of | bindings | digest |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `base` | base | - | - | - | -/-/- | - | unknown | - | fill_target/model | ✓ | - | 27 | `0b0b2f0635f4` |
| `happywan-45` | active | basic,pro | wan7 | 2–45 / -1 | 50/10/10 | happywan-prime | unknown | protocol_extend | fewest_units/model | ✓ | - | 29 | `01b3ac600d70` |
| `minih3-15` | deprecated | pro | h3_en4 | 4–15 | 9/1/1 | minimax-h3 | unknown | none | short_cuts/dp | ✓ | - | 29 | `b93979efa29a` |
| `seedance-prompts` | active | pro | seedance7 | 2–30 | 9/0/0 | - | unknown | tail_hint | fill_target/model | ✗ | 2.5,2.0 | 28 | `f3e4e411b38a` |
| `wan3-30` | active | basic,pro,mini | wan7 | 2–30 / -1 | 9/5/5 | wan3.0-video | unknown | tail_hint | fill_target/model | ✓ | h3,'',wan3,wan | 29 | `f0a230ab9dd0` |

> `seam_gate` / `unit_is_film` / `pack_target` 已不是数据字段：它们由 `derive_pack_facts(pack_id, total_seconds)` 现推（＝单段上限 × 成片总时长）。本表不带项目时长，所以 `seam_gate` 一律是 `unknown`——**没给总时长就不猜**；要看到真值看 §9 的样例卡。

> `base` 的 `status=base` 只用于 `inherits`，不作为用户可选项；可选路线 = `status in (new, active)` 且命中 `clients`（`deprecated` 需显式指定）。

## 3. overlay（路线专属补充原文，不属于任何门的正文）

原文列写的是**数据里的规范形引用**，`✓（…）` 里是它按 `roots` 解析出的仓内落点（裸路径 = `roots.suite`，`@<root>/<rel>` = `roots.<root>/<rel>`）。overlay 边不带 skill，所以 host 侧稿这类不在 `SKILL_ROOT` 下的原文只能走这一列——归属它们的是**根**，不是门。

| pack | 命中轴 | mode | 原文（按 roots 解析） |
|---|---|---|---|
| `base` | task=lock | prepend | `@host/意图分析.md` ✓（`AI/skills/short-drama-director/host/意图分析.md`） |
| `base` | task=lock | prepend | `@host/意图补充.md` ✓（`AI/skills/short-drama-director/host/意图补充.md`） |
| `happywan-45` | stage=P4,P5 | prepend | `short-drama-director/references/happywan-adapter.md` ✓（`AI/skills/manju-laoli-skill/short-drama-director/references/happywan-adapter.md`） |
| `happywan-45` | stage=P4,P5 | prepend | `short-drama-director/references/wan-adapter.md` ✓（`AI/skills/manju-laoli-skill/short-drama-director/references/wan-adapter.md`） |
| `seedance-prompts` | stage=P4 | append | `short-drama-director/references/model-adapters.md` ✓（`AI/skills/manju-laoli-skill/short-drama-director/references/model-adapters.md`） |
| `wan3-30` | stage=P4,P5 | prepend | `short-drama-director/references/wan-adapter.md` ✓（`AI/skills/manju-laoli-skill/short-drama-director/references/wan-adapter.md`） |

## 4. 壳覆盖缺口（**原文级**：`SKILL.json.files[k].shells` × `caps.shell`）

修订 3：门级 `provides.shells` 只作描述（UI/文档用），不参与判缺；只有带非空 `shells` 的**单份原文**挂到不匹配壳的路线上才算缺口。

已登记（`pack.gaps`，P0 保持等价挂载，不作为 lint 失败）：

| pack | 路线壳 | 技能门 | 原文 | stage | 该原文 shells | note |
|---|---|---|---|---|---|---|
| `happywan-45` | wan7 | `sd-real-engine` | `render-adapters.md` | P3 | seedance7 | 整册是 Seedance 2.5/2.0 投喂封装（该门 SKILL.json 的 render 键自述 shells=[seedance7]）；现状 slice_context.py:132-133 对任意 model 都挂 R1 全清单，P0 保持等价。P1 候选修法：wan… |
| `happywan-45` | wan7 | `sd-real-engine` | `render-adapters.md` | P4 | seedance7 | 整册是 Seedance 2.5/2.0 投喂封装（该门 SKILL.json 的 render 键自述 shells=[seedance7]）；现状 slice_context.py:132-133 对任意 model 都挂 R1 全清单，P0 保持等价。P1 候选修法：wan… |
| `happywan-45` | wan7 | `sd-qc-engine` | `machine-check-manual.md` | P5 | seedance7,h3_en4 | 万相稿当前无机检判据：end/gates.py:243-246 噪声分支后直接 return 0；P0 保持等价挂载，缺口待补 |
| `minih3-15` | h3_en4 | `sd-real-engine` | `render-adapters.md` | P3 | seedance7 | render 键自述 shells=[seedance7]，本路线壳 h3_en4 无对应封装章节；现状 slice_context 对任意 model 都挂 R1 全清单，P0 保持等价。 |
| `minih3-15` | h3_en4 | `sd-real-engine` | `render-adapters.md` | P4 | seedance7 | render 键自述 shells=[seedance7]，本路线壳 h3_en4 无对应封装章节；现状 slice_context 对任意 model 都挂 R1 全清单，P0 保持等价。 |
| `wan3-30` | wan7 | `sd-real-engine` | `render-adapters.md` | P3 | seedance7 | render-adapters.md 整册 Seedance 专属（该门 render 键自述 shells=[seedance7]）；现状 slice_context.py:132-133 对 h3 也挂全清单，P0 保持等价，P1 再收窄键集。 |
| `wan3-30` | wan7 | `sd-real-engine` | `render-adapters.md` | P4 | seedance7 | render-adapters.md 整册 Seedance 专属（该门 render 键自述 shells=[seedance7]）；现状 slice_context.py:132-133 对 h3 也挂全清单，P0 保持等价，P1 再收窄键集。 |
| `wan3-30` | wan7 | `sd-qc-engine` | `machine-check-manual.md` | P5 | seedance7,h3_en4 | 万相稿当前无机检判据：end/gates.py:243-246 噪声分支后直接 return 0；P0 保持等价挂载，缺口待补 |

未登记缺口：无。所有原文级 shell 不匹配都已进 `pack.gaps`。

提示（不判失败）：
- happywan-45: ui.total_presets 的 60 大于单段上限 45 —— 选这些总时长必然多段，seam_gate 由 derive 现推为 multi
- seedance-prompts: ui.total_presets 的 60 大于单段上限 30 —— 选这些总时长必然多段，seam_gate 由 derive 现推为 multi
- base 不判 requires（limits 为空），继承到具体路线后才求值：sd-feed-engine requires={"unit_max_seconds": {"gte": 4}}; sd-qc-engine requires={"unit_max_seconds": {"exists": true}}
- happywan-45: 这些门的门级 provides.shells 不含本路线壳（仅描述性字段，判缺看原文级 shells）：`sd-combat-engine`→seedance7 `sd-jieshuo-engine`→seedance7 `sd-qc-engine`→seedance7,h3_en4 `sd-real-engine`→seedance7 `sd-xuanhuan-engine`→seedance7
- minih3-15: 这些门的门级 provides.shells 不含本路线壳（仅描述性字段，判缺看原文级 shells）：`sd-combat-engine`→seedance7 `sd-jieshuo-engine`→seedance7 `sd-real-engine`→seedance7 `sd-xuanhuan-engine`→seedance7 `short-drama-director`→wan7,seedance7
- wan3-30: 这些门的门级 provides.shells 不含本路线壳（仅描述性字段，判缺看原文级 shells）：`sd-combat-engine`→seedance7 `sd-jieshuo-engine`→seedance7 `sd-qc-engine`→seedance7,h3_en4 `sd-real-engine`→seedance7 `sd-xuanhuan-engine`→seedance7
- pack:vendor-doc 豁免：1 这些行引用的是**厂商文档原值**，stale_number 已跳过（路线实际能用多久以 render_capability_card 为准，别把这里的数当上限抄进正文）：short-drama-director/references/wan-adapter.md:35

## 5. 写死数字 × limits 冲突（`stale_number` · P4 text-slot 工作量清单）

P0 的 program-slot 只让**代码**读对 limits；注入给大模型的 md 正文数字仍是写死的。下表是装配进去的原文里与本包 limits 打架的地方，必须可见：`stale_number` 清零是 P3 上 `happywan-45` 的准入门（本期不改 md——它还在生产路径上被 `registry.py:381-383` 注入）。

无冲突条目。

## 6. 旧锁值兼容（`pack_for_locks`）

| 旧锁值 | pack |
|---|---|
| （空串） | `wan3-30` |
| `2.0` | `seedance-prompts` |
| `2.5` | `seedance-prompts` |
| `h3` | `wan3-30` |
| `wan` | `wan3-30` |
| `wan3` | `wan3-30` |

## 7. lint 结论

**通过**（0 项问题）。

## 8. 分期

- **P0（本期）**：`route_packs.json` + `pack_resolver.py` + `lint()` + 本索引；只新增不接线。
- P1：`slice_context.resolve_files` / `registry.load_skill_pack` 内部切 resolver；CLI 加 `--pack`。
- P2：换判据 `caps.render_allowed` / `pack.validator` / `limits.ref` / `caps.continuity`。
- P3：上 `happywan-45`（`video_catalog` 补 `bailian` / `happywan-prime`，届时可开 `lint(check_catalog=True)`）。
- P4：md 正文数字改槽位（当前 md 里的 `{{slot}}` 命中数 = 0，见 lint 段）。
- P5：独立 PR 删 `minih3-15`（它是 `shell=h3_en4` 与 `continuity.extend=none` 的唯一反例）。

## 9. 能力卡样例（`render_capability_card`）

两段都是脚本现渲染的（不是手写文案）：同一张卡就是要注入给写稿模型读的事实段，数字只来自 `limits` / `derive_pack_facts` / `packing`，卡里不出现模型名、不出现未渲染占位符。对比点在 `total_seconds`：45 秒一片做完（无段缝），60 秒就必然多段——`seam_gate`/`min_units`/`tail_seconds` 全是「单段上限 × 成片总时长」的派生量，这正是它们从数据里删掉的理由。

### `happywan-45` · 成片总时长 45 秒 · stage=P4

```text
- 单段时长窗 2–45 秒；支持智能时长（秒数可交给模型按内容定，但仍不得超 45 秒）。
- 本片 45 秒 → 一段就够（单段上限 45 秒可覆盖全片），可一次成片，不涉及段缝。
- 素材配额：参考图 ≤50 张；参考视频 ≤10 条；参考音频 ≤10 条；参考视频总时长 ≤45 秒；参考音频总时长 ≤45 秒；单个视频文件 ≤200 MB；单个音频文件 ≤15 MB；参考视频帧率下限 ≥24 fps；参考视频帧率上限 ≤60 fps。
- 通道约束：首尾帧与参考素材互斥——选了首尾帧就没有参考素材位，要图就得放弃首尾帧，二者不可兼得。
- 衔接手段：协议级续写（ratio 强制 adaptive、media 只能给参考视频、输入与输出都计费）；可用参考视频续接；可用首帧锚定；可取回本段尾帧图（无需本地抽帧），用作下一段首帧。
- 输出规格：帧率 24；分辨率 480P/720P/1080P；画幅 21:9/16:9/4:3/1:1/3:4/9:16/adaptive。
- 正文预算：软上限 2800 字、硬上限 3000 字（超软上限要压缩，超硬上限直接判不合格）。
- 切分偏好：优先减少接缝：在能断的地方尽量少切；每段目标 45 秒，最后一段允许短于目标但不短于 2 秒。
- 段缝可选的接续手段只有四种：① 末帧定格承接、② 换机位硬切、③ 空镜过渡、④ 技巧型转场。
- 只有这三种切点允许用首帧接续：连贯动作被拆开（action_continuous）、一镜到底（oner）、单场超过本路线单段上限被拆开；其余切点（对话拆分、剧情连续、同场景切换这类离散镜头）一律改用参考素材锁角色一致性，别把首帧当默认。
- 本路线首帧与参考素材互斥：选了首帧接续就没有参考素材位，一次只能要一样。
- 用 extend 续写时：ratio 强制 adaptive、media 只能是参考视频、输入与输出都计费。
```

### `happywan-45` · 成片总时长 60 秒 · stage=P4

```text
- 单段时长窗 2–45 秒；支持智能时长（秒数可交给模型按内容定，但仍不得超 45 秒）。
- 本片 60 秒 → 至少 2 段（单段上限 45 秒，尾段 15 秒）；必须走段缝衔接，每段结尾要为下一段留可接续的画面状态。
- 素材配额：参考图 ≤50 张；参考视频 ≤10 条；参考音频 ≤10 条；参考视频总时长 ≤45 秒；参考音频总时长 ≤45 秒；单个视频文件 ≤200 MB；单个音频文件 ≤15 MB；参考视频帧率下限 ≥24 fps；参考视频帧率上限 ≤60 fps。
- 通道约束：首尾帧与参考素材互斥——选了首尾帧就没有参考素材位，要图就得放弃首尾帧，二者不可兼得。
- 衔接手段：协议级续写（ratio 强制 adaptive、media 只能给参考视频、输入与输出都计费）；可用参考视频续接；可用首帧锚定；可取回本段尾帧图（无需本地抽帧），用作下一段首帧。
- 输出规格：帧率 24；分辨率 480P/720P/1080P；画幅 21:9/16:9/4:3/1:1/3:4/9:16/adaptive。
- 正文预算：软上限 2800 字、硬上限 3000 字（超软上限要压缩，超硬上限直接判不合格）。
- 切分偏好：优先减少接缝：在能断的地方尽量少切；每段目标 45 秒，最后一段允许短于目标但不短于 2 秒。
- 段缝可选的接续手段只有四种：① 末帧定格承接、② 换机位硬切、③ 空镜过渡、④ 技巧型转场。
- 只有这三种切点允许用首帧接续：连贯动作被拆开（action_continuous）、一镜到底（oner）、单场超过本路线单段上限被拆开；其余切点（对话拆分、剧情连续、同场景切换这类离散镜头）一律改用参考素材锁角色一致性，别把首帧当默认。
- 本路线首帧与参考素材互斥：选了首帧接续就没有参考素材位，一次只能要一样。
- 用 extend 续写时：ratio 强制 adaptive、media 只能是参考视频、输入与输出都计费。
```

> 包外信息（工程侧口径，**刻意不写进卡正文**）：`happywan-45` 的 `packing` = `prefer=fewest_units · decider=model · fallback=dp · max_repair={"fast": 1, "refine": 3} · escalate_to=storyboard · target_override=null`。卡里只留「怎么写」，不出现 `dp` / `storyboard` 这类系统名——模型读到也不会去调，只会学着把内部词抄进正文。

<!-- PACK-SKILL-Index:END -->
