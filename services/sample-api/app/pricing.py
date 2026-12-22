"""Prices for the sample catalog, in cents."""


def price(item_id: int) -> int:
    return 500 + (item_id % 10) * 125
