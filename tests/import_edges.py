"""Cross-layer import edge scanner for the R0 freeze (AR-01).

Layers are the top-level packages end / Agents / AI. Root-level neutral
modules (locks, json_object, storyboard_contract, product_names, ...) are
shared by design and do not count as cross-layer edges.

An edge is (source layer, target dotted module). Source is normalized to the
top-level layer so moving code between modules of the same layer (the batch-4
splits) never creates a new edge, while any genuinely new cross-layer
dependency does. Relative imports are resolved against the source package.
"""

import ast
from pathlib import Path

LAYERS = ("end", "Agents", "AI")
SCAN_DIRS = LAYERS
EXCLUDE_PARTS = ("__pycache__", "_archive")


def _source_package(path, root):
    parts = path.relative_to(root).parts
    return ".".join(parts[:-1]) if len(parts) > 1 else ""


def _resolve_relative(module, level, source_pkg):
    base = source_pkg.split(".") if source_pkg else []
    if level > 1:
        base = base[: len(base) - (level - 1)]
    prefix = ".".join(base)
    if module:
        return prefix + "." + module if prefix else module
    return prefix


def scan_edges(root):
    """Return (edges, details): edges={(layer, target)}, details maps edge->files."""
    root = Path(root)
    edges = set()
    details = {}
    for directory in SCAN_DIRS:
        for path in sorted((root / directory).rglob("*.py")):
            if any(part in EXCLUDE_PARTS for part in path.parts):
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except SyntaxError:
                continue
            source_pkg = _source_package(path, root)
            layer = path.relative_to(root).parts[0]
            targets = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    targets.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    if node.level:
                        targets.append(_resolve_relative(node.module or "", node.level, source_pkg))
                    elif node.module:
                        targets.append(node.module)
            for target in targets:
                head = target.split(".", 1)[0]
                if head in LAYERS and head != layer:
                    edge = (layer, target)
                    edges.add(edge)
                    details.setdefault(edge, set()).add(path.relative_to(root).as_posix())
    return edges, details
