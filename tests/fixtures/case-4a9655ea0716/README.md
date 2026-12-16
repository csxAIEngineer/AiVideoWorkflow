# case-4a9655ea0716

Source project: `4a9655ea0716`「王昭君历史短剧」, landed spec pulled 2026-12-16 (Asia/Shanghai)
via `scripts/pull-dev-debug.sh --project 4a9655ea0716` into
`data/dev_debug_pulls/manual-4a9655ea0716/`. Diagnosis:
`docs/case-4a9655ea0716-重复旁白诊断.md`（成片中间重复旁白）。

`spec.json` is an **unedited byte-for-byte snapshot** (SHA-256
`9a9190e5742424815ce1363e41a79b4b204eccdb89999073c8eaaeac27a90274`) of the landed
spec, copied read-only so the regression does not depend on the mutable `data/`
pull directory. It contains no signed URLs, keys, or media.

Golden facts the regression pins:

- 14 storyboard rows, durations `[15,15,15,11,11,11,11,5,5,4,4,4,4,4]` (sum 119s);
  `shots[0].narration == shots[1].narration == "竟宁元年，汉以宫女王嫱赐匈奴呼韩邪单于为阏氏。"`
  — the board hung the opening VO on both S01 and S02 (first root-cause layer).
- 3 feed units (45/33/41s). Greedy `group_shot_durations` yields **5 groups ≠ 3
  units**, so `_shot_slices` returns three empty slices (second layer's trigger).
- Feed unit 2's own 台词栏 is 「无台词」＋ two dialogue lines — no opening VO.
  The old `_unit_spoken_fields` `has_data=False` fallback borrowed `shots[1]`'s
  narration anyway, `delivery_prompt` appended it, and the vendor read it twice.
