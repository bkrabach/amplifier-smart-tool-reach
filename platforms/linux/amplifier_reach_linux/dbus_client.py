"""Minimal pure-Python D-Bus 1.0 Unix-socket client with SCM_RIGHTS FD passing.

Supports the exact wire subset needed by Linux Wayland portals (ScreenCast,
RemoteDesktop, Request/Session signals, PipeWire FD transfer) and AT-SPI2
accessibility without external C bindings so packaged binaries stay portable
across Ubuntu releases and architectures.
"""

from __future__ import annotations

import array
import os
import select
import socket
import struct
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

_MSG_METHOD_CALL = 1
_MSG_METHOD_RETURN = 2
_MSG_ERROR = 3
_MSG_SIGNAL = 4

_HDR_PATH = 1
_HDR_INTERFACE = 2
_HDR_MEMBER = 3
_HDR_ERROR_NAME = 4
_HDR_REPLY_SERIAL = 5
_HDR_DESTINATION = 6
_HDR_SENDER = 7
_HDR_SIGNATURE = 8
_HDR_UNIX_FDS = 9

_BASIC_ALIGN = {
    "y": 1,
    "b": 4,
    "n": 2,
    "q": 2,
    "i": 4,
    "u": 4,
    "x": 8,
    "t": 8,
    "d": 8,
    "h": 4,
    "s": 4,
    "o": 4,
    "g": 1,
    "v": 1,
    "a": 4,
    "(": 8,
    "{": 8,
}


def _close_fds(fds: list[int]) -> None:
    for fd in fds:
        try:
            os.close(fd)
        except OSError:
            pass
    fds.clear()


class DBusError(RuntimeError):
    """Error returned by a D-Bus peer or transport."""

    def __init__(self, name: str, message: str = ""):
        self.name = name
        self.message = message or name
        super().__init__(f"{name}: {self.message}" if message else name)


@dataclass(frozen=True)
class Variant:
    """Explicit D-Bus variant (signature, value)."""

    signature: str
    value: Any


@dataclass(frozen=True)
class ObjectPath:
    """Explicit D-Bus object path."""

    path: str

    def __str__(self) -> str:
        return self.path


def session_bus_address() -> str | None:
    """Return the user's D-Bus session bus address, even from a systemd/SSH shell."""
    addr = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
    if addr:
        return addr
    getuid = getattr(os, "getuid", None)
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or (f"/run/user/{getuid()}" if callable(getuid) else "")
    if not runtime_dir:
        return None
    bus = os.path.join(runtime_dir, "bus")
    if os.path.exists(bus):
        return f"unix:path={bus}"
    return None


def _discover_wayland_display(runtime_dir: str) -> str | None:
    if not runtime_dir or not os.path.isdir(runtime_dir):
        return None
    try:
        sockets = sorted(
            name for name in os.listdir(runtime_dir) if name.startswith("wayland-") and not name.endswith(".lock")
        )
    except OSError:
        return None
    if "wayland-0" in sockets:
        return "wayland-0"
    return sockets[0] if sockets else None


def _discover_x11_display(uid: int) -> str | None:
    x11_dir = "/tmp/.X11-unix"
    if not os.path.isdir(x11_dir):
        return None
    if os.path.exists(os.path.join(x11_dir, "X0")):
        return ":0"
    try:
        names = sorted(os.listdir(x11_dir))
    except OSError:
        return None
    for name in names:
        if not name.startswith("X") or not name[1:].isdigit():
            continue
        try:
            if os.stat(os.path.join(x11_dir, name)).st_uid == uid:
                return f":{name[1:]}"
        except OSError:
            continue
    return None


def graphical_session_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Return an environment with XDG_RUNTIME_DIR, DBUS, WAYLAND_DISPLAY, and DISPLAY populated when discoverable.

    Needed when amplifier-reach runs from a systemd service or SSH shell whose environment lacks the active
    Wayland/X11 display variables, so GUI apps like Microsoft Edge can open onto the user's desktop.
    """
    env = dict(os.environ if base_env is None else base_env)
    getuid = getattr(os, "getuid", None)
    uid = getuid() if callable(getuid) else None
    runtime_dir = env.get("XDG_RUNTIME_DIR") or (f"/run/user/{uid}" if uid is not None else "")
    if runtime_dir and os.path.isdir(runtime_dir):
        env.setdefault("XDG_RUNTIME_DIR", runtime_dir)
        bus = os.path.join(runtime_dir, "bus")
        if not env.get("DBUS_SESSION_BUS_ADDRESS") and os.path.exists(bus):
            env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus}"
        if not env.get("WAYLAND_DISPLAY"):
            wl = _discover_wayland_display(runtime_dir)
            if wl:
                env["WAYLAND_DISPLAY"] = wl
    if not env.get("DISPLAY") and uid is not None:
        disp = _discover_x11_display(uid)
        if disp:
            env["DISPLAY"] = disp
    return env


def parse_unix_address(address: str) -> str:
    """Extract a Unix socket path (or abstract socket prefixed with '\\0') from a D-Bus address."""
    for part in address.split(";"):
        if not part.startswith("unix:"):
            continue
        params = {}
        for item in part[5:].split(","):
            if "=" in item:
                k, v = item.split("=", 1)
                params[k] = unquote(v)
        if "path" in params:
            return params["path"]
        if "abstract" in params:
            return "\0" + params["abstract"]
    raise DBusError("org.freedesktop.DBus.Error.BadAddress", f"Unsupported D-Bus address: {address}")


def _split_types(signature: str) -> list[str]:
    types: list[str] = []
    i = 0
    n = len(signature)
    while i < n:
        start = i
        ch = signature[i]
        if ch == "a":
            i += 1
            if i < n and signature[i] in ("(", "{"):
                opener, closer = signature[i], ")" if signature[i] == "(" else "}"
                depth = 1
                i += 1
                while i < n and depth > 0:
                    if signature[i] == opener:
                        depth += 1
                    elif signature[i] == closer:
                        depth -= 1
                    i += 1
            else:
                sub = _split_types(signature[i:])
                if not sub:
                    raise ValueError(f"Incomplete array signature: {signature}")
                i += len(sub[0])
            types.append(signature[start:i])
        elif ch in ("(", "{"):
            closer = ")" if ch == "(" else "}"
            depth = 1
            i += 1
            while i < n and depth > 0:
                if signature[i] == ch:
                    depth += 1
                elif signature[i] == closer:
                    depth -= 1
                i += 1
            types.append(signature[start:i])
        else:
            i += 1
            types.append(ch)
    return types


def _align(buf: bytearray, boundary: int) -> None:
    rem = len(buf) % boundary
    if rem:
        buf.extend(b"\x00" * (boundary - rem))


def _marshal_one(buf: bytearray, typ: str, value: Any) -> None:
    ch = typ[0]
    _align(buf, _BASIC_ALIGN[ch])
    if ch == "y":
        buf.append(int(value) & 0xFF)
    elif ch == "b":
        buf.extend(struct.pack("<I", 1 if value else 0))
    elif ch == "n":
        buf.extend(struct.pack("<h", int(value)))
    elif ch == "q":
        buf.extend(struct.pack("<H", int(value)))
    elif ch == "i":
        buf.extend(struct.pack("<i", int(value)))
    elif ch in ("u", "h"):
        buf.extend(struct.pack("<I", int(value)))
    elif ch == "x":
        buf.extend(struct.pack("<q", int(value)))
    elif ch == "t":
        buf.extend(struct.pack("<Q", int(value)))
    elif ch == "d":
        buf.extend(struct.pack("<d", float(value)))
    elif ch in ("s", "o"):
        raw = str(value).encode("utf-8")
        buf.extend(struct.pack("<I", len(raw)))
        buf.extend(raw)
        buf.append(0)
    elif ch == "g":
        raw = str(value).encode("ascii")
        buf.append(len(raw))
        buf.extend(raw)
        buf.append(0)
    elif ch == "v":
        if not isinstance(value, Variant):
            raise TypeError(f"Expected Variant for 'v', got {type(value).__name__}")
        _marshal_one(buf, "g", value.signature)
        _marshal_one(buf, value.signature, value.value)
    elif ch == "a":
        elem = typ[1:]
        elem_align = _BASIC_ALIGN[elem[0]]
        len_pos = len(buf)
        buf.extend(b"\x00\x00\x00\x00")
        _align(buf, elem_align)
        data_start = len(buf)
        if elem.startswith("{"):
            items = value.items() if isinstance(value, dict) else value
            k_sig, v_sig = _split_types(elem[1:-1])
            for k, v in items:
                _align(buf, 8)
                _marshal_one(buf, k_sig, k)
                _marshal_one(buf, v_sig, v)
        elif elem == "y" and isinstance(value, (bytes, bytearray)):
            buf.extend(value)
        else:
            for item in value:
                _marshal_one(buf, elem, item)
        struct.pack_into("<I", buf, len_pos, len(buf) - data_start)
    elif ch == "(":
        inner = _split_types(typ[1:-1])
        for sub_t, sub_v in zip(inner, value, strict=True):
            _marshal_one(buf, sub_t, sub_v)
    else:
        raise ValueError(f"Unsupported D-Bus type: {typ}")


def marshal(signature: str, values: tuple[Any, ...] | list[Any]) -> bytes:
    buf = bytearray()
    for typ, val in zip(_split_types(signature), values, strict=True):
        _marshal_one(buf, typ, val)
    return bytes(buf)


class _Reader:
    def __init__(self, data: bytes, endian: str = "<"):
        self.data = data
        self.pos = 0
        self.endian = endian

    def align(self, boundary: int) -> None:
        rem = self.pos % boundary
        if rem:
            self.pos += boundary - rem

    def read_fmt(self, fmt: str, size: int) -> Any:
        val = struct.unpack_from(self.endian + fmt, self.data, self.pos)[0]
        self.pos += size
        return val

    def read_one(self, typ: str) -> Any:
        ch = typ[0]
        self.align(_BASIC_ALIGN[ch])
        if ch == "y":
            val = self.data[self.pos]
            self.pos += 1
            return val
        if ch == "b":
            return bool(self.read_fmt("I", 4))
        if ch == "n":
            return self.read_fmt("h", 2)
        if ch == "q":
            return self.read_fmt("H", 2)
        if ch == "i":
            return self.read_fmt("i", 4)
        if ch in ("u", "h"):
            return self.read_fmt("I", 4)
        if ch == "x":
            return self.read_fmt("q", 8)
        if ch == "t":
            return self.read_fmt("Q", 8)
        if ch == "d":
            return self.read_fmt("d", 8)
        if ch in ("s", "o"):
            length = self.read_fmt("I", 4)
            text = self.data[self.pos : self.pos + length].decode("utf-8", errors="replace")
            self.pos += length + 1
            return text
        if ch == "g":
            length = self.data[self.pos]
            self.pos += 1
            sig = self.data[self.pos : self.pos + length].decode("ascii")
            self.pos += length + 1
            return sig
        if ch == "v":
            sig = self.read_one("g")
            return self.read_one(sig)
        if ch == "a":
            elem = typ[1:]
            byte_len = self.read_fmt("I", 4)
            self.align(_BASIC_ALIGN[elem[0]])
            end = self.pos + byte_len
            if elem == "y":
                raw = self.data[self.pos : end]
                self.pos = end
                return raw
            if elem.startswith("{"):
                k_sig, v_sig = _split_types(elem[1:-1])
                result: dict[Any, Any] = {}
                while self.pos < end:
                    self.align(8)
                    k = self.read_one(k_sig)
                    v = self.read_one(v_sig)
                    result[k] = v
                return result
            items = []
            while self.pos < end:
                items.append(self.read_one(elem))
            return items
        if ch == "(":
            inner = _split_types(typ[1:-1])
            return tuple(self.read_one(t) for t in inner)
        raise ValueError(f"Unsupported D-Bus type: {typ}")


def unmarshal(signature: str, data: bytes, endian: str = "<") -> tuple[Any, ...]:
    if not signature:
        return ()
    reader = _Reader(data, endian)
    return tuple(reader.read_one(t) for t in _split_types(signature))


@dataclass
class DBusMessage:
    msg_type: int
    serial: int
    headers: dict[int, Any]
    body: tuple[Any, ...]
    fds: list[int]


class DBusConnection:
    """Synchronous D-Bus 1.0 client over AF_UNIX with Unix FD passing and strict deadlines."""

    def __init__(self, address: str | None = None, *, timeout: float = 10.0):
        resolved = address or session_bus_address()
        if not resolved:
            raise DBusError("org.freedesktop.DBus.Error.NoServer", "No D-Bus session bus address is available.")
        self.address = resolved
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._buf = bytearray()
        self._fds: list[int] = []
        self._serial = 0
        self._queued_signals: list[DBusMessage] = []
        self.unique_name: str = ""
        self._connect()

    def _connect(self) -> None:
        sock_path = parse_unix_address(self.address)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(sock_path)
            uid_hex = str(os.getuid()).encode("ascii").hex().encode("ascii")
            sock.sendall(b"\x00AUTH EXTERNAL " + uid_hex + b"\r\n")
            line = self._read_auth_line(sock)
            if not line.startswith(b"OK "):
                raise DBusError("org.freedesktop.DBus.Error.AuthFailed", line.decode("ascii", errors="replace"))
            sock.sendall(b"NEGOTIATE_UNIX_FD\r\n")
            fd_line = self._read_auth_line(sock)
            self._unix_fd_enabled = fd_line.startswith(b"AGREE_UNIX_FD")
            sock.sendall(b"BEGIN\r\n")
            self._sock = sock
            vals, fds = self.call(
                "org.freedesktop.DBus",
                "/org/freedesktop/DBus",
                "org.freedesktop.DBus",
                "Hello",
            )
            _close_fds(fds)
            self.unique_name = str(vals[0]) if vals else ""
        except Exception:
            self.close()
            try:
                sock.close()
            except OSError:
                pass
            raise

    @staticmethod
    def _read_auth_line(sock: socket.socket) -> bytes:
        line = bytearray()
        while not line.endswith(b"\r\n"):
            chunk = sock.recv(1)
            if not chunk:
                raise DBusError("org.freedesktop.DBus.Error.Disconnected", "D-Bus closed during auth.")
            line.extend(chunk)
        return bytes(line[:-2])

    def close(self) -> None:
        _close_fds(self._fds)
        for msg in self._queued_signals:
            _close_fds(msg.fds)
        self._queued_signals.clear()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def __enter__(self) -> DBusConnection:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _next_serial(self) -> int:
        self._serial += 1
        return self._serial

    def _recv_into_buf(self, deadline: float) -> None:
        if self._sock is None:
            raise DBusError("org.freedesktop.DBus.Error.Disconnected", "D-Bus connection is closed.")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Timed out waiting for D-Bus message.")
        ready, _, _ = select.select([self._sock], [], [], remaining)
        if not ready:
            raise TimeoutError("Timed out waiting for D-Bus message.")
        fds = array.array("i")
        ancsize = socket.CMSG_SPACE(16 * fds.itemsize)
        recv_flags = getattr(socket, "MSG_CMSG_CLOEXEC", 0)
        data, ancdata, msg_flags, _ = self._sock.recvmsg(65536, ancsize, recv_flags)
        received_fds: list[int] = []
        for cmsg_level, cmsg_type, cmsg_data in ancdata:
            if cmsg_level == socket.SOL_SOCKET and cmsg_type == socket.SCM_RIGHTS:
                arr = array.array("i")
                arr.frombytes(cmsg_data[: len(cmsg_data) - (len(cmsg_data) % arr.itemsize)])
                for fd in arr:
                    try:
                        os.set_inheritable(fd, False)
                    except OSError:
                        pass
                    received_fds.append(fd)
        if msg_flags & getattr(socket, "MSG_CTRUNC", 0):
            _close_fds(received_fds)
            raise DBusError("org.freedesktop.DBus.Error.LimitsExceeded", "Ancillary Unix FD data was truncated.")
        if not data:
            _close_fds(received_fds)
            raise DBusError("org.freedesktop.DBus.Error.Disconnected", "D-Bus connection closed.")
        self._buf.extend(data)
        self._fds.extend(received_fds)

    def _read_message(self, deadline: float) -> DBusMessage:
        while len(self._buf) < 16:
            if time.monotonic() >= deadline:
                raise TimeoutError("Timed out waiting for D-Bus message header.")
            self._recv_into_buf(deadline)
        endian_byte = self._buf[0]
        endian = "<" if endian_byte == ord("l") else ">"
        msg_type = self._buf[1]
        body_len, serial, fields_len = struct.unpack_from(endian + "III", self._buf, 4)
        header_end = 16 + fields_len
        padded_header = header_end + ((8 - (header_end % 8)) % 8)
        total_len = padded_header + body_len
        while len(self._buf) < total_len:
            if time.monotonic() >= deadline:
                raise TimeoutError("Timed out waiting for D-Bus message body.")
            self._recv_into_buf(deadline)
        raw = bytes(self._buf[:total_len])
        del self._buf[:total_len]

        # Parse header fields array a(yv) starting at offset 12 (aligned relative to message offset 0).
        reader = _Reader(raw[:padded_header], endian)
        reader.pos = 12
        header_pairs = reader.read_one("a(yv)")
        headers = {code: val for code, val in header_pairs}
        fd_count = int(headers.get(_HDR_UNIX_FDS, 0))
        if fd_count > len(self._fds):
            _close_fds(self._fds)
            raise DBusError(
                "org.freedesktop.DBus.Error.InvalidArgs",
                f"D-Bus message declared {fd_count} Unix FDs but only {len(self._fds)} arrived.",
            )
        msg_fds = self._fds[:fd_count]
        del self._fds[:fd_count]
        sig = headers.get(_HDR_SIGNATURE, "")
        try:
            body = unmarshal(sig, raw[padded_header:total_len], endian) if sig else ()
        except Exception:
            _close_fds(msg_fds)
            raise
        return DBusMessage(msg_type=msg_type, serial=serial, headers=headers, body=body, fds=msg_fds)

    def _send_method_call(
        self, dest: str, path: str, interface: str, method: str, signature: str = "", args: tuple[Any, ...] = ()
    ) -> int:
        if self._sock is None:
            raise DBusError("org.freedesktop.DBus.Error.Disconnected", "D-Bus connection is closed.")
        serial = self._next_serial()
        body = marshal(signature, args) if signature else b""
        fields: list[tuple[int, Variant]] = [
            (_HDR_PATH, Variant("o", path)),
            (_HDR_INTERFACE, Variant("s", interface)),
            (_HDR_MEMBER, Variant("s", method)),
            (_HDR_DESTINATION, Variant("s", dest)),
        ]
        if signature:
            fields.append((_HDR_SIGNATURE, Variant("g", signature)))
        header_buf = bytearray(struct.pack("<BBBBII", ord("l"), _MSG_METHOD_CALL, 0, 1, len(body), serial))
        _marshal_one(header_buf, "a(yv)", fields)
        _align(header_buf, 8)
        self._sock.sendall(bytes(header_buf) + body)
        return serial

    def call(
        self,
        dest: str,
        path: str,
        interface: str,
        method: str,
        signature: str = "",
        args: tuple[Any, ...] = (),
        *,
        timeout: float | None = None,
    ) -> tuple[tuple[Any, ...], list[int]]:
        serial = self._send_method_call(dest, path, interface, method, signature, args)
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Timed out waiting for D-Bus reply to {interface}.{method}.")
            msg = self._read_message(deadline)
            if msg.msg_type == _MSG_SIGNAL:
                self._queued_signals.append(msg)
                continue
            if msg.headers.get(_HDR_REPLY_SERIAL) != serial:
                _close_fds(msg.fds)
                continue
            if msg.msg_type == _MSG_ERROR:
                _close_fds(msg.fds)
                err_name = str(msg.headers.get(_HDR_ERROR_NAME, "org.freedesktop.DBus.Error.Failed"))
                err_text = str(msg.body[0]) if msg.body else ""
                raise DBusError(err_name, err_text)
            return msg.body, msg.fds

    def get_property(self, dest: str, path: str, interface: str, prop: str, *, timeout: float | None = None) -> Any:
        vals, fds = self.call(
            dest, path, "org.freedesktop.DBus.Properties", "Get", "ss", (interface, prop), timeout=timeout
        )
        _close_fds(fds)
        return vals[0] if vals else None

    def set_property(
        self, dest: str, path: str, interface: str, prop: str, variant: Variant, *, timeout: float | None = None
    ) -> None:
        _, fds = self.call(
            dest,
            path,
            "org.freedesktop.DBus.Properties",
            "Set",
            "ssv",
            (interface, prop, variant),
            timeout=timeout,
        )
        _close_fds(fds)

    def get_all_properties(self, dest: str, path: str, interface: str, *, timeout: float | None = None) -> dict[str, Any]:
        vals, fds = self.call(
            dest, path, "org.freedesktop.DBus.Properties", "GetAll", "s", (interface,), timeout=timeout
        )
        _close_fds(fds)
        return dict(vals[0]) if vals and isinstance(vals[0], dict) else {}

    def add_match(self, rule: str, *, timeout: float | None = None) -> None:
        _, fds = self.call(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "AddMatch", "s", (rule,), timeout=timeout
        )
        _close_fds(fds)

    def _has_complete_buffered_message(self) -> bool:
        if len(self._buf) < 16:
            return False
        endian = "<" if self._buf[0] == ord("l") else ">"
        body_len, _, fields_len = struct.unpack_from(endian + "III", self._buf, 4)
        header_end = 16 + fields_len
        padded_header = header_end + ((8 - (header_end % 8)) % 8)
        return len(self._buf) >= padded_header + body_len

    def poll_signals(self) -> list[DBusMessage]:
        """Drain already-buffered and immediately readable messages; propagate transport disconnects."""
        while self._has_complete_buffered_message():
            msg = self._read_message(time.monotonic() + 0.1)
            if msg.msg_type == _MSG_SIGNAL:
                self._queued_signals.append(msg)
            else:
                _close_fds(msg.fds)
        if self._sock is not None:
            while True:
                ready, _, _ = select.select([self._sock], [], [], 0)
                if not ready:
                    break
                msg = self._read_message(time.monotonic() + 0.1)
                if msg.msg_type == _MSG_SIGNAL:
                    self._queued_signals.append(msg)
                else:
                    _close_fds(msg.fds)
        return list(self._queued_signals)

    def wait_signal(
        self,
        *,
        interface: str,
        member: str,
        path: str | None = None,
        timeout: float = 30.0,
    ) -> DBusMessage:
        for idx, queued in enumerate(self._queued_signals):
            if (
                queued.headers.get(_HDR_INTERFACE) == interface
                and queued.headers.get(_HDR_MEMBER) == member
                and (path is None or queued.headers.get(_HDR_PATH) == path)
            ):
                return self._queued_signals.pop(idx)
        deadline = time.monotonic() + timeout
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Timed out waiting for D-Bus signal {interface}.{member}.")
            msg = self._read_message(deadline)
            if (
                msg.msg_type == _MSG_SIGNAL
                and msg.headers.get(_HDR_INTERFACE) == interface
                and msg.headers.get(_HDR_MEMBER) == member
                and (path is None or msg.headers.get(_HDR_PATH) == path)
            ):
                return msg
            if msg.msg_type == _MSG_SIGNAL:
                self._queued_signals.append(msg)
            else:
                _close_fds(msg.fds)
