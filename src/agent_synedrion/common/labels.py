"""Label parsing and validation (ADR-0004 §3).

A label is `namespace:value`. Known namespaces: cap, tier, provider, tool, role.
Unknown namespaces are rejected so that typos fail loudly instead of silently never matching.
"""

KNOWN_NAMESPACES = frozenset({"cap", "tier", "provider", "tool", "role"})


def validate_label(label: str) -> str:
    """Returns `label` unchanged if it is `namespace:value` with a known namespace.

    Raises ValueError otherwise.
    """
    namespace, sep, value = label.partition(":")
    if not sep or not namespace or not value:
        raise ValueError(f"not a label (expected 'namespace:value'): {label!r}")
    if namespace not in KNOWN_NAMESPACES:
        known = ", ".join(sorted(KNOWN_NAMESPACES))
        raise ValueError(f"unknown label namespace {namespace!r} in {label!r}; known: {known}")
    return label
