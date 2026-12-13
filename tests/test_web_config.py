"""web_config 管理页：配置分层、校验、密钥只写、鉴权、openid 名录。

测试进程只加载 .env.prod 模板（见 conftest），这里把「已加载的层」换成临时目录里的三个文件，
接口照常经 FastAPI 调用，所以读写路径、重放加载与线上一致，不会碰到真实的 .env。
"""

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests import qq_event_helpers as qh

SECRET_PREFIX = "__secret__:"  # noqa: S105 - 占位符前缀，不是密码


@pytest.fixture
def layers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    from src.plugins.web_config import service
    from src.plugins.web_config.layers import Layer

    paths = {
        "base": tmp_path / ".env.prod",
        "local": tmp_path / ".env",
        "override": tmp_path / "data" / "override.env",
    }
    paths["base"].write_text("DRIVER=~fastapi\n", encoding="utf-8")
    paths["local"].write_text("", encoding="utf-8")
    loaded = [Layer(name, name, path) for name, path in paths.items()]

    monkeypatch.setattr(service, "loaded_layers", lambda: loaded)
    monkeypatch.setattr(service, "override_layer", lambda: loaded[2])
    monkeypatch.setattr(service, "_running", None)
    # 测试进程本身的环境变量（PATH、HOME…）不该锁住任何配置项
    monkeypatch.setattr(service, "_env_locked_keys", set)
    return paths


@pytest.fixture
def client(layers: dict[str, Path]) -> TestClient:
    from src.plugins.web_config import routes

    app = FastAPI()
    app.include_router(routes.public)
    app.include_router(routes.router)
    return TestClient(app)


def _field(state: dict, plugin: str, key: str) -> dict:
    p = next(p for p in state["plugins"] if p["id"] == plugin)
    return next(f for f in p["fields"] if f["key"] == key)


def _override(layers: dict[str, Path]) -> str:
    path = layers["override"]
    return path.read_text(encoding="utf-8") if path.exists() else ""


# ---------- 分层与来源 ----------


def test_env_layers_order_puts_template_at_the_bottom():
    """线上那次 bug 的回归：模板在最底层，.env 的真实值不会被模板里的占位值盖掉。"""
    from src.env_layers import env_files

    base, local, override = env_files()
    assert base.name == ".env.prod"
    assert local.name == ".env"
    assert override.parts[-2:] == ("data", "override.env")


def test_state_reports_value_source_by_layer(client: TestClient, layers: dict[str, Path]):
    layers["base"].write_text(
        "fund_display_recent_days=3\nfund_enable_etf=false\n", encoding="utf-8"
    )
    layers["local"].write_text("fund_display_recent_days=8\n", encoding="utf-8")

    state = client.get("/web_config/api/state").json()

    assert state["writable"] is True
    days = _field(state, "fund", "fund_display_recent_days")
    assert (days["value"], days["source"]) == (8, "local")
    etf = _field(state, "fund", "fund_enable_etf")
    assert (etf["value"], etf["source"]) == (False, "base")
    lof = _field(state, "fund", "fund_enable_lof")
    assert lof["source"] == "default"


def test_core_superusers_come_from_local_env(client: TestClient, layers: dict[str, Path]):
    layers["local"].write_text('SUPERUSERS=["AAA"]\n', encoding="utf-8")

    state = client.get("/web_config/api/state").json()

    superusers = _field(state, "_core", "SUPERUSERS")
    assert (superusers["value"], superusers["source"], superusers["openid"]) == (
        ["AAA"],
        "local",
        "user",
    )


def test_plugin_metadata_comes_from_loaded_plugins(client: TestClient):
    """插件名与描述取自 __plugin_meta__，不再是目录名兜底。"""
    state = client.get("/web_config/api/state").json()
    plugins = {p["id"]: p for p in state["plugins"]}

    assert plugins["web_config"]["name"] == "配置管理"
    assert plugins["gold"]["description"] == "实时黄金价格查询和走势图生成"
    assert "fund_holdings_button" in {f["key"] for f in plugins["fund"]["fields"]}


def test_group_lists_are_marked_as_group_openids(client: TestClient):
    state = client.get("/web_config/api/state").json()

    assert _field(state, "fund", "fund_group_whitelist")["openid"] == "group"
    assert _field(state, "gotify", "gotify_forward_users")["openid"] == "user"
    rules = _field(state, "gotify", "gotify_app_rules")
    assert {s["key"]: s["openid"] for s in rules["subfields"]}["forward_groups"] == "group"


# ---------- 保存与校验 ----------


def test_save_writes_only_the_override_layer(client: TestClient, layers: dict[str, Path]):
    before = {name: p.read_text(encoding="utf-8") for name, p in layers.items() if p.exists()}

    resp = client.patch("/web_config/api/config", json={"set": {"fund_display_recent_days": 10}})

    assert resp.status_code == 200
    assert "fund_display_recent_days='10'" in _override(layers)
    assert layers["base"].read_text(encoding="utf-8") == before["base"]
    assert layers["local"].read_text(encoding="utf-8") == before["local"]
    days = _field(resp.json(), "fund", "fund_display_recent_days")
    assert (days["value"], days["source"], days["pending_restart"]) == (10, "override", True)


def test_out_of_range_value_is_rejected_and_file_untouched(client: TestClient, layers):
    """写进去会让插件启动失败的值必须拒绝——旧版会直接写进文件。"""
    resp = client.patch("/web_config/api/config", json={"set": {"fund_display_recent_days": 999}})

    assert resp.status_code == 422
    problem = resp.json()["detail"]["problems"][0]
    assert problem["key"] == "fund_display_recent_days"
    assert "30" in problem["message"]
    assert _override(layers) == ""


@pytest.mark.parametrize("key", ["DRIVER", "HOST", "QQ_BOTS", "not_a_config_key"])
def test_unknown_and_core_keys_are_rejected(client: TestClient, layers, key: str):
    """只能改插件声明过的配置项；驱动、监听地址、bot 密钥不在其列。"""
    resp = client.patch("/web_config/api/config", json={"set": {key: "x"}})

    assert resp.status_code == 422
    assert _override(layers) == ""


def test_numeric_looking_string_round_trips(client: TestClient, layers):
    """NoneBot 会把小写字段名的 '123456' JSON 解码成 int，导致 str 字段校验失败。
    保存时要换一种写法，保证重启后读到的仍是字符串。"""
    resp = client.patch("/web_config/api/config", json={"set": {"gotify_url": "123456"}})

    assert resp.status_code == 200
    assert _field(resp.json(), "gotify", "gotify_url")["value"] == "123456"


def test_values_with_quotes_and_unicode_round_trip(client: TestClient):
    value = """it's "quoted" \\ 中文😀"""
    resp = client.patch("/web_config/api/config", json={"set": {"gotify_url": value}})

    assert resp.status_code == 200
    assert _field(resp.json(), "gotify", "gotify_url")["value"] == value


def test_dollar_brace_is_rejected(client: TestClient, layers):
    resp = client.patch("/web_config/api/config", json={"set": {"gotify_url": "http://${HOST}"}})

    assert resp.status_code == 422
    assert _override(layers) == ""


def test_shared_key_must_satisfy_every_plugin(client: TestClient, layers):
    """download_timeout 被 anime_trace 和 doubili 共用，字段报告共用关系。"""
    state = client.get("/web_config/api/state").json()
    assert "doubili" in _field(state, "anime_trace", "download_timeout")["shared_with"]

    resp = client.patch("/web_config/api/config", json={"set": {"download_timeout": 45}})

    assert resp.status_code == 200
    assert _field(resp.json(), "doubili", "DOWNLOAD_TIMEOUT")["value"] == 45.0


def test_unset_restores_lower_layer(client: TestClient, layers):
    layers["local"].write_text("fund_display_recent_days=8\n", encoding="utf-8")
    client.patch("/web_config/api/config", json={"set": {"fund_display_recent_days": 10}})

    resp = client.patch("/web_config/api/config", json={"unset": ["fund_display_recent_days"]})

    days = _field(resp.json(), "fund", "fund_display_recent_days")
    assert (days["value"], days["source"], days["overridden"]) == (8, "local", False)
    assert "fund_display_recent_days" not in _override(layers)


def test_orphan_override_keys_are_listed_and_removable(client: TestClient, layers):
    layers["override"].parent.mkdir(parents=True)
    layers["override"].write_text("old_removed_plugin_key='1'\n", encoding="utf-8")

    assert client.get("/web_config/api/state").json()["orphans"] == ["old_removed_plugin_key"]
    resp = client.patch("/web_config/api/config", json={"unset": ["old_removed_plugin_key"]})
    assert resp.json()["orphans"] == []


def test_env_locked_key_cannot_be_saved(client: TestClient, layers, monkeypatch):
    from src.plugins.web_config import service

    monkeypatch.setattr(service, "_env_locked_keys", lambda: {"fund_display_recent_days"})

    resp = client.patch("/web_config/api/config", json={"set": {"fund_display_recent_days": 10}})

    assert resp.status_code == 422
    assert "环境变量" in resp.json()["detail"]["problems"][0]["message"]


def test_read_only_when_override_layer_not_loaded(client: TestClient, layers, monkeypatch):
    from src.plugins.web_config import service

    monkeypatch.setattr(service, "override_layer", lambda: None)

    assert client.get("/web_config/api/state").json()["writable"] is False
    resp = client.patch("/web_config/api/config", json={"set": {"fund_display_recent_days": 10}})
    assert resp.status_code == 422


# ---------- 密钥 ----------


def test_secrets_never_leave_the_server(client: TestClient, layers):
    layers["local"].write_text(
        "gotify_client_token=tok-123\n"
        'ai_providers=[{"id": "relay", "base_url": "https://x/v1", "api_key": "sk-abc"}]\n',
        encoding="utf-8",
    )

    body = client.get("/web_config/api/state").text

    assert "tok-123" not in body
    assert "sk-abc" not in body
    assert "https://x/v1" in body  # 非密钥照常返回


def test_secret_placeholder_keeps_value_and_empty_clears(client: TestClient, layers):
    layers["local"].write_text("gotify_client_token=tok-123\n", encoding="utf-8")
    state = client.get("/web_config/api/state").json()
    token = _field(state, "gotify", "gotify_client_token")["value"]
    assert token == SECRET_PREFIX

    client.patch("/web_config/api/config", json={"set": {"gotify_client_token": token}})
    assert "tok-123" in _override(layers)

    client.patch("/web_config/api/config", json={"set": {"gotify_client_token": ""}})
    assert "gotify_client_token=''" in _override(layers)


def test_nested_secret_survives_editing_sibling_fields(client: TestClient, layers):
    layers["local"].write_text(
        'ai_providers=[{"id": "relay", "base_url": "https://x/v1", "api_key": "sk-abc"}]\n',
        encoding="utf-8",
    )
    providers = _field(client.get("/web_config/api/state").json(), "ai_provider", "ai_providers")
    value = providers["value"]
    assert value[0]["api_key"].startswith(SECRET_PREFIX)

    value[0]["base_url"] = "https://y/v1"
    resp = client.patch("/web_config/api/config", json={"set": {"ai_providers": value}})

    assert resp.status_code == 200
    saved = _override(layers)
    assert "sk-abc" in saved
    assert "https://y/v1" in saved


def test_secret_placeholder_cannot_exfiltrate_into_plain_field(client: TestClient, layers):
    """把密钥占位符填进非密钥字段，不能借此把密钥搬到会回显的地方。"""
    layers["local"].write_text(
        'ai_providers=[{"id": "relay", "api_key": "sk-abc"}]\n', encoding="utf-8"
    )
    providers = _field(client.get("/web_config/api/state").json(), "ai_provider", "ai_providers")
    placeholder = providers["value"][0]["api_key"]

    tampered = [{"id": "relay", "base_url": placeholder, "api_key": placeholder}]
    resp = client.patch("/web_config/api/config", json={"set": {"ai_providers": tampered}})

    assert resp.status_code == 422
    assert "sk-abc" not in client.get("/web_config/api/state").text


def test_web_config_token_is_itself_a_secret(client: TestClient):
    state = client.get("/web_config/api/state").json()
    assert _field(state, "web_config", "web_config_token")["secret"] is True


# ---------- 鉴权 ----------


def _with_token(monkeypatch: pytest.MonkeyPatch, token: str) -> None:
    from src.plugins import web_config
    from src.plugins.web_config.config import Config

    monkeypatch.setattr(web_config, "_config", Config(web_config_token=token))


def _with_host(monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    from src.plugins.web_config import auth

    monkeypatch.setattr(auth, "listening_on_loopback", lambda: host in ("127.0.0.1", "::1"))


def test_no_token_on_loopback_is_allowed(client: TestClient, monkeypatch):
    _with_token(monkeypatch, "")
    _with_host(monkeypatch, "127.0.0.1")

    assert client.get("/web_config/api/meta").json() == {"auth": "loopback"}
    assert client.get("/web_config/api/state").status_code == 200


def test_no_token_on_public_host_is_blocked(client: TestClient, monkeypatch):
    """Docker 里 HOST=0.0.0.0：没配口令时拒绝一切，而不是按来源 IP 猜「本机」。"""
    _with_token(monkeypatch, "")
    _with_host(monkeypatch, "0.0.0.0")  # noqa: S104 - 模拟 Docker 里的监听地址

    assert client.get("/web_config/api/meta").json() == {"auth": "disabled"}
    assert client.get("/web_config/api/state").status_code == 403
    assert client.patch("/web_config/api/config", json={"set": {"x": 1}}).status_code == 403


def test_token_is_required_when_configured(client: TestClient, monkeypatch):
    _with_token(monkeypatch, "s3cret")
    _with_host(monkeypatch, "127.0.0.1")

    assert client.get("/web_config/api/meta").json() == {"auth": "token"}
    assert client.get("/web_config/api/state").status_code == 401
    bad = {"Authorization": "Bearer nope"}
    assert client.get("/web_config/api/state", headers=bad).status_code == 401
    good = {"Authorization": "Bearer s3cret"}
    assert client.get("/web_config/api/state", headers=good).status_code == 200


# ---------- openid 名录 ----------


@pytest.fixture
async def clean_directory():
    from src.plugins.web_config import directory
    from src.storage import get_db

    directory.ensure_schema()
    directory._last_touch.clear()
    await get_db().execute("DELETE FROM web_config_directory")
    yield directory
    directory._last_touch.clear()


async def test_directory_records_group_and_member_from_messages(clean_directory):
    from src.plugins.web_config.directory import _record_event

    await _record_event(qh.make_group_event("hi", username="张三"))
    await _record_event(qh.make_private_event("hi", username="李四"))

    entries = await clean_directory.list_entries()
    assert [e["openid"] for e in entries["group"]] == [qh.GROUP_OPENID]
    users = {e["openid"]: e for e in entries["user"]}
    assert users[qh.USER_OPENID]["name"] == "张三"
    assert users[qh.USER_OPENID]["last_group"] == qh.GROUP_OPENID
    assert users[qh.PRIVATE_OPENID]["name"] == "李四"


async def test_directory_note_survives_later_messages(clean_directory):
    from src.plugins.web_config.directory import _record_event

    await clean_directory.set_note("group", qh.GROUP_OPENID, "基金群")
    clean_directory._last_touch.clear()
    await _record_event(qh.make_group_event("hi"))

    group = (await clean_directory.list_entries())["group"][0]
    assert group["note"] == "基金群"


async def test_directory_api_note_and_delete(client: TestClient, clean_directory):
    resp = client.put(f"/web_config/api/directory/group/{qh.GROUP_OPENID}", json={"note": "测试群"})
    assert resp.status_code == 200
    assert client.get("/web_config/api/directory").json()["group"][0]["note"] == "测试群"

    client.delete(f"/web_config/api/directory/group/{qh.GROUP_OPENID}")
    assert client.get("/web_config/api/directory").json()["group"] == []


def test_directory_api_rejects_unknown_kind(client: TestClient):
    assert client.put("/web_config/api/directory/channel/x", json={"note": ""}).status_code == 422
