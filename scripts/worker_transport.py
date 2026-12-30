"""Worker transport contract (ADR 0023) and transport registry.

Every worker transport (Herdr panes, T3 Code threads, and any future transport)
follows the same framework rules and differs only in the means that carry a rule
out. Differences are declared explicitly via TransportCapabilities rather than
scattered inline checks.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
from typing import Any, Callable, Mapping, Protocol, runtime_checkable

POLL_STATES = ('gone', 'idle', 'busy', 'waiting', 'silent')
LOOKUP_SECONDS = 5


class TransportUnavailable(ValueError):
    """Raised by transport preflight when the transport environment is unavailable."""


class TransportRefused(ValueError):
    """Raised when a transport permanently refuses a binding or entry by policy."""


def require(value: Any, message: str) -> None:
    if not value:
        raise ValueError(message)


def text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def has_attempt(content: str, attempt: str) -> bool:
    """Whether packet text contains the exact attempt header, alone or after its assignment."""
    return bool(re.search(r'(?m)^(?:assignment:[^\r\n]*?[ \t]+)?attempt:[ \t]+'
                          + re.escape(attempt) + r'[ \t]*$', content))


@dataclass(frozen=True)
class TransportCapabilities:
    """Capability flags declaring where a transport has or lacks the means for a rule (ADR 0023)."""

    controls_argv: bool = False
    controls_worktree_path: bool = False
    owns_session_record: bool = False
    supports_effort_readback: bool = False
    supports_remote_env: bool = False
    ambient_session: bool = False
    stamps_packet_attempt: bool = False


@runtime_checkable
class WorkerTransport(Protocol):
    """Code-level contract for worker transports under ADR 0023."""

    name: str
    guide_path: str
    resource_noun: str
    extra_setting_keys: tuple[str, ...]
    supports_native_wait: bool
    capabilities: TransportCapabilities

    def detect_session(self, env: Mapping[str, str] | None = None) -> bool:
        """Whether the process environment shows a session hosted by this transport."""
        ...

    def session_start_hint(self, host: str, root: Path) -> str | None:
        """Optional SessionStart context appended when `capabilities.ambient_session` is True and `detect_session` matches."""
        ...

    def matches_route(self, route: Mapping[str, Any]) -> bool:
        """Whether a resolved execution route targets this transport."""
        ...

    def matches_submit_argv(self, argv: Any) -> bool:
        """Whether a submit argv targets this transport."""
        ...

    def validate_config(self, data: dict[str, Any], location: str) -> None:
        """Validate transport-specific rules in an executors configuration document."""
        ...

    def expand_binding(self, binding: dict[str, Any], definition: dict[str, Any],
                       models_policy: dict[str, Any], sources: dict[str, str],
                       *, target_provider: str | None = None) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Expand a direct transport binding (`binding['transport'] == self.name`)."""
        ...

    def expand_entry(self, entry: dict[str, Any], runtime: str, definition: dict[str, Any],
                     models_policy: dict[str, Any], sources: dict[str, str],
                     *, host: str, env: Mapping[str, str],
                     target_provider: str | None = None) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Expand a `transports.<runtime>` entry (`entry['type'] == self.name`)."""
        ...

    def preflight(self, repo: Path, executor: dict[str, Any], metadata: dict[str, Any],
                  settings: dict[str, Any], *, writes: str, offline: bool = False) -> dict[str, Any]:
        """Verify transport readiness before returning a route.

        Returns optional route updates (`settings`, `extra`). Raises TransportUnavailable when the
        transport environment is not reachable/ready, or ValueError for invalid offline/config use.
        """
        ...

    def verify_placement(self, data: dict[str, Any], execution: dict[str, Any] | None = None) -> dict[str, Any]:
        """Verify worker placement at registration and return the dict stored under `saved[self.name]`."""
        ...

    def prepare_submit(self, saved: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
        """Validate submit argv and packet against the registered worker; return the watch request."""
        ...

    def watch_env(self, saved: dict[str, Any], env: Mapping[str, str] | None = None) -> dict[str, str] | None:
        """Environment mapping for `watch`, called only when `capabilities.supports_remote_env` is True; None inherits."""
        ...

    def notify_hint(self, saved: dict[str, Any], notify: dict[str, Any],
                    env: Mapping[str, str] | None = None) -> None:
        """Validate notification settings for this worker, called only when `capabilities.supports_remote_env` is True."""
        ...

    def poll_state(self, saved: dict[str, Any], budget: float | None = None) -> tuple[str, str, dict[str, Any]]:
        """Poll worker state in the unified 5-state vocabulary: (evidence, state, raw).

        `state` is always one of POLL_STATES (`gone | idle | busy | waiting | silent`).
        """
        ...

    def wait_target(self, target: str, env: Mapping[str, str] | None = None) -> dict[str, Any]:
        """Build the attempt-shaped dict `native_wait.py <transport> <target>` passes to `poll_state`."""
        ...

    def wait_exit_code(self, state: str, raw: dict[str, Any]) -> int | None:
        """Translate `(state, raw)` from `poll_state` to a `native_wait.py` exit code or None to keep waiting."""
        ...

    def option_hint(self, execution: Mapping[str, Any]) -> str | None:
        """Thinking option key from a resolved execution snapshot, called only when `capabilities.supports_effort_readback` is True."""
        ...

    def observe_record(self, path: Path, session: str, worktree: str | None,
                       *, option_hint: str | None = None) -> dict[str, Any]:
        """Parse a transport-owned session record, called only when `capabilities.owns_session_record` is True."""
        ...

    def packet_reply(self, path: Path, session: str, attempt: str,
                     *, packet: str = '') -> tuple[bool, bool]:
        """Verify packet and assistant reply in a transport-owned session record, called only when `capabilities.owns_session_record` is True."""
        ...

    def collect_check(self, saved: dict[str, Any]) -> list[str]:
        """Transport-level verification before recording a completed result; returns extra evidence strings."""
        ...

    def is_working(self, saved: dict[str, Any], timeout: float = 0.5) -> bool:
        """Best-effort check whether this worker is currently actively working."""
        ...

    def require_ended(self, saved: dict[str, Any], retire_cmd: str) -> None:
        """Refuse a hand-recorded `closed` event while the transport shows the worker present or unconfirmed."""
        ...

    def reap_check(self, saved: dict[str, Any], deadline: float, silent: set[str]) -> tuple[str, bool, str]:
        """Check whether a collected attempt's worker is already gone for `reap`: (evidence, gone, why)."""
        ...

    def retire(self, saved: dict[str, Any], state_file: Path, request: dict[str, Any], *,
               require_closable: Callable[[], None], recheck_closable: Callable[[], None],
               script_path: Path) -> tuple[list[str], str | list[str]]:
        """Retire an owned worker and return (event_evidence, returned_evidence)."""
        ...


_REGISTRY: dict[str, WorkerTransport] = {}
_BUILTINS_LOADED = False


def _ensure_builtins() -> None:
    global _BUILTINS_LOADED
    if _BUILTINS_LOADED:
        return
    _BUILTINS_LOADED = True
    import transport_herdr
    import transport_orca
    import transport_t3

    for transport in (transport_herdr.HerdrTransport(), transport_t3.T3Transport(), transport_orca.OrcaTransport()):
        if transport.name not in _REGISTRY:
            register(transport)


def register(transport: WorkerTransport) -> WorkerTransport:
    """Register a worker transport implementation by its name."""
    if not isinstance(transport, WorkerTransport):
        raise TypeError(f'{transport!r} does not implement WorkerTransport')
    if not text(transport.name):
        raise ValueError('WorkerTransport requires a nonempty name')
    if not isinstance(transport.capabilities, TransportCapabilities):
        raise TypeError('WorkerTransport.capabilities must be a TransportCapabilities instance')
    _REGISTRY[transport.name] = transport
    return transport


def unregister(name: str) -> WorkerTransport | None:
    """Remove a registered transport by name (primarily for isolated test registration)."""
    _ensure_builtins()
    return _REGISTRY.pop(name, None)


def get(name: str | None) -> WorkerTransport | None:
    """Return the registered transport for `name`, or None if unregistered."""
    _ensure_builtins()
    return _REGISTRY.get(name) if isinstance(name, str) else None


def all_transports() -> tuple[WorkerTransport, ...]:
    """All registered worker transports in registration order."""
    _ensure_builtins()
    return tuple(_REGISTRY.values())


def names() -> tuple[str, ...]:
    """Names of all registered worker transports in registration order."""
    _ensure_builtins()
    return tuple(_REGISTRY)


def guide_path(kind: str) -> str:
    """Repository-relative guide path for a transport or executor kind."""
    transport = get(kind)
    return transport.guide_path if transport is not None else f'hosts/executors/{kind}.md'


def detect_sessions(env: Mapping[str, str] | None = None, *,
                    ambient_only: bool = False) -> tuple[WorkerTransport, ...]:
    """Transports whose session environment markers are active in `env`."""
    environ = os.environ if env is None else env
    return tuple(transport for transport in all_transports()
                 if (not ambient_only or transport.capabilities.ambient_session)
                 and transport.detect_session(environ))


def for_route(route: Mapping[str, Any] | None) -> WorkerTransport | None:
    """The registered transport matching a resolved execution route, or None."""
    if not isinstance(route, Mapping):
        return None
    for transport in all_transports():
        if transport.matches_route(route):
            return transport
    return None


def for_attempt(saved: Mapping[str, Any] | None) -> WorkerTransport | None:
    """The registered transport whose placement dict is stored on `saved`, or None."""
    if not isinstance(saved, Mapping):
        return None
    for transport in all_transports():
        if saved.get(transport.name):
            return transport
    return None


def for_registration(data: Mapping[str, Any], route: Mapping[str, Any] | None = None) -> WorkerTransport | None:
    """The registered transport for a registration input and its resolved route, or None."""
    explicit = [transport for transport in all_transports() if transport.name in data]
    if len(explicit) > 1:
        listed = ', '.join(transport.name for transport in explicit)
        raise ValueError(f'Registration cannot name multiple transports ({listed})')
    routed = for_route(route)
    if explicit:
        if routed is not None and explicit[0].name != routed.name:
            raise ValueError(
                f'Registration names transport {explicit[0].name}, but resolved route requires {routed.name}')
        return explicit[0]
    return routed


def for_submit_argv(argv: Any) -> WorkerTransport | None:
    """The registered transport that recognizes a submit argv, or None."""
    for transport in all_transports():
        if transport.matches_submit_argv(argv):
            return transport
    return None
