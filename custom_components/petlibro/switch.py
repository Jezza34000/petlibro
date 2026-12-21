"""Support for PETLIBRO switches."""
from __future__ import annotations
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any, Generic
import logging
from .const import DOMAIN
from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.config_entries import ConfigEntry  # Added ConfigEntry import
from .hub import PetLibroHub  # Adjust the import path as necessary

from .entity import PetLibroEntity, _DeviceT, PetLibroEntityDescription
from .devices import Device
from .devices.feeders.feeder import Feeder
from .devices.feeders.air_smart_feeder import AirSmartFeeder
from .devices.feeders.granary_smart_feeder import GranarySmartFeeder
from .devices.feeders.granary_smart_camera_feeder import GranarySmartCameraFeeder
from .devices.feeders.granary_2_vision_feeder import Granary2VisionFeeder
from .devices.feeders.one_rfid_smart_feeder import OneRFIDSmartFeeder
from .devices.feeders.polar_wet_food_feeder import PolarWetFoodFeeder
from .devices.feeders.space_smart_feeder import SpaceSmartFeeder
from .devices.fountains.dockstream_smart_fountain import DockstreamSmartFountain
from .devices.fountains.dockstream_smart_rfid_fountain import DockstreamSmartRFIDFountain
from .devices.fountains.dockstream_2_smart_cordless_fountain import Dockstream2SmartCordlessFountain
from .devices.fountains.dockstream_2_smart_fountain import Dockstream2SmartFountain
from .devices.litterboxes.luma_smart_litter_box import LumaSmartLitterBox
from .pets.entity import PL_PetSwitchEntity


_LOGGER = logging.getLogger(__name__)

@dataclass(frozen=True)
class RequiredKeysMixin(Generic[_DeviceT]):
    """A class that describes devices switch entity required keys."""

    set_fn: Callable[[_DeviceT, bool], Coroutine[Any, Any, None]]

@dataclass(frozen=True)
class PetLibroSwitchEntityDescription(SwitchEntityDescription, PetLibroEntityDescription[_DeviceT], RequiredKeysMixin[_DeviceT]):
    """A class that describes device switch entities."""

    entity_category: EntityCategory = EntityCategory.CONFIG

DEVICE_SWITCH_MAP: dict[type[Device], list[PetLibroSwitchEntityDescription]] = {
    Feeder: [
    ],
    AirSmartFeeder: [
        PetLibroSwitchEntityDescription[AirSmartFeeder](
            key="light_switch",
            translation_key="indicator",
            icon="mdi:lightbulb",
            set_fn=lambda device, value: device.set_light_on() if value else device.set_light_off(),
            name="Indicator",
        ),
    ],
    GranarySmartFeeder: [
        PetLibroSwitchEntityDescription[GranarySmartFeeder](
            key="light_switch",
            translation_key="indicator",
            icon="mdi:lightbulb",
            set_fn=lambda device, value: device.set_light_on() if value else device.set_light_off(),
            name="Indicator",
        ),
    ],
    GranarySmartCameraFeeder: [
        PetLibroSwitchEntityDescription[GranarySmartCameraFeeder](
            key="light_switch",
            translation_key="indicator",
            icon="mdi:lightbulb",
            set_fn=lambda device, value: device.set_light_on() if value else device.set_light_off(),
            name="Indicator",
        ),
    ],
    Granary2VisionFeeder: [
        PetLibroSwitchEntityDescription[Granary2VisionFeeder](
            key="light_switch",
            translation_key="indicator",
            icon="mdi:lightbulb",
            set_fn=lambda device, value: device.set_light_on() if value else device.set_light_off(),
            name="Indicator",
        ),
        PetLibroSwitchEntityDescription[Granary2VisionFeeder](
            key="sound_switch",
            translation_key="sound_switch",
            icon="mdi:volume-high",
            set_fn=lambda device, value: device.set_sound_on() if value else device.set_sound_off(),
            name="Sound",
        ),
        PetLibroSwitchEntityDescription[Granary2VisionFeeder](
            key="child_lock_switch",
            translation_key="child_lock_switch",
            icon="mdi:lock",
            set_fn=lambda device, value: device.set_child_lock(value),
            name="Buttons Lock",
        ),
        PetLibroSwitchEntityDescription[Granary2VisionFeeder](
            key="sleep_mode_enabled",
            translation_key="sleep_mode",
            icon="mdi:sleep",
            set_fn=lambda device, value: device.set_sleep_mode(value),
            name="Sleep Mode",
        ),
        PetLibroSwitchEntityDescription[Granary2VisionFeeder](
            key="camera_switch",
            translation_key="camera_switch",
            icon="mdi:camera",
            set_fn=lambda device, value: device.set_camera_switch(value),
            name="Camera",
        ),
        PetLibroSwitchEntityDescription[Granary2VisionFeeder](
            key="fill_light_enabled",
            translation_key="fill_light",
            icon="mdi:flashlight",
            set_fn=lambda device, value: device.set_fill_light(value),
            name="Fill Light",
        ),
        PetLibroSwitchEntityDescription[Granary2VisionFeeder](
            key="video_watermark_switch",
            translation_key="video_watermark_switch",
            icon="mdi:watermark",
            set_fn=lambda device, value: device.set_video_watermark_switch(value),
            name="Video Watermark",
        ),
        PetLibroSwitchEntityDescription[Granary2VisionFeeder](
            key="ai_assistant_enabled",
            translation_key="ai_assistant",
            icon="mdi:robot-outline",
            set_fn=lambda device, value: device.set_ai_assistant(value),
            name="AI Assistant",
        ),
        PetLibroSwitchEntityDescription[Granary2VisionFeeder](
            key="pet_detection_switch",
            translation_key="pet_detection_switch",
            icon="mdi:paw",
            set_fn=lambda device, value: device.set_pet_detection_switch(value),
            name="AI Pet Detection",
        ),
        PetLibroSwitchEntityDescription[Granary2VisionFeeder](
            key="human_detection_switch",
            translation_key="human_detection_switch",
            icon="mdi:human",
            set_fn=lambda device, value: device.set_human_detection_switch(value),
            name="Human Detection",
        ),
        PetLibroSwitchEntityDescription[Granary2VisionFeeder](
            key="human_blur_enabled",
            translation_key="human_blur",
            icon="mdi:blur",
            set_fn=lambda device, value: device.set_human_blur(value),
            name="Human Blur",
        ),
        PetLibroSwitchEntityDescription[Granary2VisionFeeder](
            key="meal_call_switch",
            translation_key="meal_call_switch",
            icon="mdi:bullhorn-outline",
            set_fn=lambda device, value: device.set_meal_call_switch(value),
            name="Meal Call",
        ),
        PetLibroSwitchEntityDescription[Granary2VisionFeeder](
            key="auto_upgrade_enabled",
            translation_key="auto_upgrade",
            icon="mdi:update",
            set_fn=lambda device, value: device.set_auto_upgrade(value),
            name="Auto Firmware Update",
        ),
        PetLibroSwitchEntityDescription[Granary2VisionFeeder](
            key="notifications_enabled",
            translation_key="notifications",
            icon="mdi:bell-outline",
            set_fn=lambda device, value: device.set_notifications_enabled(value),
            name="Notifications",
        ),
    ],
    OneRFIDSmartFeeder: [
    ],
    PolarWetFoodFeeder: [
        PetLibroSwitchEntityDescription[PolarWetFoodFeeder](
            key="manual_feed_now",
            translation_key="manual_feed_now",
            set_fn=lambda device, value: device.set_manual_feed_now(value, device.plate_position),
            name="Manually Open/Close Lid"
        ),
        PetLibroSwitchEntityDescription[PolarWetFoodFeeder](
            key="light_switch",
            translation_key="indicator",
            icon="mdi:lightbulb",
            set_fn=lambda device, value: device.set_light_on() if value else device.set_light_off(),
            name="Indicator",
        ),
    ],
    SpaceSmartFeeder: [
        PetLibroSwitchEntityDescription[SpaceSmartFeeder](
            key="light_switch",
            translation_key="indicator",
            icon="mdi:lightbulb",
            set_fn=lambda device, value: device.set_light_on() if value else device.set_light_off(),
            name="Indicator",
        ),
    ],
    DockstreamSmartFountain: [
        PetLibroSwitchEntityDescription[DockstreamSmartFountain](
            key="light_switch",
            translation_key="indicator",
            icon="mdi:lightbulb",
            set_fn=lambda device, value: device.set_light_on() if value else device.set_light_off(),
            name="Indicator",
        ),
    ],
    DockstreamSmartRFIDFountain: [
        PetLibroSwitchEntityDescription[DockstreamSmartRFIDFountain](
            key="light_switch",
            translation_key="indicator",
            icon="mdi:lightbulb",
            set_fn=lambda device, value: device.set_light_on() if value else device.set_light_off(),
            name="Indicator",
        ),
    ],
    Dockstream2SmartCordlessFountain: [
        PetLibroSwitchEntityDescription[Dockstream2SmartCordlessFountain](
            key="light_switch",
            translation_key="indicator",
            icon="mdi:lightbulb",
            set_fn=lambda device, value: device.set_light_on() if value else device.set_light_off(),
            name="Indicator",
        ),
    ],
    Dockstream2SmartFountain: [
        PetLibroSwitchEntityDescription[Dockstream2SmartFountain](
            key="light_switch",
            translation_key="indicator",
            icon="mdi:lightbulb",
            set_fn=lambda device, value: device.set_light_on() if value else device.set_light_off(),
            name="Indicator",
        ),
    ],
    LumaSmartLitterBox: [
        PetLibroSwitchEntityDescription[LumaSmartLitterBox](
            key="sound_switch",
            translation_key="sound_switch",
            set_fn=lambda device, value: device.set_sound_switch(value),
            name="Sound",
        ),
        PetLibroSwitchEntityDescription[LumaSmartLitterBox](
            key="light_switch",
            translation_key="light_switch",
            set_fn=lambda device, value: device.set_light_switch(value),
            name="Light",
        ),
        PetLibroSwitchEntityDescription[LumaSmartLitterBox](
            key="deodorization_mode_switch",
            translation_key="deodorization_mode_switch",
            set_fn=lambda device, value: device.set_deodorization_switch(value),
            name="Deodorization",
        ),
    ],
}

class PetLibroSwitchEntity(PetLibroEntity[_DeviceT], SwitchEntity):
    """PETLIBRO switch entity."""

    entity_description: PetLibroSwitchEntityDescription[_DeviceT]  # type: ignore [reportIncompatibleVariableOverride]

    @property
    def is_on(self) -> bool | None:
        """Return true if switch is on."""
        return bool(getattr(self.device, self.entity_description.key))

    @property
    def available(self) -> bool:
        """Check if the device is available."""
        return getattr(self.device, 'online', False)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the switch on."""
        await self.entity_description.set_fn(self.device, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the switch off."""
        await self.entity_description.set_fn(self.device, False)

async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up PETLIBRO switches using config entry."""
    # Retrieve the hub from hass.data that was set up in __init__.py
    hub: PetLibroHub = hass.data[DOMAIN].get(entry.entry_id)

    if not hub:
        _LOGGER.error("Hub not found for entry: %s", entry.entry_id)
        return

    # Ensure that the devices are loaded
    if not (devices := hub.devices):
        _LOGGER.warning("No devices found in hub during switch setup.")

    # Ensure that the pets are loaded
    if not (pets := hub.pets):
        _LOGGER.debug("No pets found in hub during switch setup.")

    if not (devices or pets):
        return

    entities = []

    # Log the contents of the hub data for debugging
    _LOGGER.debug("Hub data: %s", hub)

    if devices:
        # Devices should already be loaded in the hub
        _LOGGER.debug("Devices in hub: %s", devices)

        # Create switch entities for each device based on the switch map
        entities.extend(
            [
                PetLibroSwitchEntity(device, hub, description)
                for device in devices.values()  # Iterate through devices from the hub
                for device_type, entity_descriptions in DEVICE_SWITCH_MAP.items()
                if isinstance(device, device_type)
                for description in entity_descriptions
            ]
        )

    if not entities:
        _LOGGER.debug("No switches added, entities list is empty!")
    else:
        # Log the number of entities and their details
        _LOGGER.debug("Adding %d PetLibro switches", len(entities))
        for entity in entities:
            _LOGGER.debug("Adding switch entity: %s for device %s", entity.entity_description.name, entity.device.name)

    if pets:
        for pet in pets.values():
            entities.extend(pet.entities(PL_PetSwitchEntity, hub))

    if entities:
        # Add switch entities to Home Assistant
        async_add_entities(entities)
