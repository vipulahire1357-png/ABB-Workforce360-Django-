"""Run Workforce 360 with the production WSGI server."""

import argparse

from waitress import serve


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="Bind address; keep loopback behind a reverse proxy")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--threads", type=int, default=8)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535 or args.threads < 1:
        parser.error("port must be 1–65535 and threads must be positive")

    import os

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "workforce360.settings")
    from django.core.wsgi import get_wsgi_application

    serve(get_wsgi_application(), host=args.host, port=args.port, threads=args.threads)


if __name__ == "__main__":
    main()
