import importlib
import sys

import pytest

from tracker.plugins import discover, load, packages


def test_the_core_has_no_plugin_of_its_own():
    registry = load([])
    assert (registry.projects, registry.extensions) == ({}, {})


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


def test_each_package_in_the_plugins_folder_loads_through_its_link(tmp_path):
    package = tmp_path / "elsewhere" / "company_plugins"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "ops.py").write_text(
        "from tracker.plugins import Plugin\nPLUGIN = Plugin(name='ops', label='Ops')\n"
    )
    folder = tmp_path / "plugins"
    folder.mkdir()
    (folder / "company").symlink_to(package)
    (folder / "README.md").write_text("notes")
    try:
        assert packages(folder) == [folder / "company"]
        assert load(packages(folder)).projects["ops"].label == "Ops"
        (folder / "company2").symlink_to(package)
        importlib.invalidate_caches()
        with pytest.raises(ValueError, match="'ops' is used twice"):
            load(packages(folder))
        (folder / "company2").unlink()
        (folder / "json").symlink_to(package)
        importlib.invalidate_caches()
        with pytest.raises(ValueError, match="already has the name 'json'"):
            load(packages(folder))
        (folder / "json").unlink()
        (folder / "notes").mkdir()
        with pytest.raises(ValueError, match="must be a Python package"):
            packages(folder)
    finally:
        sys.path.remove(str(folder))
        for name in [n for n in sys.modules if n.startswith("company")]:
            del sys.modules[name]
