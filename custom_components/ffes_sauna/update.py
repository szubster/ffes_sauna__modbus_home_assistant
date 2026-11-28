"""Update platform for FFES Sauna controller firmware."""
from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
from typing import Any

from aiohttp import ClientError

from homeassistant.components.update import UpdateDeviceClass, UpdateEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)

from .const import (
    DOMAIN,
    FIRMWARE_CHECK_INTERVAL_HOURS,
    FIRMWARE_FEED_URL,
    FIRMWARE_REQUEST_TIMEOUT_SECONDS,
    format_firmware_version,
    parse_firmware_version_tuple,
    parse_latest_firmware_release,
)
from .coordinator import FFESSaunaCoordinator

_LOGGER = logging.getLogger(__name__)


class FFESFirmwareUpdateCoordinator(DataUpdateCoordinator[dict[str, Any] | None]):
    """Coordinator polling the public FFES firmware release feed."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the firmware feed coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_firmware",
            update_interval=timedelta(hours=FIRMWARE_CHECK_INTERVAL_HOURS),
        )

    async def _async_update_data(self) -> dict[str, Any] | None:
        """Fetch latest published FFES firmware metadata."""
        session = async_get_clientsession(self.hass)
        try:
            async with asyncio.timeout(FIRMWARE_REQUEST_TIMEOUT_SECONDS):
                async with session.get(FIRMWARE_FEED_URL) as response:
                    response.raise_for_status()
                    payload = await response.json()
        except (ClientError, TimeoutError, ValueError) as err:
            raise UpdateFailed(f"Error fetching FFES firmware feed: {err}") from err

        release = parse_latest_firmware_release(payload)
        if release is None:
            raise UpdateFailed("FFES firmware feed returned no valid releases")
        return release


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up FFES Sauna firmware update entity from a config entry."""
    modbus_coordinator: FFESSaunaCoordinator = hass.data[DOMAIN][entry.entry_id]
    firmware_coordinator = FFESFirmwareUpdateCoordinator(hass)
    entry.async_on_unload(firmware_coordinator.async_shutdown)

    # Non-fatal initial check: an offline WAN must never block local Modbus setup.
    await firmware_coordinator.async_refresh()

    async_add_entities(
        [FFESSaunaFirmwareUpdate(modbus_coordinator, firmware_coordinator, entry)]
    )


class FFESSaunaFirmwareUpdate(CoordinatorEntity[FFESSaunaCoordinator], UpdateEntity):
    """Representation of FFES Sauna WiFi/Ethernet module firmware updates."""

    _attr_has_entity_name = True
    _attr_name = "Firmware"
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_title = "FFES WiFi/Ethernet Module Firmware"

    def __init__(
        self,
        coordinator: FFESSaunaCoordinator,
        firmware_coordinator: FFESFirmwareUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the firmware update entity."""
        super().__init__(coordinator)
        self._firmware_coordinator = firmware_coordinator
        self._attr_unique_id = f"{entry.entry_id}_firmware"
        device_info: dict[str, Any] = {
            "identifiers": {(DOMAIN, entry.entry_id)},
            "name": entry.data["name"],
            "manufacturer": "FFES",
            "model": "Sauna Controller",
        }
        sw_version = format_firmware_version(
            coordinator.data.get("software_version") if coordinator.data else None
        )
        if sw_version is not None:
            device_info["sw_version"] = sw_version
        self._attr_device_info = device_info

    async def async_added_to_hass(self) -> None:
        """Subscribe to firmware feed updates in addition to Modbus updates."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._firmware_coordinator.async_add_listener(self._handle_firmware_update)
        )

    @callback
    def _handle_firmware_update(self) -> None:
        """Write state when the firmware feed refreshes."""
        self.async_write_ha_state()

    async def async_update(self) -> None:
        """Allow manual refresh via homeassistant.update_entity."""
        await super().async_update()
        await self._firmware_coordinator.async_request_refresh()

    @property
    def installed_version(self) -> str | None:
        """Return currently installed controller firmware version."""
        if not self.coordinator.data:
            return None
        return format_firmware_version(self.coordinator.data.get("software_version"))

    @property
    def latest_version(self) -> str | None:
        """Return latest published firmware version from ffes.pl."""
        release = self._firmware_coordinator.data
        if not release:
            return None
        version = release.get("version")
        return str(version) if version is not None else None

    @property
    def release_url(self) -> str | None:
        """Return direct .bin download URL for the latest firmware."""
        release = self._firmware_coordinator.data
        if not release:
            return None
        url = release.get("download_url")
        return str(url) if url else None

    @property
    def release_summary(self) -> str | None:
        """Return a short summary of the latest firmware release."""
        release = self._firmware_coordinator.data
        if not release:
            return None
        version = release.get("version")
        date = release.get("date")
        date_part = f" (published {str(date)[:10]})" if date else ""
        return (
            f"FFES WiFi/Ethernet module firmware {version}{date_part}. "
            "Open Release notes to download the .bin file and upload it via the module web panel."
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose firmware feed metadata."""
        attrs: dict[str, Any] = {}
        if self.coordinator.data:
            installed_code = self.coordinator.data.get("software_version")
            if installed_code is not None:
                attrs["installed_version_code"] = installed_code
        release = self._firmware_coordinator.data
        if release:
            attrs["latest_version_code"] = release.get("version_code")
            attrs["download_url"] = release.get("download_url")
            attrs["page_url"] = release.get("page_url")
            attrs["feed_md5"] = release.get("md5")
            attrs["published_at"] = release.get("date")
        return attrs

    def version_is_newer(self, latest_version: str, installed_version: str) -> bool:
        """Return True only when latest_version is strictly newer than installed_version."""
        latest_tuple = parse_firmware_version_tuple(latest_version)
        installed_tuple = parse_firmware_version_tuple(installed_version)
        if latest_tuple is not None and installed_tuple is not None:
            return latest_tuple > installed_tuple
        return latest_version != installed_version
