"""Network link between two Indura farmers (same LAN, also works between virtual machines in bridged mode).

* HOST (account 1, the one who opens Indura and invites): runs `LinkServer`, which listens on a TCP port and
  collects the "done" signals.
* GUEST (account 2, the one who fights): calls `send_ready(...)` when it pressed "Preparation Complete" in the
  lobby and `send_done(...)` when its fight is over. Signals are retried in the background until the host
  acknowledges them, so a short network hiccup never loses a signal.

* The host also announces every invite it sends (`LinkServer.announce_invite()`); the guest asks for it every
  couple of seconds with an `InviteWatcher` ("poll"), so only the host needs to accept incoming connections.

Protocol: one JSON line per connection, answered with one JSON line.
    -> {"magic": "INDURA_LINK_1", "type": "done" | "ready" | "ping" | "poll", "id": "<uuid>", "sender": "<hostname>"}
    <- {"ok": true, "type": "ack" | "pong"}            (done / ready / ping)
    <- {"ok": true, "type": "state", "invite_seq": N, "invite_age": seconds}   (poll)
"""

import json
import queue
import socket
import threading
import time
import uuid

DEFAULT_PORT = 50505
MAGIC = "INDURA_LINK_1"
SIGNAL_TYPES = ("done", "ready")
_SIGNAL_LABELS = {"done": "TERMINÉ", "ready": "LISTO"}
_CONNECT_TIMEOUT = 5


def local_ips() -> list[str]:
    """IPv4 addresses of this machine, to tell the user which one to type on the other PC."""
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    try:
        # The address used to reach the LAN (no packet is actually sent with UDP connect)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ips.add(s.getsockname()[0])
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith("127."))


class LinkServer:
    """HOST side: listens for 'done' signals from the guest."""

    def __init__(self, port: int = DEFAULT_PORT):
        self.port = port
        self.queues: dict[str, queue.Queue] = {t: queue.Queue() for t in SIGNAL_TYPES}
        self._seen_ids: set[str] = set()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self.last_contact: float | None = None
        # Invites announced to the guest: a counter (so the guest can tell a NEW invite) and when it was sent
        self.invite_seq = 0
        self.invite_time: float | None = None

    def start(self):
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("0.0.0.0", self.port))
        self._sock.listen(5)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()
        print(f"[ENLACE] Escuchando en el puerto {self.port}. IPs de esta PC: {', '.join(local_ips()) or '?'}")

    def stop(self):
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass

    def _serve(self):
        while True:
            try:
                conn, addr = self._sock.accept()
            except OSError:
                return  # Socket closed
            threading.Thread(target=self._handle, args=(conn, addr), daemon=True).start()

    def _handle(self, conn: socket.socket, addr):
        with conn:
            conn.settimeout(_CONNECT_TIMEOUT)
            try:
                line = conn.makefile("r", encoding="utf-8").readline()
                msg = json.loads(line)
            except (OSError, ValueError):
                return
            if msg.get("magic") != MAGIC:
                return

            self.last_contact = time.time()
            if msg.get("type") == "poll":
                age = None if self.invite_time is None else round(time.time() - self.invite_time, 1)
                reply = {"ok": True, "type": "state", "invite_seq": self.invite_seq, "invite_age": age}
            elif msg.get("type") == "ping":
                reply = {"ok": True, "type": "pong"}
                print(f"[ENLACE] Prueba recibida desde {msg.get('sender', addr[0])} ({addr[0]})")
            elif msg.get("type") in SIGNAL_TYPES:
                reply = {"ok": True, "type": "ack"}
                signal_id = msg.get("id", "")
                if signal_id not in self._seen_ids:  # A retried signal is acknowledged but counted once
                    self._seen_ids.add(signal_id)
                    self.queues[msg["type"]].put(msg)
                    label = _SIGNAL_LABELS[msg["type"]]
                    print(f"[ENLACE] Señal {label} recibida desde {msg.get('sender', addr[0])} ({addr[0]})")
            else:
                reply = {"ok": False, "error": "unknown type"}

            try:
                conn.sendall((json.dumps(reply) + "\n").encode("utf-8"))
            except OSError:
                pass

    def announce_invite(self):
        """Tell the guest (on its next poll) that we just invited it, so it checks its Inbox."""
        self.invite_seq += 1
        self.invite_time = time.time()
        print(f"[ENLACE] Avisando al invitado: invitación #{self.invite_seq} enviada.")

    def wait_for(self, signal_type: str, timeout: float | None = None) -> dict | None:
        """Block until the guest sends `signal_type`. Returns the message, or None on timeout."""
        try:
            return self.queues[signal_type].get(timeout=timeout)
        except queue.Empty:
            return None

    def wait_for_done(self, timeout: float | None = None) -> dict | None:
        """Block until the guest says it finished. Returns the message, or None on timeout."""
        return self.wait_for("done", timeout)

    def poll(self, signal_type: str) -> dict | None:
        """Non-blocking version of `wait_for`."""
        return self.wait_for(signal_type, timeout=0) if not self.queues[signal_type].empty() else None

    def clear(self, signal_type: str | None = None):
        """Forget signals that arrived before we started waiting for this cycle."""
        for t in [signal_type] if signal_type else SIGNAL_TYPES:
            while not self.queues[t].empty():
                self.queues[t].get_nowait()


def _send_once(host: str, port: int, msg: dict) -> dict | None:
    with socket.create_connection((host, port), timeout=_CONNECT_TIMEOUT) as conn:
        conn.settimeout(_CONNECT_TIMEOUT)
        conn.sendall((json.dumps(msg) + "\n").encode("utf-8"))
        reply = conn.makefile("r", encoding="utf-8").readline()
        return json.loads(reply) if reply else None


def ping(host: str, port: int = DEFAULT_PORT) -> bool:
    """GUEST side: check that the host is reachable. Returns True if it answered."""
    msg = {"magic": MAGIC, "type": "ping", "id": uuid.uuid4().hex, "sender": socket.gethostname()}
    try:
        reply = _send_once(host, port, msg)
    except (OSError, ValueError) as exc:
        print(f"[ENLACE] No se pudo contactar al anfitrión {host}:{port} -> {exc}")
        return False
    return bool(reply and reply.get("ok"))


class InviteWatcher:
    """GUEST side: asks the host every `interval` seconds whether it sent a new invite (background thread)."""

    def __init__(self, host: str, port: int = DEFAULT_PORT, interval: float = 2.0):
        self.host = host
        self.port = port
        self.interval = interval
        self.connected = False
        self._seen_seq: int | None = None
        self._new_invite = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self):
        msg = {"magic": MAGIC, "type": "poll", "sender": socket.gethostname()}
        while True:
            try:
                reply = _send_once(self.host, self.port, {**msg, "id": uuid.uuid4().hex}) or {}
                if not self.connected:
                    print(f"[ENLACE] Conectado con el anfitrión {self.host}:{self.port}.")
                self.connected = True
                seq, age = reply.get("invite_seq", 0), reply.get("invite_age")
                if self._seen_seq is None:
                    # First contact: an invite sent in the last 2 minutes still counts as new
                    self._seen_seq = seq - 1 if (seq and age is not None and age < 120) else seq
                if seq > self._seen_seq:
                    self._seen_seq = seq
                    print(f"[ENLACE] El anfitrión avisa: invitación #{seq} enviada. Revisando el buzón...")
                    self._new_invite.set()
            except (OSError, ValueError):
                if self.connected:
                    print(f"[ENLACE] Se perdió la conexión con el anfitrión {self.host}:{self.port}. Reintentando...")
                self.connected = False
            time.sleep(self.interval)

    def take_new_invite(self) -> bool:
        """True once per new invite announced by the host."""
        if self._new_invite.is_set():
            self._new_invite.clear()
            return True
        return False


def send_signal(
    signal_type: str,
    host: str,
    port: int = DEFAULT_PORT,
    *,
    retry_every: float = 5.0,
    give_up_after: float = 600.0,
    block: bool = False,
    **extra,
) -> threading.Thread:
    """GUEST side: send a signal to the host. Retries in the background until the host acknowledges."""
    label = _SIGNAL_LABELS[signal_type]
    msg = {
        "magic": MAGIC,
        "type": signal_type,
        "id": uuid.uuid4().hex,
        "sender": socket.gethostname(),
        "time": time.time(),
        **extra,
    }

    def worker():
        deadline = time.time() + give_up_after
        attempt = 0
        while time.time() < deadline:
            attempt += 1
            try:
                reply = _send_once(host, port, msg)
                if reply and reply.get("ok"):
                    print(f"[ENLACE] El anfitrión recibió la señal {label} (intento {attempt}).")
                    return
            except (OSError, ValueError) as exc:
                print(f"[ENLACE] Señal {label}: intento {attempt} fallido ({exc}). Reintento en {retry_every:.0f}s...")
            time.sleep(retry_every)
        print(f"[ENLACE] [ERROR] No se pudo enviar la señal {label} al anfitrión en {give_up_after / 60:.0f} min.")

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    if block:
        thread.join()
    return thread


def send_done(host: str, port: int = DEFAULT_PORT, *, victory: bool | None = None, **kwargs) -> threading.Thread:
    """GUEST side: tell the host the fight is over."""
    return send_signal("done", host, port, victory=victory, **kwargs)


def send_ready(host: str, port: int = DEFAULT_PORT, **kwargs) -> threading.Thread:
    """GUEST side: tell the host we pressed 'Preparation Complete' in the lobby."""
    return send_signal("ready", host, port, give_up_after=kwargs.pop("give_up_after", 120.0), **kwargs)
