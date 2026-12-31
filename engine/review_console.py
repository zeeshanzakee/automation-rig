"""Temporary, loopback-only delivery planning without provider or write authority."""
import secrets
import socket

from engine.monitor import create_app
from engine.registry import ROOT


def main():
    import uvicorn
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        port = server.getsockname()[1]
        token = secrets.token_urlsafe(32)
        app = create_app(ROOT, control_token=token, port=port, enforce_loopback=True, review_only=True)
        print(f"http://127.0.0.1:{port}/intelligence?view=control", flush=True)
        print("Private review token for this process only. Keep it local.", flush=True)
        print(token, flush=True)
        uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False)).run(sockets=[server])


if __name__ == "__main__":
    main()
