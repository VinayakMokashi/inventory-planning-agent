"""The store's reorder rule, in plain code. No model is involved here.

    reorder point  = lead time (days) x average daily demand
    reorder needed = current stock <= reorder point
    order quantity = enough stock for one lead time, rounded up to whole units

This is the classic reorder-point rule ("reorder when stock <= lead time x
average daily demand"). The agent's tools and the output guardrail both use it,
so the model can explain a decision but never change it.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime

SKU_PATTERN = re.compile(r"\bsku[\s_-]*0*(\d{1,3})\b", re.IGNORECASE)


def normalize_sku(text: str) -> str | None:
    """'sku1', 'SKU-001' and 'sku 01' all become 'SKU001'. None if there is no SKU id."""
    match = SKU_PATTERN.search(text or "")
    return f"SKU{int(match.group(1)):03d}" if match else None


def find_skus(text: str) -> list[str]:
    """Every SKU id mentioned in a text, in order, without repeats."""
    return list(dict.fromkeys(f"SKU{int(m.group(1)):03d}" for m in SKU_PATTERN.finditer(text or "")))


@dataclass(frozen=True)
class Product:
    sku_id: str
    name: str
    category: str
    current_stock: int
    avg_daily_demand: float
    lead_time_days: int
    updated_at: datetime | None = None

    @property
    def days_of_stock(self) -> float | None:
        """How long the stock lasts at the average demand (None when nothing sells)."""
        return self.current_stock / self.avg_daily_demand if self.avg_daily_demand > 0 else None

    @property
    def reorder_point(self) -> float:
        return self.lead_time_days * self.avg_daily_demand

    @property
    def reorder_needed(self) -> bool:
        return self.avg_daily_demand > 0 and self.current_stock <= self.reorder_point

    @property
    def order_quantity(self) -> int:
        """The standard order: one lead time of demand, in whole units."""
        return math.ceil(self.reorder_point)

    def facts(self) -> str:
        days = "no demand" if self.days_of_stock is None else f"lasts {self.days_of_stock:.1f} days"
        return (f"{self.current_stock} units in stock, {self.avg_daily_demand:g}/day average demand, "
                f"{self.lead_time_days}-day lead time; stock {days}; reorder point {self.reorder_point:g} units")

    def decision(self) -> str:
        """The rule's answer, worded the same way every time."""
        head = f"{self.sku_id} ({self.name})"
        if self.avg_daily_demand <= 0:
            return f"NO REORDER NEEDED for {head}: no recent demand, {self.current_stock} units in stock."
        basis = (f"the reorder point of {self.reorder_point:g} units ({self.avg_daily_demand:g}/day average demand "
                 f"x {self.lead_time_days}-day lead time); stock lasts {self.days_of_stock:.1f} days")
        if self.reorder_needed:
            where = "at" if math.isclose(self.current_stock, self.reorder_point) else "below"
            return (f"REORDER NEEDED for {head}: stock of {self.current_stock} units is {where} {basis}. "
                    f"Order {self.order_quantity} units now.")
        return (f"NO REORDER NEEDED for {head} yet: stock of {self.current_stock} units is above {basis}. "
                f"When stock falls to {self.reorder_point:g} units, order {self.order_quantity} units.")

    def to_dict(self) -> dict:
        return {
            "sku_id": self.sku_id,
            "name": self.name,
            "category": self.category,
            "current_stock": self.current_stock,
            "avg_daily_demand": self.avg_daily_demand,
            "lead_time_days": self.lead_time_days,
            "days_of_stock": None if self.days_of_stock is None else round(self.days_of_stock, 1),
            "reorder_point": self.reorder_point,
            "reorder_needed": self.reorder_needed,
            "order_quantity": self.order_quantity,
            "decision": self.decision(),
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
