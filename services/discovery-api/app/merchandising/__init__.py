"""Merchandising for the self-serve catalogue API: pinning, boosting, hiding and synonyms. No model involved."""

from app.merchandising.engine import apply_rules, contains_phrase, expand, matching_rules
from app.merchandising.models import Boost, Condition, Pin, Rule, RuleBody, SynonymBody, SynonymSet
from app.merchandising.store import LimitReached, MerchandisingStore, SqliteMerchandisingStore

__all__ = [
    "Boost", "Condition", "LimitReached", "MerchandisingStore", "Pin", "Rule", "RuleBody", "SqliteMerchandisingStore",
    "SynonymBody", "SynonymSet", "apply_rules", "contains_phrase", "expand", "matching_rules",
]
