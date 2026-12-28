"""Merchandising for the self-serve catalogue API: pinning, boosting, hiding and synonyms. No model involved."""

from app.merchandising.engine import (
    apply_rules,
    contains_phrase,
    expand,
    hidden_products,
    matching_rules,
    pinned_positions,
)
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
    SuggestionBlock,
    SuggestionBlockBody,
    SynonymBody,
    SynonymSet,
)
from app.merchandising.store import (
    DuplicateBlock,
    DuplicateRewrite,
    LimitReached,
    MerchandisingStore,
    SqliteMerchandisingStore,
)

__all__ = [
    "Boost", "Condition", "DuplicateBlock", "DuplicateRewrite", "LimitReached", "MerchandisingStore", "Pin", "QueryRewrite", "QuerySuggestion", "RewriteBody",
    "RewriteStatus", "Rule", "RuleBody", "SqliteMerchandisingStore", "SuggestionBlock", "SuggestionBlockBody",
    "SynonymBody", "SynonymSet", "apply_rules", "contains_phrase", "expand", "hidden_products", "matching_rules",
    "pinned_positions",
]
