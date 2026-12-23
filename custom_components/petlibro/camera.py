"""Support for PETLIBRO camera feeders (PLAF203 & Granary 2 Vision / PLAF205).

By default the stream comes from a local go2rtc process running the clean-room
``petlibro://`` LAN transport (see go2rtc.py): no vendor SDK or add-on is
needed. The feeder's IP is taken from the ``camera_host`` option, then from any
device tracker reporting the feeder's MAC address, and otherwise discovered by
camera UID on Home Assistant's local subnet.

Users who already run their own bridge can set ``camera_stream_url`` instead.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any, TypeAlias

from aiohttp import ClientError, ClientTimeout

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_CAMERA_HOST,
    CONF_CAMERA_RTSP_PORT,
    CONF_CAMERA_STREAM_URL,
    DOMAIN,
    IntegrationSetting,
)
from .devices.feeders.granary_2_vision_feeder import Granary2VisionFeeder
from .devices.feeders.granary_smart_camera_feeder import GranarySmartCameraFeeder
from .entity import PetLibroEntity, PetLibroEntityDescription
from .go2rtc import Go2rtcRunner, Go2rtcUnavailable, petlibro_source
from .hub import PetLibroHub

_LOGGER = logging.getLogger(__name__)

_CameraFeeder: TypeAlias = GranarySmartCameraFeeder | Granary2VisionFeeder
_WAKE_UP_COOLDOWN_SECONDS = 30.0
_MAC_STRIP_RE = re.compile(r"[^0-9a-f]")
_TRACKER_MAC_ATTRS = ("mac", "mac_address")
_TRACKER_IP_ATTRS = ("ip", "ip_address", "host_ip", "ipv4")

CAMERA_DESCRIPTION = PetLibroEntityDescription[_CameraFeeder](
    key="camera",
    translation_key="camera",
    name=None,  # take the device name
)


def _normalize_mac(mac: object) -> str:
    """Normalize a MAC address to lowercase hex without separators."""
    if not isinstance(mac, str):
        return ""
    return _MAC_STRIP_RE.sub("", mac.lower())


class PetLibroCamera(PetLibroEntity[_CameraFeeder], Camera):
    """Live view of a PETLIBRO camera feeder."""

    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(
        self,
        device: _CameraFeeder,
        hub: PetLibroHub,
        runner: Go2rtcRunner | None,
        stream_url: str | None,
        host: str | None,
    ) -> None:
        """Initialise the camera entity."""
        PetLibroEntity.__init__(self, device, hub, CAMERA_DESCRIPTION)
        Camera.__init__(self)
        self._runner = runner
        self._stream_url = stream_url
        self._host = host
        self._last_wake_up: float | None = None
        self._missing_uid_logged = False
        if stream_url:
            # Let Home Assistant pull still frames directly from the configured stream URL.
            self._attr_use_stream_for_stills = True

    @property
    def is_on(self) -> bool:
        """Return True when the camera is turned on and awake."""
        if isinstance(self.device, Granary2VisionFeeder):
            return (
                self.device.enable_camera
                and self.device.camera_switch
                and not self.device.whether_in_sleep_mode
            )
        return self.device.enable_camera

    @property
    def available(self) -> bool:
        """The camera is available while it is switched on and streamable."""
        if self._stream_url:
            return super().available
        if isinstance(self.device, Granary2VisionFeeder):
            return (
                super().available
                and self.device.online
                and self.device.enable_camera
                and self.device.camera_switch
                and not self.device.whether_in_sleep_mode
                and bool(self.device.camera_id)
            )
        return super().available and self.device.enable_camera

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose non-sensitive camera transport diagnostics."""
        attrs: dict[str, Any] = {
            "stream_mode": "custom_url" if self._stream_url else "go2rtc_petlibro",
            "resolved_host": self._resolve_host(),
            "camera_id_configured": bool(self.device.camera_id),
        }
        if self._runner is not None:
            attrs["go2rtc_running"] = self._runner.is_running
            if self._runner.rtsp_exposed:
                attrs["rtsp_port"] = self._runner.rtsp_port
                attrs["rtsp_stream_path"] = f"/{self.device.serial}"
            if self._runner.last_error:
                attrs["go2rtc_last_error"] = self._runner.last_error
        return attrs

    def _resolve_host(self) -> str | None:
        if self._host:
            return self._host
        hass = getattr(self, "hass", None) or getattr(self.hub, "hass", None)
        target_mac = _normalize_mac(self.device.mac)
        if target_mac and hass is not None:
            for state in hass.states.async_all("device_tracker"):
                if not any(
                    _normalize_mac(state.attributes.get(attr)) == target_mac
                    for attr in _TRACKER_MAC_ATTRS
                ):
                    continue
                for ip_attr in _TRACKER_IP_ATTRS:
                    ip_val = state.attributes.get(ip_attr)
                    if isinstance(ip_val, str) and ip_val.strip():
                        return ip_val.strip()
        return None  # let go2rtc discover the camera by UID on the local subnet

    async def _async_wake_up_camera(self) -> None:
        """Send a throttled /device/device/wakeUpCamera before opening the stream."""
        now = time.monotonic()
        if (
            self._last_wake_up is not None
            and (now - self._last_wake_up) < _WAKE_UP_COOLDOWN_SECONDS
        ):
            return
        self._last_wake_up = now
        await self.device.async_wake_up_camera()

    async def stream_source(self) -> str | None:
        """Return the RTSP URL of the live stream."""
        if self._stream_url:
            return self._stream_url
        if self._runner is None:
            return None

        if not self.device.camera_id:
            if not self._missing_uid_logged:
                _LOGGER.warning(
                    "Camera stream for %s cannot start: no cameraId reported by PETLIBRO API.",
                    self.device.name,
                )
                self._missing_uid_logged = True
            return None
        self._missing_uid_logged = False

        if (
            isinstance(self.device, Granary2VisionFeeder)
            and self.device.power_mode is not None
            and self.device.power_mode != 1
        ):
            _LOGGER.warning(
                "Camera %s reports powerMode=%s (battery/non-AC mode), which may "
                "restrict live video streaming.",
                self.device.name,
                self.device.power_mode,
            )

        await self._async_wake_up_camera()

        host = self._resolve_host()
        source = petlibro_source(self.device.camera_id, host)
        _LOGGER.debug(
            "Ensuring go2rtc stream for %s (model=%s, host=%s)",
            self.device.name,
            self.device.model,
            host or "<broadcast>",
        )
        try:
            return await self._runner.async_ensure_stream(self.device.serial, source)
        except Go2rtcUnavailable as err:
            _LOGGER.error("Camera stream for %s is unavailable: %s", self.device.name, err)
            return None

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return a still frame from the live stream."""
        if self._stream_url or self._runner is None:
            return None
        if await self.stream_source() is None:
            return None
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(
                self._runner.frame_url(self.device.serial), timeout=ClientTimeout(total=30)
            ) as resp:
                if resp.status == 200:
                    return await resp.read()
                _LOGGER.warning(
                    "Snapshot for %s failed: HTTP %s (go2rtc last_error=%s)",
                    self.device.name,
                    resp.status,
                    self._runner.last_error or "none",
                )
        except (ClientError, asyncio.TimeoutError) as err:
            _LOGGER.warning(
                "Snapshot for %s failed: %s (go2rtc last_error=%s)",
                self.device.name,
                err or type(err).__name__,
                self._runner.last_error or "none",
            )
        return None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up PETLIBRO cameras from a config entry."""
    hub: PetLibroHub = hass.data[DOMAIN].get(entry.entry_id)
    if not hub:
        _LOGGER.error("Hub not found for entry: %s", entry.entry_id)
        return

    stream_url = (entry.options.get(CONF_CAMERA_STREAM_URL) or "").strip() or None
    host = (entry.options.get(CONF_CAMERA_HOST) or "").strip() or None
    raw_rtsp_port = entry.options.get(CONF_CAMERA_RTSP_PORT)
    rtsp_port: int | None = None
    if raw_rtsp_port is not None:
        try:
            parsed_port = int(raw_rtsp_port)
        except (TypeError, ValueError):
            parsed_port = 0
        if 1 <= parsed_port <= 65535:
            rtsp_port = parsed_port
    enabled = entry.options.get(
        IntegrationSetting.CAMERA_STREAM, IntegrationSetting.CAMERA_STREAM.default
    )

    feeders = [
        device
        for device in hub.devices.values()
        if isinstance(device, (GranarySmartCameraFeeder, Granary2VisionFeeder))
    ]
    if not feeders:
        return

    if not stream_url and not enabled:
        _LOGGER.debug("Camera streaming is disabled in the integration settings")
        return

    runner: Go2rtcRunner | None = None
    if not stream_url:
        runner = Go2rtcRunner(hass, entry.entry_id, rtsp_port=rtsp_port)

        async def _async_stop(_event: Event | None = None) -> None:
            await runner.async_stop()

        entry.async_on_unload(_async_stop)
        entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop))

    entities = [PetLibroCamera(device, hub, runner, stream_url, host) for device in feeders]
    async_add_entities(entities)

    if runner is not None:
        if rtsp_port is not None:
            entry.async_create_background_task(
                hass,
                _async_prepare_and_start(runner, entities),
                "petlibro go2rtc autostart",
            )
        else:
            entry.async_create_background_task(
                hass, _async_prepare(runner), "petlibro go2rtc download"
            )


async def _async_prepare(runner: Go2rtcRunner) -> None:
    try:
        await runner.async_prepare()
    except Go2rtcUnavailable as err:
        _LOGGER.error("Camera streaming is unavailable: %s", err)


async def _async_prepare_and_start(
    runner: Go2rtcRunner, entities: list[PetLibroCamera]
) -> None:
    """Download go2rtc and start the fixed RTSP listener immediately for external clients."""
    try:
        await runner.async_prepare()
    except Go2rtcUnavailable as err:
        _LOGGER.error("Camera streaming is unavailable: %s", err)
        return

    for entity in entities:
        if not entity.device.camera_id:
            continue
        if await entity.stream_source():
            _LOGGER.info(
                "PETLIBRO RTSP stream for %s ready on port %d at /%s",
                entity.device.name,
                runner.rtsp_port,
                entity.device.serial,
            )
