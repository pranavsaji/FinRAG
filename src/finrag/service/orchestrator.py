# src/finrag/service/orchestrator.py
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import pandas as pd

from finrag.parsing.settings import ParserSettings
from finrag.parsing.workbook_parser import parse_workbooks
from finrag.extraction.registry import load_patterns
from finrag.extraction.metrics import build_factbox, build_finals_from_pins
from finrag.models import Provenance


PathLike = Union[str, Path]

# Compute canonical repo directories based on this file's location:
# .../repo/src/finrag/service/orchestrator.py
_SRC_DIR = Path(__file__).resolve().parents[2]   # /repo/src
_REPO_ROOT = _SRC_DIR.parent                     # /repo


def _to_dict(obj: Any) -> Dict[str, Any]:
    """Best-effort, non-invasive conversion to a plain dict."""
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return obj
    if hasattr(obj, "dict") and callable(getattr(obj, "dict")):
        try:
            return obj.dict()  # pydantic models
        except Exception:
            pass
    if hasattr(obj, "__dict__"):
        try:
            return dict(obj.__dict__)
        except Exception:
            pass
    # Fallback (may raise if obj is not mappable)
    try:
        return dict(obj)
    except Exception:
        # last resort: return a shallow, string-keyed view where possible
        try:
            return {k: getattr(obj, k) for k in dir(obj) if not k.startswith("_")}
        except Exception:
            return {"value": obj}


def _resolve_patterns_path(patterns_path: Optional[PathLike]) -> Path:
    """
    Resolve patterns.yml in a robust order:
      1) Explicit path if provided (absolute or relative to CWD)
      2) Repo root: <repo>/patterns.yml
      3) Source dir: <repo>/src/patterns.yml
      4) Current working directory: ./patterns.yml
    """
    candidates: List[Path] = []
    if patterns_path:
        p = Path(patterns_path)
        # If the caller passed a relative path, respect CWD semantics
        candidates.append(p if p.is_absolute() else Path.cwd() / p)

    candidates.extend(
        [
            _REPO_ROOT / "patterns.yml",
            _SRC_DIR / "patterns.yml",
            Path.cwd() / "patterns.yml",
        ]
    )

    for cand in candidates:
        if cand.exists():
            return cand

    raise FileNotFoundError(
        "Could not find patterns.yml. Looked in: "
        + ", ".join(str(c) for c in candidates)
    )


def load_workbook_dfs(
    xlsx_path: PathLike,
    pl_name: Optional[str],
    qoe_name: Optional[str],
    wc_name: Optional[str],
) -> Tuple[Optional[pd.DataFrame], Optional[pd.DataFrame], Optional[pd.DataFrame]]:
    """
    Load the three key sheets as raw DataFrames (no headers), or None if name is None.
    """
    xlsx_path = str(xlsx_path)
    pl_df = (
        pd.read_excel(xlsx_path, sheet_name=pl_name, header=None, dtype=object)
        if pl_name
        else None
    )
    qoe_df = (
        pd.read_excel(xlsx_path, sheet_name=qoe_name, header=None, dtype=object)
        if qoe_name
        else None
    )
    wc_df = (
        pd.read_excel(xlsx_path, sheet_name=wc_name, header=None, dtype=object)
        if wc_name
        else None
    )
    return pl_df, qoe_df, wc_df


def compute_pipeline(
    xlsx_paths: List[Path],
    parser_settings: ParserSettings,
    sheet_names: Tuple[Optional[str], Optional[str], Optional[str]],
    pins: Dict[str, Any],
    patterns_path: Optional[PathLike] = None,
) -> Tuple[pd.DataFrame, Dict[str, Any], Dict[str, Any]]:
    """
    End-to-end pipeline:
      1) Parse workbooks into CSV tables + summary DataFrame (enterprise parser).
      2) Build 'factbox' (auto-computed metrics, candidates, etc).
      3) Build 'finals' (source-of-truth values re-extracted from pinned locations).

    Args:
        xlsx_paths: List of .xlsx file paths (at least one). The first is used for
                    re-extraction and provenance scope (mirrors original behavior).
        parser_settings: ParserSettings for table extraction.
        sheet_names: Tuple of (pl_sheet_name, qoe_sheet_name, wc_sheet_name).
        pins: User-selected pinned (row, col) blocks for re-extraction.
        patterns_path: Optional explicit path to patterns.yml (regex label registry).

    Returns:
        summary: pd.DataFrame describing extracted tables (workbook, sheet, rows, cols, csv_path, etc).
        factbox: dict with computed series and candidates.
        finals: dict with re-extracted, pinned source-of-truth values + provenance.

    Raises:
        FileNotFoundError: if patterns.yml cannot be located by resolution rules.
        ValueError: if xlsx_paths is empty.
    """
    if not xlsx_paths:
        raise ValueError("compute_pipeline: xlsx_paths must contain at least one workbook.")

    # 1) Parse all provided workbooks (writes CSVs under settings.outdir)
    summary = parse_workbooks(xlsx_paths, parser_settings)

    # 2) Resolve sheet names & load the first workbook for metric extraction
    xlsx_path = xlsx_paths[0]
    pl_name, qoe_name, wc_name = sheet_names
    pl_df, qoe_df, wc_df = load_workbook_dfs(xlsx_path, pl_name, qoe_name, wc_name)

    # 3) Load label patterns (robust path resolution)
    patterns_file = _resolve_patterns_path(patterns_path)
    patterns = load_patterns(patterns_file)

    # 4) Build factbox (auto-computed metrics + candidates)
    factbox_obj = build_factbox(pl_df, qoe_df, wc_df, patterns)

    # 5) Finals from pinned row/col positions (source-of-truth)
    prov = Provenance(
        workbook=Path(xlsx_path).name,
        pl_sheet=pl_name,
        wc_sheet=wc_name,
        qoe_sheet=qoe_name,
        pins=pins,
    )
    finals_obj = build_finals_from_pins(pl_df, wc_df, pins, factbox_obj, prov)

    return summary, _to_dict(factbox_obj), _to_dict(finals_obj)


__all__ = [
    "compute_pipeline",
    "load_workbook_dfs",
]
