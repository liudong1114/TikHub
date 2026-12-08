"""TikHub local entrypoint."""

from __future__ import annotations

import argparse
import os
import signal
import socket
import threading
import webbrowser

from tikhub.server import create_server


def _get_lan_ip() -> str:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except Exception:
        return "127.0.0.1"


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="TikHub - Personal GitHub Discovery Feed")
    parser.add_argument("--host", default="0.0.0.0", help="Bind host (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765, 0 for ephemeral)")
    parser.add_argument("--no-open", action="store_true", help="Do not open browser automatically")
    parser.add_argument("--db-path", default="", help="Custom SQLite database file path")
    parser.add_argument(
        "--ready-marker",
        action="store_true",
        help="Print flushed TIKHUB_READY <url> line once bound",
    )
    return parser.parse_args(argv)


def main(argv=None) -> None:
    args = parse_args(argv)

    base_dir = os.path.dirname(os.path.abspath(__file__))
    db_path = args.db_path.strip() if args.db_path else os.path.join(base_dir, "data", "tikhub.db")
    static_dir = os.path.join(base_dir, "static")

    server, _ = create_server(
        host=args.host,
        port=args.port,
        db_path=db_path,
        static_dir=static_dir,
    )
    actual_port = server.server_address[1]
    connect_host = "127.0.0.1" if args.host in ("0.0.0.0", "") else args.host
    local_url = "http://{0}:{1}".format(connect_host, actual_port)
    lan_ip = _get_lan_ip()
    lan_url = "http://{0}:{1}".format(lan_ip, actual_port)

    def _shutdown_async() -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    def _handle_sigterm(signum, frame) -> None:  # noqa: ARG001
        _shutdown_async()

    signal.signal(signal.SIGTERM, _handle_sigterm)

    if args.ready_marker:
        print("TIKHUB_READY {0}".format(local_url), flush=True)
    else:
        print("========================================")
        print("  TikHub 已启动！")
        print("  电脑访问: {0}".format(local_url))
        if args.host == "0.0.0.0" and lan_ip != "127.0.0.1":
            print("  手机局域网: {0}".format(lan_url))
        print("  数据存储: {0}".format(db_path))
        print("  按 Ctrl+C 退出")
        print("========================================")

    if not args.no_open:
        threading.Timer(0.6, lambda: webbrowser.open(local_url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
