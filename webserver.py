"""Run the HTTP development server without starting it during import."""

import http.server

from dotenv import load_dotenv

SERVER_HOST = "127.0.0.1"
SERVER_PORT = 8000


def main() -> None:
    load_dotenv()
    from handler import ElectionServerHandler

    with http.server.ThreadingHTTPServer(
        (SERVER_HOST, SERVER_PORT), ElectionServerHandler
    ) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
