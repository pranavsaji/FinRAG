# src/finrag/utils/xl.py
import re
def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower()) if isinstance(s, str) else ""

def find_sheet(sheets, wanted):
    wn = norm(wanted)
    for s in sheets:
        if norm(s) == wn: return s
    for s in sheets:
        if wn in norm(s): return s
    return None
