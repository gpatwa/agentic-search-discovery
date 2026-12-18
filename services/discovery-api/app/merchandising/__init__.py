"""Merchandising for the self-serve catalogue API: pinning, boosting, hiding and synonyms. No model involved."""

from app.merchandising.engine import apply_rules, contains_phrase, expand, matching_rules
from app.merchandising.models import (
    Boost,
    Condition,
    Pin,
    QueryRewrite,
    QuerySuggestion,
    RewriteBody,
    RewriteStatus,
    Rule,
    RuleBody,
    SynonymBody,
    SynonymSet,
)
from app.merchandising.store import DuplicateRewrite, LimitReached, MerchandisingStore, SqliteMerchandisingStore

__all__ = [
    "Boost", "Condition", "DuplicateRewrite", "LimitReached", "MerchandisingStore", "Pin", "QueryRewrite", "QuerySuggestion", "RewriteBody",
    "RewriteStatus", "Rule", "RuleBody", "SqliteMerchandisingStore",
    "SynonymBody", "SynonymSet", "apply_rules", "contains_phrase", "expand", "matching_rules",
]
