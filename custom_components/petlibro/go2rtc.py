"""Run the PETLIBRO go2rtc camera transport for Granary camera feeders.

The feeder's camera speaks a Kalay/TUTK-family UDP protocol. Home Assistant's
bundled go2rtc does not understand it, so this module runs a separate go2rtc
build that adds a clean-room ``petlibro://`` source (MIT licensed, from
https://github.com/tannerln7/Petlibro-Home-Assistant). The binary is static,
so it runs inside the Home Assistant container on any libc.

The binary is downloaded once from a pinned release and verified against a
pinned SHA-256 before it is ever executed. go2rtc listens on 127.0.0.1 only;
Home Assistant reads the RTSP stream from there.
"""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Mapping
import contextlib
import hashlib
import json
import logging
import os
import platform
import socket
import time
from typing import Any
from urllib.parse import quote

from aiohttp import ClientError, ClientTimeout

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

_LOGGER = logging.getLogger(__name__)

GO2RTC_RELEASE = "go2rtc-v0.3.12"
GO2RTC_URL = (
    "https://github.com/KadenThomp36/Petlibro-Home-Assistant/releases/download/"
    f"{GO2RTC_RELEASE}/{{asset}}"
)

# platform.machine() -> (release asset, sha256)
GO2RTC_ASSETS: dict[str, tuple[str, str]] = {
    "x86_64": (
        "petlibro-go2rtc_linux_amd64",
        "2d86fc3f2d6eebe5886b2ecfdbb6ff1663e844b679266eb6052f6115ecb8b527",
    ),
    "aarch64": (
        "petlibro-go2rtc_linux_arm64",
        "0327abfcf0142542047c45408e6b23a706741cecb22db8122b251592ac59b769",
    ),
    "armv7l": (
        "petlibro-go2rtc_linux_armv7",
        "7be23d1874771e2d743ff319b85c9138e08bb9ba142f79c006f247ae135480af",
    ),
}

RESTART_DELAY = 30
DOWNLOAD_RETRY_COOLDOWN = 60
_ERROR_LOG_MARKERS = (" ERR ", " WRN ", " FTL ")
_ERROR_KEYWORDS = ("error", "failed", "timeout", "denied", "unauthorized", "refused")


class Go2rtcUnavailable(Exception):
    """The go2rtc transport cannot run on this system."""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def petlibro_source(
    uid: str,
    host: str | None,
    *,
    quality: str = "hd",
    audio: bool = True,
) -> str:
    """Build a petlibro:// source. Without a host, go2rtc discovers the
    camera by UID on the local broadcast domain."""
    clean_uid = quote(uid.strip(), safe="")
    clean_quality = quote(quality, safe="")
    return f"petlibro://{host or ''}?uid={clean_uid}&quality={clean_quality}&audio={1 if audio else 0}"


def _is_warning_log_line(line: str) -> bool:
    """Return True if a go2rtc log line indicates an error or warning."""
    if any(marker in line for marker in _ERROR_LOG_MARKERS):
        return True
    if " INF " in line or " DBG " in line or " TRC " in line:
        return False
    lower = line.lower()
    return any(keyword in lower for keyword in _ERROR_KEYWORDS)


class Go2rtcRunner:
    """Download, run, and supervise one go2rtc process for a config entry."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        *,
        rtsp_port: int | None = None,
    ) -> None:
        self.hass = hass
        self._dir = hass.config.path(".petlibro", "go2rtc")
        self._config_path = os.path.join(self._dir, f"{entry_id}.json")
        self._streams: dict[str, str] = {}
        self._api_port = 0
        if rtsp_port is not None and 1 <= rtsp_port <= 65535:
            self._rtsp_port = rtsp_port
            self._rtsp_listen_host = "0.0.0.0"
            self._fixed_rtsp_port = True
        else:
            self._rtsp_port = 0
            self._rtsp_listen_host = "127.0.0.1"
            self._fixed_rtsp_port = False
        self._binary: str | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._supervisor: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self._stopping = False
        self._recent_logs: deque[str] = deque(maxlen=25)
        self._last_error: str | None = None
        self._last_download_failure: float | None = None
        self._last_download_error: str | None = None

    @property
    def is_running(self) -> bool:
        """Return True while the go2rtc subprocess is running."""
        return self._running

    @property
    def last_error(self) -> str | None:
        """Return the last go2rtc startup or runtime error line, if any."""
        return self._last_error

    @property
    def rtsp_port(self) -> int:
        """Return the configured/active RTSP port (0 until started if dynamic)."""
        return self._rtsp_port

    @property
    def rtsp_exposed(self) -> bool:
        """Return True when the RTSP server is bound on 0.0.0.0 with a fixed port."""
        return self._fixed_rtsp_port

    def rtsp_url(self, name: str) -> str:
        return f"rtsp://127.0.0.1:{self._rtsp_port}/{quote(name, safe='')}"

    def frame_url(self, name: str) -> str:
        return f"http://127.0.0.1:{self._api_port}/api/frame.jpeg?src={quote(name, safe='')}"

    async def async_prepare(self) -> None:
        """Fetch the binary ahead of time so the first view starts quickly."""
        async with self._lock:
            if self._binary is None:
                self._binary = await self._async_get_binary()

    async def async_ensure_stream(self, name: str, source: str) -> str:
        """Make sure go2rtc serves ``source`` as ``name``; return its RTSP URL."""
        async with self._lock:
            if self._streams.get(name) == source and self._running:
                return self.rtsp_url(name)

            self._streams[name] = source
            if self._running and self._api_port:
                if await self._async_hot_update_stream(name, source):
                    with contextlib.suppress(OSError):
                        await self.hass.async_add_executor_job(
                            self._write_config, self._build_config()
                        )
                    return self.rtsp_url(name)
                _LOGGER.debug(
                    "go2rtc hot stream update failed for %s; falling back to restart", name
                )

            await self._async_restart()
        return self.rtsp_url(name)

    async def async_stop(self) -> None:
        self._stopping = True
        if self._supervisor:
            self._supervisor.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._supervisor
            self._supervisor = None
        await self._async_kill()

    @property
    def _running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    def _build_config(self) -> dict[str, Any]:
        log_level = "debug" if _LOGGER.isEnabledFor(logging.DEBUG) else "info"
        return {
            "log": {"format": "text", "level": log_level},
            "api": {"listen": f"127.0.0.1:{self._api_port}"},
            "rtsp": {"listen": f"{self._rtsp_listen_host}:{self._rtsp_port}"},
            "webrtc": {"listen": ""},
            "srtp": {"listen": ""},
            "streams": dict(self._streams),
        }

    async def _async_hot_update_stream(self, name: str, source: str) -> bool:
        """Update or register a stream via go2rtc's HTTP API without restarting."""
        session = async_get_clientsession(self.hass)
        url = f"http://127.0.0.1:{self._api_port}/api/streams"
        try:
            async with session.put(
                url,
                params={"name": name, "src": source},
                timeout=ClientTimeout(total=5),
            ) as resp:
                if resp.status == 200:
                    _LOGGER.debug("Updated go2rtc stream %s via API without restart", name)
                    return True
                _LOGGER.debug(
                    "go2rtc PUT /api/streams for %s returned HTTP %s", name, resp.status
                )
        except (ClientError, asyncio.TimeoutError) as err:
            _LOGGER.debug("go2rtc PUT /api/streams for %s failed: %s", name, err)
        return False

    async def _async_restart(self) -> None:
        if self._supervisor:
            self._supervisor.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._supervisor
            self._supervisor = None
        await self._async_kill()
        self._recent_logs.clear()
        self._last_error = None

        try:
            if self._binary is None:
                self._binary = await self._async_get_binary()
            if not self._api_port:
                # Chosen once so a restart never changes the URLs handed to HA.
                self._api_port = _free_port()
            if not self._rtsp_port:
                self._rtsp_port = _free_port()
            try:
                await self.hass.async_add_executor_job(self._write_config, self._build_config())
            except OSError as err:
                raise Go2rtcUnavailable(f"failed to write go2rtc config: {err}") from err
            try:
                self._proc = await asyncio.create_subprocess_exec(
                    self._binary,
                    "-config",
                    self._config_path,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                )
            except OSError as err:
                raise Go2rtcUnavailable(
                    f"failed to launch go2rtc binary ({self._binary}): {err}"
                ) from err
            self._supervisor = self.hass.async_create_background_task(
                self._async_supervise(self._proc), "petlibro go2rtc"
            )
            await self._async_wait_ready()
        except Go2rtcUnavailable as err:
            self._last_error = str(err)
            raise

    async def _async_wait_ready(self) -> None:
        session = async_get_clientsession(self.hass)
        url = f"http://127.0.0.1:{self._api_port}/api"
        for _ in range(50):
            if not self._running:
                await asyncio.sleep(0.05)
                code = self._proc.returncode if self._proc else None
                detail = self._recent_logs[-1] if self._recent_logs else "no output"
                raise Go2rtcUnavailable(
                    f"go2rtc exited during startup (code={code}): {detail}"
                )
            with contextlib.suppress(ClientError, asyncio.TimeoutError):
                async with session.get(url, timeout=ClientTimeout(total=1)) as resp:
                    if resp.status == 200:
                        return
            await asyncio.sleep(0.1)
        detail = self._recent_logs[-1] if self._recent_logs else "no output"
        raise Go2rtcUnavailable(f"go2rtc did not become ready ({detail})")

    async def _async_supervise(self, proc: asyncio.subprocess.Process) -> None:
        """Forward go2rtc's log and restart it if it dies unexpectedly."""
        assert proc.stdout
        async for raw in proc.stdout:
            line = raw.decode(errors="replace").rstrip()
            if not line:
                continue
            self._recent_logs.append(line)
            if _is_warning_log_line(line):
                self._last_error = line
                _LOGGER.warning("go2rtc: %s", line)
            else:
                _LOGGER.debug("go2rtc: %s", line)
        await proc.wait()
        if self._stopping:
            return
        self._last_error = f"go2rtc exited with code {proc.returncode}"
        _LOGGER.warning(
            "go2rtc exited with code %s; restarting in %ss", proc.returncode, RESTART_DELAY
        )
        await asyncio.sleep(RESTART_DELAY)
        async with self._lock:
            if not self._stopping and not self._running:
                self._supervisor = None
                try:
                    await self._async_restart()
                except Go2rtcUnavailable as err:
                    # The next stream request tries again.
                    _LOGGER.error("Could not restart go2rtc: %s", err)

    async def _async_kill(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None or proc.returncode is not None:
            return
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), 5)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()

    def _write_config(self, config: Mapping) -> None:
        os.makedirs(self._dir, exist_ok=True)
        with open(self._config_path, "w", encoding="utf-8") as file:
            json.dump(config, file)

    async def _async_get_binary(self) -> str:
        machine = platform.machine()
        if machine not in GO2RTC_ASSETS:
            msg = f"no go2rtc build for architecture {machine}"
            self._last_error = msg
            raise Go2rtcUnavailable(msg)
        asset, sha256 = GO2RTC_ASSETS[machine]
        path = os.path.join(self._dir, GO2RTC_RELEASE, asset)
        try:
            if await self.hass.async_add_executor_job(_verified, path, sha256):
                self._last_download_failure = None
                self._last_download_error = None
                return path
        except OSError as err:
            msg = f"failed to verify go2rtc binary at {path}: {err}"
            self._last_error = msg
            raise Go2rtcUnavailable(msg) from err

        now = time.monotonic()
        if (
            self._last_download_failure is not None
            and (now - self._last_download_failure) < DOWNLOAD_RETRY_COOLDOWN
        ):
            raise Go2rtcUnavailable(
                self._last_download_error or "go2rtc download recently failed; retrying shortly"
            )

        _LOGGER.info("Downloading %s %s", GO2RTC_RELEASE, asset)
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(
                GO2RTC_URL.format(asset=asset),
                timeout=ClientTimeout(connect=15, sock_read=30, total=120),
            ) as resp:
                resp.raise_for_status()
                data = await resp.read()
        except (ClientError, asyncio.TimeoutError) as err:
            msg = f"download failed: {err}"
            self._last_download_failure = now
            self._last_download_error = msg
            self._last_error = msg
            raise Go2rtcUnavailable(msg) from err
        if hashlib.sha256(data).hexdigest() != sha256:
            msg = f"checksum mismatch for {asset}"
            self._last_download_failure = now
            self._last_download_error = msg
            self._last_error = msg
            raise Go2rtcUnavailable(msg)
        try:
            await self.hass.async_add_executor_job(_install, path, data)
        except OSError as err:
            msg = f"failed to install go2rtc binary at {path}: {err}"
            self._last_download_failure = now
            self._last_download_error = msg
            self._last_error = msg
            raise Go2rtcUnavailable(msg) from err
        self._last_download_failure = None
        self._last_download_error = None
        return path


def _verified(path: str, sha256: str) -> bool:
    if not os.path.isfile(path):
        return False
    with open(path, "rb") as file:
        return hashlib.sha256(file.read()).hexdigest() == sha256


def _install(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "wb") as file:
        file.write(data)
    os.chmod(tmp, 0o755)
    os.replace(tmp, path)
