"""
Clarium Jurisdiction Rule Engine

Loads one YAML file per jurisdiction and merges the country lists it names from
../lists. Lists only ever add countries. Each worker process re-reads the files
when they change. A file that fails to load keeps its previous rules.

With approval required, a rule set is used only if ../approvals.yaml holds the
digest of exactly that effective content.
"""

import hashlib
import json
import logging
import os
from typing import Any, Dict, List, Optional, Tuple

import yaml

from ..config import settings
from .currency import convert

logger = logging.getLogger("clarium.rules")


def rules_digest(rules: Dict) -> str:
    """Fingerprint of the effective rules, including merged lists."""
    canonical = json.dumps(rules, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _read_yaml(path: str) -> Dict:
    with open(path) as handle:
        data = yaml.safe_load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a mapping")
    return data


class JurisdictionRuleEngine:
    def __init__(self, rules_dir: str):
        self.rules_dir = rules_dir
        root = os.path.dirname(os.path.abspath(rules_dir))
        self.lists_dir = os.path.join(root, "lists")
        self.approvals_path = os.path.join(root, "approvals.yaml")
        self._cache: Dict[str, Dict] = {}
        self.unapproved: List[str] = []
        self._signature: Tuple = ()
        self.reload()

    def _scan(self) -> Tuple:
        files = []
        for directory in (self.rules_dir, self.lists_dir):
            if os.path.isdir(directory):
                files += [
                    (entry.path, entry.stat().st_mtime_ns)
                    for entry in os.scandir(directory)
                    if entry.name.endswith((".yaml", ".yml"))
                ]
        if os.path.isfile(self.approvals_path):
            files.append(
                (self.approvals_path, os.stat(self.approvals_path).st_mtime_ns)
            )
        return tuple(sorted(files))

    def _load(self, path: str) -> Dict:
        rules = _read_yaml(path)
        geo = rules.setdefault("geographic_restrictions", {})
        for name in rules.get("lists", []):
            listing = _read_yaml(os.path.join(self.lists_dir, f"{name}.yaml"))
            for group, target in listing["apply"].items():
                merged = set(geo.get(target, [])) | set(listing["countries"][group])
                geo[target] = sorted(merged)
        return rules

    def effective_rules(self) -> Dict[str, Dict]:
        """Every rule file as written, merged, whether or not it is approved."""
        loaded: Dict[str, Dict] = {}
        for path, _ in self._scan():
            if os.path.dirname(path) != self.rules_dir.rstrip("/"):
                continue
            code = os.path.basename(path).split(".")[0].upper()
            try:
                loaded[code] = self._load(path)
            except Exception as error:
                logger.error("Failed to load rules for %s: %s", code, error)
        return loaded

    def reload(self) -> None:
        signature = self._scan()
        candidates = self.effective_rules()
        try:
            approvals = _read_yaml(self.approvals_path)
        except (OSError, ValueError, yaml.YAMLError):
            approvals = {}

        loaded: Dict[str, Dict] = {}
        unapproved = []
        codes = {
            os.path.basename(path).split(".")[0].upper()
            for path, _ in signature
            if os.path.dirname(path) == self.rules_dir.rstrip("/")
        }
        for code in sorted(codes):
            rules = candidates.get(code)
            approved = rules is not None and (approvals.get(code) or {}).get(
                "digest"
            ) == rules_digest(rules)
            if rules is not None and not approved:
                unapproved.append(code)
            if rules is not None and (approved or not settings.approval_required):
                loaded[code] = rules
            elif code in self._cache:
                logger.error("Keeping previous rules for %s", code)
                loaded[code] = self._cache[code]
        self._cache = loaded
        self.unapproved = unapproved
        self._signature = signature

    def _refresh(self) -> None:
        if self._scan() != self._signature:
            self.reload()

    def get(self, jurisdiction: str) -> Optional[Dict[str, Any]]:
        self._refresh()
        return self._cache.get(jurisdiction.upper())

    def list_jurisdictions(self) -> List[str]:
        self._refresh()
        return sorted(self._cache)

    def check_transaction_limit(
        self, jurisdiction: str, amount: float, currency: str
    ) -> Dict[str, Any]:
        rules = self.get(jurisdiction) or {}
        local = rules.get("currency", "USD")
        limit = rules.get("transaction_limits", {}).get("max_single_transaction")
        local_amount = convert(amount, currency, local)
        if local_amount is None:
            return {"allowed": False, "reason": f"Unsupported currency {currency}"}
        if limit and local_amount > limit:
            return {
                "allowed": False,
                "reason": f"{amount} {currency} exceeds limit of {limit} {local}",
                "limit": limit,
            }
        return {"allowed": True}

    def check_age_gate(self, jurisdiction: str, age_years: float) -> Dict[str, Any]:
        rules = self.get(jurisdiction) or {}
        minimum = rules.get("age_gate", {}).get("minimum_age", 18)
        if age_years < minimum:
            return {
                "allowed": False,
                "reason": f"Minimum age {minimum} required in {jurisdiction}",
                "min_age": minimum,
            }
        return {"allowed": True}

    def get_disclosures(self, jurisdiction: str) -> List[str]:
        return (self.get(jurisdiction) or {}).get("required_disclosures", [])

    def get_kyc_tier(self, jurisdiction: str, amount: float) -> str:
        tiers = (self.get(jurisdiction) or {}).get("kyc_tiers", [])
        for tier in sorted(tiers, key=lambda t: t.get("threshold", 0), reverse=True):
            if amount >= tier.get("threshold", 0):
                return tier.get("level", "standard")
        return "basic"


_engine: Optional[JurisdictionRuleEngine] = None


def get_rule_engine() -> JurisdictionRuleEngine:
    global _engine
    if _engine is None:
        _engine = JurisdictionRuleEngine(settings.rules_dir)
    return _engine
