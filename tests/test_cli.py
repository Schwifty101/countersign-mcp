import re
import socket
import subprocess
import sys
import time

import httpx2
import pytest

from countersign.store import Store


def run(folder, *words):
    return subprocess.run([sys.executable, "-m", "countersign", *words], cwd=folder, capture_output=True, text=True,
                          timeout=30)


def test_demo_makes_the_files_and_one_key_per_role(tmp_path):
    result = run(tmp_path, "demo")
    assert result.returncode == 0, result.stderr
    keys = re.findall(r"cs_[\w-]{43}", result.stdout)
    assert len(keys) == 3
    store = Store(tmp_path / "control.db")
    assert {store.person_for_key(key).role for key in keys} == {"sales", "finance", "manager"}
    assert (tmp_path / "business.db").exists() and (tmp_path / "policy.toml").exists()


def test_demo_never_overwrites_an_existing_database(tmp_path):
    (tmp_path / "business.db").write_text("something important")
    result = run(tmp_path, "demo")
    assert result.returncode == 1 and "already" in result.stderr
    assert (tmp_path / "business.db").read_text() == "something important"
    assert not (tmp_path / "control.db").exists()


def test_people_can_be_added_and_removed(tmp_path):
    run(tmp_path, "demo")
    added = run(tmp_path, "add-person", "lee", "sales")
    key = re.search(r"cs_[\w-]{43}", added.stdout).group()
    store = Store(tmp_path / "control.db")
    assert store.person_for_key(key).name == "lee"
    assert run(tmp_path, "remove-person", "lee").returncode == 0
    assert store.person_for_key(key) is None


def test_a_role_that_does_not_exist_is_refused(tmp_path):
    run(tmp_path, "demo")
    result = run(tmp_path, "add-person", "lee", "boss")
    assert result.returncode == 1 and "boss" in result.stderr and "Traceback" not in result.stderr


def test_a_public_address_must_use_https(tmp_path):
    run(tmp_path, "demo")
    result = run(tmp_path, "run", "--url", "http://data.example.com")
    assert result.returncode == 1 and "https" in result.stderr and "Traceback" not in result.stderr


def test_run_serves_the_approval_page(tmp_path):
    run(tmp_path, "demo")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = subprocess.Popen([sys.executable, "-m", "countersign", "run", "--port", str(port)], cwd=tmp_path,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                assert httpx2.get(f"http://localhost:{port}/approvals").status_code == 401
                break
            except httpx2.ConnectError:
                time.sleep(0.1)
        else:
            pytest.fail("the server never answered")
    finally:
        server.terminate()
        server.wait(10)
