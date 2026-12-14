import re

GENERIC = {"inc", "corp", "corporation", "co", "company", "ltd", "limited", "plc", "the", "class", "holdings", "group",
           "sa", "nv", "ag", "se", "lp", "llc", "trust", "fund", "etf", "usd", "and"}


def _tokens(name):
    return [w for w in re.findall(r"[a-z0-9]+", (name or "").lower()) if w not in GENERIC]


def same_entity(a, b):
    """Whether two names denote the same entity: the same first distinctive word, or one name's words inside the
    other's (Apple Inc. and APPLE INC; Grayscale Ethereum Mini Trust ETF and Ethan Allen Interiors are not)."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return False
    return ta[0] == tb[0] or set(ta) <= set(tb) or set(tb) <= set(ta)

