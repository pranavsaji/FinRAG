# src/finrag/models.py
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

@dataclass
class Pin:
    sheet: str
    row: int
    col: int
    values: List[float] = field(default_factory=list)

@dataclass
class Provenance:
    workbook: str
    pl_sheet: Optional[str] = None
    wc_sheet: Optional[str] = None
    qoe_sheet: Optional[str] = None
    pins: Dict[str, Pin] = field(default_factory=dict)

@dataclass
class FactBox:
    revenue_last4: List[float] = field(default_factory=list)
    gross_profit_last4: List[float] = field(default_factory=list)
    gross_margin_pct_last3: List[Optional[float]] = field(default_factory=list)
    revenue_yoy_last3: List[Optional[float]] = field(default_factory=list)
    ebitda_reported_last4: List[float] = field(default_factory=list)
    qoe_total_adjustments_last4: List[float] = field(default_factory=list)
    ebitda_adjusted_last4: List[float] = field(default_factory=list)
    working_capital_last4: List[float] = field(default_factory=list)
    working_capital_yoy_last2: List[Optional[float]] = field(default_factory=list)
    working_capital_delta_last2: List[Optional[float]] = field(default_factory=list)

    # raw candidates (for UI pinning)
    revenue_candidates: List[Dict[str, Any]] = field(default_factory=list)
    gross_profit_candidates: List[Dict[str, Any]] = field(default_factory=list)
    ebitda_reported_candidates: List[Dict[str, Any]] = field(default_factory=list)
    ebitda_adjusted_candidates: List[Dict[str, Any]] = field(default_factory=list)
    working_capital_candidates: List[Dict[str, Any]] = field(default_factory=list)

@dataclass
class Finals:
    revenue_last4: List[float]
    gross_profit_last4: List[float]
    gross_margin_pct_last3: List[Optional[float]]
    revenue_yoy_last3: List[Optional[float]]
    ebitda_reported_last4: List[float]
    ebitda_adjusted_last4: List[float]
    qoe_total_adjustments_last4: List[float]
    working_capital_last4: List[float]
    working_capital_yoy_last2: List[Optional[float]]
    working_capital_delta_last2: List[Optional[float]]
    provenance: Provenance
