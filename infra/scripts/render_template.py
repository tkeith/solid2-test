#!/usr/bin/env python3
import os
import re
import sys
from pathlib import Path

if len(sys.argv) != 3:
    print(f"usage: {sys.argv[0]} TEMPLATE OUTPUT", file=sys.stderr)
    sys.exit(1)

src = Path(sys.argv[1])
dst = Path(sys.argv[2])
text = src.read_text()
pattern = re.compile(r"\{\{([A-Z0-9_]+)\}\}")
missing = sorted({m.group(1) for m in pattern.finditer(text) if m.group(1) not in os.environ})
if missing:
    print("missing environment variables: " + ", ".join(missing), file=sys.stderr)
    sys.exit(2)
text = pattern.sub(lambda m: os.environ[m.group(1)], text)
dst.parent.mkdir(parents=True, exist_ok=True)
dst.write_text(text)
