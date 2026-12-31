"""Isolated Docker acceptance using invented data; run with backend requirements.lock.

Never uses the caller's LLM credentials, catalog, BANK index, .env or runtime volume.
Only this script's uniquely named containers, images and volumes are removed.
"""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]


def bank_verify_code():
    """The exact pre-start BANK check of both demo_up scripts; they must not drift."""
    sh = re.search(r"<<'PY'\n(.*?)\nPY\n", (ROOT / "scripts/demo_up.sh").read_text("utf-8"), re.S)
    ps = re.search(r"@'\r?\n(.*?)\r?\n'@", (ROOT / "scripts/demo_up.ps1").read_text("utf-8"), re.S)
    assert sh and ps and sh[1] == ps[1], "demo_up.sh and demo_up.ps1 BANK checks differ"
    return sh[1]


def accept_verify_code():
    """The exact pre-start BANK-ACCEPT-01 check of demo_up.sh."""
    found = re.search(r"<<'ACCEPT'\n(.*?)\nACCEPT\n", (ROOT / "scripts/demo_up.sh").read_text("utf-8"), re.S)
    assert found, "demo_up.sh BANK-ACCEPT check is missing"
    return found[1]


def main():
    project = "backend-smoke-" + uuid4().hex[:12]
    image = project + ":local"
    audit_image = project + ":context"
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("LLM_", "CATALOG_", "BANK_", "COMPOSE_", "BACKEND_"))}
    env.update(DEMO_MODE="true", SYNTHETIC_DEMO_MODE="true",
               ANALYSIS_EXECUTION_MODE="disabled", ALFA_APP_NAME="Docker synthetic smoke",
               BACKEND_IMAGE=image, COMPOSE_DISABLE_ENV_FILE="1")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env["BACKEND_PORT"] = str(port)
    bank_project = project + "-bank"
    bank_verify = bank_verify_code()

    def docker(*args, expected=0):
        result = subprocess.run(["docker", *args], cwd=ROOT, env=env,
                                text=True, capture_output=True, timeout=300)
        if expected is not None and result.returncode != expected:
            raise RuntimeError(f"Docker command {args[:2]} returned {result.returncode}:\n"
                               + result.stdout[-3000:] + result.stderr[-3000:])
        return result.stdout.strip()

    # Fail before creating anything when the Engine is unavailable.
    docker("version", "--format", "{{.Server.Version}}")
    with tempfile.TemporaryDirectory(prefix=project) as temporary:
        directory = Path(temporary)
        empty_env = directory / "empty.env"
        empty_env.write_text("", encoding="utf-8")
        compose = ("compose", "--env-file", str(empty_env), "-p", project,
                   "-f", str(ROOT / "compose.backend.yml"))

        def dc(*args, expected=0):
            return docker(*compose, *args, expected=expected)

        def http(path, expected=200):
            try:
                with urlopen(f"http://127.0.0.1:{port}{path}", timeout=3) as response:
                    assert response.status == expected
                    return json.load(response)
            except HTTPError as error:
                assert error.code == expected
                return json.load(error)

        def wait_http():
            deadline = time.monotonic() + 45
            while True:
                try:
                    assert http("/api/v1/health") == {"status": "ok"}
                    return
                except (URLError, TimeoutError, ConnectionError):
                    if time.monotonic() >= deadline:
                        raise RuntimeError("HTTP startup timed out") from None
                    time.sleep(0.5)

        try:
            # Only tracked, public backend files plus this task's build files.
            # Synthetic forbidden sentinels exercise the real Docker ignore engine.
            context = directory / "context"
            context.mkdir()
            tracked = subprocess.check_output(
                ["git", "ls-files", "backend"], cwd=ROOT, text=True).splitlines()
            for relative in {*tracked, "backend/Dockerfile", "backend/.dockerignore"}:
                source = ROOT / relative
                target = context / Path(relative).relative_to("backend")
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
            sentinels = (".env", ".env.local", ".git/config", ".venv/private.py",
                         "catalog.sqlite", "organizer.csv", "bank.pdf", "private.txt",
                         "app/.env", "app/private/token.py", "app/data/source.py",
                         "app/catalog.sqlite", "app/__pycache__/probe.pyc",
                         "app/api/private.txt", "app/api/token", "app/unknown/token.py")
            for name in sentinels:
                target = context / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("SYNTHETIC_FORBIDDEN_SENTINEL", encoding="utf-8")
            docker("build", "--no-cache", "--target", "context-audit", "-t", audit_image, str(context))
            names = set(docker("run", "--rm", audit_image).splitlines())
            assert not names.intersection(sentinels), sorted(names.intersection(sentinels))
            assert "requirements.lock" in names and "app/main.py" in names
            sources = {str(Path(name).relative_to('backend')).replace('\\', '/')
                       for name in tracked if name.startswith('backend/app/') and name.endswith('.py')}
            assert sources <= names, sorted(sources - names)
            assert all(name in {"Dockerfile", ".dockerignore", "README.md", "requirements.lock", "pyproject.toml"}
                       or (name.startswith("app/") and name.endswith(".py")) for name in names)
            print("PASS build context: deny-by-default and forbidden sentinels")

            dc("build", "--pull", "--no-cache")
            config = json.loads(docker("image", "inspect", image))[0]["Config"]
            assert config["User"] == "10001:10001" and config["WorkingDir"] == "/app"
            assert config["Cmd"][-2:] == ["--workers", "1"]
            assert config["StopSignal"] == "SIGTERM"
            assert not any(value.startswith("LLM_API_KEY=") for value in config["Env"])
            dc("run", "--rm", "--no-deps", "backend", "python", "-m", "pip", "check")
            # A missing runtime leaves HTTP liveness available and creates no DB.
            dc("up", "-d", "--no-build")
            wait_http()
            assert "error" in http("/api/v1/ready", expected=503)
            dc("exec", "-T", "backend", "python", "-c",
               "from pathlib import Path; assert not Path('/data/runtime/runtime.sqlite').exists()")
            dc("stop")
            dc("run", "--rm", "--no-deps", "backend", "python", "-m", "app.storage.news_runtime", "--init")
            dc("run", "--rm", "--no-deps", "backend", "python", "-m", "app.demo.seed_news")
            dc("up", "-d", "--no-build", "--wait", "--wait-timeout", "60")
            wait_http()
            assert "openapi" in http("/openapi.json")
            assert http("/api/v1/ready") is None
            probe = (
                "import os, sqlite3, hashlib; from pathlib import Path; "
                "assert os.getuid() == 10001; p=Path('/data/runtime'); "
                "(p/'write-probe').write_text('synthetic'); "
                "c=sqlite3.connect(p/'runtime.sqlite'); "
                "assert c.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'; "
                "rows=c.execute('SELECT item_json FROM news_items ORDER BY news_id').fetchall(); "
                "assert len(rows)==12; print(hashlib.sha256(repr(rows).encode()).hexdigest()); c.close()"
            )
            before = dc("exec", "-T", "backend", "python", "-c", probe)
            dc("stop")
            state = json.loads(docker("inspect", dc("ps", "-aq", "backend")))[0]["State"]
            assert state["ExitCode"] == 0 and not state["OOMKilled"]
            dc("up", "-d", "--no-build", "--wait", "--wait-timeout", "60")
            assert dc("exec", "-T", "backend", "python", "-c", probe) == before
            print("PASS HTTP, healthcheck, SIGTERM, non-root WAL writes and restart persistence")
            dc("stop")

            # Existing synthetic builder, no production data or schema inventions.
            sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "backend/tests")]
            from support.catalog_fixtures import make_catalog
            catalog_dir = directory / "catalog"
            catalog_dir.mkdir()
            catalog = make_catalog(catalog_dir)
            digest = sha256(catalog.read_bytes()).hexdigest()
            # Expose only the completed SQLite, without CSV/provenance sidecars.
            mount_dir = directory / "mount"
            mount_dir.mkdir()
            shutil.copyfile(catalog, mount_dir / "catalog.sqlite")
            mounted = mount_dir / "catalog.sqlite"
            env.update(CATALOG_HOST_DIR=str(mount_dir), CATALOG_EXPECTED_SHA256=digest,
                       SYNTHETIC_DEMO_MODE="false")
            catalog_compose = (*compose, "-f", str(ROOT / "compose.backend.catalog.yml"))

            def catalog_run(*args, expected=0):
                return docker(*catalog_compose, "run", "--rm", "--no-deps", *args, expected=expected)

            catalog_run("backend", "python", "-m", "app.storage.verify_catalog")
            catalog_run("-e", "CATALOG_EXPECTED_SHA256=" + "0" * 64,
                        "backend", "python", "-m", "app.storage.verify_catalog", expected=1)
            catalog_run("backend", "python", "-c",
                        "from pathlib import Path; Path('/data/catalog/catalog.sqlite').open('ab')", expected=1)
            assert sha256(mounted.read_bytes()).hexdigest() == digest
            assert {p.name for p in mount_dir.iterdir()} == {"catalog.sqlite"}
            print("PASS catalog verification, wrong-checksum refusal, read-only mount and unchanged SHA-256")
            # Default is no BANK: the tool must be unavailable, never an invented bank context.
            catalog_run("backend", "python", "-c", """
import os
assert 'BANK_INDEX_PATH' not in os.environ and not os.path.exists('/data/bank')
from app.config import load_settings
from app.modules.analyses.bank_source import ConfiguredBankSource
from app.modules.analyses.tools import SourceUnavailable
settings = load_settings()
assert settings.bank_index_path is None
try:
    ConfiguredBankSource(settings.bank_index_path, settings.bank_index_expected_sha256).search_bank_analytics('ставка')
except SourceUnavailable:
    pass
else:
    raise SystemExit('bank context without an index')
""")
            print("PASS no BANK overlay by default: bank tool unavailable, no bank context")

            # Optional BANK-01 overlay on top of the catalog, invented index only.
            from support.bank_fixtures import make_bank_index
            index = make_bank_index(directory / "bank-build")
            bank_digest = sha256(index.read_bytes()).hexdigest()
            bank_dir = directory / "bank-mount"
            bank_dir.mkdir()
            shutil.copyfile(index, bank_dir / "bank_search.sqlite")
            bank_file = bank_dir / "bank_search.sqlite"
            env.update(BANK_HOST_DIR=str(bank_dir), BANK_INDEX_EXPECTED_SHA256=bank_digest)
            # Own project and runtime volume: the synthetic news runtime above stays apart.
            bank_compose = ("compose", "--env-file", str(empty_env), "-p", bank_project,
                            "-f", str(ROOT / "compose.backend.yml"),
                            "-f", str(ROOT / "compose.backend.catalog.yml"),
                            "-f", str(ROOT / "compose.backend.bank.yml"))

            def bank_dc(*args, expected=0):
                return docker(*bank_compose, *args, expected=expected)

            def bank_run(*args, expected=0):
                return bank_dc("run", "--rm", "--no-deps", *args, expected=expected)

            config = json.loads(bank_dc("config", "--format", "json"))["services"]["backend"]
            assert config["environment"]["BANK_INDEX_PATH"] == "/data/bank/bank_search.sqlite"
            mount = next(v for v in config["volumes"] if v["target"] == "/data/bank")
            # Some Compose versions omit a false create_host_path; the absent-folder run checks behavior.
            assert mount["read_only"] and mount.get("bind", {}).get("create_host_path") is not True
            assert "verified" in bank_run("backend", "python", "-c", bank_verify)
            bank_run("-e", "BANK_INDEX_EXPECTED_SHA256=" + "0" * 64,
                     "backend", "python", "-c", bank_verify, expected=1)
            bank_run("backend", "python", "-c",
                     "from pathlib import Path; Path('/data/bank/bank_search.sqlite').open('ab')", expected=1)
            empty_dir = directory / "bank-empty"
            empty_dir.mkdir()
            env["BANK_HOST_DIR"] = str(empty_dir)
            bank_run("backend", "python", "-c", bank_verify, expected=1)
            env["BANK_HOST_DIR"] = str(directory / "bank-absent")
            result = subprocess.run(["docker", *bank_compose, "run", "--rm", "--no-deps", "backend", "true"],
                                    cwd=ROOT, env=env, text=True, capture_output=True, timeout=300)
            assert result.returncode != 0 and not (directory / "bank-absent").exists()
            env["BANK_HOST_DIR"] = str(bank_dir)
            print("PASS BANK overlay: pinned SHA-256, wrong-checksum, missing file/folder refusals, read-only mount")

            bank_run("backend", "python", "-m", "app.storage.news_runtime", "--init")
            bank_dc("up", "-d", "--no-build", "--wait", "--wait-timeout", "60")
            wait_http()
            # The same source the Live analysis DI builds from settings (PR #44).
            tool = """
import os
assert os.environ['BANK_INDEX_PATH'] == '/data/bank/bank_search.sqlite'
from app.config import load_settings
from app.modules.analyses.bank_source import ConfiguredBankSource
from app.modules.analyses.tools import SourceUnavailable
settings = load_settings()
source = ConfiguredBankSource(settings.bank_index_path, settings.bank_index_expected_sha256)
hits = source.search_bank_analytics('ключевая ставка')
assert hits and {hit['review_status'] for hit in hits} == {'unreviewed'}, hits
try:
    ConfiguredBankSource(settings.bank_index_path, '0' * 64).search_bank_analytics('ставка')
except SourceUnavailable:
    pass
else:
    raise SystemExit('wrong checksum accepted')
"""
            bank_dc("exec", "-T", "backend", "python", "-c", tool)
            print("PASS BANK tool in the running backend: unreviewed hits, wrong checksum unavailable")
            bank_dc("stop")
            assert sha256(bank_file.read_bytes()).hexdigest() == bank_digest
            assert {p.name for p in bank_dir.iterdir()} == {"bank_search.sqlite"}
            print("PASS BANK index unchanged after backend run (SHA-256, no sidecars)")

            # Optional BANK-ACCEPT-01 overlay: invented QA PASS + approval, read-only mounts.
            from support.bank_fixtures import make_accepted_bundle
            accept_index, accept_build, pdf_build, registry_digest = make_accepted_bundle(directory / "accept-build")
            # Plain copies, as for the index above: container UID 10001 reads the mounts.
            accept_dir, pdf_dir = directory / "accept-mount", directory / "pdf-mount"
            accept_dir.mkdir()
            pdf_dir.mkdir()
            for name in ("human_review.json", "accepted_registry.json"):
                shutil.copyfile(accept_build / name, accept_dir / name)
            shutil.copyfile(pdf_build / "synthetic.pdf", pdf_dir / "synthetic.pdf")
            shutil.copyfile(accept_index, bank_file)
            env.update(BANK_INDEX_EXPECTED_SHA256=sha256(bank_file.read_bytes()).hexdigest(),
                       BANK_ACCEPT_HOST_DIR=str(accept_dir), BANK_PDF_HOST_DIR=str(pdf_dir),
                       BANK_ACCEPTED_REGISTRY_SHA256=registry_digest,
                       BANK_QA_JOURNAL_SHA256=sha256((accept_dir / "human_review.json").read_bytes()).hexdigest())
            accept_compose = (*bank_compose, "-f", str(ROOT / "compose.backend.bank-accepted.yml"))
            accept_verify = accept_verify_code()

            def accept_run(*args, expected=0):
                return docker(*accept_compose, "run", "--rm", "--no-deps", *args, expected=expected)

            config = json.loads(docker(*accept_compose, "config", "--format", "json"))["services"]["backend"]
            assert config["environment"]["BANK_PDF_DIR"] == "/data/bank-pdf"
            assert all(v["read_only"] for v in config["volumes"]
                       if v["target"] in ("/data/bank", "/data/bank-accept", "/data/bank-pdf"))
            accepted_files = {p: p.read_bytes() for p in (*accept_dir.iterdir(), *pdf_dir.iterdir(), bank_file)}
            assert "1 accepted fragment(s)" in accept_run("backend", "python", "-c", accept_verify)
            accept_run("-e", "BANK_ACCEPTED_REGISTRY_SHA256=" + "0" * 64,
                       "backend", "python", "-c", accept_verify, expected=1)
            accept_run("-e", "BANK_PDF_DIR=", "backend", "python", "-c", accept_verify, expected=1)
            accept_run("backend", "python", "-c",
                       "from pathlib import Path; Path('/data/bank-accept/accepted_registry.json').open('ab')",
                       expected=1)
            assert {p: p.read_bytes() for p in accepted_files} == accepted_files
            print("PASS BANK-ACCEPT overlay: pinned registry/journal/PDF, wrong SHA and partial env refused, read-only")
        finally:
            # Cleanup must not hide the original failure (e.g. a failed build).
            docker("compose", "--env-file", str(empty_env), "-p", bank_project,
                   "-f", str(ROOT / "compose.backend.yml"),
                   "down", "--volumes", "--remove-orphans", expected=None)
            dc("down", "--volumes", "--remove-orphans", expected=None)
            docker("image", "rm", "--force", image, audit_image, expected=None)
    print("Docker acceptance PASSED (synthetic data only; no live LLM call)")


if __name__ == "__main__":
    main()
