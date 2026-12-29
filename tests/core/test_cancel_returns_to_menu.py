"""Ctrl+C inside a main menu action returns to the menu instead of ending the app."""

from unittest.mock import Mock

import pytest

from netwatch import cli
from netwatch.cli_modules import lan, location, router, speedtest


def run_main(monkeypatch, *choices: str) -> None:
    """Run the main menu; it fails on StopIteration if an action consumes an extra answer."""
    answers = iter(choices)
    monkeypatch.setattr(cli, "_is_interactive_session", lambda: False)
    monkeypatch.setattr(cli.Prompt, "ask", lambda *a, **kw: next(answers))
    cli.main()
    assert next(answers, None) is None


def assert_returned_then_exited(capsys) -> None:
    output = capsys.readouterr().out
    assert "已返回主菜单" in output
    assert "再见" in output
    assert "已退出 netwatch-cli" not in output


def test_network_info_exit_probe(monkeypatch, capsys) -> None:
    monkeypatch.setattr(location, "get_preferred_physical_interface", lambda: None)
    monkeypatch.setattr(location, "get_default_gateway", lambda: None)
    monkeypatch.setattr(location, "probe_exit_ip", Mock(side_effect=KeyboardInterrupt))

    run_main(monkeypatch, "2", "8")

    assert_returned_then_exited(capsys)


def test_proxy_speedtest_exit_probe(monkeypatch, capsys) -> None:
    backend = Mock()
    monkeypatch.setattr(speedtest, "probe_exit_ip", Mock(side_effect=KeyboardInterrupt))
    monkeypatch.setattr(speedtest, "run_best_speedtest", backend)

    run_main(monkeypatch, "5", "8")

    backend.assert_not_called()
    assert_returned_then_exited(capsys)


@pytest.mark.parametrize("action,target", [
    ("1", "run_lan_scan"),
    ("2", "show_enhanced_lan_discovery"),
    ("3", "show_router_only_device_sync"),
])
def test_lan_menu_actions(monkeypatch, capsys, action, target) -> None:
    monkeypatch.setattr(lan, target, Mock(side_effect=KeyboardInterrupt))

    run_main(monkeypatch, "3", action, "8")

    assert_returned_then_exited(capsys)


def test_router_admin_prompt(monkeypatch, capsys) -> None:
    monkeypatch.setattr(router, "choose_router_admin_url", Mock(side_effect=KeyboardInterrupt))

    run_main(monkeypatch, "6", "8")

    assert_returned_then_exited(capsys)
