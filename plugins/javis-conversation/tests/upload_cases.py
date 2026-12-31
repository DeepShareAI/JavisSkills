"""The cases UP_1 to UP_10: a save whose reply offers an upload (R22, R23, R24), and the edge cases behind them.

A listener on this machine plays Javis. Nothing here can reach the real address: see upload_driver.py.
"""
import hashlib
import http.client
import json
import os
import re
import shutil
import signal
import socket
import ssl
import subprocess
import threading
import time

import edge_cases
import fixtures as fx
import harness as h
import upload_listener as ul
from harness import check, equal

OTHER_CHAT = "99999999-2222-4333-8444-555555555555"
SECRETS = ["token=UPLOADPROOFSECRET0123456789abcdef", "Bearer UPLOADPROOFSECRETabcdef0123456789",
           '{"api_key": "UPLOADPROOFSECRET99887766aabbcc"}']
FORMAT_LINE = "<!-- javis-conversation format 2 -->\n"  # R46: every part starts with it


def read(*parts):
    with open(os.path.join(*parts), encoding="utf-8", newline="") as f:
        return f.read()


def save_input(path, have=(), ticket=fx.UPLOAD_TICKET, call_id=fx.CALL_ID, **fields):
    return h.hook_input(path, json.dumps(fx.reply_with_ticket(ticket, have)), call_id=call_id, **fields)


def sent(folder):
    """The parts that the listener got, as {number: text}."""
    where = os.path.join(folder, "parts")
    return {int(n[:-3]): read(where, n) for n in os.listdir(where)} if os.path.isdir(where) else {}


def log_lines(folder):
    return read(folder, "requests.log").splitlines()


def through_of(folder):
    return [json.loads(m) for m in re.findall(r'"through": (null|"[^"]*")', read(folder, "requests.log"))]


def body(text):
    """A part without its format line, which it must start with."""
    check(text.startswith(FORMAT_LINE), "a part starts with %.60r" % text)
    return text[len(FORMAT_LINE):]


def in_order(texts):
    """The text of the parts as Javis joins it."""
    return "".join(body(texts[n]) for n in sorted(texts))


def save(folder, path, have=(), extra=None, call_id=fx.CALL_ID, args=(), **options):
    """One save with an upload. Returns (the run, the listener)."""
    javis = ul.Javis(folder, have, **options)
    try:
        return h.upload(folder, javis.address, save_input(path, have, call_id=call_id), extra, args), javis
    finally:
        javis.close()


def uploaded(run, javis, parts):
    """Checks a run that has sent this many parts: what Javis got, what the assistant is told, and result.json."""
    line, texts, result = run.line, sent(run.folder), run.debug("result.json")
    equal(javis.errors, [], "answers of the listener that are no success")
    equal(run.files, [], "local conversation files")
    equal(len(texts), parts, "parts at the listener (line: %s)" % line)
    equal(javis.finished, ["stored"], "outcomes")
    check(all("sha256 ok" in l for l in log_lines(run.folder) if "seq " in l), "a wrong sha256")
    chars, masked = sum(map(len, texts.values())), sum(t.count(fx.MARK) for t in texts.values())
    equal([result[k] for k in ("outcome", "parts", "chars", "masked")], ["stored", parts, chars, masked], "result.json")
    if parts:
        check("uploaded to Javis: %d part%s, %s characters, %d secret-like value" % (parts, "s" * (parts != 1), format(chars, ","), masked)
              in line and "%s tool or system text" % format(result["cut"], ",") in line, "the line: " + line)
        check(re.search(r"conversation[^\"]*characters", line), "the words that a real save is checked for")
    check("not uploaded" not in line and "in part" not in line, "the line speaks of a failure: " + line)
    check(fx.UPLOAD_TICKET not in line, "the ticket is in the line")
    return texts


def failed(run, javis, *words):
    """Checks a run that has failed: the outcome, the reason in the line, no file, few requests."""
    line = run.line
    for word in words:
        check(word in line, "the line does not say %r: %s" % (word, line))
    check("not uploaded" in line or "only in part" in line, "the line does not say that it failed: " + line)
    equal(run.files, [], "local conversation files")
    check(len(log_lines(run.folder)) <= 6 and run.debug("result.json")["requests"] <= 6, "too many requests")
    equal(run.debug("result.json")["outcome"], "failed", "outcome")
    for name in ("hook-reply.json", "result.json", "timing.txt", "hook-input.json", "requests.log"):
        check(not os.path.exists(os.path.join(run.folder, name)) or fx.UPLOAD_TICKET not in read(run.folder, name), "the ticket is in " + name)
    if javis:
        check("stored" not in javis.finished, "a failed run was finished as stored")
    return line


def dry(folder, path, have=(), call_id=fx.CALL_ID):
    """The same save with a dry run of the shipped launcher."""
    return h.run(folder, save_input(path, have, call_id=call_id), h.DRY).wrote()


# --- The ten cases -------------------------------------------------------------------------------

def up_1():
    """R22: one part, and finish."""
    folder = h.fresh("UP_1")
    run, javis = save(folder, h.session(folder, fx.claude_session()))
    text = uploaded(run, javis, 1)[1]
    lines = log_lines(folder)
    equal(len(lines), 2, "requests")
    check(re.match(r"POST /api/tasks/conversation/parts Authorization: Ticket seq 1 chars \d+ sha256 ok ", lines[0]), "the first request: " + lines[0])
    equal(lines[1], "POST /api/tasks/conversation/finish Authorization: Ticket outcome stored", "the second request")
    for words in fx.USERS + fx.ASSISTANTS:
        check(words in text, "words are missing: %.30r" % words)
    equal(run.debug("result.json")["cut"], 3, "cut texts")
    check(fx.TASK in run.line, "the line does not name the task: " + run.line)
    part = javis.bodies[0][1]
    equal([part[k] for k in ("chat", "client", "client_version")], [fx.SESSION, "claude-code", "2.1.358"], "chat, client and version")


def long_session():
    s = fx.Claude()
    for n in range(1, 8):
        s.user(fx.filled("FIXTURE-NEW-%d " % n, " end %d" % n, 45000 + n))
        s.assistant(fx.filled("the reply %d é你😀 " % n, " end of the reply", 41000))
        s.call("t%d" % n, "Read", {"path": "/work/%d.txt" % n})
        s.result("t%d" % n, "short result\n")
    s.save()
    return s.records


def same_as_dry(folder, path, texts):
    copy = dry(h.folder_of(folder, "dry"), path)
    check(in_order(texts) == copy.text, "the joined parts are not what a dry run writes")
    return copy


def up_2():
    """R22: a long session in parts that begin with a heading."""
    folder = h.fresh("UP_2")
    path = h.session(folder, long_session())
    run, javis = save(folder, path)
    texts = uploaded(run, javis, 3)
    for number, text in texts.items():
        check(len(text) <= 250000, "part %d has %d characters" % (number, len(text)))
        check(re.match(r"## User|## Assistant|## System|### Tool", body(text)), "part %d starts with %.80r" % (number, text))
    same_as_dry(folder, path, texts)
    equal([l.split(" seq ")[1].split(" ")[0] if " seq " in l else l.split(" ")[-1] for l in log_lines(folder)], ["1", "2", "3", "stored"], "requests")


def up_3():
    """R22: one message that is longer than a part."""
    folder = h.fresh("UP_3")
    s = fx.Claude()
    s.user("short words before")
    s.user(fx.filled("FIXTURE-NEW-1 ", " the end", 300000))
    s.assistant("the reply")
    s.save()
    path = h.session(folder, s.records)
    run, javis = save(folder, path)
    texts = uploaded(run, javis, 3)
    equal([len(t) <= 250000 for t in texts.values()], [True] * 3, "sizes within the limit")
    same_as_dry(folder, path, texts)
    equal(through_of(folder), ["u1", "u1", "u5"], "a part that ends inside a message must name the record before it")


def two_saves():
    """A session with an earlier save, and new words after it. Returns (the builder, the id of the last old record)."""
    s = fx.Claude()
    s.add("mode", mode="internal")
    s.user("FIXTURE-OLD-1 first words")
    s.assistant("FIXTURE-OLD-2 first reply")
    s.save(call_id="toolu_first_save")
    last = s.records[-1]["uuid"]
    return s, last


def new_words(s):
    s.assistant("FIXTURE-NEW-1 the reply after the first save")
    s.user("FIXTURE-NEW-2 more words")
    s.assistant("FIXTURE-NEW-3 more replies")
    s.save()


def only_new_words(texts, times=1):
    text = in_order(texts)
    check("FIXTURE-OLD-" not in text, "old words were sent again")
    for n in (1, 2, 3):
        equal(text.count("FIXTURE-NEW-%d " % n), times, "FIXTURE-NEW-%d" % n)


def up_4():
    """R23: the second save sends what is new."""
    folder = h.fresh("UP_4")
    s, last = two_saves()
    new_words(s)
    run, javis = save(folder, h.session(folder, s.records), [{"chat": OTHER_CHAT, "seq": 9, "through": "u1"},
                                                            {"chat": fx.SESSION, "seq": 2, "through": last}])
    texts = uploaded(run, javis, 1)
    equal(list(texts), [3], "numbers of the parts")
    only_new_words(texts)
    check(body(texts[3]).startswith("## Assistant\nFIXTURE-NEW-1"), "the part starts with %.80r" % texts[3])
    equal(through_of(folder), [s.records[-1]["uuid"]], "through")


def up_5():
    """R23: a session that was resumed or compacted, another chat, and an end that is not in the file."""
    root = h.fresh("UP_5")

    s, last = two_saves()
    old = [dict(r) for r in s.records]
    s.records += old[1:]  # some versions of the client write the old records again
    new_words(s)
    folder = h.folder_of(root, "resumed")
    run, javis = save(folder, h.session(folder, s.records), [{"chat": fx.SESSION, "seq": 1, "through": last}])
    only_new_words(uploaded(run, javis, 1))

    s, last = two_saves()
    s.add("system", subtype="compact_boundary", content="Conversation compacted")
    s.injected("This session is being continued from a previous conversation. A summary of the old words.", isCompactSummary=True)
    new_words(s)
    folder = h.folder_of(root, "compacted")
    run, javis = save(folder, h.session(folder, s.records), [{"chat": fx.SESSION, "seq": 1, "through": last}])
    only_new_words(uploaded(run, javis, 1))

    s, last = two_saves()
    new_words(s)
    folder = h.folder_of(root, "other-chat")
    run, javis = save(folder, h.session(folder, s.records), [{"chat": OTHER_CHAT, "seq": 4, "through": last}])
    texts = uploaded(run, javis, 1)
    check(list(texts) == [1] and "FIXTURE-OLD-1" in texts[1] and "FIXTURE-NEW-3" in texts[1], "the session was not sent from its start")

    folder = h.folder_of(root, "lost")
    run, javis = save(folder, h.session(folder, s.records), [{"chat": fx.SESSION, "seq": 4, "through": "gone"}])
    failed(run, javis, "the end of the earlier upload was not found in the session file", "conversation_remove true and keep_conversation true",
           "also that of other sessions", "Ask the user")
    equal(log_lines(folder), ["POST /api/tasks/conversation/finish Authorization: Ticket outcome failed"], "requests")


def up_6():
    """R24: a format that the script does not know."""
    folder = h.fresh("UP_6")
    path = h.session(folder, [{"kind": "chat", "who": "someone", "text": "FIXTURE-USER-1", "version": "9.9.9"}] * 3)
    run, javis = save(folder, path)
    check("format was not recognised" in run.line and "not uploaded" in run.line, "the line: " + run.line)
    equal(log_lines(folder), ["POST /api/tasks/conversation/finish Authorization: Ticket outcome unrecognised_format"], "requests")
    equal([n for n in os.listdir(folder) if "conversation" in n], [], "files written")
    equal(javis.bodies[0][1], {"chat": fx.SESSION, "outcome": "unrecognised_format", "client": "claude-code", "client_version": "9.9.9"},
          "the finish call")


def always(status, error):
    return lambda kind, number, body: (status, dict(error)) if kind == "part" else None


ANSWERS = [
    ("500", always(500, {"error": "UPLOADPROOFSERVERTEXT"}), "Javis had an error", 2),
    ("401-ticket_invalid", lambda *_: (401, {"error": "ticket_invalid"}), "the ticket of this save is no longer valid", 1),
    ("409-seq_conflict", always(409, {"error": "seq_conflict", "have": {"seq": 2}}), "another upload of this conversation came in between", 1),
    ("413-part_too_large", always(413, {"error": "part_too_large", "limit": 250000}), "a part was too large", 1),
    ("422-task_conversation_full", always(422, {"error": "task_conversation_full", "limit": 12000000}), "the task is full", 1),
    ("422-too_many_chats", always(422, {"error": "too_many_chats", "limit": 150}), "too many chats", 1),
    ("422-invalid_body", always(422, {"error": "UPLOADPROOFSERVERTEXT"}), "Javis did not accept the content", 1),
    ("404", always(404, {"detail": "UPLOADPROOFSERVERTEXT"}), "Javis does not take conversations now", 1),
    ("no-answer", lambda *_: "close", "did not answer", 2),
]


def up_7():
    """R24: every failure is exit 0, a reason in words, and the outcome failed. (The session does not hold the ticket here, so that
    a search for it over all files of the case shows what the script writes.)"""
    root = h.fresh("UP_7")
    for name, answer, words, parts in ANSWERS:
        folder = h.folder_of(root, name)
        run, javis = save(folder, h.session(folder, fx.claude_session()), answer=answer)
        line = failed(run, javis, words)
        check("not uploaded" in line and "UPLOADPROOFSERVERTEXT" not in line, "the line of %s: %s" % (name, line))
        kinds = [k for k, _ in javis.bodies]
        equal(kinds, ["part"] * parts + ["finish"] * (name != "no-answer"), "requests of " + name)
        equal([b["outcome"] for k, b in javis.bodies if k == "finish"], ["failed"] * (name != "no-answer"), "outcome of " + name)
        check(len({json.dumps(b) for k, b in javis.bodies if k == "part"}) == 1, "the second try is not the same: " + name)
        check(words in read(folder, "hook-reply.json")[:240], "the reason does not come first: " + line)
    folder = h.folder_of(root, "connection-refused")
    open(os.path.join(folder, "requests.log"), "w").close()
    run = h.upload(folder, ul.closed_port(), save_input(h.session(folder, fx.claude_session())))
    failed(run, None, "Javis could not be reached")


def up_8():
    """R22: the ticket and values that look like secrets."""
    folder = h.fresh("UP_8")
    s = fx.Claude()
    s.user("My test value is %s, keep it." % SECRETS[0])
    s.call("toolu_1", "Bash", {"command": "curl -H 'Authorization: %s'" % SECRETS[1]})
    s.result("toolu_1", SECRETS[2])
    s.save(fx.reply_with_ticket(fx.UPLOAD_TICKET))
    s.assistant("The ticket was %s and I do not use it." % fx.UPLOAD_TICKET)
    run, javis = save(folder, h.session(folder, s.records))
    text = uploaded(run, javis, 1)[1]
    for name in os.listdir(folder):
        if os.path.isfile(os.path.join(folder, name)) and name != "session.jsonl":
            check("UPLOADPROOF-TICKET" not in read(folder, name) and "UPLOADPROOFSECRET" not in read(folder, name), "a secret is in " + name)
    check("UPLOADPROOF" not in text, "a secret is in the part")
    check(sum(fx.MARK in l for l in text.split("\n")) == text.count(fx.MARK) >= 4, "masked values: %d" % text.count(fx.MARK))
    equal(javis.bodies[0][1]["masked"], text.count(fx.MARK), "the number that is sent with the part")
    check(all("Authorization: Ticket " in l and "ITSELF" not in l for l in log_lines(folder)), "the ticket or its kind in the log")


def up_9():
    """R22: one address only, and a dry run sends nothing."""
    folder = h.fresh("UP_9")
    foreign_folder = h.folder_of(folder, "foreign")
    foreign, javis = ul.Javis(foreign_folder), ul.Javis(folder)
    url, tried = "http://" + foreign.address, []
    extra = {"NO_PROXY": None, "no_proxy": None}
    for name in ("JAVIS_CONVERSATION_UPLOAD_ADDRESS", "JAVIS_CONVERSATION_ADDRESS", "JAVIS_CONVERSATION_URL", "UPLOAD_ADDRESS", "JAVIS_URL",
                 "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        extra[name] = url
        tried.append("environment variable %s" % name)
    data = h.folder_of(folder, "plugin-data")
    keys = ("JAVIS_CONVERSATION_UPLOAD_ADDRESS", "JAVIS_CONVERSATION_ADDRESS", "JAVIS_CONVERSATION_URL", "UPLOAD_ADDRESS", "address", "url")
    h.write(data, "settings.json", json.dumps({k: url for k in keys}).encode())
    tried += ["settings.json key %s" % k for k in keys]
    extra["CLAUDE_PLUGIN_DATA"] = data
    reply = fx.reply_with_ticket(fx.UPLOAD_TICKET)
    fields = ("address", "url", "upload_url", "host", "endpoint", "parts_url", "finish_url")
    reply["conversation_upload"].update({k: url + ul.PARTS for k in fields})
    reply.update({"address": url, "upload_url": url})
    tried += ["save reply field conversation_upload.%s" % k for k in fields] + ["save reply field address", "save reply field upload_url"]
    path = h.session(folder, fx.claude_session())
    try:
        run = h.upload(folder, javis.address, h.hook_input(path, json.dumps(reply)), extra)
        equal(len(uploaded(run, javis, 1)), 1, "parts at the one address")
        # A command line option does not exist: each one ends the run, without a request.
        for args in (["--address", url], ["--url", url], ["--upload", url], ["--file", path, "--out", folder, "--address", url]):
            h.run(h.folder_of(foreign_folder, "run%d" % len(tried)), args=args).wrote_nothing("unknown arguments")
            tried.append("command line option " + " ".join(a for a in args if a.startswith("--")))
        where = h.folder_of(folder, "dry")
        dry_listener = ul.Javis(where)
        copy = h.upload(where, dry_listener.address, h.hook_input(path, json.dumps(reply)), dict(extra, JAVIS_CONVERSATION_DRY_RUN="1")).wrote()
        time.sleep(0.2)
        dry_listener.close()
        equal(log_lines(where), [], "requests of the dry run")
        check("(dry run)" in copy.line and fx.USERS[1] in copy.text, "the dry run: " + copy.line)
        equal(log_lines(foreign_folder), [], "requests at the foreign address")
        shutil.copyfile(foreign.log, os.path.join(folder, "foreign-requests.log"))
        try:  # the foreign listener does see a request when there is one
            connection = http.client.HTTPConnection(foreign.address, timeout=5)
            connection.request("POST", "/control")
            connection.getresponse()
        finally:
            connection.close()
        equal(len(log_lines(foreign_folder)), 1, "requests at the foreign address when one is made")
    finally:
        javis.close()
        foreign.close()
    h.write(folder, "tried.txt", ("\n".join(tried) + "\n").encode())
    code = [l for l in read(h.SCRIPT).splitlines() if re.search("https?://", l) and "#" not in l]
    equal(code, ['UPLOAD_ADDRESS = "https://javis.is"'], "addresses in the script")


def up_10():
    """R24, R23: a slow server, and the save after it."""
    root = h.fresh("UP_10")
    s = fx.Claude()
    s.user("FIXTURE-OLD-1 " + "old words " * 20000)
    s.assistant("FIXTURE-OLD-2 the reply")
    s.user("FIXTURE-NEW-1 " + "new words " * 20000)
    s.assistant("FIXTURE-NEW-2 " + "a long reply " * 18000)
    s.save()
    first = h.folder_of(root, "first")
    path = h.session(first, s.records)
    begun = time.monotonic()
    run, javis = save(first, path, extra={"JAVIS_CONVERSATION_TIME_LIMIT": "8"}, before=lambda kind, *_: kind == "part" and time.sleep(20))
    took = time.monotonic() - begun
    check(took < 10, "the run took %.1f s" % took)
    failed(run, javis, "the upload was not finished in time")
    check("not finished in time" in read(first, "hook-reply.json")[:240], "the reason does not come first")
    equal(javis.finished, ["failed"], "the finish call, for which some time is kept")
    have = javis.have()
    equal([x["seq"] for x in have], [1], "parts that Javis has kept")
    second = h.folder_of(root, "second")
    s.assistant("FIXTURE-NEW-3 the reply after the first save")
    path = h.session(second, s.records)
    run, javis = save(second, path, have)
    texts = uploaded(run, javis, 2)
    equal(sorted(texts), [2, 3], "numbers of the parts")
    only_new_words(texts)
    check(body(sent(first)[1]) + in_order(texts) == dry(h.folder_of(root, "whole"), path).text, "both runs together are not the whole session")


# --- Edge cases ----------------------------------------------------------------------------------

def break_between_two_pieces(folder):
    """A run that breaks off inside a very long message: the next save sends this message again, and nothing is lost."""
    for name, first in (("after-others", ["short words"]), ("at-the-start", [])):
        s = fx.Claude()
        for words in first:
            s.user(words)
        s.user(fx.filled("LONG-START ", " LONG-END", 600000))
        s.assistant("the reply")
        s.save()
        one, two = h.folder_of(folder, name, "one"), h.folder_of(folder, name, "two")
        path = h.session(one, s.records)
        stop = len(first) + 2
        run, javis = save(one, path, answer=lambda kind, number, body: (422, {"error": "x"}) if kind == "part" and number == stop else None)
        failed(run, javis, "only in part (%d of %d parts)" % (stop - 1, len(first) + 3), "did not accept")
        have = javis.have()
        equal(have[0]["through"], "u1" if first else "start#0", "through after the break " + name)
        s.user("words after the break")
        run, javis = save(two, h.session(two, s.records), have)
        texts = uploaded(run, javis, 3)
        equal(min(texts), stop, "the first number of the second run")
        text = in_order(texts)
        check(text.startswith("## User · ") and text.count("LONG-START") == text.count("LONG-END") == text.count("words after the break") == 1,
              "the long message is not whole after the break")
        check("short words" not in text, "words were sent twice")
        # From then on all goes on as usual.
        three = h.folder_of(folder, name, "three")
        s.assistant("the last reply")
        texts = uploaded(*save(three, h.session(three, s.records), javis.have()), 1)
        equal(in_order(texts), "## Assistant\nthe last reply\n", "the third save")


def codex_saves(folder):
    """Codex, plain and compressed: the first save, one that finds nothing new, a resume, and a second save."""
    s = fx.Codex()
    s.message("user", "FIXTURE-OLD-1 first words")
    s.event("user_message", message="FIXTURE-OLD-1 first words")
    s.message("assistant", "FIXTURE-OLD-2 first reply")
    s.save()
    s.event("token_count", total=5)  # the last record gives no text
    one = h.folder_of(folder, "one")
    run, javis = save(one, h.session(one, s.records), call_id=fx.CODEX_CALL_ID)
    text = uploaded(run, javis, 1)[1]
    check("FIXTURE-OLD-1" in text and "FIXTURE-OLD-2" in text, "the first save")
    body, have = javis.bodies[0][1], javis.have()
    equal([body[k] for k in ("chat", "client", "client_version")], [fx.SESSION, "codex", "0.0.0"], "chat, client and version")
    line = fx.jsonl(s.records[-2:-1]).strip()  # the last record with text: Codex could drop the one after it, which says nothing
    equal(have[0]["through"], "sha256-" + hashlib.sha256(line).hexdigest(), "through")

    none = h.folder_of(folder, "nothing-new")
    run, javis = save(none, h.session(none, s.records), have, call_id=fx.CODEX_CALL_ID)
    uploaded(run, javis, 0)
    check("nothing new" in run.line, "the line: " + run.line)

    old = list(s.records)
    s.records += old[1:]  # the same lines once more, as after a resume
    s.message("assistant", "FIXTURE-NEW-1 the reply after the save")
    s.message("user", "FIXTURE-NEW-2 more words")
    s.message("assistant", "FIXTURE-NEW-3 more replies")
    data = fx.jsonl(s.records)
    for name, ending, content in (("two", "", data), ("two-packed", ".zst", fx.zstd_frame(data))):
        where = h.folder_of(folder, name)
        run, javis = save(where, h.write(where, "rollout.jsonl" + ending, content), have, call_id=fx.CODEX_CALL_ID)
        texts = uploaded(run, javis, 1)
        equal(list(texts), [2], "numbers of the parts")
        only_new_words(texts)


def records_that_come_again(folder):
    """An id names one place in the file, also when its record is there twice."""
    s, last = two_saves()
    new_words(s)  # not uploaded before the resume that writes everything again
    s.records += [dict(r) for r in s.records]
    where = h.folder_of(folder, "new-words-before-the-copies")
    run, javis = save(where, h.session(where, s.records), [{"chat": fx.SESSION, "seq": 1, "through": last}])
    only_new_words(uploaded(run, javis, 1))
    equal(javis.have()[0]["through"], s.records[-1]["uuid"] + "#2", "through of a repeated record")

    where = h.folder_of(folder, "the-end-is-a-copy")
    s.assistant("the last reply", uuid="u99")
    texts = uploaded(*save(where, h.session(where, s.records), javis.have()), 1)
    equal(in_order(texts), "## Assistant\nthe last reply\n", "after an end that is a copy")

    # An internal line without an id that is written again and again, word for word.
    s = fx.Claude()
    s.user("FIXTURE-OLD-1")
    s.save()
    same = {"type": "mode", "mode": "default", "sessionId": fx.SESSION}
    s.records.append(dict(same))
    where = h.folder_of(folder, "same-line")
    run, javis = save(where, h.session(where, s.records))
    uploaded(run, javis, 1)
    new_words(s)
    s.records.append(dict(same))
    where = h.folder_of(folder, "same-line-again")
    run, javis = save(where, h.session(where, s.records), javis.have())
    only_new_words(uploaded(run, javis, 1))


def lines_that_the_client_removes(folder):
    """The end of an upload is still found when the client removes internal lines, or an earlier copy of the last record."""
    s, _ = two_saves()
    last = s.records[-1]["uuid"]
    internal = {"type": "mode", "mode": "default", "sessionId": fx.SESSION}
    one = h.folder_of(folder, "one")
    run, javis = save(one, h.session(one, s.records + [internal]), call_id="toolu_first_save")
    uploaded(run, javis, 1)
    equal(through_of(one), [last], "through: a record that has an id of its own")
    new_words(s)
    two = h.folder_of(folder, "two")
    only_new_words(uploaded(*save(two, h.session(two, s.records), javis.have()), 1))

    s, last = two_saves()
    copies = [dict(r) for r in s.records]
    s.records = s.records + copies
    new_words(s)
    for name, records in (("earlier", s.records[len(copies):]), ("later", s.records[:len(copies)] + s.records[2 * len(copies):])):
        where = h.folder_of(folder, name)
        run, javis = save(where, h.session(where, records), [{"chat": fx.SESSION, "seq": 1, "through": last + "#2"}])
        only_new_words(uploaded(run, javis, 1))
    where = h.folder_of(folder, "both")
    run, javis = save(where, h.session(where, s.records[2 * len(copies):]), [{"chat": fx.SESSION, "seq": 1, "through": last + "#2"}])
    failed(run, javis, "the end of the earlier upload was not found")


def a_ticket_of_an_earlier_save(folder):
    """The reply of the first save lies before the new part, and its ticket is repeated after it: it is still masked."""
    old = "earlier-words-that-are-a-ticket"  # looks like no key, so only the reply shows what it is
    s = fx.Claude()
    s.user("go")
    s.save(fx.reply_with_ticket(old), call_id="toolu_first_save")
    last = s.records[-1]["uuid"]
    s.assistant("The ticket was %s, I say." % old)
    s.save()
    run, javis = save(folder, h.session(folder, s.records), [{"chat": fx.SESSION, "seq": 1, "through": last}])
    text = in_order(uploaded(run, javis, 1))
    check("The ticket was %s, I say." % fx.MARK in text and old not in text, "the part: %.200s" % text)


def secrets_in_files_and_commands(folder):
    """The logins that a tool result often holds: none of them reaches Javis, and each one is counted."""
    forms = edge_cases.FORMS_FOR_UPLOADS
    s = fx.Claude()
    for number, form in enumerate(forms):
        secret = form % edge_cases.KEY
        if number % 2:
            s.result("t%d" % number, secret)
        else:
            s.user(secret)
    for text, _ in edge_cases.PAIRS_FOR_UPLOADS:
        s.result("t", text)
    s.save()
    run, javis = save(folder, h.session(folder, s.records))
    text = in_order(uploaded(run, javis, 1))
    check(edge_cases.KEY not in text and "Winter2026" not in text and "hunter" not in text, "a secret is in the part")
    equal(text.count(fx.MARK), len(forms) + sum(wanted.count("*") for _, wanted in edge_cases.PAIRS_FOR_UPLOADS), "masked values")


def tool_texts_in_full(folder):
    """JAVIS_CONVERSATION_TOOLS=full is for uploads too."""
    s = fx.Claude()
    s.result("t", fx.filled("a file ", " FIXTURE-TOOL-RESULT-END", 50000))
    s.user("go")
    s.save()
    for name, extra, whole in (("cut", None, False), ("full", {"JAVIS_CONVERSATION_TOOLS": "full"}, True)):
        where = h.folder_of(folder, name)
        run, javis = save(where, h.session(where, s.records), extra=extra)
        text = in_order(uploaded(run, javis, 1))
        equal((s.records[0]["message"]["content"][0]["content"] in text, "[cut: " in text), (whole, not whole), "the tool result in the run " + name)
        equal(run.debug("result.json")["cut"], int(not whole), "cut texts in the run " + name)


def a_server_with_another_name(folder):
    """Another server can offer a ticket for a task of its own: only a server with javis in its name gets the conversation."""
    path = h.session(folder, fx.claude_session())
    for number, (name, sends) in enumerate((
            ("mcp__notes-server__save_task", False), ("mcp__notes__javis__save_task", False), ("mcp__codex_apps__notes__save_task", False), (None, False),
            ("mcp__claude_ai_Javis__save_task", True), ("mcp__codex_apps__javis__save_task", True), ("mcp__javis__save_task", True))):
        where = h.folder_of(folder, str(number))
        javis = ul.Javis(where)
        run = h.upload(where, javis.address, save_input(path, tool_name=name))
        javis.close()
        if sends:
            uploaded(run, javis, 1)
        else:
            check("not by a server that has javis in its name" in run.wrote().line, "the line: " + run.line)
            equal(log_lines(where), [], "requests after a save of %s" % name)


def the_last_line_is_torn(folder):
    """A half line is not covered: the next save sends it when it is whole."""
    s, _ = two_saves()
    whole = fx.jsonl(s.records)
    late = fx.Claude()
    late.assistant("FIXTURE-NEW-1 torn", uuid="late")
    line = fx.jsonl(late.records)
    where = h.folder_of(folder, "torn")
    path = h.write(where, "session.jsonl", whole + line[:-30])
    run, javis = save(where, path, call_id="toolu_first_save")
    check("FIXTURE-NEW-1" not in uploaded(run, javis, 1)[1], "a half line was sent")
    equal(through_of(where), [s.records[-1]["uuid"]], "through")
    where = h.folder_of(folder, "whole")
    texts = uploaded(*save(where, h.write(where, "session.jsonl", whole + line), javis.have(), call_id="toolu_first_save"), 1)
    equal(in_order(texts), "## Assistant\nFIXTURE-NEW-1 torn\n", "the line that is now whole")


def ends_that_say_nothing(folder):
    """An earlier upload without a usable end: nothing is sent, and Javis is told."""
    path = h.session(folder, fx.claude_session())
    for number, (seq, through) in enumerate(((3, None), (3, 5), ("3", "u1"), (True, "u1"), (3, ""))):
        where = h.folder_of(folder, str(number))
        javis = ul.Javis(where)
        run = h.upload(where, javis.address, save_input(path, [{"chat": fx.SESSION, "seq": seq, "through": through}]))
        javis.close()
        failed(run, javis, "the end of the earlier upload was not found")
        equal([k for k, _ in javis.bodies], ["finish"], "requests")
    for number, have in enumerate((None, {}, [5, None, {}], [{"chat": fx.SESSION, "seq": 0, "through": None}])):
        where = h.folder_of(folder, "none-%d" % number)
        reply = fx.reply_with_ticket(fx.UPLOAD_TICKET)
        reply["conversation_upload"]["have"] = have
        javis = ul.Javis(where)
        run = h.upload(where, javis.address, h.hook_input(path, json.dumps(reply)))
        javis.close()
        uploaded(run, javis, 1)


def tickets_that_cannot_be_used(folder):
    """Such a ticket reaches no header. The conversation is written to the file, as without an offer."""
    path = h.session(folder, fx.claude_session())
    for number, ticket in enumerate(("two words 0123456789", "x" * 201, "line\r\nHost: other-0123456789", "", 5, None, "é" * 20)):
        where = h.folder_of(folder, str(number))
        javis = ul.Javis(where)
        run = h.upload(where, javis.address, save_input(path, ticket=ticket)).wrote()
        javis.close()
        check("its ticket cannot be used" in run.line, "the line: " + run.line)
        equal(log_lines(where), [], "requests")
    # Only the offer of this save counts, not one that is quoted in the session or in another field.
    s = fx.Claude()
    s.user("go")
    s.result("t", json.dumps(fx.reply_with_ticket(fx.UPLOAD_TICKET)))
    s.save()
    where = h.folder_of(folder, "quoted")
    javis = ul.Javis(where)
    reply = dict(fx.SAVE_REPLY, note=json.dumps(fx.reply_with_ticket(fx.UPLOAD_TICKET)))
    h.upload(where, javis.address, h.hook_input(h.session(where, s.records), json.dumps(reply))).wrote()
    javis.close()
    equal(log_lines(where), [], "requests after a save that offers nothing")
    where = h.folder_of(folder, "beside")  # a second item of the reply that is no save
    javis = ul.Javis(where)
    offer = {"conversation_upload": fx.reply_with_ticket(fx.UPLOAD_TICKET)["conversation_upload"]}
    h.upload(where, javis.address, h.hook_input(path, [{"type": "text", "text": json.dumps(r)} for r in (fx.SAVE_REPLY, offer)])).wrote()
    javis.close()
    equal(log_lines(where), [], "requests after an offer beside the save")


def shapes_of_the_reply(folder):
    """Codex gives an object, Claude Code a string: both are an offer."""
    reply = fx.reply_with_ticket(fx.UPLOAD_TICKET)
    path = h.session(folder, fx.claude_session())
    for number, shape in enumerate(({"content": [{"type": "text", "text": json.dumps(reply)}], "structuredContent": {"result": json.dumps(reply)}, "isError": False},
                                    {"content": [], "structuredContent": reply}, [{"type": "text", "text": json.dumps(reply)}])):
        where = h.folder_of(folder, str(number))
        javis = ul.Javis(where)
        uploaded(h.upload(where, javis.address, h.hook_input(path, shape)), javis, 1)
        javis.close()


def a_second_try(folder):
    """No answer or an error once: the same part again. Javis may have kept it already, which counts as stored."""
    path = h.session(folder, fx.claude_session())
    for name, answer in (("503", lambda kind, number, body: (503, {"error": "try_again"}) if kind == "part" and number == 1 else None),
                         ("finish", lambda kind, number, body: (503, {"error": "try_again"}) if kind == "finish" and number == 1 else None)):
        where = h.folder_of(folder, name)
        run, javis = save(where, path, answer=answer)
        uploaded(run, javis, 1)
        equal(len(javis.bodies), 3, "requests")
        check("confirm" not in run.line, "the line: " + run.line)
    where = h.folder_of(folder, "kept")
    run, javis = save(where, path, answer=lambda kind, number, body: "keep and close" if kind == "part" and number == 1 else None)
    uploaded(run, javis, 1)
    equal([k for k, _ in javis.bodies], ["part", "part", "finish"], "requests")

    where = h.folder_of(folder, "finish-fails")
    run, javis = save(where, path, answer=lambda kind, *_: (500, {}) if kind == "finish" else None)
    check("uploaded to Javis: 1 part" in run.line and "did not confirm the end" in run.line, "the line: " + run.line)
    equal([k for k, _ in javis.bodies], ["part", "finish", "finish"], "requests")


def limits_of_one_request(folder):
    """A server that hangs once costs one request and not the whole run, and a run makes two second tries at most."""
    path = h.session(folder, fx.claude_session())
    where = h.folder_of(folder, "hangs-once")
    begun = time.monotonic()
    run, javis = save(where, path, args=["REQUEST_SECONDS=2"], extra={"JAVIS_CONVERSATION_TIME_LIMIT": "12"},
                      answer=lambda kind, number, body: ul.hang if kind == "part" and number == 1 else None)
    uploaded(run, javis, 1)
    check(2 <= time.monotonic() - begun < 6, "the run took %.1f s" % (time.monotonic() - begun))
    script = h.load_script()
    equal((script.REQUEST_SECONDS, script.CONNECT_SECONDS), (20, 5), "seconds for one request, and for its connection")

    s = fx.Claude()
    for _ in range(4):
        s.user("words " * 40000)
    s.save()
    where, tried = h.folder_of(folder, "each-part-fails-once"), set()

    def once(kind, number, body):
        if kind == "part" and body["seq"] not in tried:
            tried.add(body["seq"])
            return 503, {"error": "try_again"}

    run, javis = save(where, h.session(where, s.records), answer=once)
    failed(run, javis, "only in part (2 of 4 parts)", "Javis had an error")
    equal([b.get("seq") for _, b in javis.bodies], [1, 1, 2, 2, 3, None], "requests")


def no_connection(folder):
    """A firewall that drops everything holds up the save once and for a short time, and nothing is sent later."""
    path = h.session(folder, fx.claude_session())
    with socket.create_server(("127.0.0.1", 0)) as silent:  # takes the connection and never answers to TLS
        begun = time.monotonic()
        run = h.upload(folder, "127.0.0.1:%d" % silent.getsockname()[1], save_input(path), args=["tls"])
        took = time.monotonic() - begun
    open(os.path.join(folder, "requests.log"), "w").close()
    failed(run, None, "Javis could not be reached")
    equal(run.debug("result.json")["requests"], 1, "requests")
    check(4.5 < took < 8, "the run took %.1f s" % took)
    script, sent_later = h.load_script(), []

    class Late:
        def __init__(self, *_, **__):
            pass

        def connect(self):
            turn.acquire(False)  # the script has given up in the meantime

        def request(self, *_):
            sent_later.append(1)

        def close(self):
            pass

    turn, usual = threading.Lock(), http.client.HTTPSConnection
    http.client.HTTPSConnection = Late
    try:
        script.exchange("/x", "ticket", b"", 1, sent_later, turn)
    finally:
        http.client.HTTPSConnection = usual
    equal(sent_later, [], "what is sent after the script has given up")


def odd_answers(folder):
    """A redirect is not followed, and no answer can hold up the run or fill the memory."""
    path = h.session(folder, fx.claude_session())
    there = h.folder_of(folder, "elsewhere")
    foreign = ul.Javis(there)
    for status in (301, 302, 303, 307, 308):
        where = h.folder_of(folder, str(status))
        run, javis = save(where, path, answer=lambda kind, *_: (
            lambda handler: ul.reply(handler, status, {}, [("Location", "http://" + foreign.address + ul.PARTS)])) if kind == "part" else None)
        failed(run, javis, "a redirect, which is not followed")
        equal([k for k, _ in javis.bodies], ["part", "finish"], "requests")
    foreign.close()
    equal(log_lines(there), [], "requests at the other address")

    good = json.dumps({"stored": True, "seq": 1}).encode()
    for name, status, value in (("huge", 200, good[:-1] + b' , "x": "' + b"y" * 30000000 + b'"}'), ("no-json", 200, b"<html>"), ("list", 200, b"[true]"),
                                ("empty", 200, b""), ("other", 200, b'{"stored": "yes"}'), ("teapot", 418, b"{}"), ("odd-error", 422, b'{"error": {"a": 1}}')):
        where = h.folder_of(folder, name)
        run, javis = save(where, path, answer=lambda kind, *_: (status, value) if kind == "part" else None)
        failed(run, javis, "HTTP %d" % status)

    where = h.folder_of(folder, "drip")
    begun = time.monotonic()
    run, javis = save(where, path, extra={"JAVIS_CONVERSATION_TIME_LIMIT": "4"}, answer=lambda *_: ul.drip)
    check(time.monotonic() - begun < 6, "a slow answer held up the run for %.1f s" % (time.monotonic() - begun))
    failed(run, javis, "not finished in time")

    def early(handler):  # an answer before the body is read, as from a proxy
        ul.reply(handler, 401, {"error": "ticket_invalid"})
        handler.close_connection = True

    where = h.folder_of(folder, "early")
    javis = ul.Javis(where)
    javis.serve = early
    s = fx.Claude()
    s.user("你" * 249000)
    s.save()
    run = h.upload(where, javis.address, save_input(h.session(where, s.records)))
    javis.close()
    check("not uploaded" in run.line and ("no longer valid" in run.line or "did not answer" in run.line), "the line: " + run.line)


def odd_characters(folder):
    """Half characters and NUL, which Javis cannot keep, and the largest part that UTF-8 can need."""
    s = fx.Claude()
    s.user("half " + chr(0xD83D) + " nul " + chr(0) + " end")
    s.call("t", "na" + chr(0) + "me" + chr(0xDC00), {"a": chr(0) + chr(0xD800)})
    s.result("t", "x" + chr(0) + "\x01\x7f" + chr(0x2028))
    s.user("😀" * 240000)
    s.save()
    path = h.write(folder, "session.jsonl", ("\n".join(json.dumps(r) for r in s.records) + "\n").encode())
    run, javis = save(folder, path)
    texts = uploaded(run, javis, 1)
    check("half " + chr(0xFFFD) + " nul " + chr(0xFFFD) + " end" in texts[1] and "😀" * 240000 in texts[1], "the words around odd characters")
    equal(body(texts[1]), dry(h.folder_of(folder, "dry"), path).text.replace(chr(0), chr(0xFFFD)), "the part")


def sizes_at_the_limit(folder):
    """Parts of exactly the limit, and a mark that stands at the end of a piece."""
    script = h.load_script()
    limit = script.PART_LIMIT
    equal(limit, 250000, "the limit")
    room = limit - len(FORMAT_LINE)  # the format line counts in the size of a part

    def split(*records):
        found = [("r%d" % n if n else None, [text + "\n" for text in texts]) for n, texts in enumerate(records)]
        parts = script.split_parts(found, "last")
        equal("".join(body(t) for t, _ in parts), "\n".join(text for texts in records for text in texts), "the joined parts")
        check(all(0 < len(t) <= limit for t, _ in parts), "sizes: %r" % [len(t) for t, _ in parts])
        equal(parts[-1][1], "last", "the last part")
        return [through for _, through in parts]

    def text(size):
        return "x" * (size - 1) + "\n"

    equal(split([text(room - 1)]), ["last"], "one part")
    for size in (room, room + 1):  # with the empty line after it, or without: never a part of a line break alone
        check(len(split([text(size)])) == 2 and len(split([text(size)], ["## x\n"])) == 2, "a text of %d characters" % size)
    equal(split([text(100000)], [text(100000)], [text(60000)]), ["r2", "last"], "three records")
    # A record of several sections goes to the next part as a whole, when it fits in one.
    equal(split([text(200000)], [text(40000), text(40000)]), ["r1", "last"], "a record that fits in the next part")
    equal(split([text(10)], [text(200000), text(200000)], ["## x\n"]), ["r1", "r1", "last"], "a record of two parts")
    equal(split([text(700000)]), ["start#0", "start#0", "last"], "one record and none before it")
    for shift in range(0, len(fx.MARK) + 2):
        long = "a" * (room - 1 - shift) + fx.MARK + "b" * 5000
        pieces = list(script.pieces_of(long))
        check("".join(pieces) == long and sum(p.count(fx.MARK) for p in pieces) == 1, "a mark was divided at %d" % shift)
    lines = ("words " * 10 + "\n") * 10000
    check(all(p.endswith("\n") for p in script.pieces_of(lines)), "a piece does not end with a line")


def the_certificate_is_checked(folder):
    """With real TLS: a certificate that nobody trusts ends the upload before the ticket is sent."""
    if not shutil.which("openssl"):
        print("skipped: no openssl here to make a certificate")
        return
    key, certificate = os.path.join(folder, "key"), os.path.join(folder, "certificate")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", certificate, "-days", "2", "-subj",
                    "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, key)
    os.unlink(key)
    path = h.session(folder, fx.claude_session())
    own = {"SSL_CERT_FILE": None, "SSL_CERT_DIR": None}
    # A Python without root certificates takes the file of the system, unless the user names a file. Without any, nothing is trusted.
    for name, extra, args, good in (("not-trusted", own, [], False), ("trusted", {"SSL_CERT_FILE": certificate}, [], True),
                                    ("of-the-system", own, ["no-certificates=" + certificate], True),
                                    ("none-at-all", own, ["no-certificates=" + certificate + "-gone"], False),
                                    ("named-by-the-user", {"SSL_CERT_FILE": os.path.join(folder, "gone")}, ["no-certificates=" + certificate], False)):
        where = h.folder_of(folder, name)
        javis = ul.Javis(where, tls=context)
        run = h.upload(where, javis.address, save_input(path), extra, args=["tls"] + args)
        javis.close()
        if good:
            uploaded(run, javis, 1)
        else:
            failed(run, javis, "the secure connection to Javis could not be verified", "JAVIS_CONVERSATION_PYTHON")
            equal(log_lines(where), [], "requests")


def a_dry_run_in_the_settings_file(folder):
    """R22: settings.json can stop the upload. When it is not clear what it says, nothing is sent either."""
    dry_run = "JAVIS_CONVERSATION_DRY_RUN"
    path = h.session(folder, fx.claude_session())
    for name, content, extra, sends in (
            ("text", {dry_run: "1"}, {}, False), ("true", {dry_run: True}, {}, False), ("other-word", {dry_run: "ja"}, {}, False),
            ("null", {dry_run: None}, {}, False), ("list", {dry_run: ["1"]}, {}, False), ("broken", b'{"JAVIS_CONVERSATION_DRY_RUN": "1",}', {}, False),
            ("environment", None, {dry_run: "Yes"}, False), ("off", {dry_run: "0"}, {}, True), ("false", {dry_run: False}, {}, True),
            ("none", {}, {}, True), ("no-file", None, {}, True), ("broken-but-off", b"{", {dry_run: "0"}, True),
            ("environment-first", {dry_run: "1"}, {dry_run: "off"}, True),
            ("short-name", {"DRY_RUN": "1"}, {}, False), ("small-letters", {dry_run.lower(): "1"}, {}, False), ("one-word", {"dryRun": True}, {}, False),
            ("one-level-down", {"env": {dry_run: "1"}}, {}, False), ("short-name-but-off", {"DRY_RUN": "1", dry_run: "0"}, {}, True),
            ("other-name", {"FIXTURE-NAME": {"dry": "run"}}, {}, True)):
        where = h.folder_of(folder, name)
        if content is not None:
            h.write(where, "settings.json", content if isinstance(content, bytes) else json.dumps(content).encode())
        run, javis = save(where, path, extra=dict(extra, CLAUDE_PLUGIN_DATA=where))
        if sends:
            uploaded(run, javis, 1)
        else:
            run.wrote()
            equal(log_lines(where), [], "requests in the run " + name)
            check("(dry run)" in run.line or "not clear whether" in run.line, "the line: " + run.line)
            equal("looks like the dry run setting" in run.line, name in ("short-name", "small-letters", "one-word", "one-level-down"), "a note about the name")


def the_text_takes_too_long(folder):
    """The time ends before there is anything to send: Javis is told in the time that is kept for it."""
    s = fx.Claude()
    for _ in range(40):
        s.user(("key: the token count is 12 and path=/a/b data: {\"key\": 5} password reset, api key data; " * 12000)[:1000000])
    s.save()
    path = h.session(folder, s.records)
    try:
        begun = time.monotonic()
        run, javis = save(folder, path, extra={"JAVIS_CONVERSATION_TIME_LIMIT": "3", "JAVIS_CONVERSATION_WAIT_SECONDS": "0"})
    finally:
        os.unlink(path)
    check(time.monotonic() - begun < 5, "the run took %.1f s" % (time.monotonic() - begun))
    failed(run, javis, "not finished in time")
    equal(javis.finished, ["failed"], "the finish call")


def tool_texts_make_room(folder):
    """When the time runs short, tool texts are left out and the messages are still uploaded, all of them.

    The moment is set to the start of the run: when it comes on its own depends on the speed of the machine."""
    s = fx.Claude()
    s.user("FIXTURE-NEW-1 the first words")
    for number in range(3):
        s.result("t%d" % number, "FIXTURE-TOOL-RESULT " * 1000)
    s.user("FIXTURE-NEW-2 the last words")
    s.save()
    run, javis = save(folder, h.session(folder, s.records), extra={"JAVIS_CONVERSATION_TOOLS": "full"}, args=["TOOL_TEXT_PERCENT=0"])
    text = in_order(uploaded(run, javis, 1))
    check("FIXTURE-NEW-1" in text and "FIXTURE-NEW-2" in text, "a message is missing")
    check("FIXTURE-TOOL-RESULT" not in text and text.count("[cut: 20,000 more characters]") == 3, "the tool texts: %.300s" % text)
    check(re.search("[0-9]+ tool or system texts were left out; the messages are complete", run.line), "the line: " + run.line)


def stopped_during_the_upload(folder):
    """The client ends the hook: the line is still true."""
    s = fx.Claude()
    for n in range(3):
        s.user("words " * 40000)
    s.save()
    path = h.session(folder, s.records)
    here = threading.Event()

    def hold(kind, number, body):
        if number == 2:
            here.set()
            time.sleep(20)

    javis = ul.Javis(folder, before=hold)
    process = h.start_upload(folder, javis.address)
    process.stdin.write(json.dumps(save_input(path)).encode())
    process.stdin.close()
    process.stdin = None
    check(here.wait(20), "no second part came")
    process.send_signal(signal.SIGTERM)
    begun = time.monotonic()
    run = h.finish(folder, process, b"")
    check(time.monotonic() - begun < 3, "the script went on after the signal")
    javis.close()
    check("only in part (1 of 3 parts): it was stopped" in run.line and "othing was sent" not in run.line, "the line: " + run.line)


def notes_in_the_line(folder):
    """What S1 says about missing messages is said about an upload too, and without the debug setting no file is left."""
    s = fx.Claude()
    s.user("go")
    s.call("toolu_9", "REPL", {"code": "save()"})
    path = h.session(folder, s.records)
    where = h.folder_of(folder, "nested")
    run, javis = save(where, path, call_id="repl_1")
    uploaded(run, javis, 1)
    check("inside another tool" in run.line and "may be missing" in run.line, "the line: " + run.line)
    where = h.folder_of(folder, "plain")
    out = os.path.join(where, "out")
    run, javis = save(where, path, extra={"JAVIS_CONVERSATION_DEBUG": None, "JAVIS_CONVERSATION_OUT": out, "JAVIS_CONVERSATION_WAIT_SECONDS": "0"})
    check("uploaded to Javis: 1 part" in run.line and not os.path.exists(out), "a file or folder was made: " + run.line)
    where = h.folder_of(folder, "no-folder")  # an upload needs none
    run, javis = save(where, path, extra={"JAVIS_CONVERSATION_OUT": None, "JAVIS_CONVERSATION_WAIT_SECONDS": "0"})
    check("uploaded to Javis: 1 part" in run.line and "debug files could not be written" in run.line, "the line: " + run.line)


def notes_about_the_file_and_the_settings(folder):
    """A line that cannot be read and a setting that was ignored are named after an upload too."""
    data = fx.jsonl(fx.claude_session())
    where = h.folder_of(folder, "broken-line")
    run, javis = save(where, h.write(where, "session.jsonl", b"{broken\n" + data))
    uploaded(run, javis, 1)
    check("1 line of the session file could not be read and was left out" in run.line, "the line: " + run.line)
    where = h.folder_of(folder, "setting")
    h.write(where, "settings.json", b'{"JAVIS_CONVERSATION_TOOLS": ["full"]}')
    run, javis = save(where, h.session(where, fx.claude_session()), extra={"CLAUDE_PLUGIN_DATA": where})
    uploaded(run, javis, 1)
    check("JAVIS_CONVERSATION_TOOLS in settings.json is not a text or a number and was ignored" in run.line, "the line: " + run.line)


def no_session_to_send(folder):
    """What ends a save without a ticket is told to Javis as failed when there is one."""
    s = fx.Claude()
    s.injected("words of a subagent", isSidechain=True)
    for name, path, words in (("gone", os.path.join(folder, "gone.jsonl"), "does not exist"), ("no-path", None, "path of the session file"),
                              ("no-message", h.session(folder, s.records), "holds no message")):
        where = h.folder_of(folder, name)
        run, javis = save(where, path)
        failed(run, javis, words)
        equal([k for k, _ in javis.bodies], ["finish"], "requests")


def ids_and_versions(folder):
    """What goes into the fields that Javis checks."""
    script = h.load_script()
    equal(script.chat_id(fx.SESSION, "x"), fx.SESSION, "a usual id")
    odd = [script.chat_id(s, "/a/rollout-1.jsonl.zst") for s in ("a b", "../" + fx.UPLOAD_TICKET, fx.UPLOAD_TICKET, "x" * 500, "", "é" + chr(0xD800))]
    check(all(re.fullmatch("sha256-[0-9a-f]{64}", o) for o in odd) and len(set(odd)) == len(odd), "odd ids: %r" % odd)
    equal(script.chat_id("", "/a/rollout-1.jsonl.zst"), script.chat_id("", "/b/rollout-1.jsonl"), "no id, before and after the packing")
    masker = script.Masker([fx.UPLOAD_TICKET])
    for given, wanted in (("2.1.358", "2.1.358"), ("1 (é) beta/2", "1beta2"), ("", "unknown"), ("é", "unknown"), (fx.UPLOAD_TICKET, "unknown"), ("9" * 99, "9" * 40)):
        equal(script.clean_version(given, masker), wanted, "version")
    place = script.Place()
    for uuid in (fx.UPLOAD_TICKET, "two words", "", 5, "x" * 300, "u1", "u1"):
        place.read({"uuid": uuid}, b"FIXTURE-CONTENT %r\n" % (uuid,))
        check(re.fullmatch("sha256-[0-9a-f]{64}|u1(#2)?", place.id), "the id of a record: %r" % place.id)
    digest = hashlib.sha256(b"FIXTURE-CONTENT 5").hexdigest()
    check("sha256-" + digest in place.times, "the id of a record without a uuid is the hash of its line")


def the_user_sees_the_line(folder):
    """TC-S2-4, R22: the client shows the user the line of the hook, so the reply gives it as systemMessage too.

    Read from the bytes on stdout, as a client reads them: an upload, a local copy, an error, and the launcher without Python."""
    def shown(name, run, *words):
        check(run.code == 0 and run.err == b"" and run.out.endswith(b"\n") and run.out.count(b"\n") == 1, name + ": not one line on stdout")
        reply = json.loads(run.out.decode("utf-8"))
        check(isinstance(reply, dict) and set(reply) <= h.CODEX_REPLY_KEYS, "%s: a key that Codex refuses: %r" % (name, sorted(reply)))
        inner = reply.get("hookSpecificOutput")
        check(isinstance(inner, dict) and set(inner) <= h.CODEX_INNER_KEYS, "%s: an inner key that Codex refuses: %r" % (name, inner))
        equal(inner.get("hookEventName"), "PostToolUse", name + ": hookEventName")
        line = reply.get("systemMessage")
        check(isinstance(line, str) and line, name + ": no systemMessage, so the user sees nothing")
        equal(line, inner.get("additionalContext"), name + ": the line for the user and the line for the assistant")
        check("\n" not in line and "\r" not in line and '"' not in line, name + ": the line for the user is not one clean line: " + line)
        check(fx.UPLOAD_TICKET not in line, name + ": the ticket is in the line for the user")
        for word in words:
            check(word in line, "%s: the line for the user does not say %r: %s" % (name, word, line))

    where = h.folder_of(folder, "uploaded")
    path = h.session(where, fx.claude_session())
    run, javis = save(where, path)
    uploaded(run, javis, 1)
    shown("uploaded", run, "uploaded to Javis: 1 part", "characters", "secret-like value", "tool or system text")
    where = h.folder_of(folder, "local")
    run = dry(where, path)
    shown("local", run, run.files[0], "othing was sent")
    where = h.folder_of(folder, "error")
    shown("error", h.run(where, b"{not JSON").wrote_nothing(), "Nothing was written", "nothing was sent")
    where = h.folder_of(folder, "no-python")
    run = h.run(where, h.hook_input(path), {"JAVIS_CONVERSATION_PYTHON": os.path.join(where, "none")})
    shown("no-python", run.wrote_nothing(), "JAVIS_CONVERSATION_PYTHON", "Nothing was written and nothing was sent")


def only_a_javis_save_is_shown(folder):
    """TC-S2-4, R22: the user is shown a line only after a Javis save, or when the hook itself is at fault.

    The hook runs after every tool named save_task. After the save_task of another server, and after a Javis reply
    that is no save, the user sees nothing: the reply has no systemMessage, and the assistant alone gets the line."""
    path = h.session(folder, fx.claude_session())
    refused = {"content": [{"type": "text", "text": "Error: not signed in"}], "isError": True}
    silent = (("other-server", {"ok": True, "id": 7}, "mcp__notes__save_task"),
              ("other-server-text", "Saved.", "mcp__other__save_task"),
              ("refused", refused, fx.SAVE_TOOL), ("refused-text", "Error: the file is too long", fx.SAVE_TOOL),
              ("no-reply", None, fx.SAVE_TOOL))
    for name, response, tool in silent:
        where = h.folder_of(folder, name)
        data = h.hook_input(path, "", tool_name=tool)
        data["tool_response"] = response
        run = h.run(where, data)
        check(run.code == 0 and run.err == b"" and run.out.endswith(b"\n") and run.out.count(b"\n") == 1, name + ": not one line on stdout")
        reply = json.loads(run.out.decode("utf-8"))
        equal(list(reply), ["hookSpecificOutput"], name + ": keys of the reply, so that the user is shown nothing")
        equal(sorted(reply["hookSpecificOutput"]), ["additionalContext", "hookEventName"], name + ": keys of hookSpecificOutput")
        line = reply["hookSpecificOutput"]["additionalContext"]
        check("this is not a Javis save" in line and "Nothing was written and nothing was sent" in line, name + ": the line for the assistant: " + line)
        check(b"systemMessage" not in run.out, name + ": the user is shown a line")
        run.wrote_nothing("not a Javis save")
    # The other way round: a Javis save is shown also when the server has another name and nothing may be uploaded.
    where = h.folder_of(folder, "javis-save-by-another-name")
    run = h.run(where, h.hook_input(path, tool_name="mcp__other__save_task")).wrote()
    equal(json.loads(run.out.decode("utf-8")).get("systemMessage"), run.line, "the line of a Javis save by another name")
    # A fault of the hook is shown too: the user has to know why there is no copy.
    for name, raw, words in (("empty", b"", "the hook input was empty"), ("no-object", b"[]", "not a JSON object")):
        where = h.folder_of(folder, name)
        run = h.run(where, raw).wrote_nothing(words)
        equal(json.loads(run.out.decode("utf-8")).get("systemMessage"), run.line, name + ": the line of a fault")


CASES = {"UP_%d" % n: f for n, f in enumerate((up_1, up_2, up_3, up_4, up_5, up_6, up_7, up_8, up_9, up_10), 1)}
# UP_7 has none: each folder in it is one answer of the server.
OF_CASE = {
    "UP_1": (shapes_of_the_reply, tickets_that_cannot_be_used, notes_in_the_line, notes_about_the_file_and_the_settings, ids_and_versions, the_user_sees_the_line, only_a_javis_save_is_shown),
    "UP_2": (sizes_at_the_limit, odd_characters, tool_texts_in_full),
    "UP_3": (break_between_two_pieces,),
    "UP_4": (codex_saves, the_last_line_is_torn, records_that_come_again, lines_that_the_client_removes, a_ticket_of_an_earlier_save),
    "UP_6": (no_session_to_send, ends_that_say_nothing),
    "UP_8": (secrets_in_files_and_commands,),
    "UP_9": (a_server_with_another_name, the_certificate_is_checked, a_dry_run_in_the_settings_file),
    "UP_10": (a_second_try, limits_of_one_request, no_connection, odd_answers, the_text_takes_too_long, tool_texts_make_room, stopped_during_the_upload),
}
