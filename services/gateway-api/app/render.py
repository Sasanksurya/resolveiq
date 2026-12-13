"""Start the single hosted container:  python -m app.render

1. Set the production environment (app.production: console notifications, Groq only...).
2. Make the database ready (app.bootstrap, in its own process so its memory is returned).
3. Start the mock bank on localhost, then serve the gateway on $PORT. The pipeline and
   the models run in this same process.
"""

from __future__ import annotations

import os
import subprocess
import sys

from app import bootstrap, production


def main() -> None:
    production.apply()
    if not bootstrap.up_to_date(os.environ["DATABASE_URL"]):  # no second interpreter on a normal start
        subprocess.run([sys.executable, "-m", "app.bootstrap"], check=True)

    import uvicorn

    from app import mock_bank

    mock_bank.start(production.MOCK_BANK_PORT)
    # Keep-alive longer than uvicorn's 5 s: on 0.1 CPU the event loop can stall that long,
    # and the proxy in front then reuses a connection that is just being closed.
    uvicorn.run("app.server:app", host="0.0.0.0", port=int(os.environ.get("PORT") or 8000), workers=1,
                timeout_keep_alive=75)


if __name__ == "__main__":
    main()
