import asyncio
import socket
import ssl
import time
from datetime import timezone

import pytest

from src.core.link_protocol import LinkAction, encode_frame, new_id, validate_envelope
from src.core.link_receiver import result
from src.core.link_service import Channel, KestrelLinkService
from src.core.link_store import LinkStore, Peer
from src.core.link_tls import LinkIdentity
from src.core.memory_store import MemoryStore
from src.core.reminder_schedule import ReminderSchedule


def test_pinned_tls13_in_memory_and_modified_record_rejected(tmp_path):
    for suffix in ("server", "phone", "stranger"):
        (tmp_path / suffix).mkdir()
    server = LinkIdentity(tmp_path / "server", new_id())
    phone = LinkIdentity(tmp_path / "phone", new_id())
    stranger = LinkIdentity(tmp_path / "stranger", new_id())
    client_context = phone.client(server.pem)
    server_context = server.server([phone.pem])
    client, remote, client_in, remote_in, client_out, remote_out = handshake(client_context, server_context)
    assert client.version() == remote.version() == "TLSv1.3"
    assert remote.getpeercert(binary_form=True) == ssl.PEM_cert_to_DER_cert(phone.pem)
    assert client.getpeercert(binary_form=True) == ssl.PEM_cert_to_DER_cert(server.pem)
    client.write(b"permitted link frame")
    remote_in.write(client_out.read())
    assert remote.read() == b"permitted link frame"
    client.write(b"a modified TLS record")
    data = bytearray(client_out.read())
    data[-1] ^= 1
    remote_in.write(data)
    with pytest.raises(ssl.SSLError):
        remote.read()
    for wrong in (stranger.client(server.pem), phone.client(stranger.pem), phone.client(server.pem, present_identity=False)):
        with pytest.raises(ssl.SSLError):
            handshake(wrong, server_context)


def handshake(client_context, server_context):
    client_in, client_out, remote_in, remote_out = (ssl.MemoryBIO() for _ in range(4))
    client = client_context.wrap_bio(client_in, client_out)
    remote = server_context.wrap_bio(remote_in, remote_out, server_side=True)
    complete = set()
    for _ in range(20):
        for local, output, ingress in ((client, client_out, remote_in), (remote, remote_out, client_in)):
            try:
                local.do_handshake()
                complete.add(local)
            except ssl.SSLWantReadError:
                pass
            for data in iter(output.read, b""):
                ingress.write(data)
        if len(complete) == 2:
            return client, remote, client_in, remote_in, client_out, remote_out
    raise AssertionError("TLS handshake did not complete.")


@pytest.fixture
def service(tmp_path):
    calls = []
    link = KestrelLinkService(
        tmp_path / "link", lambda action, peer, op: calls.append((action, peer, op)) or result(True, "Applied."),
        allowed=lambda action: True, advertised_host="127.0.0.1",
    )
    yield link, calls
    link.stop()


def pair(link, tmp_path, monkeypatch, label="phone"):
    with monkeypatch.context() as move:
        move.setattr(link, "_loop", object())
        invitation = link.create_pairing_session()
    identity_path = tmp_path / label
    identity_path.mkdir()
    device_id = new_id()
    peer = LinkIdentity(identity_path, device_id)
    request = {"token": invitation.pair_token, "name": label, "kind": "phone", "device_id": device_id, "certificate": peer.pem}
    pending = link._pair_request(request)
    assert pending["fingerprint"] == peer.fingerprint
    assert not link.store.peers() or all(item.device_id != device_id for item in link.store.peers())
    assert not link._pair_request(request)["ok"]
    assert link._pair_request({"check_token": pending["check_token"]})["pending"]
    with pytest.raises(ValueError):
        link.approve_pair("0" * 64)
    link.approve_pair(peer.fingerprint)
    assert link._pair_request({"check_token": pending["check_token"]})["device_id"] == link.store.device_id
    return device_id, peer


def test_explicit_pairing_confirmations_and_revocation(service, tmp_path, monkeypatch):
    link, calls = service
    phone, _ = pair(link, tmp_path, monkeypatch)
    other, _ = pair(link, tmp_path, monkeypatch, "other")
    operation = new_id()
    locked = {"actions": [LinkAction("LOCK_SCREEN").to_dict()]}
    ask = link.receiver.receive(phone, operation, locked)
    token = ask["confirm_id"]
    assert not calls
    assert not link.receiver.receive(other, operation, {**locked, "confirm_id": token})["ok"]
    assert not link.receiver.receive(phone, operation, {"actions": [LinkAction("PLAY").to_dict()], "confirm_id": token})["ok"]
    assert not link.receiver.receive(phone, new_id(), {**locked, "confirm_id": token})["ok"]
    assert link.receiver.receive(phone, operation, {**locked, "confirm_id": token})["ok"]
    assert link.receiver.receive(phone, operation, {**locked, "confirm_id": token})["ok"]
    assert len(calls) == 1
    operation = new_id()
    token = link.receiver.receive(phone, operation, locked)["confirm_id"]
    link.set_paused(True)
    link.set_paused(False)
    assert not link.receiver.receive(phone, operation, {**locked, "confirm_id": token})["ok"]
    assert link.unpair(phone)
    assert not link.receiver.receive(phone, new_id(), {"actions": [LinkAction("PLAY").to_dict()]})["ok"]
    assert len(calls) == 1


def test_receiver_blocks_entire_batch_before_any_side_effect(service, tmp_path, monkeypatch):
    link, calls = service
    phone, _ = pair(link, tmp_path, monkeypatch)
    reply = link.receiver.receive(phone, new_id(), {
        "actions": [LinkAction("PLAY").to_dict(), LinkAction("RUN_IN_TERMINAL", "echo hello").to_dict()]
    })
    assert not reply["ok"]
    assert calls == []


class PathSocket:
    def __init__(self, fail_on_send=False):
        self.fail_on_send = fail_on_send
        self.sent = []

    async def send(self, text):
        if self.fail_on_send:
            raise ConnectionError("Acknowledgment lost")
        self.sent.append(validate_envelope(text))


def test_ack_lost_after_reminder_saved_then_retried_on_second_path(tmp_path, monkeypatch):
    async def run_inline(function, *args):
        return function(*args)

    # Exercise both connection handlers without a cross-thread socket wake-up in this simulation.
    monkeypatch.setattr(asyncio, "to_thread", run_inline)
    memory = MemoryStore(str(tmp_path / "memory.db"))
    reminders = ReminderSchedule(memory, timezone=timezone.utc)
    link = KestrelLinkService(
        tmp_path / "link", lambda action, peer, op: result(*reminders.schedule(action.query, remote_operation=(peer, op))),
        allowed=lambda action: action.name == "REMINDER_SET", advertised_host="127.0.0.1",
    )
    try:
        phone, _ = pair(link, tmp_path, monkeypatch)
        task = {"actions": [LinkAction("REMINDER_SET", "in 20 minutes to check the link").to_dict()]}
        op = new_id()
        broken_lan = Channel(PathSocket(fail_on_send=True), {}, "LAN")
        mesh = Channel(PathSocket(), {}, "Mesh")
        with pytest.raises(ConnectionError):
            asyncio.run(link._on_frame(broken_lan, phone, validate_envelope(encode_frame("exec", op, task))))
        assert len(memory.list_pending_reminders()) == 1
        asyncio.run(link._on_frame(mesh, phone, validate_envelope(encode_frame("exec", op, task))))
        assert len(memory.list_pending_reminders()) == 1
        assert mesh.socket.sent[0]["payload"]["ok"]
        assert mesh.socket.sent[0]["op_id"] == op
    finally:
        link.stop()
        memory.close()


def test_persistent_queue_with_expiry_private_contents_and_revocation(tmp_path):
    directory = tmp_path / "link"
    peer_id = new_id()
    now = time.time()
    store = LinkStore(directory)
    store.add_peer(Peer(peer_id, "work phone", "phone", "b" * 64, "certificate"))
    plain = "clipboard text should stay private"
    task = store.queue(peer_id, (LinkAction("CLIPBOARD_PUSH", plain),), now + 900)
    store.close()
    assert plain.encode() not in (directory / "link.db").read_bytes()
    reopened = LinkStore(directory)
    assert reopened.pending(peer_id)[0][2][0].query == plain
    assert reopened.mark_sent(task["op_id"])
    assert not reopened.cancel_task(task["number"])
    assert reopened.finish_task(task["op_id"], {"ok": False, "confirm_id": "temporary"})
    assert reopened.approval_task(task["number"])[0] == task["op_id"]
    assert reopened.remove_peer(peer_id)
    assert reopened.tasks()[0]["status"] == "cancelled"
    assert reopened.pending(peer_id) == []
    reopened.close()


def find_ports():
    try:
        with socket.socket() as probe, socket.socket() as next_probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
            next_probe.bind(("127.0.0.1", port + 1))
            return port
    except OSError:
        pytest.skip("The test environment cannot bind loopback TCP listeners.")


def test_real_loopback_websocket_authentication_and_query(tmp_path, monkeypatch):
    from websockets.sync.client import connect

    port = find_ports()
    link = KestrelLinkService(
        tmp_path / "link", lambda *_: result(True, "Connected."),
        allowed=lambda action: action.name == "BATTERY_STATUS",
        host="127.0.0.1", port=port,
    )
    try:
        _, phone = pair(link, tmp_path, monkeypatch)
        assert link.start()
        context = phone.client(link.identity.pem)
        with connect(f"wss://127.0.0.1:{port}/link", ssl=context, proxy=None) as connection:
            op_id = new_id()
            connection.send(encode_frame("exec", op_id, {"actions": [LinkAction("BATTERY_STATUS").to_dict()]}))
            frame = validate_envelope(connection.recv(timeout=4))
            assert frame["op_id"] == op_id
            assert frame["payload"]["message"] == "Connected."
    finally:
        link.stop()


def test_offline_launch_inspection_reconnect_and_single_completion(service, tmp_path, monkeypatch):
    source, _ = service
    inspections, _ = pair(source, tmp_path, monkeypatch, "office PC")
    target_id, _ = pair(source, tmp_path, monkeypatch, "work laptop")
    target = source.resolve(target_id)
    executions = []
    completions = []
    receiver = KestrelLinkService(
        tmp_path / "target", lambda action, peer, op: executions.append((action.query, op)) or result(True, "Opening VS Code."),
        allowed=lambda action: action.name == "OPEN_APP", advertised_host="127.0.0.1",
    )
    try:
        receiver.store.add_peer(Peer(source.store.device_id, "phone", "phone", source.identity.fingerprint, source.identity.pem))
        task = source.queue(target, (LinkAction("OPEN_APP", "VS Code"),), time.time() + 600)
        assert source._task_query(inspections, {})["tasks"] == [{
            "number": task["number"], "target_device_id": target_id, "status": "queued", "actions": ["OPEN_APP"],
        }]
        source._completed = completions.append
        channel = Channel(PathSocket(), {}, "LAN")
        source._channels[target_id] = channel

        async def run_inline(function, *args):
            return function(*args)

        attempts = []

        async def send(peer, message_type, op, request, timeout):
            assert peer == target_id
            attempts.append(op)
            response = receiver.receiver.receive(source.store.device_id, op, request)
            return response if len(attempts) > 1 else None

        monkeypatch.setattr(asyncio, "to_thread", run_inline)
        monkeypatch.setattr(source, "_send", send)
        receiver.set_paused(True)
        assert not receiver.receiver.receive(source.store.device_id, task["op_id"], {
            "actions": [LinkAction("OPEN_APP", "VS Code").to_dict()]
        })["ok"]
        receiver.set_paused(False)

        asyncio.run(source._drain(target_id, channel))
        assert source._task_query(inspections, {})["tasks"][0]["status"] == "sending"
        channel = Channel(PathSocket(), {}, "Mesh")
        source._channels[target_id] = channel
        asyncio.run(source._drain(target_id, channel))
        asyncio.run(source._drain(target_id, channel))

        assert attempts == [task["op_id"], task["op_id"]]
        assert executions == [("VS Code", task["op_id"])]
        assert completions == ["Linked task completed."]
        assert source._task_query(inspections, {})["tasks"][0]["status"] == "done"
    finally:
        receiver.stop()
