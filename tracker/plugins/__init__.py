"""Project plugins.

A project is one module in a plugin package. The module sets `PLUGIN` to a `Plugin` instance.
The core finds every module in each package at start-up, so a new project needs no change to
the core. `--plugins` names a package folder that lives outside this repository.
"""

from __future__ import annotations

import importlib
import pkgutil
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

NAME = re.compile(r"^[a-z][a-z0-9-]{0,30}$")


class Context(Protocol):
    """What the core gives a plugin when it collects rows."""

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any: ...


@dataclass
class Plugin:
    name: str
    label: str
    docs_root: Path | None = None
    """Folder that holds the project's explainers. The UI opens `links.explainer` paths in it."""

    async def collect(self, ctx: Context) -> list[dict[str, Any]]:
        """Rows that the plugin finds by itself, in the import format."""
        return []


def discover(package: str = __name__) -> dict[str, Plugin]:
    plugins: dict[str, Plugin] = {}
    root = importlib.import_module(package)
    for info in pkgutil.iter_modules(root.__path__):
        if info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{package}.{info.name}")
        plugin = getattr(module, "PLUGIN", None)
        if not isinstance(plugin, Plugin):
            raise TypeError(f"{module.__name__}: PLUGIN must be a Plugin instance")
        if not NAME.match(plugin.name):
            raise ValueError(
                f"{module.__name__}: plugin name {plugin.name!r} must match {NAME.pattern}"
            )
        if plugin.name in plugins:
            raise ValueError(f"{module.__name__}: plugin name {plugin.name!r} is used twice")
        plugins[plugin.name] = plugin
    return plugins


def load(folders: Sequence[Path]) -> dict[str, Plugin]:
    """The plugins of this package and of each package folder, by name."""
    plugins = discover()
    for folder in folders:
        folder = folder.resolve()
        if not (folder / "__init__.py").is_file():
            raise ValueError(f"{folder}: a plugin folder must be a Python package")
        if str(folder.parent) not in sys.path:
            sys.path.insert(0, str(folder.parent))
        for name, plugin in discover(folder.name).items():
            if name in plugins:
                raise ValueError(f"{folder}: plugin name {name!r} is used twice")
            plugins[name] = plugin
    return plugins
