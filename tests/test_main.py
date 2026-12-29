import os
import socket
import stat
from pathlib import Path

import pytest

from pewch.__main__ import HOST, listen_args, parse_args, prepare_socket, server_args


def test_the_default_listens_only_on_the_socket(tmp_path):
    assert listen_args(tmp_path / "t.sock", None) == {"path": str(tmp_path / "t.sock")}
    assert listen_args(tmp_path / "t.sock", 8765) == {
        "path": str(tmp_path / "t.sock"),
        "host": "127.0.0.1",
        "port": 8765,
    }
    assert HOST == "127.0.0.1"


def test_the_socket_folder_is_private(tmp_path):
    folder = tmp_path / "run" / "pewch"
    folder.mkdir(parents=True, mode=0o755)
    prepare_socket(folder / "t.sock")
    assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700


def test_a_socket_left_by_a_stopped_server_is_removed(tmp_path):
    path = tmp_path / "t.sock"
    with socket.socket(socket.AF_UNIX) as old:
        old.bind(str(path))
    prepare_socket(path)
    assert not path.exists()


def test_a_running_server_is_not_replaced(tmp_path):
    path = tmp_path / "t.sock"
    with socket.socket(socket.AF_UNIX) as live:
        live.bind(str(path))
        live.listen()
        with pytest.raises(SystemExit, match="another pewch server listens"):
            prepare_socket(path)
    assert path.exists()


def test_every_file_lives_in_the_home(tmp_path):
    args = parse_args([], tmp_path)
    assert (args.db, args.socket, args.hosts) == (
        tmp_path / "pewch.db",
        tmp_path / "pewch.sock",
        tmp_path / "hosts",
    )


def test_config_sets_the_defaults_and_the_command_line_wins(tmp_path):
    (tmp_path / "config.toml").write_text('chat-cwd = "~/work"\ninterval = 60\nname = "hub"\n')
    args = parse_args(["--interval", "5"], tmp_path)
    assert (args.chat_cwd, args.interval, args.name) == (Path.home() / "work", 5.0, "hub")
    (tmp_path / "config.toml").write_text('chat_dir = "~/work"\n')
    with pytest.raises(SystemExit):
        parse_args([], tmp_path)


def test_the_supervised_server_turns_off_a_reload_from_the_config(tmp_path):
    (tmp_path / "config.toml").write_text("reload = true\n")
    assert parse_args([], tmp_path).reload is True
    child = server_args(["--reload", "--name", "hub"])
    assert child == ["--name", "hub", "--no-reload"]
    assert parse_args(child, tmp_path).reload is False


def test_a_tailscale_login_is_lowercase_and_not_empty(tmp_path):
    args = parse_args(["--tailscale-user", " Me@Example.com "], tmp_path)
    assert args.tailscale_user == ["me@example.com"]
    with pytest.raises(SystemExit):
        parse_args(["--tailscale-user", " "], tmp_path)
    (tmp_path / "config.toml").write_text('tailscale-user = "me@example.com"\n')
    with pytest.raises(SystemExit):
        parse_args([], tmp_path)


def test_an_origin_must_be_https_with_no_path(tmp_path):
    (tmp_path / "config.toml").write_text('origin = ["https://Pewch.Tail1234.TS.Net/"]\n')
    assert parse_args([], tmp_path).origin == ["https://pewch.tail1234.ts.net"]
    for bad in ["http://me.example", "https://me.example/chat", "*"]:
        with pytest.raises(SystemExit):
            parse_args(["--origin", bad], tmp_path)
