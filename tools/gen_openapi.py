"""Write the API's OpenAPI document to docs/reference/openapi-v1.json (UPS-BE-31).

    python tools/gen_openapi.py          # regenerate
    python tools/gen_openapi.py --check  # exit 1 if the committed file is stale (CI runs this via the tests)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "docs" / "reference" / "openapi-v1.json"


def render() -> str:
    sys.path.insert(0, str(ROOT))
    from bookstore.api import create_app
    from bookstore.config import Settings
    from bookstore.db import connect

    app = create_app(Settings(db_path=Path(":memory:")), conn=connect(":memory:"))
    return json.dumps(app.openapi(), indent=2, sort_keys=True) + "\n"


def main() -> int:
    text = render()
    if "--check" in sys.argv:
        if not TARGET.exists() or TARGET.read_text() != text:
            print(f"{TARGET.relative_to(ROOT)} is stale: run python tools/gen_openapi.py", file=sys.stderr)
            return 1
        return 0
    TARGET.write_text(text)
    print(f"wrote {TARGET.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
