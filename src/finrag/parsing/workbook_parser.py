"""
Workbook parser that extracts multiple irregular tables from messy Excel sheets.

This module refactors your original `excel_multi_table_parser.py` into a reusable unit:
- Cleans cells and builds a non-empty mask
- Finds connected components of cells to detect table blocks
- Morphological close (dilate+erode) to bridge single-cell gaps
- Recursively splits blocks by empty rows/cols
- Heuristically promotes a header row (optional)
- Writes each detected table to CSV and returns a summary DataFrame

The public entry point is `parse_workbooks(inputs, settings)`.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List, Tuple, Optional

import numpy as np
import pandas as pd
import re

try:
    import openpyxl  # ensures engine available
except Exception:
    pass

# import ParserSettings from sibling settings module if present
try:
    from .settings import ParserSettings
except Exception:
    @dataclass
    class ParserSettings:
        """
        Fallback inline definition if .settings is not available.
        """
        min_rows: int = 2
        min_cols: int = 2
        min_nonempty_cells: int = 10
        min_density: float = 0.15
        row_gap_thresh: float = 0.90
        col_gap_thresh: float = 0.90
        min_gap_rows: int = 1
        min_gap_cols: int = 1
        morph_iters: int = 1
        headerize: bool = True
        header_string_ratio: float = 0.5
        outdir: Path = Path("./tables_out")
        write_summary: bool = True
        csv_header: Optional[bool] = None


# ---------------- UTILITIES ---------------------------------------------------------


def clean_cell(v):
    if pd.isna(v):
        return np.nan
    if isinstance(v, str):
        s = v.strip()
        return np.nan if s == "" else s
    return v


def nonempty_mask(df: pd.DataFrame):
    """
    Return (mask, cleaned_df) where mask is boolean non-null indicator for cleaned cells.
    """
    try:
        cleaned = df.map(clean_cell)
    except AttributeError:
        cleaned = df.applymap(clean_cell)
    return cleaned.notna(), cleaned


def bbox_of_coords(coords: List[Tuple[int, int]]):
    rs = [r for r, _ in coords]
    cs = [c for _, c in coords]
    return min(rs), max(rs), min(cs), max(cs)


def connected_components(mask: np.ndarray):
    """
    4-neighborhood flood-fill to extract connected components of the non-empty mask.
    Returns a list of component coordinate lists.
    """
    R, C = mask.shape
    visited = np.zeros_like(mask, dtype=bool)
    comps = []
    for r in range(R):
        for c in range(C):
            if mask[r, c] and not visited[r, c]:
                q = [(r, c)]
                visited[r, c] = True
                comp = [(r, c)]
                qi = 0
                while qi < len(q):
                    cr, cc = q[qi]
                    qi += 1
                    for dr, dc in [(-1, 0), (1, 0), (0, -1), (0, 1)]:
                        nr, nc = cr + dr, cc + dc
                        if 0 <= nr < R and 0 <= nc < C and mask[nr, nc] and not visited[nr, nc]:
                            visited[nr, nc] = True
                            q.append((nr, nc))
                            comp.append((nr, nc))
                comps.append(comp)
    return comps


def trim_border_empty(df: pd.DataFrame) -> pd.DataFrame:
    """
    Remove fully-empty rows/cols from the outer border of a block.
    """
    row_nonempty = df.apply(lambda r: r.notna().any(), axis=1)
    col_nonempty = df.apply(lambda c: c.notna().any(), axis=0)
    if not row_nonempty.any() or not col_nonempty.any():
        return df.iloc[0:0, 0:0]
    r_idx = np.where(row_nonempty.values)[0]
    c_idx = np.where(col_nonempty.values)[0]
    r0, r1 = r_idx.min(), r_idx.max()
    c0, c1 = c_idx.min(), c_idx.max()
    return df.iloc[r0 : r1 + 1, c0 : c1 + 1]


def morph_close(mask: np.ndarray, iters: int = 1) -> np.ndarray:
    """
    Very small morphological closing (dilate then erode) to bridge 1-cell gaps.
    """
    if iters <= 0:
        return mask.copy()

    def dilate(m):
        R, C = m.shape
        out = m.copy()
        for r in range(R):
            for c in range(C):
                if not m[r, c]:
                    for dr, dc in [(-1, 0), (1, 0), (0, -1), (0, 1)]:
                        nr, nc = r + dr, c + dc
                        if 0 <= nr < R and 0 <= nc < C and m[nr, nc]:
                            out[r, c] = True
                            break
        return out

    def erode(m):
        R, C = m.shape
        out = m.copy()
        for r in range(R):
            for c in range(C):
                if m[r, c]:
                    ok = True
                    for dr, dc in [(-1, 0), (1, 0), (0, -1), (0, 1)]:
                        nr, nc = r + dr, c + dc
                        if 0 <= nr < R and 0 <= nc < C:
                            if not m[nr, nc]:
                                ok = False
                                break
                    if not ok:
                        out[r, c] = False
        return out

    out = mask.copy()
    for _ in range(iters):
        out = dilate(out)
        out = erode(out)
    return out


def split_by_empty_lines(block: pd.DataFrame, axis: int, emptiness_thresh: float, min_gap_len: int):
    """
    Split a block along runs of empty rows (axis=0) or empty columns (axis=1)
    when the fraction of emptiness crosses `emptiness_thresh` for >= `min_gap_len`.
    """
    if block.empty:
        return [block]
    if axis == 0:
        totals = block.shape[1]
        emptiness = 1.0 - (block.notna().sum(axis=1) / max(1, totals))
    else:
        totals = block.shape[0]
        emptiness = 1.0 - (block.notna().sum(axis=0) / max(1, totals))
    sep = emptiness >= emptiness_thresh
    if not sep.any():
        return [block]
    indices = np.where(sep.values)[0]
    if len(indices) == 0:
        return [block]

    ranges = []
    start = indices[0]
    prev = indices[0]
    for i in indices[1:]:
        if i == prev + 1:
            prev = i
        else:
            ranges.append((start, prev))
            start, prev = i, i
    ranges.append((start, prev))
    cut_ranges = [(a, b) for (a, b) in ranges if (b - a + 1) >= min_gap_len]
    if not cut_ranges:
        return [block]

    parts = []
    last = -1
    for (a, b) in cut_ranges:
        part = block.iloc[last + 1 : a, :] if axis == 0 else block.iloc[:, last + 1 : a]
        if not part.empty:
            parts.append(part)
        last = b
    tail = block.iloc[last + 1 :, :] if axis == 0 else block.iloc[:, last + 1 :]
    if not tail.empty:
        parts.append(tail)
    return parts if parts else [block]


def recursive_split(block: pd.DataFrame, settings: ParserSettings) -> List[pd.DataFrame]:
    """
    Breadth-first recursive split of a candidate block by empty rows and columns,
    until parts are indivisible under the configured thresholds.
    """
    queue = [block]
    out: List[pd.DataFrame] = []
    while queue:
        cur = queue.pop(0)
        row_parts = split_by_empty_lines(
            cur, axis=0, emptiness_thresh=settings.row_gap_thresh, min_gap_len=settings.min_gap_rows
        )
        if len(row_parts) == 1:
            col_parts = split_by_empty_lines(
                cur, axis=1, emptiness_thresh=settings.col_gap_thresh, min_gap_len=settings.min_gap_cols
            )
            if len(col_parts) == 1:
                out.append(cur)
            else:
                queue.extend(col_parts)
        else:
            queue.extend(row_parts)
    return out


def _dedupe_cols(cols: list) -> list:
    seen = {}
    out = []
    for c in cols:
        base = c if c else "col"
        if base not in seen:
            seen[base] = 0
            out.append(base)
        else:
            seen[base] += 1
            out.append(f"{base}.{seen[base]}")
    return out


def promote_header(df: pd.DataFrame, settings: ParserSettings) -> Tuple[pd.DataFrame, bool]:
    """
    Select a header row among the first 3 rows based on highest string ratio,
    if it exceeds `header_string_ratio`. Returns (body, used_header_flag).
    """
    if df.empty or df.shape[0] < 1:
        return df, False
    k = min(3, df.shape[0])
    best_row = None
    best_ratio = -1.0
    for r in range(k):
        row = df.iloc[r]
        non_na = row.dropna()
        if len(non_na) == 0:
            continue
        str_ratio = (non_na.map(lambda x: isinstance(x, str)).sum()) / len(non_na)
        if str_ratio > best_ratio:
            best_ratio = str_ratio
            best_row = r
    if best_row is not None and best_ratio >= settings.header_string_ratio:
        cols = df.iloc[best_row].astype(str).fillna("")
        body = df.iloc[best_row + 1 :].reset_index(drop=True).copy()
        body.columns = _dedupe_cols(cols.tolist())
        return body, True
    return df, False


def extract_tables_from_sheet(cleaned: pd.DataFrame, settings: ParserSettings) -> List[pd.DataFrame]:
    """
    Using connected components over the non-empty mask, produce candidate table blocks,
    trim borders, and recursively split by empty lines, finally filtering by density.
    """
    mask = cleaned.notna().values.astype(bool)
    if settings.morph_iters > 0:
        mask = morph_close(mask, iters=settings.morph_iters)
    comps = connected_components(mask)
    # Sort by top-left corner to have deterministic order
    comps = sorted(comps, key=lambda comp: bbox_of_coords(comp)[:2])

    results: List[pd.DataFrame] = []
    for comp in comps:
        r0, r1, c0, c1 = bbox_of_coords(comp)
        block = cleaned.iloc[r0 : r1 + 1, c0 : c1 + 1]
        block = trim_border_empty(block)
        parts = recursive_split(block, settings)
        for p in parts:
            p = trim_border_empty(p)
            if p.shape[0] < settings.min_rows or p.shape[1] < settings.min_cols:
                continue
            nonempty = int(p.notna().sum().sum())
            area = p.shape[0] * p.shape[1]
            density = (nonempty / area) if area > 0 else 0.0
            if nonempty < settings.min_nonempty_cells or density < settings.min_density:
                continue
            results.append(p)
    return results


def sanitize_name(s: str) -> str:
    bad = '<>:"/\\|?*'
    for ch in bad:
        s = s.replace(ch, "_")
    return s.replace(" ", "_")


# ---------------- PUBLIC API --------------------------------------------------------


def parse_workbooks(inputs: List[str | Path], settings: ParserSettings) -> pd.DataFrame:
    """
    Parse one or more Excel workbooks, extract all tables, and write them to CSV.

    :param inputs: list of paths to .xlsx files
    :param settings: ParserSettings
    :return: DataFrame summary with columns:
             [workbook, sheet, table_index, rows, cols, nonempty_cells, density, headerized, csv_path]
    """
    settings.outdir.mkdir(parents=True, exist_ok=True)
    summary_rows = []

    for xlsx in inputs:
        xlsx = Path(xlsx)
        if not xlsx.exists():
            print(f"[WARN] Missing file: {xlsx}")
            continue

        # Use stem (no extension) for a clean workbook name
        wb_name = sanitize_name(xlsx.stem)

        try:
            xls = pd.ExcelFile(xlsx, engine="openpyxl")
        except Exception as e:
            print(f"[ERROR] Failed to open {wb_name}: {e}")
            continue

        for sheet in xls.sheet_names:
            try:
                raw = pd.read_excel(xlsx, sheet_name=sheet, header=None, dtype=object, engine="openpyxl")
            except Exception as e:
                print(f"[ERROR] Failed to read {wb_name}::{sheet}: {e}")
                continue

            _, cleaned = nonempty_mask(raw)
            tables = extract_tables_from_sheet(cleaned, settings)

            base_dir = settings.outdir / sanitize_name(wb_name) / sanitize_name(sheet)
            base_dir.mkdir(parents=True, exist_ok=True)

            for i, t in enumerate(tables, start=1):
                used_header = False
                out_df = t.copy()

                header_flag = settings.csv_header
                if header_flag is None and settings.headerize:
                    out_df, used_header = promote_header(out_df, settings)
                    header_flag = True if used_header else False
                elif header_flag is None:
                    header_flag = False

                out_df = trim_border_empty(out_df)
                out_path = base_dir / f"table_{i:02d}.csv"
                out_df.to_csv(out_path, index=False, header=header_flag)

                nonempty = int(out_df.notna().sum().sum())
                area = out_df.shape[0] * out_df.shape[1] if out_df.size > 0 else 0
                density = (nonempty / area) if area else 0.0

                summary_rows.append(
                    {
                        "workbook": wb_name,
                        "sheet": sheet,
                        "table_index": i,
                        "rows": out_df.shape[0],
                        "cols": out_df.shape[1],
                        "nonempty_cells": nonempty,
                        "density": round(float(density), 3),
                        "headerized": bool(used_header),
                        "csv_path": str(out_path),
                    }
                )

    summary_df = pd.DataFrame(summary_rows).sort_values(
        ["workbook", "sheet", "table_index"], ignore_index=True
    )
    if settings.write_summary:
        summary_csv = settings.outdir / "summary.csv"
        summary_df.to_csv(summary_csv, index=False)
    return summary_df
