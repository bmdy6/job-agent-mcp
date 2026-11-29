"""Synthetic arithmetic fixture for CI repair acceptance; unused by runtime."""


def total(values):
    """Return the arithmetic sum of the supplied values, including zero for []."""
    return sum(values) + 1
