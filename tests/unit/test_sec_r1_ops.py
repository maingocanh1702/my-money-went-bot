"""Regression tests for the 2026-12-14 AppSec round 1, slice D (ops, CI, image).

FT-008 cron failures reach the owner · FT-011 Telegram webhook self-check ·
FT-020 reproducible image and pins · FT-036 container · FT-022 publisher gone ·
FT-037 weak-secret warnings · FT-039 lost route test · FT-041 root route.
"""
import importlib.util
import re
import time
from pathlib import Path

import httpx
import pytest
import yaml
from google.oauth2.service_account import Credentials
from httpx import ASGITransport, AsyncClient

ROOT = Path(__file__).resolve().parents[2]
CRON = "cron-secret-for-tests"


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _workflow(rel: str) -> dict:
    wf = yaml.safe_load(_read(rel))
    wf["on"] = wf.pop(True, wf.get("on"))      # YAML 1.1 reads the bare key `on` as True
    return wf


# ─── FT-008: a failed scheduled trigger reaches the owner ───────────────────

def test_a_failed_scheduled_trigger_opens_or_updates_an_issue():
    """The cron failed 2026-10-18..31 and 2026-12-12..14 and nobody knew."""
    job = _workflow(".github/workflows/cron.yml")["jobs"]["fire"]
    assert job["permissions"] == {"contents": "read", "issues": "write"}
    report = job["steps"][-1]
    assert report["if"] == "failure()"
    assert "gh issue create" in report["run"] and "gh issue comment" in report["run"]
    assert re.search(r"--assignee .*\n\s+\|\| gh issue create", report["run"])   # unassignable owner
    # a hang fails the step; a timed-out job is only cancelled. (This repo has a placeholder guard step first.)
    fire = next(step for step in job["steps"] if "curl" in step.get("run", ""))
    assert "--max-time" in fire["run"]


def test_ci_runs_with_a_read_only_token_and_runs_the_apps_script_test():
    wf = _workflow(".github/workflows/ci.yml")
    assert wf["permissions"] == {"contents": "read"}
    runs = [step.get("run", "") for step in wf["jobs"]["test"]["steps"]]
    assert "node tests/unit/test_google_apps_script.cjs" in runs          # FT-039


def test_the_selfcheck_is_scheduled_daily_and_can_be_fired_by_hand():
    wf = _workflow(".github/workflows/cron.yml")
    assert {"cron": "17 1 * * *"} in wf["on"]["schedule"]
    assert "selfcheck" in wf["on"]["workflow_dispatch"]["inputs"]["endpoint"]["options"]
    assert re.search(r'"17 1 \* \* \*"\)\s+ep="selfcheck"', _read(".github/workflows/cron.yml"))


# ─── FT-011: /trigger/selfcheck ─────────────────────────────────────────────

def _telegram(monkeypatch, *, info=None, unreachable=False) -> list:
    """Replace the self-check's HTTP client; returns the paths it was asked for."""
    from handlers import selfcheck

    asked = []

    def handler(request):
        asked.append(request.url.path)
        if unreachable:   # httpx messages can quote the URL, which holds the token
            raise httpx.ConnectError(f"cannot reach {request.url}", request=request)
        return httpx.Response(200, json={"ok": True, "result": info})

    monkeypatch.setattr(selfcheck, "_client", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return asked


async def _selfcheck(headers):
    import main

    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="https://finance.example") as client:
        return await client.post("/trigger/selfcheck", headers=headers)


@pytest.fixture
def authorized(monkeypatch):
    import main

    from handlers import selfcheck

    monkeypatch.setattr(main, "CRON_SECRET", CRON)
    monkeypatch.setattr(selfcheck, "_last_secret_rejection", 0.0, raising=False)   # other tests send wrong secrets
    return {"Authorization": f"Bearer {CRON}"}


_HEALTHY = {"url": "https://finance.example/webhook", "pending_update_count": 0, "has_custom_certificate": False,
            "last_error_date": int(time.time()) - 2 * 3600}       # an old error does not count


async def test_selfcheck_passes_when_the_webhook_points_at_this_host(monkeypatch, authorized):
    asked = _telegram(monkeypatch, info=_HEALTHY)
    response = await _selfcheck(authorized)
    assert response.status_code == 200 and response.json() == {"ok": True}
    assert len(asked) == 1 and asked[0].endswith("/getWebhookInfo")


@pytest.mark.parametrize("change, failing", [
    ({"url": "https://attacker.example/webhook"}, "webhook_host_matches"),    # repointed
    ({"url": ""}, "webhook_host_matches"),                                     # deleted: getUpdates mode
    ({"url": "https://finance.example/webhook/email"}, "webhook_path_matches"),
    ({"url": "https://finance.example/zalo/webhook"}, "webhook_path_matches"),
    ({"has_custom_certificate": True, "ip_address": "203.0.113.9"}, "no_custom_certificate"),  # same URL, other server
    ({"last_error_date": int(time.time()) - 60}, "no_recent_delivery_error"),
    ({"pending_update_count": 50}, "pending_updates_ok"),
])
async def test_selfcheck_fails_with_booleans_only(monkeypatch, authorized, capsys, change, failing):
    from handlers.selfcheck import BOT_TOKEN

    _telegram(monkeypatch, info={**_HEALTHY, **change})
    response = await _selfcheck(authorized)
    body = response.json()
    assert response.status_code == 503 and body["ok"] is False and body[failing] is False
    assert all(isinstance(v, bool) for v in body.values())
    assert "example" not in response.text                                  # no webhook URL
    assert BOT_TOKEN not in response.text + capsys.readouterr().out


async def test_selfcheck_fails_closed_when_telegram_is_unreachable(monkeypatch, authorized, capsys):
    from handlers.selfcheck import BOT_TOKEN

    _telegram(monkeypatch, unreachable=True)
    response = await _selfcheck(authorized)
    assert response.status_code == 503
    assert set(response.json().values()) == {False}
    assert BOT_TOKEN not in capsys.readouterr().out


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}])
async def test_selfcheck_needs_the_cron_secret(monkeypatch, authorized, headers):
    asked = _telegram(monkeypatch, info=_HEALTHY)
    response = await _selfcheck(headers)
    assert response.status_code == 403
    assert asked == []


async def test_an_update_rejected_for_its_secret_fails_the_next_selfcheck(monkeypatch, authorized):
    """A leaked token can keep the URL and change only secret_token: the updates
    are dropped with a 200 and getWebhookInfo still looks healthy."""
    import main

    monkeypatch.setattr(main, "TELEGRAM_WEBHOOK_SECRET", "tg-secret")
    _telegram(monkeypatch, info=_HEALTHY)
    assert (await _selfcheck(authorized)).status_code == 200

    update = {"update_id": 1, "message": {"chat": {"id": 1}, "text": "/today"}}
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        await client.post("/webhook", json=update, headers={"X-Telegram-Bot-Api-Secret-Token": "attacker-set"})

    response = await _selfcheck(authorized)
    assert response.status_code == 503 and response.json()["no_recent_secret_rejection"] is False


async def test_a_bare_post_without_the_secret_header_does_not_fail_the_selfcheck(monkeypatch, authorized):
    """Integration review: anyone can POST an update without the header; only a wrong secret counts."""
    import main

    monkeypatch.setattr(main, "TELEGRAM_WEBHOOK_SECRET", "tg-secret")
    _telegram(monkeypatch, info=_HEALTHY)
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        await client.post("/webhook", json={"update_id": 1})
    assert (await _selfcheck(authorized)).status_code == 200


# ─── FT-039: the lost route-level Telegram secret test ──────────────────────

async def test_a_telegram_update_without_the_right_secret_header_is_never_dispatched(monkeypatch):
    """The May 2026 route test was lost in the 2026-09-01 migration: deleting
    the header check in /webhook would have passed CI."""
    import main

    dispatched = []

    async def capture(body):
        dispatched.append(body)

    monkeypatch.setattr(main, "_process", capture)
    monkeypatch.setattr(main, "TELEGRAM_WEBHOOK_SECRET", "tg-secret")
    update = {"update_id": 1, "message": {"chat": {"id": 1}, "text": "/today"}}
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        for headers in ({}, {"X-Telegram-Bot-Api-Secret-Token": "wrong"}):
            await client.post("/webhook", json=update, headers=headers)
        assert dispatched == []
        await client.post("/webhook", json=update, headers={"X-Telegram-Bot-Api-Secret-Token": "tg-secret"})
    assert dispatched == [update]


# ─── FT-041: the root route names nothing ───────────────────────────────────

async def test_the_root_route_does_not_name_the_product():
    import main

    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        response = await client.get("/")
    assert response.json() == {"status": "ok"}


# ─── FT-020 / FT-036 / FT-022: image, pins, repository ──────────────────────

@pytest.mark.skipif(not (ROOT / "Dockerfile").exists(), reason="this repo deploys on Railway, not a Dockerfile")
def test_the_image_is_pinned_and_does_not_reuse_a_host_uid():
    docker = "\n".join(line for line in _read("Dockerfile").splitlines() if not line.startswith("#"))
    python = _read(".python-version").strip()
    assert re.search(rf"^FROM python:{re.escape(python)}-slim@sha256:[0-9a-f]{{64}}$", docker, re.M)
    assert "apt-get upgrade" not in docker
    assert "groupadd -g 10001 " in docker and "useradd -u 10001 -g 10001 " in docker
    assert re.search(r"^HEALTHCHECK .*\n\s+CMD .*/healthz", docker, re.M)
    # Sheets calls block the event loop: the window (interval x retries) must outlast a stall.
    assert "--interval=60s" in docker and "--retries=5" in docker
    assert {"knowledge", "scripts"} <= {line.strip() for line in _read(".dockerignore").splitlines()}
    ecosystems = {u["package-ecosystem"] for u in yaml.safe_load(_read(".github/dependabot.yml"))["updates"]}
    assert "docker" in ecosystems


def test_every_runtime_dependency_is_pinned():
    """Only the top-level packages were pinned, so each build resolved the rest afresh."""
    from importlib import metadata
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    pins = {}
    for line in _read("requirements.txt").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            req = Requirement(line)
            assert str(req.specifier).startswith("=="), line
            pins[canonicalize_name(req.name)] = req
    todo = [(name, frozenset(req.extras)) for name, req in pins.items()
            if req.marker is None or req.marker.evaluate()]
    seen, unpinned = set(), set()
    while todo:
        name, extras = todo.pop()
        if (name, extras) in seen:
            continue
        seen.add((name, extras))
        for raw in metadata.requires(name) or []:
            dep = Requirement(raw)
            if dep.marker and not any(dep.marker.evaluate({"extra": e}) for e in extras or {""}):
                continue
            dep_name = canonicalize_name(dep.name)
            if dep_name in pins:
                todo.append((dep_name, frozenset(dep.extras)))
            else:
                unpinned.add(dep_name)
    assert not unpinned, f"requirements.txt does not pin: {sorted(unpinned)}"


def test_the_one_shot_public_publisher_is_gone():
    """FT-022: its rsync would have pushed security/ and other private files to the public mirror."""
    assert not (ROOT / "scripts" / "publish_oss_v1.sh").exists()


# ─── FT-037: weak production secrets are named at startup ───────────────────

def _load_production_config(monkeypatch, tmp_path, **env):
    """Execute config.py as production would, as tests/unit/test_config_production.py does."""
    import dotenv

    credential_path = tmp_path / "credentials.json"
    credential_path.write_text("{}", encoding="utf-8")
    values = {
        "BOT_TOKEN": "123456:production-token", "CHAT_ID": "123", "SHEET_ID": "sheet-id",
        "GOOGLE_CREDS": str(credential_path),
        "SEPAY_SECRET": "s" * 32, "TELEGRAM_WEBHOOK_SECRET": "t" * 32,
        "EMAIL_SECRET": "e" * 32, "CRON_SECRET": "c" * 32,
        **env,
    }
    for name in ("GOOGLE_CREDS_JSON", "ZALO_ENABLED", "ZALO_ALLOW_UNVERIFIED_WEBHOOK"):
        monkeypatch.delenv(name, raising=False)
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(dotenv, "load_dotenv", lambda: False)
    monkeypatch.setattr(Credentials, "from_service_account_file", staticmethod(lambda path: object()))
    spec = importlib.util.spec_from_file_location("config_sec_r1_ops", ROOT / "config.py")
    config = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(config)
    return config


def test_a_short_production_secret_is_named_but_never_printed(monkeypatch, tmp_path, capsys):
    _load_production_config(monkeypatch, tmp_path, CRON_SECRET="x1y2z3", EMAIL_SECRET="q" * 23)
    out = capsys.readouterr().out
    assert "WARNING" in out and "CRON_SECRET" in out and "EMAIL_SECRET" in out
    assert "SEPAY_SECRET" not in out and "x1y2z3" not in out and "q" * 23 not in out


def test_long_production_secrets_boot_without_a_warning(monkeypatch, tmp_path, capsys):
    _load_production_config(monkeypatch, tmp_path)
    assert "WARNING" not in capsys.readouterr().out


def test_the_zalo_test_bypass_flag_is_reported_as_ignored_in_production(monkeypatch, tmp_path, capsys):
    config = _load_production_config(monkeypatch, tmp_path, ZALO_ALLOW_UNVERIFIED_WEBHOOK="1")
    assert config.ZALO_ALLOW_UNVERIFIED_WEBHOOK is False
    assert "ZALO_ALLOW_UNVERIFIED_WEBHOOK is ignored in production" in capsys.readouterr().out
