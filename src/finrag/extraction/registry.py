# src/finrag/extraction/registry.py
from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Union

import yaml

PatternLike = Union[str, re.Pattern]

def _compile_one(pat: PatternLike) -> re.Pattern:
    if isinstance(pat, re.Pattern):
        return pat
    return re.compile(str(pat).strip(), re.I)

def load_patterns(path: Union[str, Path]) -> Dict[str, List[re.Pattern]]:
    """
    Load patterns.yml and return a dict[str, list[re.Pattern]].
    Accepts either strings or regexes in YAML; everything is compiled case-insensitively.
    """
    text = Path(path).read_text(encoding="utf-8")
    raw = yaml.safe_load(text) or {}

    out: Dict[str, List[re.Pattern]] = {}
    for key, val in raw.items():
        if val is None:
            out[key] = []
        elif isinstance(val, (list, tuple)):
            out[key] = [_compile_one(v) for v in val]
        else:
            out[key] = [_compile_one(val)]
    return out
