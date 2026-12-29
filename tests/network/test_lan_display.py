"""Device names come from the network, so the LAN pages must print them verbatim."""

import io

import pytest
from rich.console import Console

from netwatch.cli_modules import lan, router as router_ui
from netwatch.network.info import NetworkCandidate
from netwatch.network.router import (
    RouterApiError,
    RouterDevice,
    router_devices_to_network_devices,
    scan_results_to_network_devices,
)
from netwatch.network.scanner import HostScanResult


@pytest.fixture
def output(monkeypatch):
    buffer = io.StringIO()
    console = Console(file=buffer, force_terminal=False, width=200)
    monkeypatch.setattr(lan, "console", console)
    monkeypatch.setattr(router_ui, "console", console)
    return buffer


@pytest.mark.parametrize("name", ["[/x]", "[home]", "[red]tv[/red]", "[link=x", "pc\\", ":smile:", "客厅[电视]"])
def test_device_names_are_printed_verbatim(output, name) -> None:
    lan.print_network_devices(
        router_devices_to_network_devices([RouterDevice(name, "192.168.31.2", None, True, None, "t", {})]),
        title="t",
    )
    lan.print_network_devices(
        scan_results_to_network_devices([HostScanResult("192.168.31.3", True, None, name)]),
        title="t",
        debug=True,
    )

    # One name cell for the first table; name and hostname cells for the second.
    assert output.getvalue().count(name) == 3


def test_mac_address_is_not_turned_into_emoji(output) -> None:
    mac = "00:ab:cd:ef:01:02"

    lan.print_network_devices(
        scan_results_to_network_devices([HostScanResult("192.168.31.3", True, mac, None)]), title="t"
    )

    assert mac in output.getvalue()


def test_interface_names_are_printed_verbatim(monkeypatch, output) -> None:
    import ipaddress

    network = ipaddress.ip_network("192.168.31.0/24")
    candidates = [
        NetworkCandidate(name=name, ipv4="192.168.31.5", mac=None, network=network)
        for name in ("[/x]", "Wi-Fi [home]")
    ]
    monkeypatch.setattr(lan, "get_lan_scan_candidates", lambda: candidates)
    monkeypatch.setattr(lan.IntPrompt, "ask", lambda *a, **kw: 1)
    monkeypatch.setattr(lan.Confirm, "ask", lambda *a, **kw: False)

    assert lan.run_lan_scan() is None

    assert output.getvalue().count("[/x]") == 2
    assert "Wi-Fi [home]" in output.getvalue()


def test_router_error_text_is_printed_verbatim(monkeypatch, output) -> None:
    def fail(gateway, stok):
        raise RouterApiError("router says [/x] [home]")

    monkeypatch.setattr(router_ui, "get_lan_router_gateway", lambda: "192.168.31.1")
    monkeypatch.setattr(router_ui, "fetch_xiaomi_device_list", fail)
    monkeypatch.setattr(router_ui.Prompt, "ask", lambda *a, **kw: "http://192.168.31.1/;stok=abcdef/web/home")

    assert router_ui.prompt_and_fetch_xiaomi_redmi_stok_devices() is None

    assert "router says [/x] [home]" in output.getvalue()


def test_pasted_router_url_is_printed_verbatim(output) -> None:
    router_ui.print_missing_stok_guidance("http://router/[/x]")

    assert "http://router/[/x]" in output.getvalue()
