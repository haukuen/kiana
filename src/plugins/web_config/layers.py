"""配置层：进程加载了哪些 env 文件，以及覆盖层文件的读写。

层的顺序由启动入口决定（见 ``src/env_layers.py``），这里不假设，直接读 NoneBot
初始化时实际用的文件列表 ``driver.config._env_file``。管理页只写其中的覆盖层。

覆盖层文件由本模块整体生成：每行 ``key='value'``，值里的 ``\\`` 和 ``'`` 转义。
python-dotenv 会展开 ``${VAR}``（单引号里也会），这种值直接拒绝。
"""

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values
from nonebot import get_driver

from src.env_layers import base_env_file, local_env_file, override_env_file

_OVERRIDE_HEADER = (
    "# 由 web_config 管理页生成，请在页面上修改。\n"
    "# 优先级高于 .env.prod 和 .env；删除某一行即恢复下层的值。\n"
)


@dataclass(frozen=True)
class Layer:
    """一个已加载的 env 文件。"""

    name: str  # base / local / override / 其他文件名
    label: str
    path: Path

    @property
    def exists(self) -> bool:
        return self.path.is_file()


def loaded_layers() -> list[Layer]:
    """NoneBot 实际加载的 env 文件，按优先级从低到高。"""
    raw = get_driver().config._env_file
    if raw is None:
        return []
    files = [raw] if isinstance(raw, str | os.PathLike) else list(raw)

    known = {
        base_env_file().resolve(): ("base", "基础配置"),
        local_env_file().resolve(): ("local", "本地 .env"),
        override_env_file().resolve(): ("override", "管理页覆盖"),
    }
    layers: list[Layer] = []
    for file in files:
        path = Path(file).expanduser().resolve()
        name, label = known.get(path, (path.name, path.name))
        layers.append(Layer(name=name, label=label, path=path))
    return layers


def override_layer() -> Layer | None:
    """覆盖层；进程没有加载它时返回 None（此时管理页只读）。"""
    return next((layer for layer in loaded_layers() if layer.name == "override"), None)


def read_layer(path: Path) -> dict[str, str]:
    """读一个 env 文件的原始键值；文件不存在时返回空字典。"""
    if not path.is_file():
        return {}
    return {k: v or "" for k, v in dotenv_values(path, encoding="utf-8").items()}


def check_writable_value(raw: str) -> str | None:
    """检查一个即将写入的原始值；不能写返回原因。"""
    if "${" in raw:
        return "值里不能包含 ${（python-dotenv 会把它当成变量展开）"
    return None


def render(values: dict[str, str]) -> str:
    """生成覆盖层文件内容。"""
    lines = [_OVERRIDE_HEADER]
    for key in sorted(values):
        escaped = values[key].replace("\\", "\\\\").replace("'", "\\'")
        lines.append(f"{key}='{escaped}'\n")
    return "".join(lines)


def write_atomic(path: Path, content: str) -> None:
    """先写同目录临时文件再替换，避免写一半时进程崩溃留下坏文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(content, encoding="utf-8")
    try:
        tmp.replace(path)
    except OSError:
        # 文件本身是 bind mount 时不能被替换，退回原地写
        tmp.unlink(missing_ok=True)
        path.write_text(content, encoding="utf-8")


__all__ = [
    "Layer",
    "check_writable_value",
    "loaded_layers",
    "override_layer",
    "read_layer",
    "render",
    "write_atomic",
]
