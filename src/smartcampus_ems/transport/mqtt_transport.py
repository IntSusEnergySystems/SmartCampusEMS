"""MQTT transport — TLS broker on port 8883."""

from __future__ import annotations

import json
import logging
import ssl
import threading
from collections.abc import Callable
from typing import Any

try:
    import paho.mqtt.client as mqtt
except ImportError:             # a site with `transport: local` does not need it
    mqtt = None

from smartcampus_ems.config import MqttConfig
from smartcampus_ems.transport.base import Transport

log = logging.getLogger(__name__)


class MqttTransport(Transport):
    def __init__(self, site: str, mqtt_cfg: MqttConfig, *, realtime: bool = False) -> None:
        if mqtt is None:
            raise RuntimeError("`transport: mqtt` needs the package paho-mqtt")
        self._site = site
        self._cfg = mqtt_cfg
        # docs/realtime.md — see publish_feedback().
        self._realtime = realtime
        self._telemetry_topic = f"smartcampus/{site}/telemetry"
        self._command_topic = f"smartcampus/{site}/command"
        self._feedback_topic = f"smartcampus/{site}/command/feedback"
        self._setpoint_topic = f"smartcampus/{site}/setpoint"
        self._catalogue_topic = f"smartcampus/{site}/catalogue"
        self._command_cb: Callable[[dict[str, Any]], None] | None = None
        self._connected = False
        self._lock = threading.Lock()

        self._client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            protocol=mqtt.MQTTProtocolVersion.MQTTv311,
        )
        self._client.username_pw_set(mqtt_cfg.username, mqtt_cfg.password)
        if mqtt_cfg.tls:
            if mqtt_cfg.ca:
                self._client.tls_set(ca_certs=mqtt_cfg.ca, cert_reqs=ssl.CERT_REQUIRED)
            else:
                self._client.tls_set(cert_reqs=ssl.CERT_REQUIRED)
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message
        self._client.reconnect_delay_set(min_delay=1, max_delay=60)

    def _on_connect(
        self,
        client: mqtt.Client,
        userdata: object,
        flags: mqtt.ConnectFlags,
        reason_code: mqtt.ReasonCode,
        properties: mqtt.Properties | None = None,
    ) -> None:
        if reason_code.is_failure:
            log.error("MQTT connect failed: %s", reason_code)
            self._connected = False
            return
        self._connected = True
        log.info("MQTT connected to %s:%s", self._cfg.host, self._cfg.port)
        client.subscribe(self._command_topic, qos=1)

    def _on_disconnect(
        self,
        client: mqtt.Client,
        userdata: object,
        disconnect_flags: mqtt.DisconnectFlags,
        reason_code: mqtt.ReasonCode,
        properties: mqtt.Properties | None = None,
    ) -> None:
        self._connected = False
        log.warning("MQTT disconnected: %s", reason_code)

    def _on_message(
        self,
        client: mqtt.Client,
        userdata: object,
        msg: mqtt.MQTTMessage,
    ) -> None:
        if self._command_cb is None:
            return
        try:
            payload = json.loads(msg.payload.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            log.warning("Invalid command payload: %s", exc)
            return
        if isinstance(payload, dict):
            self._command_cb(payload)

    def connect(self) -> None:
        self._client.connect_async(self._cfg.host, self._cfg.port, keepalive=60)
        self._client.loop_start()

    def subscribe_commands(self, callback: Callable[[dict[str, Any]], None]) -> None:
        self._command_cb = callback

    def publish_telemetry(self, payload: dict[str, Any]) -> bool:
        return self._publish(self._telemetry_topic, payload)

    def publish_feedback(self, payload: dict[str, Any]) -> bool:
        # Feedback is sent from the command callback, i.e. ON paho's network
        # thread — the thread that would have to send the message and read its
        # PUBACK. Waiting there can only time out: the "done" reached the web
        # page ~10 s late, and the main loop's telemetry/setpoint publishes
        # queued behind the lock meanwhile. Real-time mode hands the message to
        # paho and returns; QoS 1 still guarantees delivery.
        return self._publish(self._feedback_topic, payload, wait=not self._realtime)

    def publish_setpoint(self, payload: dict[str, Any]) -> bool:
        """Active-override mirror. Retained: a bridge that (re)connects gets
        the last state immediately instead of waiting for the next change
        (consumed by the web control interface via ems_setpoint)."""
        return self._publish(self._setpoint_topic, payload, retain=True)

    def publish_catalogue(self, payload: dict[str, Any]) -> bool:
        """Retained: a bridge updated or restarted later still gets it."""
        return self._publish(self._catalogue_topic, payload, retain=True)

    def _publish(
        self, topic: str, payload: dict[str, Any], *, retain: bool = False, wait: bool = True
    ) -> bool:
        body = json.dumps(payload, separators=(",", ":"))
        with self._lock:
            if not self._connected:
                return False
            info = self._client.publish(topic, body, qos=1, retain=retain)
            if wait:
                info.wait_for_publish(timeout=10)
            if info.rc != mqtt.MQTT_ERR_SUCCESS:
                log.warning("MQTT publish failed rc=%s topic=%s", info.rc, topic)
                return False
        return True

    def disconnect(self) -> None:
        self._client.loop_stop()
        self._client.disconnect()

    @property
    def connected(self) -> bool:
        return self._connected
