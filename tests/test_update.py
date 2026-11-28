"""Tests for FFES Sauna firmware UpdateEntity and WordPress OTA feed parsing."""
from __future__ import annotations

import importlib
from pathlib import Path
import sys
import types
from typing import Any
import unittest
from unittest.mock import patch


class _FakeClientError(Exception):
    """Stub aiohttp.ClientError."""


class _FakeResponse:
    def __init__(self, payload: Any, status_error: Exception | None = None) -> None:
        self._payload = payload
        self._status_error = status_error

    async def __aenter__(self) -> _FakeResponse:
        return self

    async def __aexit__(self, *args: Any) -> bool:
        return False

    def raise_for_status(self) -> None:
        if self._status_error is not None:
            raise self._status_error

    async def json(self) -> Any:
        return self._payload


class _FakeSession:
    def __init__(self, response: _FakeResponse | None = None, get_error: Exception | None = None) -> None:
        self._response = response
        self._get_error = get_error
        self.requested_urls: list[str] = []

    def get(self, url: str) -> _FakeResponse:
        self.requested_urls.append(url)
        if self._get_error is not None:
            raise self._get_error
        assert self._response is not None
        return self._response


def _load_update_module():
    """Load custom_components.ffes_sauna.update with minimal HA stubs."""
    aiohttp_stub = types.ModuleType("aiohttp")
    aiohttp_stub.ClientError = _FakeClientError

    update_comp_stub = types.ModuleType("homeassistant.components.update")

    class UpdateDeviceClass:
        FIRMWARE = "firmware"

    class UpdateEntity:
        async def async_added_to_hass(self) -> None:
            pass

    update_comp_stub.UpdateDeviceClass = UpdateDeviceClass
    update_comp_stub.UpdateEntity = UpdateEntity

    coord_stub_mod = types.ModuleType("homeassistant.helpers.update_coordinator")

    class UpdateFailed(Exception):
        pass

    class DataUpdateCoordinator:
        def __class_getitem__(cls, item: Any) -> type:
            return cls

        def __init__(self, hass: Any, logger: Any, **kwargs: Any) -> None:
            self.hass = hass
            self.data = None
            self.last_update_success = True
            self.listeners: list[Any] = []
            self.shutdown_called = False

        async def async_refresh(self) -> None:
            try:
                self.data = await self._async_update_data()
                self.last_update_success = True
            except UpdateFailed:
                self.last_update_success = False

        async def async_request_refresh(self) -> None:
            await self.async_refresh()

        def async_add_listener(self, listener: Any):
            self.listeners.append(listener)
            return lambda: self.listeners.remove(listener)

        async def async_shutdown(self) -> None:
            self.shutdown_called = True

    class CoordinatorEntity:
        def __class_getitem__(cls, item: Any) -> type:
            return cls

        def __init__(self, coordinator: Any) -> None:
            self.coordinator = coordinator
            self.unsub_callbacks: list[Any] = []
            self.state_writes = 0

        async def async_added_to_hass(self) -> None:
            pass

        def async_on_remove(self, func: Any) -> None:
            self.unsub_callbacks.append(func)

        def async_write_ha_state(self) -> None:
            self.state_writes += 1

    coord_stub_mod.CoordinatorEntity = CoordinatorEntity
    coord_stub_mod.DataUpdateCoordinator = DataUpdateCoordinator
    coord_stub_mod.UpdateFailed = UpdateFailed

    core_stub = types.ModuleType("homeassistant.core")
    core_stub.HomeAssistant = object
    core_stub.callback = lambda fn: fn

    aiohttp_client_stub = types.ModuleType("homeassistant.helpers.aiohttp_client")
    aiohttp_client_stub.async_get_clientsession = lambda hass: hass.session

    stubs = {
        "aiohttp": aiohttp_stub,
        "homeassistant": types.ModuleType("homeassistant"),
        "homeassistant.components": types.ModuleType("homeassistant.components"),
        "homeassistant.components.update": update_comp_stub,
        "homeassistant.config_entries": types.ModuleType("homeassistant.config_entries"),
        "homeassistant.core": core_stub,
        "homeassistant.helpers": types.ModuleType("homeassistant.helpers"),
        "homeassistant.helpers.aiohttp_client": aiohttp_client_stub,
        "homeassistant.helpers.entity_platform": types.ModuleType(
            "homeassistant.helpers.entity_platform"
        ),
        "homeassistant.helpers.update_coordinator": coord_stub_mod,
    }
    stubs["homeassistant.config_entries"].ConfigEntry = object
    stubs["homeassistant.helpers.entity_platform"].AddEntitiesCallback = object

    package_name = "_ffes_update_test_pkg"
    package = types.ModuleType(package_name)
    package.__path__ = [
        str(Path(__file__).resolve().parents[1] / "custom_components" / "ffes_sauna")
    ]
    sys.modules[package_name] = package
    with patch.dict(sys.modules, stubs):
        update_mod = importlib.import_module(f"{package_name}.update")
        const_mod = importlib.import_module(f"{package_name}.const")
    return update_mod, const_mod, UpdateFailed


update_module, const, UpdateFailed = _load_update_module()


SAMPLE_FEED = [
    {
        "id": 2223,
        "date": "2026-10-20T11:18:42",
        "link": "https://ffes.pl/firmware/firmware-1-60/",
        "title": {"rendered": "Firmware 1.60"},
        "ota_info": {
            "version": "160",
            "url": "https://ffes.pl/wp-content/uploads/firmware/FFES_WIFI_ETHERNET_1.60.bin",
            "md5": "bf2abe5a528c6530a9c955572c64fadf",
        },
    },
    {
        "id": 2239,
        "date": "2026-10-27T09:11:34",
        "link": "https://ffes.pl/firmware/firmware-1-61/",
        "title": {"rendered": "Firmware 1.61"},
        "ota_info": {
            "version": "161",
            "url": "https://ffes.pl/wp-content/uploads/firmware/FFES_WIFI_ETHERNET_1.61.bin",
            "md5": "35dcc2278b4f02641a887ab196fb1e60",
        },
    },
]


class _DummyHass:
    def __init__(self, session: _FakeSession) -> None:
        self.session = session
        self.data: dict[str, Any] = {}


class _DummyEntry:
    def __init__(self) -> None:
        self.entry_id = "entry_1"
        self.data = {"name": "FFES Sauna"}
        self.unload_callbacks: list[Any] = []

    def async_on_unload(self, cb: Any) -> None:
        self.unload_callbacks.append(cb)


class _DummyModbusCoordinator:
    def __init__(self, software_version: int = 161) -> None:
        self.data = {"software_version": software_version}
        self.last_update_success = True


class FirmwareUpdateTests(unittest.IsolatedAsyncioTestCase):
    """Verify firmware feed parsing, version comparison, and entity lifecycle."""

    def test_format_and_parse_versions(self) -> None:
        self.assertEqual(const.format_firmware_version(161), "1.61")
        self.assertEqual(const.format_firmware_version("160"), "1.60")
        self.assertEqual(const.format_firmware_version("1.61"), "1.61")
        self.assertEqual(const.format_firmware_version(95), "0.95")
        self.assertIsNone(const.format_firmware_version(0))
        self.assertIsNone(const.format_firmware_version(None))
        self.assertIsNone(const.format_firmware_version("invalid"))

    def test_parse_latest_firmware_selects_highest_version(self) -> None:
        release = const.parse_latest_firmware_release(SAMPLE_FEED)
        assert release is not None
        self.assertEqual(release["version_code"], 161)
        self.assertEqual(release["version"], "1.61")
        self.assertEqual(
            release["download_url"],
            "https://ffes.pl/wp-content/uploads/firmware/FFES_WIFI_ETHERNET_1.61.bin",
        )
        self.assertEqual(release["page_url"], "https://ffes.pl/firmware/firmware-1-61/")
        self.assertEqual(release["md5"], "35dcc2278b4f02641a887ab196fb1e60")

    def test_parse_latest_firmware_handles_invalid_payloads(self) -> None:
        self.assertIsNone(const.parse_latest_firmware_release(None))
        self.assertIsNone(const.parse_latest_firmware_release({}))
        self.assertIsNone(const.parse_latest_firmware_release([]))
        self.assertIsNone(
            const.parse_latest_firmware_release([{"ota_info": {"version": "abc", "url": ""}}])
        )

    async def test_setup_entry_and_entity_properties(self) -> None:
        session = _FakeSession(_FakeResponse(SAMPLE_FEED))
        hass = _DummyHass(session)
        entry = _DummyEntry()
        modbus_coord = _DummyModbusCoordinator(software_version=160)
        hass.data[const.DOMAIN] = {entry.entry_id: modbus_coord}

        added: list[Any] = []
        await update_module.async_setup_entry(hass, entry, added.extend)

        self.assertEqual(len(added), 1)
        self.assertEqual(len(entry.unload_callbacks), 1)
        self.assertEqual(session.requested_urls, [const.FIRMWARE_FEED_URL])

        entity = added[0]
        await entity.async_added_to_hass()

        self.assertEqual(entity.installed_version, "1.60")
        self.assertEqual(entity.latest_version, "1.61")
        self.assertEqual(
            entity.release_url,
            "https://ffes.pl/wp-content/uploads/firmware/FFES_WIFI_ETHERNET_1.61.bin",
        )
        self.assertTrue(entity.version_is_newer("1.61", "1.60"))
        self.assertFalse(entity.version_is_newer("1.61", "1.61"))
        self.assertFalse(entity.version_is_newer("1.61", "1.62"))
        self.assertIn("2026-10-27", entity.release_summary)
        self.assertEqual(entity.extra_state_attributes["installed_version_code"], 160)
        self.assertEqual(entity.extra_state_attributes["latest_version_code"], 161)

    async def test_offline_feed_does_not_fail_setup(self) -> None:
        session = _FakeSession(get_error=_FakeClientError("network unreachable"))
        hass = _DummyHass(session)
        entry = _DummyEntry()
        modbus_coord = _DummyModbusCoordinator(software_version=161)
        hass.data[const.DOMAIN] = {entry.entry_id: modbus_coord}

        added: list[Any] = []
        await update_module.async_setup_entry(hass, entry, added.extend)

        self.assertEqual(len(added), 1)
        entity = added[0]
        self.assertEqual(entity.installed_version, "1.61")
        self.assertIsNone(entity.latest_version)
        self.assertIsNone(entity.release_url)


if __name__ == "__main__":
    unittest.main()
