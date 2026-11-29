"""Write the gateway's OpenAPI schema to a file (for the console's generated types).

    uv run python -m app.export_openapi ../../frontend/openapi.json

Needs no database or secrets: it builds the app with placeholder settings and
never starts it.
"""

import json
import sys
from pathlib import Path

from app.config import Settings
from app.main import create_app


def main() -> None:
    placeholder = Settings(app_database_url="postgresql://unused", bank_api_key="unused",
                           jwt_secret="x" * 32, accounts=())
    schema = create_app(placeholder, pipeline_factory=lambda *a: None).openapi()
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("openapi.json")
    out.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {out} ({len(schema['paths'])} paths, {len(schema['components']['schemas'])} schemas)")


if __name__ == "__main__":
    main()
