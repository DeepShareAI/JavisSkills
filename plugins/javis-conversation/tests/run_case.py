"""One test case per call: python3 run_case.py TC_S1_1 or UP_1 (through run.sh).

Leaves the files of the case in $JV_OUT/<case>/ and prints PASS <case> or FAIL <case>: <why> last.
"""
import sys

sys.dont_write_bytecode = True  # nothing is written into the repo

import ast  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import socket  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import traceback  # noqa: E402
import urllib.request  # noqa: E402

import edge_cases  # noqa: E402
import fixtures as fx  # noqa: E402
import format_cases  # noqa: E402
import harness as h  # noqa: E402
import upload_cases  # noqa: E402
import upload_listener  # noqa: E402
from harness import check, equal  # noqa: E402

IN_TURN = ["FIXTURE-USER-1", "FIXTURE-ASSISTANT-1", "FIXTURE-USER-2", "FIXTURE-ASSISTANT-2",
           "FIXTURE-USER-3", "FIXTURE-ASSISTANT-3"]


def kinds(run):
    return [re.sub(r" · .*", "", x) for x in run.headings()]


def check_words(run):
    """R2, R3: the words are whole and in turn, and what must be left out is left out."""
    equal(re.findall("FIXTURE-USER-[0-9]|FIXTURE-ASSISTANT-[0-9]", run.text), IN_TURN, "order of the messages")
    for words in fx.USERS:
        check(re.search(r"## User · 2026-01-02T03:04:\d\d\.000Z\n" + re.escape(words) + "\n", run.text),
              "a user message is not whole: %.30r" % words)
    for words in fx.ASSISTANTS:
        check("## Assistant\n" + words + "\n" in run.text, "a reply is not whole: %.30r" % words)
    parts = edge_cases.sections(run)
    for head, all_words in (("User", fx.USERS), ("Assistant", fx.ASSISTANTS)):
        equal([t for h_, t in parts if h_ == head], [w.strip("\n") for w in all_words], "all words under " + head)
    for word in ("FIXTURE-THINKING", "FIXTURE-IMAGE-DATA", "FIXTURE-INTERNAL"):
        check(word not in run.text, word + " is in the conversation")
    check("## System\nFIXTURE-SYSTEM" in run.text, "the injected text is not under System")


def tc_1():
    """R2: a Claude Code session."""
    folder = h.fresh("TC_S1_1")
    run = h.run(folder, h.hook_input(h.session(folder, fx.claude_session()))).wrote()
    check_words(run)
    equal(kinds(run), ["## User", "## System", "## Assistant", "### Tool call: Write", "### Tool result", "## User",
                       "## Assistant", "## User", "## Assistant", "### Tool call: " + fx.SAVE_TOOL, "### Tool result"],
          "headings")
    equal(os.path.basename(run.files[0]), "conversation-claude-code-%s.md" % fx.SESSION, "file name")


def tc_2():
    """R3: a Codex rollout, plain and compressed."""
    texts = []
    data = fx.jsonl(fx.codex_session())
    for name, ending, content in (("plain", "", data), ("zst", ".zst", fx.zstd_frame(data))):
        folder = h.fresh("TC_S1_2", name)
        path = h.write(folder, "rollout.jsonl" + ending, content)
        run = h.run(folder, h.hook_input(path, call_id=fx.CODEX_CALL_ID)).wrote()
        check_words(run)
        equal(kinds(run), ["## User", "## System", "## Assistant", "### Tool call: write_file", "### Tool result",
                           "## User", "## Assistant", "## User", "## Assistant", "### Tool call: " + fx.SAVE_TOOL,
                           "### Tool result"], "headings")
        equal(os.path.basename(run.files[0]), "conversation-codex-%s.md" % fx.SESSION, "file name")
        texts.append(run.text)
    check(texts[0] == texts[1], "plain and compressed do not give the same text")


def tc_3():
    """R4: tool texts and system texts are cut, words never."""
    markers = {}
    for name, extra in (("cut", None), ("full", {"JAVIS_CONVERSATION_TOOLS": "full"})):
        folder = h.fresh("TC_S1_3", name)
        run = h.run(folder, h.hook_input(h.session(folder, fx.claude_session())), extra).wrote()
        markers[name] = re.findall(r"\[cut: [0-9,]+ more characters\]", run.text)
        equal(run.debug("result.json")["counts"]["cut"], len(markers[name]), "counts.cut")
        check(fx.USERS[1] in run.text, "the long user message was cut")
        for end in ("FIXTURE-TOOL-INPUT-END", "FIXTURE-TOOL-RESULT-END"):
            equal(end in run.text, name == "full", end + " in the run " + name)
    equal(sorted(markers["cut"]), ["[cut: %s more characters]" % n for n in ("18,400", "3,000", "61,000")], "markers")
    equal(markers["full"], [], "markers of the full run")


def tc_4():
    """R5: secrets and the ticket."""
    folder = h.fresh("TC_S1_4")
    path = h.session(folder, fx.secrets_session())
    run = h.run(folder, h.hook_input(path, json.dumps(fx.reply_with_ticket())), h.DRY).wrote()
    check(run.text.count(fx.MARK) >= 6, "fewer than 6 replacements")
    for name in os.listdir(folder):
        if name == "session.jsonl":
            continue
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            text = f.read()
        for secret in ("FIXTUREBEARER", "FIXTURETOKEN", "sk-FIXTURE", "FIXTUREJSONTOKEN", "FIXTUREPRIVATEKEY",
                       "FIXTURETICKET"):
            check(secret not in text, "%s is in %s" % (secret, name))
    check("I will not use it." in run.text and "\ndone." in run.text, "words beside a secret were lost")


def tc_5():
    """R6: the wait."""
    whole = fx.claude_session()
    first = next(i for i, r in enumerate(whole) if fx.CALL_ID in json.dumps(r))
    folder = h.fresh("TC_S1_5", "late")
    path = h.session(folder, whole[:first])

    def add_later():
        time.sleep(2)
        with open(path, "ab") as f:
            f.write(fx.jsonl(whole[first:first + 1]))

    writer = threading.Thread(target=add_later)
    started = time.monotonic()
    process = h.launch(folder)
    writer.start()
    run = h.finish(folder, process, h.hook_input(path))
    ended = time.monotonic() - started
    writer.join()
    run.wrote()
    with open(os.path.join(folder, "timing.txt"), "a") as f:
        f.write("test: the save record was added after 2.0 s, the script ended after %.1f s\n" % ended)
    check(2 <= ended < 6, "the script ended after %.1f s" % ended)
    check(fx.ASSISTANTS[2] in run.text and "### Tool call: " + fx.SAVE_TOOL in run.text, "the end is missing")
    check("catch up" not in run.line, "the line says that the file did not catch up")
    check("limit_seconds: 10\n" in run.debug("timing.txt"), "the wait of a user is not 10 s")

    folder = h.fresh("TC_S1_5", "never")
    path = h.session(folder, whole[:first])
    started = time.monotonic()
    run = h.run(folder, h.hook_input(path), {"JAVIS_CONVERSATION_WAIT_SECONDS": "3"}).wrote()
    ended = time.monotonic() - started
    check(3 <= ended < 6, "with a limit of 3 s the script ended after %.1f s" % ended)
    check("did not catch up" in run.line and "may be missing" in run.line, "the line does not say so: " + run.line)
    check("limit_seconds: 3" in run.debug("timing.txt"), "timing.txt does not give the limit")
    check(fx.ASSISTANTS[2] in run.text, "what the file holds was not written")

    folder = h.fresh("TC_S1_5", "nofile-reply")
    started = time.monotonic()
    run = h.run(folder, h.hook_input(h.session(folder, fx.claude_session(answered=False)))).wrote()
    check(time.monotonic() - started < 3, "the script waited for the result record")
    check(fx.TASK in run.line, "the line does not name the task of the reply")
    check(fx.ASKED not in run.line, "the line names the task of the call and not of the reply")


class Listener:
    """A local listener that is set as the proxy: any request of the script would be logged here."""

    def __init__(self, log):
        self.log = log
        open(log, "w").close()
        self.server = socket.create_server(("127.0.0.1", 0))
        self.url = "http://127.0.0.1:%d" % self.server.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            connection, _ = self.server.accept()
            with open(self.log, "a") as f:
                f.write("request\n")
            connection.close()

    def lines(self):
        time.sleep(0.2)
        with open(self.log) as f:
            return len(f.readlines())

    def environment(self):
        env = {"no_proxy": None, "NO_PROXY": None}
        for name in ("http_proxy", "https_proxy", "all_proxy"):
            env[name] = env[name.upper()] = self.url
        return env


def tc_6():
    """R7: without a ticket or on a dry run a local file, and nothing sent."""
    folder = h.fresh("TC_S1_6")
    control = Listener(os.path.join(folder, "listener-check.log"))
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": control.url}))
        opener.open("http://example.invalid/", timeout=5)
    except OSError:
        pass
    equal(control.lines(), 1, "requests seen by the listener when one is made")

    dry = {"JAVIS_CONVERSATION_DRY_RUN": "1"}
    for name, reply, extra in (("noticket", fx.SAVE_REPLY, {}), ("dryrun", fx.reply_with_ticket(), dry), ("noticket-dryrun", fx.SAVE_REPLY, dry)):
        folder = h.fresh("TC_S1_6", name)
        listener = Listener(os.path.join(folder, "requests.log"))
        env = dict(listener.environment(), **extra)
        path = h.session(folder, fx.claude_session(reply))
        run = h.run(folder, h.hook_input(path, json.dumps(reply)), env).wrote()
        equal(listener.lines(), 0, "requests in the run " + name)
        check("FIXTURETICKET" not in run.text + run.line, "the ticket was written")
        equal("dry run" in run.line, "dryrun" in name, "the line speaks of a dry run")
        check(re.search(r'conversation[^"]*characters', run.out.decode()), "the words TC-S2-1 looks for")
        # The one address of the script, and not only a proxy, sees no request either.
        where = h.folder_of(folder, "with-a-listener")
        javis = upload_listener.Javis(where, ticket=fx.TICKET)
        equal(h.upload(where, javis.address, h.hook_input(path, json.dumps(reply)), env).wrote().text, run.text, "the text with the listener")
        time.sleep(0.2)
        javis.close()
        equal(upload_cases.log_lines(where), [], "requests at the address of the script in the run " + name)
    folder = h.fresh("TC_S1_6", "ticket")  # the same check does see an upload
    run, javis = upload_cases.save(folder, h.session(folder, fx.claude_session()))
    upload_cases.uploaded(run, javis, 1)
    with open(h.SCRIPT, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    used = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    used |= {(n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    equal(used - ALLOWED_MODULES, set(), "modules of the script that nobody has checked for network code")
    only_known_programs(tree)
    only_known_commands()
    default_folder()


# Only http and ssl can open a connection, and only_one_connection looks at their use. The private modules below them
# (_socket, ...) are not in the list.
ALLOWED_MODULES = {"http", "ssl", "contextlib", "hashlib", "json", "os", "re", "secrets", "shutil", "signal", "stat", "subprocess", "sys",
                   "tempfile", "threading", "time", "unicodedata", "compression", "zstandard"}


def only_known_commands():
    """The launcher starts nothing but xcode-select and Python with the script of the plugin."""
    with open(h.LAUNCHER, encoding="utf-8") as f:
        text = f.read().replace("\\\n", " ")
    code = "\n".join(line for line in text.split("\n") if not line.lstrip().startswith("#"))
    equal(re.findall(r"-c '([^']*)'", code), ["import sys; sys.exit(sys.version_info < (3, 9))"], "Python code in the launcher")
    check("\x60" not in code and "/dev/" not in code.replace("/dev/null", ""), "another way to start or reach something")
    strings = r"'[^']*'|\"(?:[^\"\\]|\\.)*\""
    check(not any("$(" in s for s in re.findall(strings, code)), "a command inside a text of the launcher")
    code = re.sub(strings, lambda m: m.group() if re.fullmatch(r'"\$\w+"', m.group()) else "TEXT", code)
    pieces = re.split(r"&&|\|\||\$\(|[;|\n(){}!]|(?<!>)&(?![0-9])|\b(?:if|then|elif|else|while|until|do|exec|eval|command(?: -v)?)\s", code)
    words = {re.sub(r"^(?:\w+=\S*\s+)+", "", piece.strip()).split(" ")[0] for piece in pieces} - {""}
    equal(words - KNOWN_WORDS, set(), "commands in the launcher that nobody has checked for network use")


# What a command of the launcher starts with: shell built-ins, its own functions, patterns, and the programs it may start.
KNOWN_WORDS = {"umask", "printf", "exit", "return", "continue", "cd", "pwd", "[", "case", "esac", "fi", "for", "done", "say", "usable",
               "*/*", "*", "here=", "here=.", "script=$here/javis_conversation.py", "python=", "/opt/homebrew/bin/python3",
               "/usr/bin/xcode-select", '"$1"', '"$JAVIS_CONVERSATION_PYTHON"', '"$python"', '"$name"'}


# Attributes that lead from one module or object to others that the script has not imported.
HIDDEN_WAYS = {"os", "sys", "subprocess", "socket", "_socket", "posix", "_posixsubprocess", "builtins", "importlib", "modules", "ctypes",
               "_os", "_sys", "urllib", "http", "ssl", "asyncio", "__dict__", "__globals__", "__builtins__", "__class__", "__subclasses__",
               "__getattribute__", "__loader__", "__spec__", "__self__", "__import__"}


def only_plain_use_of_modules(tree):
    """A module is only used as module.name, so that the checks of these names see every use."""
    imports = [n for n in ast.walk(tree) if isinstance(n, ast.Import)]
    modules = {a.name.split(".")[0] for n in imports for a in n.names}
    equal(modules - ALLOWED_MODULES, set(), "modules that nobody has checked for network code")
    check(not any(a.asname for n in imports for a in n.names), "a module under another name")
    equal([(n.module, a.name, a.asname) for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names],
          [("compression", "zstd", None)], "names imported from a module")
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    equal(names & {"vars", "globals", "locals", "setattr", "delattr", "dir", "__builtins__", "__loader__", "__spec__"}, set(),
          "ways to reach a module by a text")
    equal({n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} & HIDDEN_WAYS, set(), "ways from one module to another")
    plain = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    for call in ast.walk(tree):  # getattr is only used to name a signal
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "getattr":
            check(isinstance(call.args[0], ast.Name) and call.args[0].id == "signal", "getattr on something else than signal")
            plain |= {id(call.args[0]), id(call.func)}
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and id(n) not in plain}
    equal(used & (modules | {"getattr"}), set(), "modules used other than as module.name")


def only_one_connection(tree):
    """One place makes a connection: to the constant address, over TLS with the default checks. Only run_upload leads to it,
    and that is called in one place, after the look at the dry run and at the ticket (R22)."""
    def uses(module):
        return [n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == module]

    def names(name, where=tree):
        return [n for n in ast.walk(where) if isinstance(n, ast.Name) and n.id == name]

    equal([a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names if a.name.split(".")[0] in ("http", "ssl")],
          ["http.client", "ssl"], "imports of the modules that can connect")
    equal(uses("http"), ["client"], "uses of http")
    equal(set(uses("ssl")), {"create_default_context", "get_default_verify_paths", "SSLCertVerificationError", "SSLEOFError"}, "uses of ssl")
    clients = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Attribute) and n.value.attr == "client"
               and isinstance(n.value.value, ast.Name) and n.value.value.id == "http"]
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and n.func in clients]
    equal([n.attr for n in clients], ["HTTPSConnection"], "uses of http.client")
    equal(len(calls), 1, "places that make a connection")
    equal([ast.unparse(a) for a in calls[0].args], ["UPLOAD_ADDRESS.split('//')[1]"], "the address of the connection")
    equal({k.arg: ast.unparse(k.value) for k in calls[0].keywords}, {"timeout": "seconds", "context": "ssl.create_default_context(cafile=own_certificates())"},
          "the other arguments of the connection")
    # The checks are the default ones; only the file with the root certificates can be the one of the system.
    own = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "own_certificates"]
    equal([ast.unparse(n) for f in own for n in ast.walk(f) if isinstance(n, ast.Return)], ["return SYSTEM_CERTIFICATES", "return None"],
          "the files with root certificates")
    equal([ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "SYSTEM_CERTIFICATES"],
          ["/etc/ssl/cert.pem"], "the root certificates of the system")
    attributes = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    equal(attributes & {"set_tunnel", "check_hostname", "verify_mode", "load_verify_locations", "sock", "HTTPConnection"}, set(), "other settings")
    set_to = [ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "UPLOAD_ADDRESS"]
    equal(set_to, ["https://javis.is"], "the address")
    equal([type(n.ctx).__name__ for n in names("UPLOAD_ADDRESS")], ["Store", "Load"], "uses of the address")
    functions = {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
    for name, user in (("exchange", "Upload"), ("Upload", "run_upload"), ("run_upload", "run_hook")):
        equal((len(names(name)), len(names(name, functions[user]))), (1, 1), "uses of %s, and of these in %s" % (name, user))
    lines = [ast.unparse(n).split("\n")[0] for n in ast.walk(functions["run_hook"]) if isinstance(n, (ast.If, ast.Assign))
             and ("offer" in ast.unparse(n).split("\n")[0])]
    equal(lines[:5], ["offer = None if is_on('DRY_RUN') else offered_upload(data['tool_response'])", "if offer and (not may_upload()):",
                      "if offer and (not JAVIS_TOOL.fullmatch(str(data.get('tool_name')))):", "if offer:",
                      "if isinstance(offer.get('ticket'), str) and TICKET.fullmatch(offer['ticket']):"], "what comes before the upload")


def only_known_programs(tree):
    """No hidden import, one kind of connection, and no program but zstd and node with the fixed text that only unpacks."""
    only_plain_use_of_modules(tree)
    only_one_connection(tree)
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    attributes = {(n.value.id, n.attr) for n in ast.walk(tree)
                  if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)}
    modules = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    equal(names & {"__import__", "exec", "eval", "compile", "importlib"}, set(), "ways to import or run hidden code")
    check(not modules & {"importlib", "runpy", "pty", "multiprocessing"}, "a module that can run other code")
    starts = {a for o, a in attributes if o == "os" and re.match("system|popen|spawn|exec|posix_spawn|fork", a)}
    equal(starts, set(), "programs started through os")
    equal({a for o, a in attributes if o == "subprocess"}, {"Popen", "PIPE", "DEVNULL"}, "uses of subprocess")
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "Popen"]
    equal(len(calls), 1, "places that start a program")
    loop = [n for n in ast.walk(tree) if isinstance(n, ast.For) and any(c is calls[0] for c in ast.walk(n))]
    programs = [item.elts[0].value for item in loop[0].iter.elts]
    equal(programs, ["zstd", "node"], "programs")
    node = h.load_script().NODE
    equal(re.findall(r"require\('(\w+)'\)", node), ["zlib", "fs"], "modules of the node program")
    check(not re.search(r"fetch|import|http|net|WebSocket|eval|Function|process\.(?!exit)", node), "the node program does more")


def default_folder():
    """The folder used when JAVIS_CONVERSATION_OUT is not set."""
    folder = h.fresh("TC_S1_6", "default-folder")
    data = os.path.join(folder, "plugin-data")
    path = h.session(folder, fx.claude_session())
    run = h.run(folder, h.hook_input(path), {"JAVIS_CONVERSATION_OUT": None, "CLAUDE_PLUGIN_DATA": data})
    line = run.line
    names = [n for n in os.listdir(data) if n.startswith("conversation-")] if os.path.isdir(data) else []
    equal(len(names), 1, "conversation files in the plugin data folder")
    check(os.path.join(data, names[0]) in line, "the line does not give the path")
    return data


def tc_7():
    """R8: every failure ends with exit 0 and one line."""
    def go(name, make, *words):
        folder = h.fresh("TC_S1_7", name)
        h.run(folder, make(folder)).wrote_nothing(*words)

    unknown = [{"kind": "chat", "who": "someone", "text": "FIXTURE-USER-1"}] * 3
    go("unknown-format", lambda d: h.hook_input(h.session(d, unknown)), "not recognised", "othing was written")
    go("missing-file", lambda d: h.hook_input(os.path.join(d, "gone.jsonl")), "does not exist")
    go("empty-stdin", lambda d: b"", "empty")
    go("bad-json", lambda d: b'{"tool_response": ', "not valid JSON")
    go("unreadable-zst", lambda d: h.hook_input(h.write(d, "rollout.jsonl.zst", b"\x28\xb5\x2f\xfdnot zstd data")),
       "could not be decompressed")


JAVIS_NAMES = [fx.SAVE_TOOL, "mcp__javis__save_task", "mcp__claude_ai_Javis__save_task", "mcp__my-own_name__save_task"]
OTHER_NAMES = ["mcp__plugin_javis-skills_javis-mcp__open_task", "mcp__javis__list_tasks",
               "mcp__claude_ai_Javis__read_task_file", "mcp__javis__save_task_file", "save_task", "Bash", "Write"]


def tc_8():
    """R1: the matcher, and a save_task of another server."""
    folder = h.fresh("TC_S1_8")
    with open(os.path.join(h.PLUGIN, "hooks", "hooks.json"), encoding="utf-8") as f:
        hooks = json.load(f)["hooks"]
    equal(list(hooks), ["PostToolUse"], "hook events")
    equal(len(hooks["PostToolUse"]), 1, "entries")
    equal(len(hooks["PostToolUse"][0]["hooks"]), 1, "commands that run after a save")
    matcher = hooks["PostToolUse"][0]["matcher"]
    command = hooks["PostToolUse"][0]["hooks"][0]["command"].strip('"')
    equal(command.replace("$" + "{CLAUDE_PLUGIN_ROOT}", h.PLUGIN), h.LAUNCHER, "the command of the hook")
    check(os.access(h.LAUNCHER, os.X_OK), "the launcher is not executable")
    equal(hooks["PostToolUse"][0]["hooks"][0]["timeout"], 60, "seconds that the client gives the hook")
    limits = re.findall(r'"TIME_LIMIT", ([0-9.]+), [0-9.]+\) or ([0-9.]+)', open(h.SCRIPT, encoding="utf-8").read())
    equal(limits, [("50.0", "50.0")], "own time limit of the script, below the 60 s of the hook")
    rows = [(name, bool(re.search(matcher, name))) for name in JAVIS_NAMES + OTHER_NAMES]
    with open(os.path.join(folder, "matcher.txt"), "w") as f:
        f.writelines("%-14s %s\n" % ("fires" if fires else "does not fire", name) for name, fires in rows)
    equal([n for n, fires in rows if fires], JAVIS_NAMES, "names that fire")

    skills = os.path.join(h.PLUGINS, "javis-skills")
    check(os.path.isdir(skills), "javis-skills is missing")
    found = [n for _, folders, files in os.walk(skills) for n in folders + files if "hook" in n.lower()]
    equal(found, [], "hook files in javis-skills")
    for manifest in (".claude-plugin", ".codex-plugin"):
        with open(os.path.join(skills, manifest, "plugin.json"), encoding="utf-8") as f:
            check("hooks" not in json.load(f), manifest + " of javis-skills names hooks")

    folder = h.fresh("TC_S1_8", "other-server")
    other = json.dumps({"id": 5, "task": "done", "saved": True})
    path = h.session(folder, fx.claude_session())
    h.run(folder, h.hook_input(path, other, tool_name="mcp__other__save_task")).wrote_nothing("not a Javis save")
    equal(sorted(os.listdir(folder)), ["exit.txt", "hook-reply.json", "session.jsonl"], "files after another save_task")


CASES = {"TC_S1_%d" % n: f for n, f in enumerate((tc_1, tc_2, tc_3, tc_4, tc_5, tc_6, tc_7, tc_8), 1)}
CASES.update(upload_cases.CASES)
CASES.update(format_cases.CASES)
OF_CASE = dict(edge_cases.OF_CASE, **upload_cases.OF_CASE)


def main(args):
    case = args[0] if args else ""
    if case not in CASES:
        print("FAIL %s: unknown case, use one of %s" % (case or "?", " ".join(CASES)))
        return 1
    try:
        if case == "TC_S1_6" and args[1:] == ["--show-default-folder"]:
            print(default_folder())
            return 0
        CASES[case]()
        for test in OF_CASE.get(case, ()):
            try:
                test(h.fresh(case, "edge", test.__name__))
            except h.Failed as e:
                raise h.Failed("%s: %s" % (test.__name__, e))
            print("ok " + test.__name__)
    except h.Failed as e:
        why = str(e)
    except Exception as e:  # the last line must always be PASS or FAIL
        traceback.print_exc()
        sys.stderr.flush()
        why = "%s: %s" % (type(e).__name__, e)
    else:
        print("PASS " + case)
        return 0
    print("FAIL %s: %s" % (case, " ".join(why.split())))
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
