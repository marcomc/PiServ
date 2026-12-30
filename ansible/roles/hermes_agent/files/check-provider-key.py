"""Check that an initially provisioned provider key is present."""

import sys
from dotenv import dotenv_values

sys.exit(0 if (dotenv_values(sys.argv[1]).get("OPENAI_API_KEY") or "").strip() else 1)
