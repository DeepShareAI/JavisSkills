"""A local listener that plays the two upload routes of Javis, with the same checks, limits and answers."""
import hashlib
import http.server
import json
import os
import re
import socket
import threading
import time

import fixtures as fx

PARTS, FINISH = "/api/tasks/conversation/parts", "/api/tasks/conversation/finish"
TEXT = {"chat": r"[A-Za-z0-9._:-]{1,128}", "client": r"[A-Za-z0-9._:-]{1,80}", "client_version": r"[A-Za-z0-9._+-]{1,40}"}
MOST_BYTES = 3200000


def whole(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def is_number(value, low, high):
    return type(value) is int and low <= value <= high


def wrong_field(body, names):
    """The first field that Javis would refuse, or None."""
    if not isinstance(body, dict) or not set(body) <= set(names):
        return "body"
    for name in names:
        value = body.get(name)
        good = {"seq": lambda: is_number(value, 1, 1000000), "masked": lambda: is_number(value, 0, 1000000),
                "content": lambda: isinstance(value, str) and value and "\0" not in value and not fx.has_surrogate(value),
                "sha256": lambda: whole("[0-9A-Fa-f]{64}", value),
                "through": lambda: "through" in body and (value is None or whole("[!-~]{1,200}", value)),
                "outcome": lambda: value in ("stored", "unrecognised_format", "failed")}.get(name, lambda: whole(TEXT[name], value))
        if not good():
            return name
    return None


class Javis:
    """The listener. Writes requests.log, and parts/<seq>.md as received, to the folder of the run.

    answer(kind, number, body) can give another answer to a request; kind is part or finish, number counts the requests of
    that kind. It gives None for the usual answer, (status, value) for JSON, "close" for no answer at all,
    "keep and close" when the part is kept first, or a function that gets
    the handler and answers by itself. before, when given, is called in the same way before the usual answer.
    """

    def __init__(self, folder, have=(), answer=None, before=None, ticket=fx.UPLOAD_TICKET, tls=None):
        self.folder, self.answer, self.before, self.ticket = folder, answer, before, ticket
        self.last = {h["chat"]: [h["seq"], h["through"], None] for h in have}
        self.bodies, self.finished, self.counted, self.errors = [], [], {"part": 0, "finish": 0}, []
        self.lock = threading.Lock()
        self.log = os.path.join(folder, "requests.log")
        open(self.log, "w").close()
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                owner.serve(self)

            do_GET = do_PUT = do_CONNECT = do_HEAD = do_POST

            def log_message(self, *_):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.server.handle_error = lambda *_: None  # a client that has gone away is no failure of the listener
        if tls:
            self.server.socket = tls.wrap_socket(self.server.socket, server_side=True)
        self.address = "127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def have(self):
        """What the next save reply says about the chats."""
        return [{"chat": chat, "seq": seq, "through": through} for chat, (seq, through, _) in self.last.items()]

    def write(self, handler, body, kind):
        words = (handler.headers.get("Authorization") or "none").split()
        line = "%s %s Authorization: %s " % (handler.command, handler.path, words[0])
        if kind == "part" and isinstance(body, dict):
            content = body.get("content") if isinstance(body.get("content"), str) else ""
            good = hashlib.sha256(content.encode("utf-8", "replace")).hexdigest() == body.get("sha256")
            line += "seq %s chars %d sha256 %s \"masked\": %s, \"through\": %s" % (
                body.get("seq"), len(content), "ok" if good else "bad", json.dumps(body.get("masked")), json.dumps(body.get("through")))
            folder = os.path.join(self.folder, "parts")
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, "%s.md" % body.get("seq")), "w", encoding="utf-8", errors="replace", newline="") as f:
                f.write(content)
        elif kind == "finish" and isinstance(body, dict):
            line += "outcome %s" % body.get("outcome")
        with open(self.log, "a") as f:
            f.write(line.replace(self.ticket, "THE-TICKET-ITSELF") + "\n")

    def serve(self, handler):
        raw = handler.rfile.read(int(handler.headers.get("Content-Length") or 0))
        kind = {PARTS: "part", FINISH: "finish"}.get(handler.path)
        try:
            body = json.loads(raw.decode("utf-8"))
        except ValueError:
            body = None
        with self.lock:
            self.write(handler, body, kind)
            if kind:
                self.counted[kind] += 1
                self.bodies.append((kind, body))
            number = self.counted.get(kind, 0)
        given = self.answer(kind, number, body) if self.answer else None
        if given is None:
            with self.lock:
                given = self.usual(handler, kind, body, raw)
            if given[0] not in (200, 401):
                self.errors.append(given)
            if self.before:
                self.before(kind, number, body)
        if given == "keep and close":
            with self.lock:
                self.usual(handler, kind, body, raw)
            given = "close"
        if given == "close":
            handler.close_connection = True
            handler.connection.shutdown(socket.SHUT_RDWR)
        elif callable(given):
            given(handler)
        else:
            reply(handler, *given)

    def usual(self, handler, kind, body, raw):
        if handler.command != "POST" or not kind:
            return 404, {"detail": "Not Found"}
        if handler.headers.get("Authorization") != "Ticket " + self.ticket or self.finished:
            return 401, {"error": "ticket_invalid"}
        if len(raw) > MOST_BYTES:
            return 413, {"error": "part_too_large", "limit": 250000}
        names = ["chat", "seq", "content", "sha256", "masked", "through", "client", "client_version"]
        wrong = wrong_field(body, names if kind == "part" else ["chat", "outcome", "client", "client_version"])
        if wrong:
            return 422, {"error": "invalid_body", "field": wrong}
        if kind == "finish":
            self.finished.append(body["outcome"])
            return 200, {"parts": 0, "chars": 0, "masked": 0}
        if len(body["content"]) > 250000:
            return 413, {"error": "part_too_large", "limit": 250000}
        if hashlib.sha256(body["content"].encode("utf-8")).hexdigest() != body["sha256"]:
            return 422, {"error": "sha256_mismatch"}
        seq, _, digest = self.last.get(body["chat"], [0, None, None])
        if body["seq"] == seq and digest == body["sha256"]:
            return 200, {"stored": False, "seq": seq}
        if body["seq"] != seq + 1:
            return 409, {"error": "seq_conflict", "have": {"seq": seq}}
        self.last[body["chat"]] = [body["seq"], body["through"], body["sha256"]]
        return 200, {"stored": True, "seq": body["seq"], "chars": len(body["content"])}


def reply(handler, status, value, headers=()):
    data = value if isinstance(value, bytes) else json.dumps(value).encode()
    handler.send_response(status)
    for name, text in headers:
        handler.send_header(name, text)
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def drip(handler):
    """A good answer, one byte at a time and without an end."""
    handler.connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")
    for _ in range(600):
        handler.connection.sendall(b" ")
        time.sleep(0.1)


def hang(handler):
    """No answer for as long as a test takes."""
    time.sleep(60)


def closed_port():
    """An address where nothing listens."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return "127.0.0.1:%d" % s.getsockname()[1]
