"""把插件的 Config 模型转成前端表单要的字段描述。

Config 类直接取自已加载插件的 ``__plugin_meta__.config``，不再按文件路径执行源码。

标注（都写在 ``Field(json_schema_extra={...})`` 里）：

- ``secret``: 密钥。接口只返回「是否已设置」，嵌套模型里的同样处理。
- ``openid``: ``"group"`` / ``"user"``。列表里填的是 openid，前端从名录里选。
  分群白/黑名单（字段名以 ``group_whitelist`` / ``group_blacklist`` 结尾）自动视为 ``"group"``。
"""

import types
import typing
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from pydantic import BaseModel
from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined

FieldType = Literal[
    "bool", "int", "float", "string", "enum", "list_string", "list_object", "object", "json"
]
OpenidKind = Literal["group", "user"]

_GROUP_LIST_SUFFIXES = ("group_whitelist", "group_blacklist")


@dataclass
class FieldSpec:
    key: str
    type: FieldType
    label: str
    description: str | None = None
    default: Any = None
    required: bool = False
    nullable: bool = False
    secret: bool = False
    openid: OpenidKind | None = None
    min: float | None = None
    max: float | None = None
    options: list[str] | None = None
    subfields: list["FieldSpec"] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PluginSpec:
    id: str
    name: str
    description: str
    config_cls: type[BaseModel]
    fields: list[FieldSpec] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "fields": [f.to_dict() for f in self.fields],
        }


def _extra(info: FieldInfo) -> dict[str, Any]:
    extra = info.json_schema_extra
    return extra if isinstance(extra, dict) else {}


def _unwrap_optional(annotation: Any) -> tuple[Any, bool]:
    """``X | None`` → (X, True)；其他原样返回。"""
    origin = typing.get_origin(annotation)
    if origin in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        if len(args) == 1:
            return args[0], True
    return annotation, False


def _bounds(info: FieldInfo) -> tuple[float | None, float | None]:
    lo = hi = None
    for c in info.metadata:
        if (v := getattr(c, "ge", None)) is not None or (v := getattr(c, "gt", None)) is not None:
            lo = float(v)
        if (v := getattr(c, "le", None)) is not None or (v := getattr(c, "lt", None)) is not None:
            hi = float(v)
    return lo, hi


def _is_model(tp: Any) -> bool:
    return isinstance(tp, type) and issubclass(tp, BaseModel)


def _classify(annotation: Any) -> tuple[FieldType, list[str] | None, type[BaseModel] | None]:
    origin = typing.get_origin(annotation)
    args = typing.get_args(annotation)
    if origin is Literal:
        return "enum", [str(a) for a in args], None
    if origin is list:
        if args and _is_model(args[0]):
            return "list_object", None, args[0]
        if not args or args[0] is str:
            return "list_string", None, None
        return "json", None, None
    if _is_model(annotation):
        return "object", None, annotation
    simple: dict[Any, FieldType] = {bool: "bool", int: "int", float: "float", str: "string"}
    return simple.get(annotation, "json"), None, None


def _default(info: FieldInfo) -> Any:
    if info.is_required():
        return None
    value = info.get_default(call_default_factory=True)
    if value is PydanticUndefined:
        return None
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, list):
        return [v.model_dump(mode="json") if isinstance(v, BaseModel) else v for v in value]
    return value


def _field_spec(key: str, info: FieldInfo) -> FieldSpec:
    annotation, nullable = _unwrap_optional(info.annotation)
    ftype, options, model = _classify(annotation)
    extra = _extra(info)
    lo, hi = _bounds(info)

    openid = extra.get("openid")
    if openid is None and ftype == "list_string" and key.lower().endswith(_GROUP_LIST_SUFFIXES):
        openid = "group"

    return FieldSpec(
        key=key,
        type=ftype,
        label=info.title or info.description or key,
        description=info.description,
        default=_default(info),
        required=info.is_required(),
        nullable=nullable,
        secret=bool(extra.get("secret", False)),
        openid=openid if openid in ("group", "user") else None,
        min=lo,
        max=hi,
        options=options,
        subfields=model_fields(model) if model is not None else None,
    )


def model_fields(model: type[BaseModel]) -> list[FieldSpec]:
    return [_field_spec(key, info) for key, info in model.model_fields.items()]


def plugin_specs() -> list[PluginSpec]:
    """所有声明了 Config 的已加载插件（不含第三方插件），按插件 id 排序。"""
    from nonebot import get_loaded_plugins  # noqa: PLC0415

    specs: list[PluginSpec] = []
    for plugin in get_loaded_plugins():
        meta = plugin.metadata
        config_cls = getattr(meta, "config", None) if meta else None
        if meta is None or not _is_model(config_cls):
            continue
        if not plugin.module_name.startswith("src.plugins."):
            continue
        assert config_cls is not None
        specs.append(
            PluginSpec(
                id=plugin.id_,
                name=meta.name,
                description=meta.description,
                config_cls=config_cls,
                fields=model_fields(config_cls),
            )
        )
    return sorted(specs, key=lambda s: s.id)


def secret_paths(spec: FieldSpec) -> list[tuple[str, ...]]:
    """字段值里所有密钥的位置。``()`` 表示整个值是密钥；``("*", "api_key")`` 表示列表每项的 api_key。"""
    if spec.secret:
        return [()]
    if not spec.subfields:
        return []
    prefix: tuple[str, ...] = ("*",) if spec.type == "list_object" else ()
    paths: list[tuple[str, ...]] = []
    for sub in spec.subfields:
        paths.extend((*prefix, sub.key, *p) for p in secret_paths(sub))
    return paths


__all__ = ["FieldSpec", "PluginSpec", "model_fields", "plugin_specs", "secret_paths"]
