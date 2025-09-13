# src/finrag/utils/numbers.py
import re, pandas as pd
from typing import List, Optional

def parse_number(x):
    if isinstance(x, (int, float)) and pd.notna(x):
        return float(x)
    if isinstance(x, str):
        s = x.strip()
        if s in ("", "-", "—"):
            return None
        neg = s.startswith("(") and s.endswith(")")
        if neg: s = s[1:-1]
        s = s.replace(",", "")
        if re.fullmatch(r"-?\d+(\.\d+)?%", s):
            v = float(s[:-1]) / 100.0
            return -v if neg else v
        if re.fullmatch(r"-?\d+(\.\d+)?", s):
            v = float(s)
            return -v if neg else v
    return None

def pct(a, b): 
    try:
        if b in (0, None): return None
        return a / b
    except Exception: return None

def yoy(series: List[float]) -> List[Optional[float]]:
    out = []
    for i in range(1, len(series)):
        prev, curr = series[i-1], series[i]
        out.append((curr/prev - 1.0) if (prev not in (None, 0)) else None)
    return out

def last3(v): return v[-3:] if len(v) >= 3 else v
def safe_round2(x): return None if x is None else round(x, 2)
