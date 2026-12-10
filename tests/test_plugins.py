import sys

import pytest

from tracker.plugins import discover, load


def test_demo_is_found():
    plugins = discover()
    assert plugins["demo"].label == "Demo"


def test_a_new_project_is_one_file(tmp_path, monkeypatch):
    package = tmp_path / "myplugins"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "ops.py").write_text(
        "from tracker.plugins import Plugin\nPLUGIN = Plugin(name='ops', label='Ops')\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        assert sorted(discover("myplugins")) == ["ops"]
    finally:
        for name in [n for n in sys.modules if n.startswith("myplugins")]:
            del sys.modules[name]


def test_module_without_a_plugin_is_an_error(tmp_path, monkeypatch):
    package = tmp_path / "badplugins"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "broken.py").write_text("PLUGIN = 'not a plugin'\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        with pytest.raises(TypeError, match="must be a Plugin instance"):
            discover("badplugins")
    finally:
        for name in [n for n in sys.modules if n.startswith("badplugins")]:
            del sys.modules[name]


def test_a_plugin_folder_outside_the_repo_is_loaded(tmp_path):
    package = tmp_path / "company_plugins"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "ops.py").write_text(
        "from tracker.plugins import Plugin\nPLUGIN = Plugin(name='ops', label='Ops')\n"
    )
    try:
        registry = load([package])
        assert registry.projects["ops"].label == "Ops"
        assert "example" in registry.extensions
        with pytest.raises(ValueError, match="'ops' is used twice"):
            load([package, package])
        with pytest.raises(ValueError, match="must be a Python package"):
            load([tmp_path])
    finally:
        sys.path.remove(str(tmp_path))
        for name in [n for n in sys.modules if n.startswith("company_plugins")]:
            del sys.modules[name]
