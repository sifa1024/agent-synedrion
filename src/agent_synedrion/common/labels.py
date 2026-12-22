"""Label parsing and validation (ADR-0004 §3).

A label is `namespace:value`. Known namespaces: cap, tier, provider, tool, role,
billing.
Unknown namespaces are rejected so that typos fail loudly instead of silently never matching.
"""

KNOWN_NAMESPACES = frozenset({"cap", "tier", "provider", "tool", "role", "billing"})

# On an agent whose calls a subscription pays for, so that they don't cost extra (ADR-0003).
PAID_BY_SUBSCRIPTION = "billing:subscription"


def validate_label(label: str) -> str:
    """Returns `label` unchanged if it is `namespace:value` with a known namespace.

    Raises ValueError otherwise. The message leaves the label out: config errors show it,
    and must not repeat what is in a config file.
    """
    namespace, sep, value = label.partition(":")
    if not sep or not namespace or not value:
        raise ValueError("not a label (expected 'namespace:value')")
    if namespace not in KNOWN_NAMESPACES:
        known = ", ".join(sorted(KNOWN_NAMESPACES))
        raise ValueError(f"unknown label namespace; known: {known}")
    return label
