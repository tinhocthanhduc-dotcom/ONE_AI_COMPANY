"""ONE-237: infra/ops/auto_update.sh against a real git remote and a small real compose stack (PostgreSQL 17)."""
import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "infra" / "ops" / "auto_update.sh"

COMPOSE = """
x-app: &app
  image: postgres:17-alpine
  init: true
  stop_signal: SIGKILL
  environment: {PGPASSWORD: boot}
  volumes: ["./app:/app:ro"]
services:
  db:
    image: postgres:17-alpine
    restart: unless-stopped
    environment: {POSTGRES_USER: boot, POSTGRES_PASSWORD: boot, POSTGRES_DB: one_local}
    volumes: ["pg:/var/lib/postgresql/data"]
    healthcheck: {test: ["CMD-SHELL", "psql -U boot -d one_local -h 127.0.0.1 -c 'select 1'"], interval: 1s, retries: 60}
  migrate:
    <<: *app
    command: ["sh", "/app/migrate.sh"]
    depends_on: {db: {condition: service_healthy}}
  api:
    <<: *app
    command: ["sh", "/app/api.sh"]
    restart: unless-stopped
    healthcheck: {test: ["CMD", "test", "-e", "/tmp/ok"], interval: 1s, retries: 5}
    depends_on: {migrate: {condition: service_completed_successfully}}
  worker:
    <<: *app
    command: ["sh", "/app/worker.sh"]
    restart: unless-stopped
    depends_on: {migrate: {condition: service_completed_successfully}}
volumes: {pg: {}}
"""
PSQL = "psql -X -q -v ON_ERROR_STOP=1 -h db -U boot -d one_local"
V1 = f"""{PSQL} <<'SQL'
create table if not exists alembic_version (version_num text);
create table if not exists orders (id int primary key, note text);
insert into alembic_version select '001' where not exists (select 1 from alembic_version);
do $$ begin create role one_app; exception when duplicate_object then null; end $$;
grant select on orders to one_app;
SQL
"""
V2 = V1 + f"""{PSQL} <<'SQL'
create table if not exists lines (order_id int references orders(id));
update alembic_version set version_num = '002';
delete from orders;
SQL
"""
API_OK = "touch /tmp/ok; sleep 3600\n"
WORKER = f"{PSQL} -c \"insert into orders values (floor(random()*1e9)::int, 'worker')\"; sleep 3600\n"


def _run(args, cwd, **kw):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=300, check=False, **kw)


class Host:
    """A server checkout, its GitHub remote, the check-runs API and the notification program."""

    def __init__(self, tmp, api):
        self.origin, self.dev, self.home = tmp / "origin.git", tmp / "dev", tmp / "home"
        self.box, self.sent, self.api = tmp / "box", tmp / "sent", api
        self.home.mkdir()
        self.project = "oneupd" + uuid.uuid4().hex[:8]
        for args in (["git", "init", "-q", "--bare", "-b", "main", str(self.origin)],
                     ["git", "clone", "-q", str(self.origin), str(self.dev)]):
            assert _run(args, tmp).returncode == 0
        self.git("checkout", "-q", "-b", "main")
        self.old = self.release({"compose.yaml": COMPOSE, ".env.example": "A=1\n", ".gitignore": ".env\n",
                                 "app/migrate.sh": V1, "app/api.sh": API_OK, "app/worker.sh": WORKER,
                                 "infra/ops/auto_update.sh": SCRIPT.read_text()}, "first")
        assert _run(["git", "clone", "-q", str(self.origin), str(self.box)], tmp).returncode == 0
        notify = tmp / "notify.sh"
        notify.write_text(f'#!/bin/sh\nprintf "%s\\n--\\n" "$2" >> {self.sent}\n')
        notify.chmod(0o755)
        (self.box / ".env").write_text(f"A=1\nCOMPOSE_PROJECT_NAME={self.project}\nONE_UPDATE_WAIT_SECONDS=40\n"
                                       f"ONE_UPDATE_MIN_DISK_GB=0\nONE_UPDATE_GITHUB_API={api.url}\n"
                                       f"ONE_UPDATE_HOURS=00:00-24:00\nONE_UPDATE_NOTIFY={notify} --send\n")

    def git(self, *args):
        out = _run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], self.dev)
        assert out.returncode == 0, out.stderr
        return out.stdout.strip()

    def release(self, files, message):
        for name, text in files.items():
            path = self.dev / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        (self.dev / "infra/ops/auto_update.sh").chmod(0o755)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        self.git("push", "-q", "origin", "main")
        return self.git("rev-parse", "HEAD")

    def update(self, *args, **env):
        return _run(["bash", "infra/ops/auto_update.sh", *args], self.box,
                    env={"PATH": env.pop("PATH", os.environ["PATH"]), "HOME": str(self.home), **env})

    def compose(self, *args):
        return _run(["docker", "compose", *args], self.box)

    def sql(self, query):
        out = self.compose("exec", "-T", "db", "psql", "-U", "boot", "-d", "one_local", "-Atc", query)
        assert out.returncode == 0, out.stderr
        return out.stdout.strip()

    @property
    def head(self):
        return _run(["git", "rev-parse", "HEAD"], self.box).stdout.strip()

    @property
    def messages(self):
        return self.sent.read_text() if self.sent.exists() else ""

    def running(self):
        return set(self.compose("ps", "--services", "--status", "running").stdout.split())

    @property
    def state(self):
        return self.home / ".one-update"


@pytest.fixture
def api():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            server.paths.append(self.path)
            body = json.dumps({"check_runs": [{"name": n, "conclusion": c, "app": {"slug": s}}
                                              for n, c, s in server.runs]}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.url, server.paths = f"http://127.0.0.1:{server.server_port}", []
    server.runs = [("checks", "success", "github-actions"), ("compose", "success", "github-actions")]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


@pytest.fixture
def host(tmp_path, api):
    return Host(tmp_path, api)


@pytest.fixture
def live(host):
    if not shutil.which("docker") or _run(["docker", "info"], host.box).returncode:
        assert not os.environ.get("CI"), "CI must run these tests"
        pytest.skip("no Docker daemon")
    try:
        out = host.compose("up", "-d", "--wait")
        assert out.returncode == 0, out.stderr
        host.sql("insert into orders values (1, 'khách')")
        yield host
    finally:
        host.compose("down", "-v", "-t", "1")


GA = "github-actions"


@pytest.mark.parametrize("runs, code, told", [
    ([("checks", "success", GA)], 0, ""),  # compose missing: wait
    ([("checks", "success", GA), ("compose", None, GA)], 0, ""),
    ([("checks", "success", GA), ("compose", "success", "someone-else")], 0, ""),
    ([("checks", "cancelled", GA), ("compose", "success", GA)], 0, ""),
    ([("checks", "failure", GA), ("compose", "success", GA)], 1, "(CI) trên GitHub bị lỗi"),
])
def test_only_a_commit_with_green_ci_is_deployed(host, api, runs, code, told):
    new = host.release({"x": "1"}, "second")
    api.runs = runs
    out = host.update()
    assert (out.returncode, host.head) == (code, host.old), out.stdout + out.stderr
    assert api.paths and f"/commits/{new}/check-runs" in api.paths[-1]
    assert told in host.messages and bool(told) == bool(host.messages)
    host.update()
    assert host.messages.count("--\n") == bool(told)  # told once per version


def test_github_unreachable_waits(host):
    host.release({"x": "1"}, "second")
    out = host.update(ONE_UPDATE_GITHUB_API="http://127.0.0.1:9")
    assert out.returncode == 0 and host.head == host.old and not host.messages


def test_hours_pause_and_check(host):
    host.release({"x": "1"}, "Bản hai")
    assert host.update(ONE_UPDATE_HOURS="25:00-26:00").stdout == ""
    (host.state / "paused").touch()
    assert host.update().stdout == ""
    out = host.update("--check").stdout
    assert "Bản hai" in out and "CI: ok" in out and "TẠM DỪNG" in out
    assert host.head == host.old and not host.messages


def test_hold_line_dirty_tree_and_local_commit_stop_the_update(host):
    host.release({"x": "1"}, "Bản hai\n\nZ2-Hold: lên app bán hàng #570 trước")
    assert host.update().returncode == 1
    assert "cần làm tay trước: lên app bán hàng #570 trước" in host.messages
    host.release({"x": "2"}, "Bản ba")  # the hold still covers the range
    assert host.update().returncode == 1
    (host.box / "app/api.sh").write_text("changed by hand")
    assert host.update("--now").returncode == 1
    assert "bị sửa tay" in host.messages
    _run(["git", "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-qam", "local"], host.box)
    assert host.update("--now").returncode == 1
    assert "commit riêng" in host.messages


def test_update_migrates_backs_up_and_reports(live):
    new = live.release({"app/migrate.sh": V2.replace("delete from orders;", ""), ".env.example": "A=1\nNEW_KEY=\n",
                        "infra/ops/install.sh": "x"}, "Thêm dòng đơn")
    out = live.update()
    assert out.returncode == 0, out.stdout + out.stderr
    assert live.head == new and live.sql("select version_num from alembic_version") == "002"
    assert live.sql("select note from orders where id = 1") == "khách"
    assert {"db", "api", "worker"} <= live.running()
    dumps = list((live.state / "backups").iterdir())
    assert len(dumps) == 1 and dumps[0].stat().st_mode & 0o077 == 0
    for text in ("✅", "• Thêm dòng đơn", "NEW_KEY", "install.sh"):
        assert text in live.messages
    assert not (live.state / "in-progress").exists()
    assert live.update().stdout == ""  # nothing new


def test_api_that_does_not_start_rolls_back_code_and_database(live):
    before = live.sql("select count(*) from orders")
    live.release({"app/migrate.sh": V2, "app/api.sh": "exit 1\n"}, "Bản hỏng")
    out = live.update()
    assert out.returncode == 1 and live.head == live.old, out.stdout + out.stderr
    assert live.sql("select version_num from alembic_version") == "001"
    assert live.sql("select note from orders where id = 1") == "khách"
    # Only the restarted old worker wrote again; the new worker never ran on the version that was rolled back.
    assert int(live.sql("select count(*) from orders")) == int(before) + 1
    assert live.sql("select to_regclass('lines') is null") == "t"
    assert live.sql("select has_table_privilege('one_app', 'orders', 'select')") == "t"
    assert live.sql("select count(*) from pg_database where datname not in ('postgres', 'template0', 'template1', 'one_local')") == "0"
    assert {"db", "api", "worker"} <= live.running()
    assert "TỰ QUAY LẠI" in live.messages and "Database đã trả về" in live.messages
    assert live.update().stdout == "" and live.messages.count("--\n") == 1  # not tried again


def test_compose_error_keeps_the_running_version(live):
    ids = live.compose("ps", "-q").stdout
    live.release({"compose.yaml": COMPOSE + "  broken: [\n"}, "Compose hỏng")
    assert live.update().returncode == 1
    assert live.head == live.old and live.compose("ps", "-q").stdout == ids
    assert "build lỗi" in live.messages



def fake_docker(tmp_path, match, action):
    """PATH where docker does `action` for commands matching the shell pattern, and is the real one otherwise."""
    fake = tmp_path / ("bin" + uuid.uuid4().hex[:6])
    fake.mkdir()
    real = shutil.which("docker")
    (fake / "docker").write_text(f'#!/bin/bash\nif [[ "$*" == {match} ]]; then {action.replace("REAL", real)}; fi\n'
                                 f'exec {real} "$@"\n')
    (fake / "docker").chmod(0o755)
    return f"{fake}:{os.environ['PATH']}"


DIE = 'pkill -9 -f "$ONE_UPDATE_COPY"; exit 137'  # the script is gone at this point, as after a power cut
FAILING = {"app/migrate.sh": V2.replace("delete from orders;", ""), "app/api.sh": "exit 1\n"}


def cut(host, tmp_path, match, action=DIE):
    """Run an update that is killed when docker gets a command matching `match`."""
    out = host.update(PATH=fake_docker(tmp_path, match, action))
    assert out.returncode not in (0, 1), out.stdout + out.stderr
    assert (host.state / "in-progress").exists()


@pytest.mark.parametrize("match, action", [
    ('*pg_dump*', "exit 1"),
    ('*pg_dump*', 'REAL "$@" | head -c -200; exit 0'),  # a cut-off dump that reports success
])
def test_failed_backup_starts_the_old_version_again(live, tmp_path, match, action):
    live.release({"app/migrate.sh": V2}, "Bản hai")
    assert live.update(PATH=fake_docker(tmp_path, match, action)).returncode == 1
    assert live.head == live.old and live.sql("select version_num from alembic_version") == "001"
    assert {"db", "api", "worker"} <= live.running() and "sao lưu database lỗi" in live.messages


@pytest.mark.parametrize("match, action", [
    ('*"pg_restore --exit-on-error"*', "exit 1"),
    ('*"pg_restore --exit-on-error"*', 'exit 0'),  # nothing restored but reported as success
])
def test_failed_restore_keeps_the_database_and_says_one_is_down(live, tmp_path, match, action):
    live.release(FAILING, "Bản hỏng")
    assert live.update(PATH=fake_docker(tmp_path, match, action)).returncode == 1
    assert "ONE ĐANG DỪNG" in live.messages and "worker" not in live.running()
    assert live.sql("select note from orders where id = 1") == "khách"
    live.release({"x": "1"}, "Bản ba")
    assert live.update().stdout == "" and (live.state / "paused").exists()  # nothing runs on its own after this


@pytest.mark.parametrize("match", ['*"compose build"*', '*"compose stop"*', '*pg_dump*'])
def test_cut_before_the_backup_goes_back_then_updates_with_a_backup(live, tmp_path, match):
    new = live.release({"app/migrate.sh": V2.replace("delete from orders;", "")}, "Bản hai")
    cut(live, tmp_path, match)
    (live.state / "paused").touch()
    live.update(ONE_UPDATE_HOURS="25:00-26:00")  # finished even when paused and outside hours
    assert live.head == live.old and live.sql("select version_num from alembic_version") == "001"
    assert {"db", "api", "worker"} <= live.running() and "sẽ thử lại" in live.messages
    (live.state / "paused").unlink()
    out = live.update()
    assert out.returncode == 0 and live.head == new, out.stdout + out.stderr
    assert live.sql("select version_num from alembic_version") == "002"
    assert len(list((live.state / "backups").iterdir())) == 1


def test_cut_while_starting_api_goes_on_or_rolls_back(live, tmp_path):
    new = live.release({"app/migrate.sh": V2.replace("delete from orders;", "")}, "Bản hai")
    cut(live, tmp_path, '*"up -d"*api', 'REAL "$@"; ' + DIE)
    out = live.update()
    assert out.returncode == 0 and live.head == new, out.stdout + out.stderr
    assert "✅" in live.messages and "worker" in live.running()

    live.release(FAILING | {"app/migrate.sh": V2.replace("'002'", "'003'")}, "Bản hỏng")
    cut(live, tmp_path, '*"up -d"*api', 'REAL "$@"; ' + DIE)
    assert live.update().returncode == 1
    assert live.head == new and live.sql("select version_num from alembic_version") == "002"
    assert live.sql("select note from orders where id = 1") == "khách"


@pytest.mark.parametrize("match, action", [
    ('*"pg_restore --exit-on-error"*', 'head -c -200 | REAL "$@"; ' + DIE),
    ('*"RENAME TO"*', DIE),
    ('*"RENAME TO"*', 'REAL "$@"; ' + DIE),
])
def test_cut_while_restoring_never_starts_on_a_partial_database(live, tmp_path, match, action):
    live.release(FAILING | {"app/migrate.sh": V2}, "Bản hỏng")
    cut(live, tmp_path, match, action)
    live.update()
    assert live.head == live.old and live.sql("select version_num from alembic_version") == "001"
    assert live.sql("select note from orders where id = 1") == "khách"
    assert {"db", "api", "worker"} <= live.running() and "TỰ QUAY LẠI" in live.messages
    assert live.update().stdout == ""


def test_cut_after_api_is_healthy_never_restores(live, tmp_path):
    new = live.release({"app/migrate.sh": V2.replace("delete from orders;", "")}, "Bản hai")
    cut(live, tmp_path, '*"--wait-timeout 40"')  # `up` of everything, without a service name
    live.sql("insert into orders values (2, 'mới ghi')")
    assert live.update().returncode == 0 and live.head == new
    assert live.sql("select note from orders where id = 2") == "mới ghi"


@pytest.mark.parametrize("cut_at, broken", [
    ('*"up -d"*api', '*'),  # Docker itself not ready
    ('*"up -d"*api', '*" db"'),  # database not healthy yet
    ('*pg_dump*', '*"compose build"*'),
    ('*"pg_restore --exit-on-error"*', '*"compose build"*'),
    ('*"pg_restore --exit-on-error"*', '*version_num*'),  # revision unreadable is not "changed"
])
def test_resume_that_fails_once_is_tried_again(live, tmp_path, cut_at, broken):
    live.release(FAILING, "Bản hỏng")
    cut(live, tmp_path, cut_at)
    bad = fake_docker(tmp_path, broken, "exit 1")
    for _ in range(2):
        assert live.update(PATH=bad).returncode == 1
    assert live.messages.count("--\n") == 1 and "tự thử lại" in live.messages
    assert (live.state / "in-progress").exists() and not (live.state / "paused").exists()
    live.update()
    assert live.head == live.old and live.sql("select version_num from alembic_version") == "001"
    assert live.sql("select note from orders where id = 1") == "khách"
    assert {"db", "api", "worker"} <= live.running() and "TỰ QUAY LẠI" in live.messages
    assert not (live.state / "in-progress").exists()


def test_rest_that_does_not_start_is_tried_again_without_restore(live, tmp_path):
    new = live.release({"app/migrate.sh": V2.replace("delete from orders;", "")}, "Bản hai")
    assert live.update(PATH=fake_docker(tmp_path, '*"--wait-timeout 40"', "exit 1")).returncode == 1
    assert "có phần khác chưa lên" in live.messages
    live.sql("insert into orders values (2, 'mới ghi')")
    (live.box / ".git/index.lock").touch()
    assert live.update().returncode == 0 and live.head == new and "worker" in live.running()
    assert live.sql("select note from orders where id = 2") == "mới ghi"


def test_git_lock_left_by_a_cut_is_removed(live, tmp_path):
    live.release({"x": "1"}, "Bản hai")
    cut(live, tmp_path, '*"compose build"*')
    (live.box / ".git/index.lock").touch()
    live.update()
    assert live.head == live.old and "worker" in live.running()


def test_branch_disk_and_file_modes(live):
    live.release({"infra/init-roles.sh": "x"}, "Bản hai")
    assert live.update(ONE_UPDATE_MIN_DISK_GB="999999").returncode == 1
    assert "ổ đĩa chỉ còn" in live.messages
    _run(["git", "checkout", "-q", "-b", "other"], live.box)
    assert live.update("--now").returncode == 1 and "không ở nhánh main" in live.messages
    _run(["git", "checkout", "-q", "main"], live.box)
    assert live.update("--now").returncode == 0
    assert (live.box / "infra/init-roles.sh").stat().st_mode & 0o777 == 0o644
    assert live.state.stat().st_mode & 0o777 == 0o700


def test_ci_that_never_finishes_is_told_once(host, api):
    new = host.release({"x": "1"}, "Bản hai")
    api.runs = [("checks", "cancelled", GA), ("compose", "success", GA)]
    host.update()
    assert not host.messages
    (host.state / "ci-wait").write_text(f"{new} {int(time.time()) - 7300} 0\n")
    host.update()
    host.update()
    assert host.messages.count("--\n") == 1 and "hơn 2 giờ" in host.messages
