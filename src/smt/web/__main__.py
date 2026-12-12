"""python -m smt.web [--host 127.0.0.1] [--port 8000]: start the app on this computer only."""

import argparse
import sys

from smt.web.app import HOST, PORT, check_host, create_app


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m smt.web", description="Stock reports in a browser, this computer only.")
    p.add_argument("--host", default=HOST)
    p.add_argument("--port", type=int, default=PORT)
    a = p.parse_args(argv)
    try:
        check_host(a.host)
    except ValueError as e:
        sys.exit(str(e))
    import socket

    with socket.socket() as s:  # a clear message instead of uvicorn's bind error
        if s.connect_ex((a.host, a.port)) == 0:
            sys.exit(f"port {a.port} is already in use by another program; start with --port {a.port + 1}")
    import uvicorn

    print(f"Open http://{a.host}:{a.port}/  (Ctrl+C stops it)")
    uvicorn.run(create_app(), host=a.host, port=a.port, log_level="warning")


if __name__ == "__main__":
    main(sys.argv[1:])
