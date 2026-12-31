"""Create .env with a fresh random key. Usage: python3 scripts/setup_env.py yourname"""

import re
import secrets
import sys
from pathlib import Path

root = Path(__file__).resolve().parent.parent
target = root / ".env"
name = sys.argv[1] if len(sys.argv) > 1 else "me"

if target.exists():
    sys.exit(".env already exists; leaving it alone.")
if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
    sys.exit("Use only letters, digits, dots, dashes and underscores in the name.")

key = secrets.token_hex(32)
text = (root / ".env.example").read_text()
text = re.sub(r"^API_KEYS=.*$", f"API_KEYS={name}:{key}", text, flags=re.MULTILINE)
target.write_text(text)
target.chmod(0o600)
print(f"Wrote .env for {name}.\nYour API key: {key}")
