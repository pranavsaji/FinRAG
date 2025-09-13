

# src/finrag/extraction/metrics.py
from __future__ import annotations

import re
from typing import Any, Dict, List, Sequence, Tuple, Union

import pandas as pd

from ..utils.numbers import parse_number, pct, yoy, last3
from ..models import FactBox, Finals, Provenance

PatternLike = Union[str, re.Pattern]


def _ensure_compiled(patterns: Sequence[PatternLike] | None) -> List[re.Pattern]:
    """
    Accept a list of strings or compiled regex objects and return compiled regexes.
    Defensive fix for cases where YAML loads strings instead of regex objects.
    """
    if not patterns:
        return []
    out: List[re.Pattern] = []
    for p in patterns:
        if isinstance(p, re.Pattern):
            out.append(p)
        else:
            out.append(re.compile(str(p).strip(), re.I))
    return out


def _extract_all_rows_numbers_by_label(
    df: pd.DataFrame | None,
    patterns: Sequence[PatternLike],
    max_take: int = 16,
) -> List[Tuple[int, int, List[float]]]:
    """
    Scan the dataframe and return [(row, col, numbers...)] for any cell whose string
    label matches ANY of the provided patterns.
    """
    out: List[Tuple[int, int, List[float]]] = []
    if df is None or df.empty:
        return out

    pats = _ensure_compiled(patterns)

    for r in range(df.shape[0]):
        for c in range(df.shape[1]):
            v = df.iat[r, c]
            if isinstance(v, str) and any(p.search(v) for p in pats):
                nums: List[float] = []
                for x in df.iloc[r, c + 1 : c + 1 + max_take].values.tolist():
                    val = parse_number(x)
                    if val is not None:
                        nums.append(val)
                if nums:
                    out.append((r, c, nums))
    return out


def infer_year_labels_for_row(
    df: pd.DataFrame,
    row_idx: int,
    start_col: int,
    n_values: int,
):
    max_header_scan = min(5, row_idx)
    years: List[int] = []
    for header_row in range(max(0, row_idx - max_header_scan), row_idx):
        cand: List[int] = []
        ok = True
        for i in range(n_values):
            col = start_col + 1 + i
            if col >= df.shape[1]:
                ok = False
                break
            cell = df.iat[header_row, col]
            val = None
            if isinstance(cell, (int, float)) and not pd.isna(cell):
                iv = int(cell)
                val = iv if 1990 <= iv <= 2100 else None
            elif isinstance(cell, str):
                m = re.search(r"\b(19|20)\d{2}\b", cell)
                val = int(m.group(0)) if m else None
            if val is None:
                ok = False
                break
            cand.append(val)
        if ok and cand:
            years = cand
            break
    return years or None


def reorder_by_year(values, years):
    if not years:
        return values, years
    pairs = [(years[i], values[i]) for i in range(min(len(values), len(years)))]
    pairs = [(y, v) for y, v in pairs if y is not None]
    if not pairs:
        return values, years
    pairs.sort(key=lambda t: t[0])
    yrs_sorted = [p[0] for p in pairs]
    vals_sorted = [p[1] for p in pairs]
    return vals_sorted, yrs_sorted


def extract_run_from_position(
    df: pd.DataFrame | None,
    row: int,
    col: int,
    max_take: int = 16,
) -> List[float]:
    vals: List[float] = []
    if df is None:
        return vals
    for j in range(1, max_take + 1):
        c = col + j
        if c >= df.shape[1]:
            break
        v = df.iat[row, c]
        num = parse_number(v)
        if num is None:
            break
        vals.append(num)
    return vals


def values_from_pin_or_candidate(
    df: pd.DataFrame | None,
    pin: Dict[str, Any] | None,
    candidate_values: List[float],
    max_take: int = 16,
) -> List[float]:
    if pin and all(k in pin for k in ("row", "col")):
        run = extract_run_from_position(df, int(pin["row"]), int(pin["col"]), max_take=max_take)
        if run:
            return run[:4]
    return (candidate_values or [])[:4]


def build_factbox(pl_df, qoe_df, wc_df, patterns) -> FactBox:
    fb = FactBox()

    # revenue/gross profit
    if pl_df is not None:
        rev_cand = _extract_all_rows_numbers_by_label(pl_df, patterns.get("revenue", []))
        gp_cand = _extract_all_rows_numbers_by_label(pl_df, patterns.get("gross_profit", []))
        if rev_cand:
            fb.revenue_candidates = [{"row": r, "col": c, "values": nums[:4]} for (r, c, nums) in rev_cand]
            fb.revenue_last4 = rev_cand[0][2][:4]
        if gp_cand:
            fb.gross_profit_candidates = [{"row": r, "col": c, "values": nums[:4]} for (r, c, nums) in gp_cand]
            fb.gross_profit_last4 = gp_cand[0][2][:4]

        # derived GM% & YoY
        if fb.revenue_last4 and fb.gross_profit_last4:
            k = min(len(fb.revenue_last4), len(fb.gross_profit_last4))
            gm = [pct(fb.gross_profit_last4[i], fb.revenue_last4[i]) for i in range(k)]
            fb.gross_margin_pct_last3 = [round(x, 6) for x in last3([g for g in gm if g is not None])]
            fb.revenue_yoy_last3 = [round(x, 6) if x is not None else None for x in last3(yoy(fb.revenue_last4))]

        # EBITDA rep/adj
        rep = _extract_all_rows_numbers_by_label(pl_df, patterns.get("ebitda_reported", []))
        adj = _extract_all_rows_numbers_by_label(pl_df, patterns.get("ebitda_adjusted", []))
        if rep:
            fb.ebitda_reported_candidates = [{"row": r, "col": c, "values": nums[:4]} for (r, c, nums) in rep]
            fb.ebitda_reported_last4 = rep[0][2][:4]
        if adj:
            fb.ebitda_adjusted_candidates = [{"row": r, "col": c, "values": nums[:4]} for (r, c, nums) in adj]
            fb.ebitda_adjusted_last4 = adj[0][2][:4]

    # QoE totals
    if qoe_df is not None:
        qoe_cand = _extract_all_rows_numbers_by_label(qoe_df, [re.compile(r"^total\s*adjustments$", re.I)])
        if qoe_cand:
            if fb.ebitda_reported_last4 and fb.ebitda_adjusted_last4:
                delta = [
                    (fb.ebitda_adjusted_last4[i] - fb.ebitda_reported_last4[i])
                    for i in range(min(len(fb.ebitda_reported_last4), len(fb.ebitda_adjusted_last4)))
                ]

                def score(nums: List[float]) -> float:
                    k = min(len(nums), len(delta), 4)
                    return sum(abs(delta[j] - nums[j]) for j in range(k))

                best = min(qoe_cand, key=lambda t: score(t[2]))
                fb.qoe_total_adjustments_last4 = best[2][:4]
            else:
                fb.qoe_total_adjustments_last4 = qoe_cand[0][2][:4]

            if fb.ebitda_reported_last4 and not fb.ebitda_adjusted_last4:
                k = min(len(fb.ebitda_reported_last4), len(fb.qoe_total_adjustments_last4))
                fb.ebitda_adjusted_last4 = [
                    fb.ebitda_reported_last4[i] + fb.qoe_total_adjustments_last4[i] for i in range(k)
                ]

    # Working Capital
    if wc_df is not None:
        wc_cand = _extract_all_rows_numbers_by_label(wc_df, patterns.get("working_capital", []))
        if wc_cand:
            fb.working_capital_candidates = [{"row": r, "col": c, "values": nums[:4]} for (r, c, nums) in wc_cand]
            vals = wc_cand[0][2][:4]
            fb.working_capital_last4 = vals
            if len(vals) >= 3:
                wc_y = yoy(vals)
                if wc_y:
                    fb.working_capital_yoy_last2 = [
                        round(wc_y[-2], 6) if len(wc_y) >= 2 and wc_y[-2] is not None else None,
                        round(wc_y[-1], 6) if wc_y[-1] is not None else None,
                    ]
                    fb.working_capital_delta_last2 = [
                        round(vals[-2] - vals[-3], 2),
                        round(vals[-1] - vals[-2], 2),
                    ]
    return fb


def build_finals_from_pins(
    pl_df: pd.DataFrame | None,
    wc_df: pd.DataFrame | None,
    pins: Dict[str, Any],
    factbox: FactBox,
    provenance: Provenance,
) -> Finals:
    def df_for(pin_key: str):
        return wc_df if pin_key == "working_capital" else pl_df

    # re-extract with pins (fallback to snapshot values)
    def pull(key: str) -> List[float]:
        pin = pins.get(key)
        dfx = df_for(key)
        return values_from_pin_or_candidate(dfx, pin, (pin or {}).get("values", []), max_take=16)

    rev_vals = pull("revenue")
    gp_vals = pull("gross_profit")
    rep_vals = pull("ebitda_reported")
    adj_vals = pull("ebitda_adjusted")
    wc_vals = pull("working_capital")
    qoe_vals = factbox.qoe_total_adjustments_last4 or []

    if (not adj_vals) and rep_vals and qoe_vals:
        k = min(len(rep_vals), len(qoe_vals))
        adj_vals = [rep_vals[i] + qoe_vals[i] for i in range(k)]

    gm: List[float | None] = []
    if rev_vals and gp_vals:
        k = min(len(rev_vals), len(gp_vals))
        gm = [pct(gp_vals[i], rev_vals[i]) for i in range(k)]
    rev_yoy = yoy(rev_vals) if rev_vals else []
    wc_yoy = yoy(wc_vals) if wc_vals else []

    return Finals(
        revenue_last4=rev_vals,
        gross_profit_last4=gp_vals,
        gross_margin_pct_last3=[round(x, 6) if x is not None else None for x in last3(gm)],
        revenue_yoy_last3=[round(x, 6) if x is not None else None for x in last3(rev_yoy)],
        ebitda_reported_last4=rep_vals,
        ebitda_adjusted_last4=adj_vals,
        qoe_total_adjustments_last4=qoe_vals,
        working_capital_last4=wc_vals,
        working_capital_yoy_last2=[
            (None if not wc_yoy or len(wc_yoy) < 2 else round(wc_yoy[-2], 6)),
            (None if not wc_yoy else round(wc_yoy[-1], 6)),
        ],
        working_capital_delta_last2=[
            (None if not wc_vals or len(wc_vals) < 3 else round(wc_vals[-2] - wc_vals[-3], 2)),
            (None if not wc_vals or len(wc_vals) < 2 else round(wc_vals[-1] - wc_vals[-2], 2)),
        ],
        provenance=provenance,
    )
