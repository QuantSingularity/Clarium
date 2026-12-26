"""
Record a compliance reviewer's approval of the effective rules.

    python -m src.tools.approve_rules US --reviewer "Full Name"

Running this is a statement that the named person reviewed the rules. It is not
something to automate.
"""

import argparse
from datetime import date

import yaml

from ..config import settings
from ..services.rule_engine import JurisdictionRuleEngine, rules_digest

HEADER = "# Written by python -m src.tools.approve_rules. See COMPLIANCE_REVIEW.md.\n"


def approve(rules_dir: str, code: str, reviewer: str) -> str:
    engine = JurisdictionRuleEngine(rules_dir)
    rules = engine.effective_rules().get(code.upper())
    if not rules:
        raise SystemExit(f"No rules for {code}")
    try:
        with open(engine.approvals_path) as handle:
            approvals = yaml.safe_load(handle) or {}
    except FileNotFoundError:
        approvals = {}
    digest = rules_digest(rules)
    approvals[code.upper()] = {
        "reviewer": reviewer,
        "date": date.today().isoformat(),
        "digest": digest,
    }
    with open(engine.approvals_path, "w") as handle:
        handle.write(HEADER + yaml.safe_dump(approvals, sort_keys=True))
    return digest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("code")
    parser.add_argument("--reviewer", required=True)
    arguments = parser.parse_args()
    if not arguments.reviewer.strip():
        raise SystemExit("A reviewer name is required")
    digest = approve(settings.rules_dir, arguments.code, arguments.reviewer.strip())
    print(f"Approved {arguments.code.upper()}: {digest}")


if __name__ == "__main__":
    main()
