"""A loopback imitation of the Home Assistant WebSocket protocol (a simulated counterpart, never a real instance)."""

import json
import threading
from collections.abc import Callable
from types import TracebackType
from typing import Self

from websockets.exceptions import ConnectionClosed
from websockets.sync.server import Server
from websockets.sync.server import ServerConnection
from websockets.sync.server import serve

type Json = None | bool | int | float | str | list[Json] | dict[str, Json]
"""Plain JSON value."""

type JsonDict = dict[str, Json]
"""Plain JSON object."""

TOKEN = "example-token"
"""The only token the imitation accepts."""


class FakeHomeAssistant:
    """A WebSocket server on 127.0.0.1 (ephemeral port) that speaks enough of the Home Assistant protocol.

    Attributes:
        states: Answer of ``get_states``.
        entity_registry: Answer of ``config/entity_registry/list``.
        device_registry: Answer of ``config/device_registry/list``.
        area_registry: Answer of ``config/area_registry/list``.
        label_registry: Answer of ``config/label_registry/list``.
        config: Answer of ``get_config``.
        requests: Every command received after authentication, in order.
        subscriptions: Subscription ids by event type of the current connection.
        service_error: If set, ``call_service`` answers ``success: false`` with this message.
    """

    def __init__(self, token: str = TOKEN) -> None:
        """Create the server (not yet listening).

        Args:
            token: The accepted access token.
        """
        self.token = token
        self.states: list[Json] = []
        self.entity_registry: list[Json] = []
        self.device_registry: list[Json] = []
        self.area_registry: list[Json] = []
        self.label_registry: list[Json] = []
        self.config: JsonDict = {"unit_system": {"temperature": "°C"}}
        self.requests: list[JsonDict] = []
        self.subscriptions: dict[str, int] = {}
        self.service_error: str | None = None
        self._server: Server | None = None
        self._thread: threading.Thread | None = None
        self._connections: list[ServerConnection] = []
        self._lock = threading.Lock()
        self._subscribed = threading.Condition(self._lock)

    @property
    def port(self) -> int:
        """The ephemeral port the server listens on.

        Returns:
            The port.
        """
        assert self._server is not None
        port = self._server.socket.getsockname()[1]
        assert isinstance(port, int)
        return port

    @property
    def url(self) -> str:
        """The base URL of the imitation.

        Returns:
            ``http://127.0.0.1:<port>``.
        """
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self) -> Self:
        """Start listening.

        Returns:
            This server.
        """
        self._server = serve(self._handle, "127.0.0.1", 0)
        self._thread = threading.Thread(target=self._server.serve_forever, name="fake-ha-server", daemon=True)
        self._thread.start()
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        """Stop listening and close every connection.

        Args:
            exc_type: Exception type, if any.
            exc: Exception, if any.
            tb: Traceback, if any.
        """
        self.drop_connections()
        if self._server is not None:
            self._server.shutdown()
        if self._thread is not None:
            self._thread.join(5.0)

    def drop_connections(self) -> None:
        """Close every open connection from the server side (a dropped connection)."""
        with self._lock:
            connections = list(self._connections)
        for connection in connections:
            connection.close()

    def push(self, event_type: str, event: JsonDict) -> None:
        """Send an event frame to every connection subscribed to ``event_type``.

        Args:
            event_type: The event type.
            event: The ``event`` object of the frame.
        """
        with self._lock:
            subscription = self.subscriptions.get(event_type)
            connections = list(self._connections)
        if subscription is None:
            return
        frame = json.dumps({"id": subscription, "type": "event", "event": event})
        for connection in connections:
            connection.send(frame)

    def wait_for_subscriptions(self, count: int, timeout: float = 5.0) -> bool:
        """Block until a number of subscriptions exists.

        Args:
            count: The number of event types subscribed.
            timeout: Seconds to wait.

        Returns:
            Whether the number was reached.
        """
        with self._subscribed:
            return self._subscribed.wait_for(lambda: len(self.subscriptions) >= count, timeout)

    def _handle(self, connection: ServerConnection) -> None:
        """Serve one connection: auth handshake, then commands until it closes.

        Args:
            connection: The server side of the connection.
        """
        with self._lock:
            self._connections.append(connection)
            self.subscriptions = {}
        try:
            connection.send(json.dumps({"type": "auth_required", "ha_version": "2026.1.0"}))
            auth = json.loads(connection.recv())
            if auth.get("access_token") != self.token:
                connection.send(
                    json.dumps({"type": "auth_invalid", "message": f"invalid token {auth.get('access_token')}"})
                )
                return
            connection.send(json.dumps({"type": "auth_ok", "ha_version": "2026.1.0"}))
            for raw in connection:
                self._answer(connection, json.loads(raw))
        except ConnectionClosed:
            return
        finally:
            with self._lock:
                if connection in self._connections:
                    self._connections.remove(connection)

    def _answer(self, connection: ServerConnection, message: JsonDict) -> None:
        """Answer one command.

        Args:
            connection: The connection.
            message: The decoded command frame.
        """
        with self._lock:
            self.requests.append(message)
        message_type = message["type"]
        result: Json = None
        success = True
        error: Json = None
        handlers: dict[str, Callable[[], Json]] = {
            "get_states": lambda: self.states,
            "get_config": lambda: self.config,
            "config/entity_registry/list": lambda: self.entity_registry,
            "config/device_registry/list": lambda: self.device_registry,
            "config/area_registry/list": lambda: self.area_registry,
            "config/label_registry/list": lambda: self.label_registry,
        }
        if message_type in handlers:
            result = handlers[message_type]()
        elif message_type == "subscribe_events":
            with self._subscribed:
                event_type = message.get("event_type")
                assert isinstance(event_type, str)
                subscription_id = message["id"]
                assert isinstance(subscription_id, int)
                self.subscriptions[event_type] = subscription_id
                self._subscribed.notify_all()
        elif message_type == "call_service":
            if self.service_error is not None:
                success = False
                error = {"code": "unknown_error", "message": self.service_error}
            else:
                result = {"context": {"id": "ctx"}}
        else:
            success = False
            error = {"code": "unknown_command", "message": "unknown command"}
        connection.send(
            json.dumps({"id": message["id"], "type": "result", "success": success, "result": result, "error": error})
        )
