"""Support for PETLIBRO image entities."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import logging
from typing import Any
from urllib.parse import urlparse

from aiohttp import ClientError, ClientTimeout
from homeassistant.components.image import ImageEntity, ImageEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util.dt import utcnow

from .const import DOMAIN
from .devices import Device
from .devices.event import EVENT_UPDATE
from .devices.feeders.granary_2_vision_feeder import Granary2VisionFeeder
from .entity import PetLibroEntity, PetLibroEntityDescription, _DeviceT
from .hub import PetLibroHub
from .pets.entity import PL_PetImageEntity

_LOGGER = logging.getLogger(__name__)


def _is_trusted_image_url(url: str) -> bool:
    """Validate that an image URL is HTTPS on a trusted Petlibro/AWS host."""
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and (
        host == "petlibro.com"
        or host.endswith(".petlibro.com")
        or host.endswith(".amazonaws.com")
    )


@dataclass(frozen=True)
class PetLibroImageEntityDescription(ImageEntityDescription, PetLibroEntityDescription[_DeviceT]):
    """A class that describes device image entities."""

    image_url_fn: Callable[[_DeviceT], str | None] = lambda _: None
    image_id_fn: Callable[[_DeviceT], str | None] = lambda _: None
    extra_state_attributes_fn: Callable[[_DeviceT], dict[str, Any] | None] = lambda _: None


class PetLibroImageEntity(PetLibroEntity[_DeviceT], ImageEntity):
    """PETLIBRO device image entity."""

    entity_description: PetLibroImageEntityDescription[_DeviceT]

    def __init__(self, device: _DeviceT, hub: PetLibroHub, description: PetLibroImageEntityDescription[_DeviceT]) -> None:
        """Initialise the image entity."""
        super().__init__(device, hub, description)
        ImageEntity.__init__(self, hub.hass)
        self._attr_content_type = "image/jpeg"
        self._attr_image_last_updated = utcnow()
        self._cached_record_id: str | None = None
        self._cached_url: str | None = None
        self._image_bytes: bytes | None = None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return optional entity attributes."""
        return self.entity_description.extra_state_attributes_fn(self.device)

    def _refresh_image_timestamp_if_changed(self) -> None:
        """Invalidate cached image metadata when a newer record arrives."""
        new_id = self.entity_description.image_id_fn(self.device)
        new_url = self.entity_description.image_url_fn(self.device)
        if (new_id and new_id != self._cached_record_id) or (
            not new_id and new_url and new_url != self._cached_url
        ):
            self._cached_image = None
            self._attr_image_last_updated = utcnow()

    def _handle_device_event_update(self) -> None:
        """Handle direct device update events and refresh image metadata."""
        self._refresh_image_timestamp_if_changed()
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        """Register device update listener that also invalidates thumbnail cache."""
        await ImageEntity.async_added_to_hass(self)
        self.async_on_remove(self.device.on(EVENT_UPDATE, self._handle_device_event_update))

    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._refresh_image_timestamp_if_changed()
        super()._handle_coordinator_update()

    async def async_image(self) -> bytes | None:
        """Fetch and return the latest snapshot bytes, caching per record ID."""
        record_id = self.entity_description.image_id_fn(self.device)
        url = self.entity_description.image_url_fn(self.device)

        if self._image_bytes is not None:
            if record_id and record_id == self._cached_record_id:
                return self._image_bytes
            if not record_id and url and url == self._cached_url:
                return self._image_bytes

        if not url:
            return self._image_bytes

        if not _is_trusted_image_url(url):
            _LOGGER.warning("Blocked untrusted image URL for %s: %s", self.device.name, url)
            return self._image_bytes

        try:
            async with self.device.api.session.websession.get(
                url, timeout=ClientTimeout(total=15)
            ) as resp:
                if resp.status == 200:
                    data = await resp.read()
                    if data:
                        self._image_bytes = data
                        self._cached_record_id = record_id
                        self._cached_url = url
                        self._attr_image_last_updated = utcnow()
                        content_type = resp.headers.get("Content-Type")
                        if content_type and content_type.startswith("image/"):
                            self._attr_content_type = content_type.split(";", 1)[0].strip()
                else:
                    _LOGGER.debug("Failed to fetch image for %s: HTTP %s", self.device.name, resp.status)
        except (ClientError, asyncio.TimeoutError) as err:
            _LOGGER.debug("Error fetching image for %s: %s", self.device.name, err)

        return self._image_bytes


def _last_thumbnail_attributes(device: Granary2VisionFeeder) -> dict[str, Any] | None:
    record = device.last_event_with_thumbnail
    if not record:
        return None
    attrs = {
        "record_id": record.get("id"),
        "event_type": record.get("eventType"),
        "type": record.get("type"),
        "pet_name": record.get("petName"),
        "content": record.get("content"),
        "record_time": record.get("formatRecordTime") or record.get("recordTime"),
    }
    return {k: v for k, v in attrs.items() if v is not None}


DEVICE_IMAGE_MAP: dict[type[Device], list[PetLibroImageEntityDescription]] = {
    Granary2VisionFeeder: [
        PetLibroImageEntityDescription[Granary2VisionFeeder](
            key="last_event_thumbnail",
            translation_key="last_event_thumbnail",
            icon="mdi:image-outline",
            name="Last Activity Snapshot",
            image_url_fn=lambda device: device.last_event_thumbnail_url,
            image_id_fn=lambda device: device.last_event_thumbnail_id,
            extra_state_attributes_fn=_last_thumbnail_attributes,
        ),
    ],
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Petlibro images using config entry."""
    hub: PetLibroHub = hass.data[DOMAIN].get(entry.entry_id)

    if not hub:
        _LOGGER.error("Hub not found for entry: %s", entry.entry_id)
        return

    devices = hub.devices
    pets = hub.pets
    if not (devices or pets):
        return

    entities: list[ImageEntity] = []

    if devices:
        entities.extend(
            [
                PetLibroImageEntity(device, hub, description)
                for device in devices.values()
                for device_type, entity_descriptions in DEVICE_IMAGE_MAP.items()
                if isinstance(device, device_type)
                for description in entity_descriptions
            ]
        )

    if pets:
        for pet in pets.values():
            entities.extend(pet.entities(PL_PetImageEntity, hub))

    if entities:
        async_add_entities(entities)
