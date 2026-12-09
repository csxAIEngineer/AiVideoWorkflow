"""Compatibility shim: canonical module is root-level ``pack_resolver``.

搬到仓库根的原因与 `end/locks.py` 完全同型：路线包数据要被 `end/`、`Agents/`、根 `locks.py`
和 `AI/` 四面同时读取，而 front/end/AI 三个目录互不 import（README:5、docs/architecture-deps.md）。
真身住在 `AI/skills/` 时，`end/` 那 42 处判据根本读不到它。根级模块对三方都是合法 import 面。

`AI/skills/pack_resolver.py` 这个名字必须继续可用：`tests/` 里四个套件按路径加载它，
`slice_context._pack_resolver()` 与 `registry._pack_module()` 也按这个名字取模块对象，
而 roots 表里的 `@skills/pack_resolver.py` 还要能解析到一个真实文件。所以这里保留薄壳转发，
而不是让所有引用方各改各的。
"""

import pack_resolver as _canonical

globals().update({k: v for k, v in vars(_canonical).items() if not k.startswith("__")})
