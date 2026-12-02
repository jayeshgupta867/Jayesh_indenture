"""The indenture: a readable TOML document of numbered covenants per agent.

Example (indentures/001.toml):

    number = "001"
    owner  = "Jayesh"

    [[agents]]
    id = "fund"
    name = "Agentic Fund Committee"
    kind = "trading"

      [[agents.covenants]]
      section = "4.02"
      title = "Sector"
      rule = "max_sector_pct"
      limit = 30

Each rule has a default action ("reject" or "hold") that a covenant may change, and may be
marked hard = true so no Owner override can waive it. Unknown rules or missing parameters
fail loudly at load time: a typo must never silently switch a limit off.
"""
from __future__ import annotations

import csv
import hashlib
import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

# rule name -> (agent kind, default action, required params)
RULES: dict[str, tuple[str, str, tuple[str, ...]]] = {
    # spending
    "currency":            ("spending", "reject", ("currency",)),
    "max_per_purchase":    ("spending", "hold",   ("limit",)),
    "monthly_budget":      ("spending", "hold",   ("limit",)),
    "allowed_categories":  ("spending", "hold",   ("categories",)),
    "new_payee":           ("spending", "hold",   ()),
    "changed_bank_details": ("spending", "hold",  ()),
    "pressure_words":      ("spending", "hold",   ("words",)),
    # trading
    "universe":            ("trading", "reject",  ()),
    "no_short_selling":    ("trading", "reject",  ()),
    "max_position_pct":    ("trading", "reject",  ("limit",)),
    "max_sector_pct":      ("trading", "reject",  ("limit",)),
    "max_gross_pct":       ("trading", "reject",  ("limit",)),
    "daily_loss_halt":     ("trading", "reject",  ("limit",)),
    "drawdown_freeze":     ("trading", "reject",  ("limit",)),
    "approval_above":      ("trading", "hold",    ("limit",)),
    "max_orders_per_hour": ("trading", "reject",  ("limit",)),
    # adaptive: the risk model can only lower this cap below the Owner's ceiling, never raise it
    "risk_scaled_gross":   ("trading", "reject",  ("ceiling",)),
}


class IndentureError(ValueError):
    pass


@dataclass(frozen=True)
class Covenant:
    section: str
    title: str
    rule: str
    params: dict
    action: str
    hard: bool = False


@dataclass
class AgentTerms:
    id: str
    name: str
    kind: str                                   # "spending" or "trading"
    covenants: list[Covenant]
    currency: str = "EUR"
    sectors: dict[str, str] = field(default_factory=dict)     # trading: symbol -> sector
    universe: set[str] = field(default_factory=set)           # trading: allowed symbols (empty = no rule)

    def covenant(self, section: str) -> Covenant | None:
        return next((c for c in self.covenants if c.section == section), None)


@dataclass
class Indenture:
    number: str
    owner: str
    agents: dict[str, AgentTerms]
    source: str = ""                            # the exact text that was sealed

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.source.encode()).hexdigest()

    def terms(self, agent_id: str) -> AgentTerms:
        if agent_id not in self.agents:
            raise IndentureError(f"agent {agent_id!r} is not party to indenture {self.number}")
        return self.agents[agent_id]


def load(path: str | Path) -> Indenture:
    path = Path(path)
    return parse(path.read_text(), base=path.parent)


def parse(text: str, base: Path | None = None) -> Indenture:
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise IndentureError(f"not valid TOML: {e}") from e
    for k in ("number", "owner", "agents"):
        if k not in doc:
            raise IndentureError(f"missing top-level field {k!r}")
    agents: dict[str, AgentTerms] = {}
    seen_sections: set[str] = set()
    for a in doc["agents"]:
        for k in ("id", "name", "kind", "covenants"):
            if k not in a:
                raise IndentureError(f"agent entry missing {k!r}")
        if a["kind"] not in ("spending", "trading"):
            raise IndentureError(f"agent {a['id']}: kind must be 'spending' or 'trading'")
        covs = []
        for c in a["covenants"]:
            covs.append(_covenant(a, c, seen_sections))
        sectors = {k.upper(): v for k, v in a.get("sectors", {}).items()}
        universe = {s.upper() for s in a.get("universe", [])}
        if "universe_file" in a:
            f = (base or Path(".")) / a["universe_file"]
            with open(f, newline="") as fh:
                for row in csv.DictReader(fh):
                    universe.add(row["ticker"].upper())
                    sectors.setdefault(row["ticker"].upper(), row.get("sector") or None)
        agents[a["id"]] = AgentTerms(id=a["id"], name=a["name"], kind=a["kind"], covenants=covs,
                                     currency=a.get("currency", "EUR"), sectors=sectors, universe=universe)
    return Indenture(number=str(doc["number"]), owner=doc["owner"], agents=agents, source=text)


def _covenant(agent: dict, c: dict, seen: set[str]) -> Covenant:
    for k in ("section", "rule"):
        if k not in c:
            raise IndentureError(f"agent {agent['id']}: covenant missing {k!r}")
    rule, section = c["rule"], str(c["section"])
    if rule not in RULES:
        raise IndentureError(f"§{section}: unknown rule {rule!r}")
    kind, default_action, required = RULES[rule]
    if kind != agent["kind"]:
        raise IndentureError(f"§{section}: rule {rule!r} is for {kind} agents, not {agent['kind']}")
    if section in seen:
        raise IndentureError(f"§{section} is used twice")
    seen.add(section)
    params = {k: v for k, v in c.items() if k not in ("section", "rule", "title", "action", "hard")}
    for p in required:
        if p not in params:
            raise IndentureError(f"§{section} ({rule}) needs parameter {p!r}")
    action = c.get("action", default_action)
    if action not in ("reject", "hold"):
        raise IndentureError(f"§{section}: action must be 'reject' or 'hold'")
    return Covenant(section=section, title=c.get("title", rule.replace("_", " ").capitalize()),
                    rule=rule, params=params, action=action, hard=bool(c.get("hard", False)))


def canonical(obj) -> str:
    """Stable JSON used for hashing and fingerprints."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


# ---------------------------------------------------------------------------- amending
# Parameters the Owner may change from the web form, per rule (the full document stays editable).
EDITABLE: dict[str, tuple[str, ...]] = {
    "currency": ("currency",), "max_per_purchase": ("limit",), "monthly_budget": ("limit",),
    "allowed_categories": ("categories",), "pressure_words": ("words",),
    "max_position_pct": ("limit",), "max_sector_pct": ("limit",), "max_gross_pct": ("limit",),
    "risk_scaled_gross": ("ceiling", "floor"), "daily_loss_halt": ("limit",), "drawdown_freeze": ("limit",),
    "approval_above": ("limit",), "max_orders_per_hour": ("limit",),
}


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(int(v)) if float(v).is_integer() else repr(float(v))
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(json.dumps(str(x), ensure_ascii=False) for x in v) + "]"
    return json.dumps(str(v), ensure_ascii=False)


def amend(source: str, changes: dict[str, dict]) -> str:
    """Return the indenture text with some covenants' parameters or actions changed.

    `changes` maps a section ("2.01") to {param: value, ...} and optionally {"action": "hold"}.
    Only the lines that change are touched: comments, order and everything else stay as written,
    so the sealed text still reads like the document the Owner knows. The result must still be
    sealed (and so parsed and validated) like any other version."""
    lines = source.split("\n")
    starts = [i for i, l in enumerate(lines) if l.strip() == "[[agents.covenants]]"]
    todo = {str(k): dict(v) for k, v in changes.items() if v}
    for n, start in enumerate(starts):
        end = next((j for j in range(start + 1, len(lines)) if lines[j].strip().startswith("[")), len(lines))
        block = range(start + 1, end)
        sec = next((tomllib.loads(lines[j])["section"] for j in block
                    if lines[j].strip().startswith("section")), None)
        if str(sec) not in todo:
            continue
        indent = next((lines[j][:len(lines[j]) - len(lines[j].lstrip())] for j in block if lines[j].strip()), "  ")
        for key, value in todo.pop(str(sec)).items():
            new = f"{key} = {_toml_value(value)}"
            hit = next((j for j in block if lines[j].strip().split("=")[0].strip() == key), None)
            if hit is not None:
                comment = lines[hit].split("#", 1)[1] if "#" in lines[hit] and '"' not in lines[hit].split("#", 1)[1] \
                    and not lines[hit].strip().startswith("#") and "[" not in lines[hit] else None
                lines[hit] = indent + new + (f"   #{comment}" if comment else "")
            else:
                last = max((j for j in block if lines[j].strip() and not lines[j].strip().startswith("#")), default=start)
                lines.insert(last + 1, indent + new)
                starts[n + 1:] = [s + 1 for s in starts[n + 1:]]
                end += 1
                block = range(start + 1, end)
    if todo:
        raise IndentureError(f"no covenant with section {', '.join('§' + s for s in todo)}")
    return "\n".join(lines)
