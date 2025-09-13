# src/finrag/parsing/settings.py
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

@dataclass
class ParserSettings:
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
