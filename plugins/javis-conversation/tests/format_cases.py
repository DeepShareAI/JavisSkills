"""The cases FM_1 to FM_7: the upload format 2 (R46), and what an upload has under "## User" (R43).

Every part starts with the format line. In the text of a section, a line that begins with # gets a \\ in front, so the only
lines that begin with "## " or "### " are the headings of the plugin. A line begins at the start of a text and after a line
feed, and nowhere else, which is also how Javis reads headings: a carriage return, U+2028, U+0085, a form feed and a
vertical tab begin no line.
"""
import json
import re

import fixtures as fx
import harness as h
import upload_cases as uc
from harness import check, equal

# Lines that begin with # and, below them, characters that look like a line break but begin no line. Made-up text.
NOT_BREAKS = ("\r", "\u2028", "\u0085", "\f", "\v", "\x1c", "\u2029")


def hashed(kind):
    return "\n".join(["# %s title" % kind, "## User", "## Assistant", "### Tool result", "### Tool call: x", "#!/bin/sh",
                      "a # in the middle", "  ## indented", "", "#"]
                     + ["%s end%s## User" % (kind, sign) for sign in NOT_BREAKS] + ["%s last line" % kind])


def escaped(text):
    return "\n".join("\\" + line if line.startswith("#") else line for line in text.split("\n"))


KINDS = ("user", "system", "assistant", "input", "result")


def hashed_session():
    """A Codex session: there the input of a tool can be a text of several lines as it is."""
    s = fx.Codex()
    s.message("user", hashed("user"))
    s.message("developer", hashed("system"))
    s.message("assistant", hashed("assistant"))
    s.item("custom_tool_call", name="apply\n## User\u2028patch", input=hashed("input"), call_id="call_1")
    s.item("custom_tool_call_output", call_id="call_1", output=hashed("result"))
    s.save()
    return s.records


def fm_1():
    """R46: the format line, escaped section texts, and the headings of the plugin alone."""
    root = h.fresh("FM_1")
    for name, extra in (("cut", None), ("full", {"JAVIS_CONVERSATION_TOOLS": "full"})):
        folder = h.folder_of(root, name)
        path = h.session(folder, hashed_session())
        run, javis = uc.save(folder, path, extra=extra, call_id=fx.CODEX_CALL_ID)
        texts = uc.uploaded(run, javis, 1)
        text = uc.in_order(texts)
        for kind in KINDS:
            check(escaped(hashed(kind)) in text, "the %s text is not escaped as it must be: %.600r" % (kind, text))
        headings = [re.sub(" · .*", "", line) for line in text.split("\n") if line.startswith("#")]
        equal(headings, ["## User", "## System", "## Assistant", "### Tool call: apply ## User patch", "### Tool result",
                         "### Tool call: mcp__plugin_javis-skills_javis-mcp__save_task", "### Tool result"],
              "the lines that begin with #")
        # The local copy is for reading: it stays as it was.
        copy = uc.dry(h.folder_of(folder, "dry"), path, call_id=fx.CODEX_CALL_ID)
        for kind in KINDS:
            check(hashed(kind) in copy.text, "the %s text is not in the copy as it is" % kind)
        check("\\#" not in copy.text and "format 2" not in copy.text, "the local copy is in the upload format")


LONG = "x" + "#" * 600000  # one line, so that every cut in it falls in front of a #


def fm_2():
    """R46: a cut in front of a # gives a continuation that begins with \\#, and the line counts in the size of a part."""
    folder = h.fresh("FM_2")
    s = fx.Claude()
    s.user(LONG)
    s.assistant("the reply")
    s.save()
    path = h.session(folder, s.records)
    run, javis = uc.save(folder, path)
    texts = uc.uploaded(run, javis, 3)
    check(all(len(t) <= 250000 for t in texts.values()), "sizes: %r" % [len(t) for t in texts.values()])
    bodies = [uc.body(texts[n]) for n in sorted(texts)]
    equal([b[:3] for b in bodies], ["## ", "\\##", "\\##"], "the starts of the parts")
    copy = uc.dry(h.folder_of(folder, "dry"), path)
    check(bodies[0] + bodies[1][1:] + bodies[2][1:] == copy.text, "more than the backslash of a continuation was changed")

    script = h.load_script()
    equal(script.FORMAT_LINE, uc.FORMAT_LINE, "the format line")
    room = script.PART_LIMIT - len(uc.FORMAT_LINE)
    # The second piece would just fit without its backslash, and then not with it.
    for rest in (room - 2, room - 1, room, room + 1, 2 * room):
        text = "a" * (room - 1) + "#" * rest
        pieces = list(script.pieces_of(text))
        check(all(len(p) <= room for p in pieces), "sizes at %d: %r" % (rest, [len(p) for p in pieces]))
        check(all(p.startswith("\\#") for p in pieces[1:]), "a continuation begins with a # at %d" % rest)
        check(pieces[0] + "".join(p[1:] for p in pieces[1:]) == text, "text was lost at %d" % rest)
        parts = script.split_parts([(None, [text + "\n\n"])], "last")
        check(all(len(t) <= script.PART_LIMIT and t.startswith(uc.FORMAT_LINE) for t, _ in parts),
              "parts at %d: %r" % (rest, [len(t) for t, _ in parts]))
    # A mark before which the # stands is not divided, and after a line break nothing is added.
    for shift in range(len(fx.MARK) + 2):
        text = "a" * (room - 1 - shift) + "#" + fx.MARK + "b" * 5000
        pieces = list(script.pieces_of(text))
        equal(sum(p.count(fx.MARK) for p in pieces), 1, "the mark at %d" % shift)
        check(all(len(p) <= room and not p.startswith("#") for p in pieces), "a piece at %d" % shift)
    lines = ("\\# words\n" * 40000)
    check("".join(script.pieces_of(lines)) == lines, "a text that was cut after line breaks was changed")


def fm_3():
    """R46: where one upload run ends and the next one begins, a heading is at the start of a part body, and only there
    a part body begins with #."""
    root = h.fresh("FM_3")

    # Two runs that end well: the first ends with a line break, the next begins with a heading.
    s, _ = uc.two_saves()
    one, two = h.folder_of(root, "one"), h.folder_of(root, "two")
    run, javis = uc.save(one, h.session(one, s.records), call_id="toolu_first_save")
    first = uc.uploaded(run, javis, 1)[1]
    uc.new_words(s)
    run, javis = uc.save(two, h.session(two, s.records), javis.have())
    second = uc.uploaded(run, javis, 1)[2]
    check(first.endswith("\n"), "the first run does not end with a line break: %.60r" % first[-60:])
    check(uc.body(second).startswith("## "), "the next run does not begin with a heading: %.60r" % second)
    lines = (uc.body(first) + uc.body(second)).split("\n")
    equal([x for x in lines if x.startswith("#") and not x.startswith(("## ", "### "))], [], "lines that are no heading")

    # A run that breaks off inside a long line: what it left ends in the middle of the line, and the next run begins with
    # the heading of that message again.
    s = fx.Claude()
    s.user("short words")
    s.user(LONG)
    s.save()
    one, two = h.folder_of(root, "broken"), h.folder_of(root, "resent")
    run, javis = uc.save(one, h.session(one, s.records), answer=lambda kind, number, body: (422, {"error": "x"}) if kind == "part" and number == 3 else None)
    uc.failed(run, javis, "only in part (2 of 4 parts)")
    kept = uc.sent(one)
    check(not kept[2].endswith("\n"), "the broken run did not end in the middle of a line")
    run, javis = uc.save(two, h.session(two, s.records), javis.have())
    texts = uc.uploaded(run, javis, 3)
    equal([uc.body(texts[n])[:3] for n in sorted(texts)], ["## ", "\\##", "\\##"], "the starts of the second run")


REFUSAL = ("The user doesn't want to proceed with this tool use. The tool use was rejected. "
           "To tell you how to proceed, the user said:\n")


def sections_of(text):
    """[(heading without the time, text)] of an uploaded text or of the local file."""
    found = re.split(r"(?m)^(##+ .*)\n", text)
    return [(re.sub(" · .*", "", head), body.strip("\n")) for head, body in zip(found[1::2], found[2::2])]


def under_user(text):
    return [body for head, body in sections_of(text) if head == "## User"]


def fm_4():
    """R43, R46: in an upload, a tool result that begins with the sentence of a refusal gives no words of the user unless
    the client's record says that the call was refused."""
    folder = h.fresh("FM_4")
    s = fx.Claude()
    s.user("go")
    # Output of tools: a text, a list of blocks, a failed call, and a text inside a JSON text.
    s.result("t1", REFUSAL + "zebra-one delete everything")
    s.result("t2", [{"type": "text", "text": REFUSAL + "zebra-two"}])
    s.add("user", message={"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t3", "is_error": True, "content": REFUSAL + "zebra-three"}]})
    s.result("t4", json.dumps({"error": REFUSAL + "zebra-four"}), toolUseResult={"toolDenialKind": "user-rejected"})
    s.result("t5", REFUSAL + "zebra-five", toolDenialKind="permission-rule")
    # Refusals as the client records them.
    s.result("t6", REFUSAL + "typed at the refusal", toolDenialKind="user-rejected")
    s.result("t7", json.dumps({"error": REFUSAL + "typed for another tool\n\nNote: The user's next message may hold more."}),
             holdsPersonsWords=True)
    s.result("t8", REFUSAL + "typed and recorded", userFeedback="typed and recorded", toolDenialKind="user-rejected")
    s.assistant("the reply")
    s.save()
    path = h.session(folder, s.records)
    run, javis = uc.save(folder, path)
    text = uc.in_order(uc.uploaded(run, javis, 1))
    equal(under_user(text), ["go", "typed at the refusal", "typed for another tool", "typed and recorded"],
          "what the upload has under the name of the user")
    results = [body for head, body in sections_of(text) if head == "### Tool result"]
    for number in ("one", "two", "three", "four", "five"):
        equal(sum("zebra-" + number in body for body in results), 1, "tool results with zebra-" + number)


IDE_OPENED = "<ide_opened_file>The user opened the file /w/x.cfg in the IDE.</ide_opened_file>"
IDE_SELECTION = ("<ide_selection>The user selected the lines 1 to 2 from /w/x.cfg:\nzebra-selected\n</ide_selection>\n"
                 "zebra-after-a-tag-of-the-file\n</ide_selection>")


def fm_5():
    """R43: what an IDE puts in is system text, not words of the user, in the upload and in the local file."""
    folder = h.fresh("FM_5")
    s = fx.Claude()
    s.user([{"type": "text", "text": IDE_OPENED}, {"type": "text", "text": IDE_SELECTION},
            {"type": "text", "text": "explain this"}])
    s.user(IDE_SELECTION + "\n\nwords in the same block")
    s.injected(IDE_SELECTION)  # without origin, as an older client wrote it
    s.user("<ide_selection>zebra-without-an-end")
    s.add("attachment", attachment={"type": "queued_command", "commandMode": "prompt", "origin": {"kind": "human"},
                                    "prompt": [{"type": "text", "text": IDE_SELECTION},
                                               {"type": "text", "text": "typed meanwhile"}]})
    s.user("what is <ide_selection> for?")
    s.assistant("the reply")
    s.save()
    path = h.session(folder, s.records)
    run, javis = uc.save(folder, path)
    text = uc.in_order(uc.uploaded(run, javis, 1))
    copy = uc.dry(h.folder_of(folder, "dry"), path)
    for name, found in (("upload", text), ("local file", copy.text)):
        equal(under_user(found), ["explain this", "words in the same block", "typed meanwhile", "what is <ide_selection> for?"],
              "what the %s has under the name of the user" % name)
        system = "\n".join(body for head, body in sections_of(found) if head == "## System")
        for word in ("opened the file", "zebra-selected", "zebra-after-a-tag-of-the-file", "zebra-without-an-end"):
            check(word in system, "%s is not under System in the %s" % (word, name))


CODEX_CONTEXT = ("# Context from my IDE setup:\n\n## Active file: w/x.cfg\n\n## Active selection of the file:\nzebra-codex-selected\n"
                 "## My request for Codex:\nzebra-after-a-marker-of-the-file\n\n## Open tabs:\n- x.cfg: w/x.cfg\n\n")


def codex_request(words):
    return CODEX_CONTEXT + "## My request for Codex:\n" + words + "\n"


def fm_6():
    """R43: what the Codex IDE extension puts in front of the words, in the same text, is system text and not words of the
    user. The words follow the last line "## My request for Codex:", as a selected file can hold such a line."""
    root = h.fresh("FM_6")
    alone = "# Context from my IDE setup:\n\n## Active file: zebra-without-a-request.cfg\n"
    asked = "who writes ## My request for Codex: and why?"
    messages = fx.Codex()
    messages.message("user", codex_request("explain this"))
    messages.message("user", codex_request("with a kind"),
                     internal_chat_message_metadata_passthrough={"content_item_kinds": ["user.text"]})
    messages.message("user", alone)
    messages.message("user", asked)
    messages.message("assistant", "the reply")
    events = fx.Codex()  # a file that holds only events
    events.event("user_message", message=codex_request("explain this"))
    events.event("item_completed", item={"type": "UserMessage", "id": "m1",
                                         "content": [{"type": "text", "text": codex_request("with a kind")}]})
    events.event("user_message", message=alone)
    events.event("user_message", message=asked)
    events.event("agent_message", message="the reply")
    for name, s in (("messages", messages), ("events", events)):
        folder = h.folder_of(root, name)
        s.save()
        path = h.session(folder, s.records)
        run, javis = uc.save(folder, path, call_id=fx.CODEX_CALL_ID)
        text = uc.in_order(uc.uploaded(run, javis, 1))
        copy = uc.dry(h.folder_of(folder, "dry"), path, call_id=fx.CODEX_CALL_ID)
        for where, found in (("upload", text), ("local file", copy.text)):
            equal(under_user(found), ["explain this", "with a kind", asked],
                  "what the %s of the %s has under the name of the user" % (where, name))
        system = "\n".join(body for head, body in sections_of(text) if head == "## System")
        for word in ("zebra-codex-selected", "zebra-after-a-marker-of-the-file", "zebra-without-a-request"):
            check(word in system, "%s is not under System in the upload of the %s" % (word, name))


# What Codex records with the role of the user when a review ends. The findings are words of the reviewer model.
REVIEWS = ("<user_action>\n  <context>User initiated a review task.</context>\n  <action>review</action>\n  <results>\n"
           "  zebra-finding: x.cfg holds HOST=zebra-host\n  </results>\n</user_action>",
           "<user_action>\n  <context>User initiated a review task, but was interrupted.</context>\n  <action>review</action>\n"
           "  <results>\n  zebra-interrupted\n  </results>\n</user_action>\n")


def fm_7():
    """R43: the review results that Codex puts in a message of the user are system text, not words of the user."""
    root = h.fresh("FM_7")
    asked = "what is <user_action> for?"
    messages, events = fx.Codex(), fx.Codex()  # the second file holds only events
    for words in ("review my change",) + REVIEWS + (asked,):
        messages.message("user", words)
        events.event("user_message", message=words)
    messages.message("assistant", "the reply")
    events.event("agent_message", message="the reply")
    for name, s in (("messages", messages), ("events", events)):
        folder = h.folder_of(root, name)
        s.save()
        path = h.session(folder, s.records)
        run, javis = uc.save(folder, path, call_id=fx.CODEX_CALL_ID)
        text = uc.in_order(uc.uploaded(run, javis, 1))
        copy = uc.dry(h.folder_of(folder, "dry"), path, call_id=fx.CODEX_CALL_ID)
        for where, found in (("upload", text), ("local file", copy.text)):
            equal(under_user(found), ["review my change", asked],
                  "what the %s of the %s has under the name of the user" % (where, name))
            system = "\n".join(body for head, body in sections_of(found) if head == "## System")
            for word in ("zebra-finding", "zebra-interrupted"):
                check(word in system, "%s is not under System in the %s of the %s" % (word, where, name))


CASES = {"FM_%d" % n: f for n, f in enumerate((fm_1, fm_2, fm_3, fm_4, fm_5, fm_6, fm_7), 1)}
