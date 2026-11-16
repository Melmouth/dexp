#!/usr/bin/env python3
"""Regenerate the packaged API v1 request schema from server DTOs."""
from pathlib import Path
import json

from harness.product.api_schema import api_schema


if __name__=='__main__':
    target=Path(__file__).resolve().parent.parent/'product/schemas/api-v1.json'
    target.write_text(json.dumps(api_schema(),ensure_ascii=False,indent=2)+'\n')
