"""Tier convergence point: one kernel, two SKUs (docs/basic-pro-architecture.md §2).

Basic = "fast", Pro = "refine" — the wire values are NOT renamed: 42 RPCs, the
1818-test suite, and the miniprogram autopilot all depend on them.

The capability table is DATA (config/tier_capabilities.json); this module is a
small generic interpreter, mirroring the gate_policy philosophy (table is data,
interpreter is small code). Rules:

  * unknown mode / None -> PRO (identical to gate_policy.normalize_mode: only
    the literal string "fast" is Basic);
  * unknown capability -> False (fail-closed: a misspelled name never passes);
  * Basic never gets a Pro capability; new capabilities default to Pro and are
    explicitly downgraded to Basic only on purpose.

Public surface:
  BASIC / PRO / TIERS
  tier_of(project_or_view)  -> BASIC | PRO
  capabilities(tier)        -> frozenset[str]
  allows(tier, capability)  -> bool
  require(tier, capability) -> None | raises TierDenied
  pure_capabilities()       -> frozenset[str]  # 纯能力开关（非 RPC 方法名）
  gated_capabilities()      -> frozenset[str]  # Pro 独占能力（含纯开关）
  gated_rpcs()              -> frozenset[str]  # Pro-only RPC 方法名（不含纯开关）
"""

import json
from pathlib import Path

from end.gate_policy import normalize_mode

BASIC = "fast"      # wire value unchanged
PRO = "refine"
TIERS = (BASIC, PRO)

ROOT = Path(__file__).resolve().parents[1]
TABLE_PATH = ROOT / "config" / "tier_capabilities.json"

_LABEL = {BASIC: "快出版本", PRO: "精修版"}


class TierDenied(Exception):
    """A capability is not allowed for the project's tier."""

    def __init__(self, tier_value, capability):
        self.tier = tier_value
        self.capability = capability
        super().__init__(
            "当前是%s，不支持 %s 能力" % (_LABEL.get(tier_value, tier_value), capability)
        )


def _load_table():
    with TABLE_PATH.open(encoding="utf-8") as handle:
        return json.load(handle)


def tier_of(project_or_view):
    """Map a project/view (or a raw mode value) to BASIC | PRO.

    Only the literal string "fast" selects Basic; every other value — None,
    missing, unknown — is Pro, matching gate_policy.normalize_mode exactly.
    """
    if isinstance(project_or_view, dict):
        mode = project_or_view.get("mode")
    else:
        mode = project_or_view
    return BASIC if normalize_mode(mode) == BASIC else PRO


def capabilities(tier_value):
    """frozenset of capability names for the tier, from the data file."""
    return frozenset((_load_table().get(tier_of(tier_value)) or ()))


def allows(tier_value, capability):
    """Fail-closed: an unknown/misspelled capability is never allowed."""
    return capability in capabilities(tier_value)


def require(tier_value, capability):
    if not allows(tier_value, capability):
        raise TierDenied(tier_of(tier_value), capability)


def gated_rpcs():
    """Pro-only RPC method names. Pure capability flags are excluded: they
    gate behaviour, not an endpoint (see pure_capabilities())."""
    return capabilities(PRO) - capabilities(BASIC) - pure_capabilities()


def gated_capabilities():
    """Pro-only capabilities (RPC names plus pure capability flags)."""
    return capabilities(PRO) - capabilities(BASIC)


def pure_capabilities():
    """Pure capability flags: names that gate behaviour, not an RPC endpoint."""
    return frozenset((_load_table().get("pure") or ()))
