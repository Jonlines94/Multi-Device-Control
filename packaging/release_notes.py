"""Print the CHANGELOG.md section for one version (used as the GitHub Release notes and shown in the app)."""
import re
import sys
from pathlib import Path

version = sys.argv[1]
text = Path(__file__).resolve().parent.parent.joinpath("CHANGELOG.md").read_text(encoding="utf-8")
m = re.search(rf"^## {re.escape(version)}\b.*?$(.*?)(?=^## |\Z)", text, re.M | re.S)
print(m.group(1).strip() if m else f"Version {version}.")
