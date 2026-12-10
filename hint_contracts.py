"""提示词契约：每条会改变模型行为的提示词,都要能回答三个问题。

1. **存在** —— 它承诺的出路(字段 / 格式 / 动作)真的存在吗?
2. **正确** —— 照它改,这一类失败真的消失吗?
3. **安全** —— 照它改,会不会撞上**另一个**门(振荡)?

## 为什么需要它

本仓库的提示词踩过三种坑,每一种都让模型白跑一轮甚至反复振荡(每轮计费):

| 形态 | 实例 | 后果 |
|---|---|---|
| 指向**不存在**的字段 | "就写进钩子栏"(分镜格式里没有钩子栏) | 模型找不到栏,下一轮同样 FAIL |
| 指向**有害**的动作 | "把字段名写进出场名单" | 语义审查报幽灵角色 → 删掉又撞回机检 → 振荡 |
| 指向**错误**的动作 | "Segment N 须为 ## EP001-SC01｜…" | 把垃圾标题改写成真场次,凭空多出 4 场 |

共同点:**提示词在"检测层判不了"的地方替模型做决定,而它做的决定是错的**。
检测层判"有问题"很容易,难的是"怎么改"——而没有任何一处会检查那个"怎么改"。

## 设计:契约是元数据,提示词正文留在原地

**不要**把 45 条提示词正文搬进这个文件——它们散在 `end/packing_gate.py`、
`end/board_shots.py`、`Agents/workers/script_skeleton.py` 等处,搬走会破坏局部性,
也会让"提示词和发出它的判据"分家。这里只登记:

- 它承诺了什么(可机检的标记)
- 它禁止了什么
- 闭环测试在哪

提示词正文仍由原文件持有。

## 三条性质怎么验

**闭环测试**(每条提示词一组):

```python
from hint_contracts import assert_hint_loop

def test_onscreen_absent_hint_loop():
    assert_hint_loop(
        "script.onscreen_speaker_absent",
        failing="出场：林萧\\n新字段：随便写点什么",     # 必须被 gate 拒
        fixed="出场：林萧\\n【新字段】随便写点什么",      # 必须通过 gate 的**全部**检查
        gate=lambda text: (not errors_of(text), detail),
    )
```

**关键在最后一句**:必须断言改完之后通过**全部**门,而不只是原来抱怨的那一道。
只断言"原来那条 FAIL 消失了"会漏掉振荡——字段名进了出场名单,原门是过了,
但语义审查那边会冒出幽灵角色。

## 根级模块的导入纪律

本文件在仓库根,按 `from hint_contracts import ...` 导入。
`tests/test_import_contract.py` 只拦"目标 head 属于 end/Agents/AI"的跨层边,
根级模块这样导入**不产生新边**(与 `extensibility.py` / `locks.py` 同理)。
**不要**把它挪进 `end/`,也不要写成 `from end.hint_contracts import ...`。
"""

from dataclasses import dataclass, field
from typing import Callable, Dict, Optional, Tuple


@dataclass(frozen=True)
class HintContract:
    """一条提示词的契约。

    ``id``      稳定标识,形如 ``<层>.<判据>``(例 ``script.onscreen_speaker_absent``)
    ``where``   提示词正文所在位置 ``文件:函数``——正文**不搬**,只记位置
    ``promises`` 它承诺的出路里出现的**可机检标记**(字段名 / 格式 / 动作关键词)
    ``forbids`` 它明令禁止的动作(用于"安全"那一问的断言)
    ``note``    为什么这么写 / 曾经踩过什么坑
    """

    id: str
    where: str
    promises: Tuple[str, ...] = ()
    forbids: Tuple[str, ...] = ()
    note: str = ""


HINTS: Dict[str, HintContract] = {}


def register(contract: HintContract) -> HintContract:
    """登记一条契约。同 id 重复登记会直接报错——重复意味着有人改了没同步。"""
    if contract.id in HINTS:
        raise ValueError("提示词契约重复登记：%s（已由 %s 登记）" % (contract.id, HINTS[contract.id].where))
    HINTS[contract.id] = contract
    return contract


def all_contracts():
    """按 id 排序的全部契约(测试遍历用)。"""
    return [HINTS[key] for key in sorted(HINTS)]


def assert_hint_loop(hint_id: str, failing: str, fixed: str,
                     gate: Callable[[str], Tuple[bool, str]],
                     *, where: str = "") -> None:
    """闭环:**failing 必须被拒,fixed 必须通过 gate 的全部检查**。

    ``gate`` 收一段文本,返回 ``(passed, detail)``。调用方负责把该层的门
    归一成这个形状(剧本门、分镜门、封装门、划分门的返回形状各不相同)。

    两条断言缺一不可:
    - ``not before_passed`` —— 否则"失败样例"根本没触发这条提示词,测的是空话;
    - ``after_passed`` —— 照提示改完必须**全绿**。只断言"原来那条 FAIL 消失"
      会漏掉振荡(见模块 docstring)。
    """
    if hint_id not in HINTS:
        raise KeyError("提示词契约未登记：%s（先在发出它的地方 register）" % hint_id)
    contract = HINTS[hint_id]
    before_passed, before_detail = gate(failing)
    if before_passed:
        raise AssertionError(
            "[%s] 失败样例居然通过了 gate,这条闭环测的是空话%s\n样例：%r\ngate 说：%s"
            % (hint_id, ("（%s）" % where) if where else "", failing, before_detail))
    after_passed, after_detail = gate(fixed)
    if not after_passed:
        raise AssertionError(
            "[%s] 照提示词改完仍然没过 gate —— 这条提示词要么指向不存在的出路,"
            "要么把模型推向了另一个门（振荡）%s\n契约位置：%s\n改后：%r\ngate 说：%s"
            % (hint_id, ("（%s）" % where) if where else "", contract.where, fixed, after_detail))
