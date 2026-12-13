"""Start the single hosted container:  python -m app.render

1. Set the production environment (app.production: console notifications, Groq only...).
2. Serve on $PORT. The pipeline and the models run in this same process, and so does the
   mock bank, on localhost.
3. On an empty (or changed) database, app.bootstrap fills it in a background thread once
   the server is listening, so the host's health check passes while it works.
"""

from __future__ import annotations

import functools
import os

from app import bootstrap, production


def main() -> None:
    production.apply()
    url = os.environ["DATABASE_URL"]

    import uvicorn
    from riq_pipeline.logjson import setup_logging

    from app import mock_bank
    from app.main import create_app

    setup_logging("gateway-api")
    bank = mock_bank.load()  # here, before any other thread imports anything
    serve_bank = functools.cache(functools.partial(mock_bank.start, production.MOCK_BANK_PORT, app=bank))

    def prepare() -> None:
        bootstrap.bootstrap(url, serve_bank)
        serve_bank()

    if bootstrap.up_to_date(url):
        serve_bank()
        app = create_app()
    else:
        app = create_app(prepare=prepare)
    # Keep-alive longer than uvicorn's 5 s: on 0.1 CPU the event loop can stall that long,
    # and the proxy in front then reuses a connection that is just being closed.
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT") or 8000), log_config=None,
                timeout_keep_alive=75)


if __name__ == "__main__":
    main()
