"""Run the HTTP development server without starting it during import."""

import http.server
import threading

from dotenv import load_dotenv

SERVER_HOST = "127.0.0.1"
SERVER_PORT = 8000
RETRY_SECONDS = 60


def _keep_statuses_current() -> None:
    """Apply election start and end times when they arrive, sleeping in between."""
    from models.elections import Election
    from models.elections.election import STATUS_CLOCK_CHANGED
    from services.logger import get_logger

    logger = get_logger(__name__)
    while True:
        wait: float | None = RETRY_SECONDS
        try:
            Election.refresh_statuses()
            STATUS_CLOCK_CHANGED.clear()
            seconds = Election.seconds_until_next_change()
            wait = None if seconds is None else min(seconds + 1, threading.TIMEOUT_MAX)
        except Exception:
            logger.error("Election status refresh failed", private=True)
        STATUS_CLOCK_CHANGED.wait(wait)


def main() -> None:
    load_dotenv()
    from handler import ElectionServerHandler

    threading.Thread(target=_keep_statuses_current, daemon=True).start()
    with http.server.ThreadingHTTPServer(
        (SERVER_HOST, SERVER_PORT), ElectionServerHandler
    ) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
