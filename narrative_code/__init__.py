"""narrative_code — 可执行叙事代码层。

brief → NarrativeCode（LLM 生成，Pydantic 校验）
     → compile_to_feed（确定性编译，无 LLM）
     → check（确定性检查，纯规则）
     → 投喂稿（H3 四段式 / Wan 格式）

本模块不修改现有 Agents/workers 的任何文件。
"""
