"""The command line: make the demo files, manage people, run the server."""

import argparse
import shutil
import sys
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn

from .auth import LOCAL
from .policy import Policy, PolicyError
from .sample import create_sample
from .server import create_app
from .store import Store, StoreError

BUSINESS, CONTROL, POLICY = Path("business.db"), Path("control.db"), Path("policy.toml")


def main() -> None:
    parser = argparse.ArgumentParser(prog="countersign", description="Works on the files in the current folder.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("demo", help="make a sample database, a policy file and three people")
    add = commands.add_parser("add-person", help="add somebody and show their access key once")
    add.add_argument("name")
    add.add_argument("role")
    commands.add_parser("remove-person", help="lock somebody out straight away").add_argument("name")
    run = commands.add_parser("run", help="start the server")
    run.add_argument("--host", default="127.0.0.1")
    run.add_argument("--port", type=int, default=8000)
    run.add_argument("--url", help="the public https address, if people reach the server through one")
    options = parser.parse_args()
    try:
        if options.command == "demo":
            demo()
        elif options.command == "add-person":
            Policy.load(POLICY).role(options.role)
            print(f"{options.name} ({options.role}): {Store(CONTROL).add_person(options.name, options.role)}")
            print("Keep this key safe. It cannot be shown again.")
        elif options.command == "remove-person":
            Store(CONTROL).remove_person(options.name)
            print(f"{options.name} can no longer sign in, and their connected apps have stopped working.")
        else:
            serve(options.host, options.port, options.url or f"http://localhost:{options.port}")
    except (PolicyError, StoreError, FileExistsError, ValueError) as error:
        sys.exit(f"countersign: {error}")


def demo() -> None:
    for path in (BUSINESS, CONTROL, POLICY):
        if path.exists():
            raise FileExistsError(f"{path} is already here, so nothing was changed. Use an empty folder.")
    create_sample(BUSINESS)
    shutil.copy(Path(__file__).parent / "policy.toml", POLICY)
    store = Store(CONTROL)
    print("Made business.db, control.db and policy.toml. All the data is invented.\n\nAccess keys, shown only once:")
    for name, role in (("sam", "sales"), ("fran", "finance"), ("mia", "manager")):
        print(f"  {name} ({role}): {store.add_person(name, role)}")
    print("\nNext: countersign run")


def serve(host: str, port: int, url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme != "https" and parts.hostname not in LOCAL:
        raise ValueError("A public address has to start with https, because keys and tokens travel over it.")
    app = create_app(BUSINESS, CONTROL, Policy.load(POLICY), url)
    print(f"Connect Claude to: {url}/mcp\nApprove changes at: {url}/approvals")
    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
