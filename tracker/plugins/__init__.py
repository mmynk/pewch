"""Project plugins and extensions.

A project is one module in a plugin package. The module sets `PLUGIN` to a `Plugin` instance.
A module can instead set `EXTENSION` to an `Extension`, which adds behaviour that belongs to a
company or a tool rather than to one project, such as links for its ids. The core finds every
module in each package at start-up, so a new project needs no change to the core. Each package
in the `plugins/` folder of the repository is loaded; git ignores that folder, so a private
package can live there or be linked there. A module whose name starts with `_` holds helpers,
and the scan skips it.
"""

from __future__ import annotations

import importlib
import pkgutil
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from ..markup import TextLink
from ..mcp import McpServer
from ..model import IdLink

if TYPE_CHECKING:
    from ..reviews import ReviewSource

NAME = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
PLUGINS_DIR = Path(__file__).parents[2] / "plugins"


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


@dataclass(frozen=True)
class Extension:
    name: str
    text_links: tuple[TextLink, ...] = ()
    """Ids in chat text that become links."""
    id_links: tuple[IdLink, ...] = ()
    """Task link kinds whose value can be an id."""
    review_sources: tuple[Callable[[Context], ReviewSource], ...] = ()
    """Each one builds a review source from the tool context."""
    mcp_servers: tuple[McpServer, ...] = ()
    """The servers behind the tool context, with the read-only tools of each."""


@dataclass
class Registry:
    projects: dict[str, Plugin] = field(default_factory=dict)
    extensions: dict[str, Extension] = field(default_factory=dict)

    def text_links(self) -> list[TextLink]:
        return [rule for ext in self.extensions.values() for rule in ext.text_links]

    def id_links(self) -> list[IdLink]:
        return [kind for ext in self.extensions.values() for kind in ext.id_links]

    def mcp_servers(self) -> list[McpServer]:
        return [server for ext in self.extensions.values() for server in ext.mcp_servers]

    def review_sources(self, ctx: Context) -> list[ReviewSource]:
        return [build(ctx) for ext in self.extensions.values() for build in ext.review_sources]

    def add(self, origin: str, item: Plugin | Extension) -> None:
        if not NAME.match(item.name):
            raise ValueError(f"{origin}: name {item.name!r} must match {NAME.pattern}")
        if item.name in self.projects or item.name in self.extensions:
            raise ValueError(f"{origin}: plugin name {item.name!r} is used twice")
        if isinstance(item, Plugin):
            self.projects[item.name] = item
        else:
            self.extensions[item.name] = item


def scan(package: str, registry: Registry) -> None:
    root = importlib.import_module(package)
    for info in pkgutil.iter_modules(root.__path__):
        if info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{package}.{info.name}")
        plugin = getattr(module, "PLUGIN", None)
        extension = getattr(module, "EXTENSION", None)
        if plugin is None and isinstance(extension, Extension):
            registry.add(module.__name__, extension)
        elif isinstance(plugin, Plugin):
            registry.add(module.__name__, plugin)
        else:
            raise TypeError(
                f"{module.__name__}: PLUGIN must be a Plugin instance, or EXTENSION an Extension"
            )


def discover(package: str = __name__) -> dict[str, Plugin]:
    registry = Registry()
    scan(package, registry)
    return registry.projects


def packages(folder: Path = PLUGINS_DIR) -> list[Path]:
    """Each package in the folder, through a link if there is one. A folder that is not a
    package is an error, so a plugin that cannot load is never skipped in silence."""
    if not folder.is_dir():
        return []
    found = []
    for entry in sorted(folder.iterdir()):
        if entry.name.startswith((".", "_")) or not entry.is_dir():
            continue
        if not (entry / "__init__.py").is_file():
            raise ValueError(f"{entry}: a plugin folder must be a Python package")
        found.append(entry)
    return found


def load(folders: Sequence[Path]) -> Registry:
    """The plugins of this package and of each package folder."""
    registry = Registry()
    scan(__name__, registry)
    for folder in folders:
        if not (folder / "__init__.py").is_file():
            raise ValueError(f"{folder}: a plugin folder must be a Python package")
        if str(folder.parent) not in sys.path:
            sys.path.insert(0, str(folder.parent))
        found = getattr(importlib.import_module(folder.name), "__file__", None)
        if found is None or Path(found).resolve().parent != folder.resolve():
            raise ValueError(f"{folder}: another module already has the name {folder.name!r}")
        scan(folder.name, registry)
    return registry
