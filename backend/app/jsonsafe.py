"""Recursively convert pandas/numpy values (Timestamps, NaN/NaT, numpy scalar
types) into plain JSON-serialisable Python values, for tool results returned
to the Claude API and for API responses."""
from __future__ import annotations

import math
from datetime import datetime

import numpy as np
import pandas as pd


def to_json_safe(value):
    if value is None:
        return None
    if isinstance(value, (pd.Timestamp, datetime)):
        if pd.isna(value):
            return None
        return value.isoformat()
    if isinstance(value, float) and math.isnan(value):
        return None
    if isinstance(value, (np.generic,)):
        return value.item()
    if isinstance(value, dict):
        return {k: to_json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_json_safe(v) for v in value]
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    return value
