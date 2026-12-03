"""The demo store's sample data, shared by the three agents, and product lookup from text."""

import re

PRODUCTS = {
    "SKU-001": {"name": "Wireless Headphones", "cost": 45.00, "category": "Electronics"},
    "SKU-002": {"name": "Running Shoes", "cost": 65.00, "category": "Footwear"},
    "SKU-003": {"name": "Coffee Maker", "cost": 35.00, "category": "Appliances"},
    "SKU-004": {"name": "Yoga Mat", "cost": 15.00, "category": "Fitness"},
    "SKU-005": {"name": "Backpack", "cost": 25.00, "category": "Accessories"},
}

INVENTORY = {
    "SKU-001": {"current_stock": 150, "warehouse_capacity": 500, "reorder_point": 100},
    "SKU-002": {"current_stock": 45, "warehouse_capacity": 300, "reorder_point": 50},
    "SKU-003": {"current_stock": 200, "warehouse_capacity": 400, "reorder_point": 80},
    "SKU-004": {"current_stock": 30, "warehouse_capacity": 200, "reorder_point": 40},
    "SKU-005": {"current_stock": 75, "warehouse_capacity": 250, "reorder_point": 60},
}

# Units sold per month over the last 12 months, oldest first
SALES_HISTORY = {
    "SKU-001": [120, 135, 150, 140, 160, 155, 170, 165, 180, 175, 190, 185],
    "SKU-002": [80, 75, 90, 95, 100, 110, 105, 115, 120, 125, 130, 140],
    "SKU-003": [60, 65, 70, 55, 75, 80, 70, 85, 90, 80, 95, 100],
    "SKU-004": [40, 45, 50, 55, 60, 70, 65, 75, 80, 85, 90, 95],
    "SKU-005": [50, 55, 45, 60, 55, 65, 70, 60, 75, 70, 80, 85],
}

# Shorter words people use for a product, besides its full name
KEYWORDS = {
    "headphone": "SKU-001",
    "shoe": "SKU-002",
    "sneaker": "SKU-002",
    "coffee": "SKU-003",
    "yoga": "SKU-004",
    "backpack": "SKU-005",
    "bag": "SKU-005",
}

_SKU = re.compile(r"\bsku[-\s]?0*(\d{1,3})\b", re.IGNORECASE)


def find_product_id(text: str) -> str | None:
    """The product a piece of text is about: a SKU code ("SKU-001", "sku 4"), a full
    name ("Yoga Mat") or a keyword ("shoes"). A SKU code is returned even when the
    store doesn't carry it, so the caller can say it is unknown. None if nothing matches."""
    text = text or ""
    match = _SKU.search(text)
    if match:
        return f"SKU-{int(match.group(1)):03d}"
    lowered = text.lower()
    for sku, product in PRODUCTS.items():
        if product["name"].lower() in lowered:
            return sku
    for keyword, sku in KEYWORDS.items():
        if re.search(rf"\b{keyword}", lowered):
            return sku
    return None
