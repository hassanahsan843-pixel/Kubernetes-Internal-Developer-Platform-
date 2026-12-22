"""Prices for the sample catalog, in cents."""


def price(item_id: int) -> int:
    base = 500 + (item_id % 10) * 125
    # Deliberate fault for the M1 rollback proof: fails for every tenth item.
    return base + (item_id % 10) // (item_id % 10) - 1
