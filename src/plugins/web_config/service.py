"""配置读取、校验与写入。

核心做法：任何「生效值」都通过**重放 NoneBot 启动时的加载流程**得到——用同一组 env 文件
构造全局 Config，再按 ``get_plugin_config`` 的方式算出每个插件的配置。保存前把候选的覆盖层
写到临时文件里重放一遍，插件加载失败或读回的值与提交的不一致就拒绝写入。

这样不需要复刻 NoneBot 的解析细节。例如小写字段名的字符串会被全局配置 JSON 解码
（``'123456'`` 读成 int），大写字段名则不会；这里按候选编码逐个试，读回一致的才用。

密钥（字段标了 ``secret``，包括嵌套模型里的）不出接口：已设置的值换成占位符
``__secret__:<位置>``，提交时原样带回表示不改，空串表示清空。
"""

import json
import os
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nonebot.compat import model_dump, type_validate_python
from nonebot.config import BaseSettings, Config as NoneBotConfig, SettingsError
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from .fields import FieldSpec, PluginSpec, model_fields, plugin_specs, secret_paths
from .layers import (
    Layer,
    check_writable_value,
    loaded_layers,
    override_layer,
    read_layer,
    render,
    write_atomic,
)

SECRET_PREFIX = "__secret__:"  # noqa: S105 - 占位符前缀，不是密码
CORE_PLUGIN_ID = "_core"


class CoreConfig(BaseModel):
    """管理页允许修改的 NoneBot 核心配置（只开放这两项，DRIVER、HOST 等不在此列）。"""

    SUPERUSERS: list[str] = Field(
        default=[],
        description="超级用户 openid（可使用 gotify列表 等管理命令）",
        json_schema_extra={"openid": "user"},
    )
    NICKNAME: list[str] = Field(default=[], description="机器人昵称")


class ConfigError(Exception):
    """提交的配置无法保存；``problems`` 每项含 key（可能为 None）、plugin、message。"""

    def __init__(self, problems: list[dict[str, Any]]):
        super().__init__("; ".join(p["message"] for p in problems))
        self.problems = problems


@dataclass
class Owner:
    plugin: PluginSpec
    spec: FieldSpec


@dataclass
class Snapshot:
    """用一组 env 文件重放加载后的结果。"""

    values: dict[str, dict[str, Any]] = field(default_factory=dict)  # plugin id -> {key: json}
    errors: dict[str, str] = field(default_factory=dict)  # plugin id -> 错误信息


# ── 插件与字段索引 ─────────────────────────────────────────────


def all_plugins() -> list[PluginSpec]:
    core = PluginSpec(
        id=CORE_PLUGIN_ID,
        name="核心配置",
        description="NoneBot 本身的配置",
        config_cls=CoreConfig,
        fields=model_fields(CoreConfig),
    )
    return [core, *plugin_specs()]


def owners_by_key(plugins: Iterable[PluginSpec]) -> dict[str, list[Owner]]:
    """配置项名（小写，NoneBot 不区分大小写）→ 使用它的插件字段。同名字段会被多个插件共用。"""
    owners: dict[str, list[Owner]] = {}
    for plugin in plugins:
        for spec in plugin.fields:
            owners.setdefault(spec.key.lower(), []).append(Owner(plugin, spec))
    return owners


# ── 重放加载 ───────────────────────────────────────────────────


def _json_value(value: Any) -> Any:
    return json.loads(json.dumps(value, default=list, ensure_ascii=False))


def replay(files: list[Path], plugins: list[PluginSpec]) -> Snapshot:
    """按 NoneBot 的规则用 ``files`` 构造全局配置与各插件配置。"""
    snapshot = Snapshot()
    try:
        global_config = NoneBotConfig(_env_file=tuple(files))
    except (SettingsError, ValidationError) as e:
        for plugin in plugins:
            snapshot.errors[plugin.id] = f"全局配置解析失败：{e}"
        return snapshot

    dumped = model_dump(global_config)
    for plugin in plugins:
        try:
            if plugin.id == CORE_PLUGIN_ID:
                values = {
                    "SUPERUSERS": sorted(global_config.superusers),
                    "NICKNAME": sorted(global_config.nickname),
                }
            else:
                built = BaseSettings._settings_build_values(
                    plugin.config_cls,
                    dumped,
                    env_file=tuple(files),
                    env_file_encoding="utf-8",
                    env_nested_delimiter="__",
                )
                model = type_validate_python(plugin.config_cls, built)
                values = model.model_dump(mode="json")
            snapshot.values[plugin.id] = {
                spec.key: _json_value(values.get(spec.key)) for spec in plugin.fields
            }
        except (SettingsError, ValidationError, ValueError) as e:
            snapshot.errors[plugin.id] = _describe_error(e)
    return snapshot


def _describe_error(e: Exception) -> str:
    if isinstance(e, ValidationError):
        parts = []
        for err in e.errors():
            loc = ".".join(str(p) for p in err["loc"])
            parts.append(f"{loc}: {err['msg']}" if loc else err["msg"])
        return "；".join(parts)
    return str(e)


def _layer_files() -> list[Path]:
    return [layer.path for layer in loaded_layers()]


def current_snapshot(plugins: list[PluginSpec]) -> Snapshot:
    return replay(_layer_files(), plugins)


_running: Snapshot | None = None


def take_running_snapshot() -> None:
    """记录启动时的生效值，用来判断哪些修改「已保存、待重启」。在 on_startup 调用。

    必须在任何保存之前调用：保存后再拍，新值会被当成「已在运行」，待重启标记就丢了。
    """
    global _running  # noqa: PLW0603
    _running = current_snapshot(all_plugins())


def running_snapshot(plugins: list[PluginSpec]) -> Snapshot:
    if _running is None:
        take_running_snapshot()
    assert _running is not None
    return _running


def _ensure_running_snapshot() -> None:
    """保存前兜底：启动快照缺失时先拍一张，保证它反映的是保存前的状态。"""
    if _running is None:
        take_running_snapshot()


# ── 密钥占位 ───────────────────────────────────────────────────


def _matches(pointer: tuple[str | int, ...], pattern: tuple[str, ...]) -> bool:
    if len(pointer) != len(pattern):
        return False
    return all(
        (p == "*" and isinstance(v, int)) or p == v for v, p in zip(pointer, pattern, strict=True)
    )


def _token(pointer: tuple[str | int, ...]) -> str:
    return SECRET_PREFIX + "/".join(str(p) for p in pointer)


def mask(value: Any, patterns: list[tuple[str, ...]], pointer: tuple[str | int, ...] = ()) -> Any:
    """把密钥位置的非空字符串换成占位符；空值原样保留（没什么可藏的）。"""
    if not patterns:
        return value
    if any(_matches(pointer, p) for p in patterns):
        return _token(pointer) if value not in (None, "") else value
    if isinstance(value, dict):
        return {k: mask(v, patterns, (*pointer, k)) for k, v in value.items()}
    if isinstance(value, list):
        return [mask(v, patterns, (*pointer, i)) for i, v in enumerate(value)]
    return value


def _lookup(value: Any, pointer: list[str]) -> Any:
    for part in pointer:
        if isinstance(value, list):
            value = value[int(part)]
        elif isinstance(value, dict):
            value = value[part]
        else:
            raise KeyError(part)
    return value


def unmask(
    submitted: Any,
    original: Any,
    patterns: list[tuple[str, ...]],
    pointer: tuple[str | int, ...] = (),
) -> Any:
    """把提交值里的占位符换回原值。占位符只能出现在密钥位置、也只能指向密钥位置。"""
    if isinstance(submitted, str) and submitted.startswith(SECRET_PREFIX):
        if not any(_matches(pointer, p) for p in patterns):
            raise ValueError("密钥占位符出现在了非密钥位置")
        raw = submitted.removeprefix(SECRET_PREFIX)
        ref = raw.split("/") if raw else []
        ref_pointer = tuple(int(p) if p.isdigit() else p for p in ref)
        if not any(_matches(ref_pointer, p) for p in patterns):
            raise ValueError("密钥占位符指向了非密钥位置")
        try:
            return _lookup(original, ref)
        except (KeyError, IndexError, ValueError):
            raise ValueError("密钥占位符已失效，请重新填写该密钥") from None
    if isinstance(submitted, dict):
        return {k: unmask(v, original, patterns, (*pointer, k)) for k, v in submitted.items()}
    if isinstance(submitted, list):
        return [unmask(v, original, patterns, (*pointer, i)) for i, v in enumerate(submitted)]
    return submitted


# ── 状态 ───────────────────────────────────────────────────────


def _env_locked_keys() -> set[str]:
    return {k.lower() for k in os.environ}


def _source(
    key: str, layers: list[Layer], raw_layers: list[dict[str, str]], locked: set[str]
) -> str:
    if key.lower() in locked:
        return "env"
    for layer, raw in zip(reversed(layers), reversed(raw_layers), strict=True):
        if any(k.lower() == key.lower() for k in raw):
            return layer.name
    return "default"


def config_state() -> dict[str, Any]:
    """管理页需要的全部状态：层、插件、字段、当前值（密钥已占位）、来源、是否待重启。"""
    plugins = all_plugins()
    owners = owners_by_key(plugins)
    layers = loaded_layers()
    raw_layers = [read_layer(layer.path) for layer in layers]
    locked = _env_locked_keys()
    now = current_snapshot(plugins)
    running = running_snapshot(plugins)
    override = override_layer()
    override_raw = read_layer(override.path) if override else {}

    plugin_states = []
    pending = 0
    for plugin in plugins:
        values = now.values.get(plugin.id, {})
        running_values = running.values.get(plugin.id, {})
        field_states = []
        for spec in plugin.fields:
            key = spec.key
            patterns = secret_paths(spec)
            value = values.get(key, spec.default)
            is_pending = (
                plugin.id in now.values
                and plugin.id in running.values
                and value != running_values.get(key)
            )
            pending += is_pending
            field_states.append(
                {
                    **spec.to_dict(),
                    "value": mask(value, patterns),
                    "source": _source(key, layers, raw_layers, locked),
                    "overridden": any(k.lower() == key.lower() for k in override_raw),
                    "env_locked": key.lower() in locked,
                    "pending_restart": is_pending,
                    "shared_with": [
                        o.plugin.id for o in owners[key.lower()] if o.plugin.id != plugin.id
                    ],
                }
            )
        plugin_states.append(
            {
                "id": plugin.id,
                "name": plugin.name,
                "description": plugin.description,
                "error": now.errors.get(plugin.id),
                "fields": field_states,
            }
        )

    known = set(owners)
    return {
        "writable": override is not None,
        "layers": [
            {"name": la.name, "label": la.label, "path": str(la.path), "exists": la.exists}
            for la in layers
        ],
        "pending_restart": pending,
        "orphans": sorted(k for k in override_raw if k.lower() not in known),
        "plugins": plugin_states,
    }


# ── 保存 ───────────────────────────────────────────────────────


def _candidates(value: Any) -> list[str]:
    """一个值写进 env 文件的候选编码，按可读性排序。哪个能原样读回由重放决定。"""
    encoded = json.dumps(value, ensure_ascii=False)
    if isinstance(value, str):
        return [value, encoded]
    return [encoded]


def _normalize(owner: Owner, value: Any) -> Any:
    """按字段类型规整提交值（如 int 30 → float 30.0），用于和读回值比较。"""
    if owner.plugin.id == CORE_PLUGIN_ID:
        return sorted(value) if isinstance(value, list) else value
    info = owner.plugin.config_cls.model_fields[owner.spec.key]
    adapter: TypeAdapter[Any] = TypeAdapter(info.annotation)
    return _json_value(adapter.dump_python(adapter.validate_python(value), mode="json"))


def _without_key(raw: dict[str, str], key: str) -> dict[str, str]:
    return {k: v for k, v in raw.items() if k.lower() != key.lower()}


def _problem(key: str | None, message: str, plugin: str | None = None) -> dict[str, Any]:
    return {"key": key, "plugin": plugin, "message": message}


@dataclass
class _Intended:
    owners: list[Owner]
    value: Any  # 占位符已换回原值
    expected: dict[str, Any]  # plugin id -> 读回时应得到的值


def _check_keys(
    set_values: dict[str, Any],
    unset_keys: list[str],
    owners: dict[str, list[Owner]],
    override_raw: dict[str, str],
) -> list[dict[str, Any]]:
    locked = _env_locked_keys()
    problems = [
        _problem(key, f"{key} 由进程环境变量设置，页面修改不会生效")
        for key in [*set_values, *unset_keys]
        if key.lower() in locked
    ]
    problems += [
        _problem(key, f"未知的配置项：{key}") for key in set_values if key.lower() not in owners
    ]
    removable = set(owners) | {k.lower() for k in override_raw}
    problems += [
        _problem(key, f"未知的配置项：{key}") for key in unset_keys if key.lower() not in removable
    ]
    return problems


def _resolve_values(
    set_values: dict[str, Any], owners: dict[str, list[Owner]], plugins: list[PluginSpec]
) -> tuple[dict[str, _Intended], list[dict[str, Any]]]:
    """密钥占位符换回原值，并按每个使用它的插件字段规整（同名字段可能被多个插件共用）。"""
    current = current_snapshot(plugins)
    intended: dict[str, _Intended] = {}
    problems: list[dict[str, Any]] = []
    for key, value in set_values.items():
        key_owners = owners[key.lower()]
        first = key_owners[0]
        original = current.values.get(first.plugin.id, {}).get(first.spec.key)
        try:
            resolved = unmask(value, original, secret_paths(first.spec))
            expected = {o.plugin.id: _normalize(o, resolved) for o in key_owners}
        except ValidationError as e:
            problems.append(_problem(key, _describe_error(e), first.plugin.id))
        except ValueError as e:
            problems.append(_problem(key, str(e), first.plugin.id))
        else:
            intended[key] = _Intended(key_owners, resolved, expected)
    return intended, problems


def _choose_encoding(
    key: str, item: _Intended, base_raw: dict[str, str], override: Layer
) -> tuple[str | None, str]:
    """挑一种写进去能原样读回的编码；都不行时返回 (None, 原因)。"""
    plugins = [o.plugin for o in item.owners]
    reason = f"{key} 写入后无法原样读回"
    for encoded in _candidates(item.value):
        if bad := check_writable_value(encoded):
            reason = bad
            continue
        snapshot = _replay_with_override({**base_raw, key: encoded}, override, plugins)
        if snapshot.errors:
            reason = "；".join(snapshot.errors.values())
            continue
        if all(
            snapshot.values[o.plugin.id].get(o.spec.key) == item.expected[o.plugin.id]
            for o in item.owners
        ):
            return encoded, ""
    return None, reason


def apply_changes(set_values: dict[str, Any], unset_keys: list[str]) -> None:
    """校验并写入覆盖层。失败抛 :class:`ConfigError`，文件不动。"""
    override = override_layer()
    if override is None:
        raise ConfigError([_problem(None, "当前进程没有加载覆盖层，只读")])

    _ensure_running_snapshot()
    plugins = all_plugins()
    owners = owners_by_key(plugins)
    override_raw = read_layer(override.path)
    if problems := _check_keys(set_values, unset_keys, owners, override_raw):
        raise ConfigError(problems)

    intended, problems = _resolve_values(set_values, owners, plugins)
    if problems:
        raise ConfigError(problems)

    new_raw = dict(override_raw)
    for key in [*unset_keys, *intended]:
        new_raw = _without_key(new_raw, key)
    for key, item in intended.items():
        encoded, reason = _choose_encoding(key, item, new_raw, override)
        if encoded is None:
            problems.append(_problem(key, reason, item.owners[0].plugin.id))
        else:
            new_raw[key] = encoded
    if problems:
        raise ConfigError(problems)

    # 整体再校验一次：删除覆盖项后回落到的下层值也必须能让插件加载
    affected = {o.plugin.id for k in [*set_values, *unset_keys] for o in owners.get(k.lower(), [])}
    snapshot = _replay_with_override(new_raw, override, [p for p in plugins if p.id in affected])
    if snapshot.errors:
        raise ConfigError(
            [
                _problem(None, f"{pid} 将无法加载：{msg}", pid)
                for pid, msg in snapshot.errors.items()
            ]
        )

    write_atomic(override.path, render(new_raw))


def _replay_with_override(
    new_raw: dict[str, str], override: Layer, plugins: list[PluginSpec]
) -> Snapshot:
    with tempfile.TemporaryDirectory(prefix="kiana-web-config-") as tmp:
        candidate = Path(tmp) / "override.env"
        candidate.write_text(render(new_raw), encoding="utf-8")
        files = [candidate if p == override.path else p for p in _layer_files()]
        return replay(files, plugins)


__all__ = [
    "CORE_PLUGIN_ID",
    "SECRET_PREFIX",
    "ConfigError",
    "CoreConfig",
    "all_plugins",
    "apply_changes",
    "config_state",
    "mask",
    "replay",
    "take_running_snapshot",
    "unmask",
]
