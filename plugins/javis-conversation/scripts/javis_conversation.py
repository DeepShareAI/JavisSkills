"""Uploads a Claude Code or Codex session to the Javis task that was just saved, or writes a readable copy to a local file.

As a hook (PostToolUse of the Javis save_task) it reads the hook input on stdin, waits until the
session file holds that call, and makes a readable text of the session with secret-like values masked.
When the reply of this save offers an upload (conversation_upload with a ticket) and the server has javis in its
name, what is new since the last upload goes to Javis, to the one address below, and no file is written. Else, and always with
JAVIS_CONVERSATION_DRY_RUN=1, it writes conversation-<client>-<session>.md and sends nothing. An upload is in format 2: see
FORMAT_LINE. By hand:

    javis-conversation --file <session file> --out <folder>     (sends nothing)

It always ends with exit 0 and one line of JSON for the assistant, also when it could do nothing.

Settings (environment variables, or the same names in settings.json in the plugin's data folder; the environment comes first,
and the --file mode reads no settings.json):
  JAVIS_CONVERSATION_OUT           folder to write to (else the plugin's data folder); an absolute path or ~ in settings.json
  JAVIS_CONVERSATION_TOOLS=full    do not cut tool inputs, tool results and system texts
  JAVIS_CONVERSATION_DEBUG=1       also write hook-input.json (masked), timing.txt and result.json
  JAVIS_CONVERSATION_DRY_RUN=1     never send: write the whole session to the local file, also when Javis offers an upload
  JAVIS_CONVERSATION_WAIT_SECONDS  longest wait for the session file (10), at most half of the time limit
  JAVIS_CONVERSATION_TIME_LIMIT    longest run as a hook, in seconds (50), the upload included

Standard library only, Python 3.9 or newer. The session formats are internal to
the clients and can change; what is not recognised is left out, or nothing is written or uploaded.
"""
import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata

LIMIT = 2000  # characters kept of a tool text or system text
MARK = "[removed: looked like a secret]"
MAX_UNPACKED = 2 * 1024 ** 3
UNPACK_SECONDS = 40  # longest run of a program that unpacks
MAX_LINE = 64 * 1024 ** 2  # a longer line is no message, and as JSON it could take all memory
MAX_PARTS = 2000000  # nor is a line with more objects, lists and fields: each takes far more memory than its text
NAME = "Javis conversation copy (javis-conversation)"
STARTED = time.monotonic()

USER, ASSISTANT, CALL, RESULT, SYSTEM = "## User", "## Assistant", "### Tool call: ", "### Tool result", "## System"


class Stop(Exception):
    """Ends the run. The text is the reason for the one line; it never holds words of a file."""


class Unrecognised(Stop):
    """The session file has a format that this script does not know."""

    def __init__(self, source):
        super().__init__("the session format was not recognised")
        self.source = source


class NotASave(Stop):
    """The reply is not that of a Javis save. Only the assistant is told: the user is shown no line."""


class TooSlow(Stop):
    """The time limit has ended the run."""


class Stopped(Stop):
    """A signal has ended the run."""


# --- Secrets -------------------------------------------------------------------------------------
# Every pattern must stay linear on millions of characters: bounded repeats, or an unbounded repeat
# that nothing can fail after. Tool texts are JSON, so a quote can have backslashes before it and a
# value can follow an escape such as \n.

# A terminal colour code, as it is or escaped, and an opening quote, also escaped.
_COLOUR = r"(?:\x1b|\\{1,8}(?:u001[bB]|x1[bB]|033|e))\[[0-9;]{0,20}[mK]"
_QUOTE = r"(?:\\{0,8}[\"'\x60]|\\{1,8}u002[27]|&quot;|&#3[49];)"
_GAP = r"(?:\s|\\{1,8}[nrt]|" + _COLOUR + r"){0,6}"
_COLON = r"(?::(?!:)|\uff1a|\\{1,8}u(?:003[aA]|[fF][fF]1[aA])|%3[aA](?!%3[aA]))"  # not the :: of a test id or a C++ name
_EQUALS = r"(?:={1,3}|\uff1d|\\{1,8}u003[dD]|%3[dD]|&#61;)"
_MARK = re.escape(MARK)
# For use in [...]: Chinese, Japanese and Korean letters and the full-width signs. There can be no space between a value and the
# words after it, so a value without quotes ends there.
_CJK_SIGNS = r"\u3001-\u3004\u3008-\u3020\uff01-\uff0f\uff1a-\uff20\uff3b-\uff40\uff5b-\uff65"
_CJK_LETTERS = (r"\u1100-\u11ff\u3005-\u3007\u3021-\u303f\u3040-\u318f\u31a0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\ua960-\ua97f\uac00-\ud7ff"
                r"\uf900-\ufaff\uff66-\uffdc\U00020000-\U0003ffff")
_CJK = _CJK_SIGNS + _CJK_LETTERS


def _starts(prefix):
    """prefix, not in the middle of a word; an escaped line break, a colour code or %3D is not a word."""
    before = [r"(?<![A-Za-z0-9]%s)", r"(?<=\\[nrtbf]%s)", r"(?<=\\u00[0-9a-fA-F]{2}%s)", r"(?<=%%[0-9a-fA-F]{2}%s)"]
    before += [r"(?<=\[[0-9;]{" + str(n) + r"}[mK]%s)" for n in range(21)]
    return prefix + "(?:" + "|".join(b % prefix for b in before) + ")"


# (a text that each such key holds, the pattern): the plain search first, because it is much faster.
KNOWN_KEYS = [(words.split(), re.compile(p)) for words, p in (
    ("AKIA ASIA", r"(?:AKIA|ASIA)[0-9A-Z]{16}"),
    ("ghp_ gho_ ghu_ ghs_ ghr_", r"gh[pousr]_[A-Za-z0-9]{20,}"),
    ("github_pat_", r"github_pat_[A-Za-z0-9_]{20,}"),
    ("glpat- glrt- gldt- glcbt- glptt- glsoat- glagent-", r"gl(?:pat|rt|dt|cbt|ptt|soat|agent)-[A-Za-z0-9_-]{16,}"),
    ("xox", r"xox[a-z]-[A-Za-z0-9-]{10,}"),
    ("xapp-", r"xapp-[A-Za-z0-9-]{20,}"),
    ("AIza", r"AIza[0-9A-Za-z_-]{30,}"),
    ("k_live_ k_test_", r"[rs]k_(?:live|test)_[A-Za-z0-9]{16,}"),
    ("whsec_", r"whsec_[A-Za-z0-9+/=]{20,}"),
    ("npm_", r"npm_[A-Za-z0-9]{36,}"),
    ("hf_", r"hf_[A-Za-z0-9]{30,}"),
    ("SG.", r"SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"),
    ("GOCSPX-", r"GOCSPX-[A-Za-z0-9_-]{20,}"),
    ("ya29.", r"ya29\.[A-Za-z0-9_-]{20,}"),
    ("_v1_", r"do[opr]_v1_[a-f0-9]{32,}"),
    ("hooks.slack.com", r"hooks\.slack\.com\\{0,8}/(?:services|workflows)(?:\\{0,8}/[A-Za-z0-9_-]{1,100}){2,6}"),
    (":AA", r"(?<![0-9])[0-9]{8,10}:AA[A-Za-z0-9_-]{33}(?![A-Za-z0-9_-])"),
    ("AQ.", _starts(r"AQ\.") + r"[A-Za-z0-9_-]{30,}"),
    ("shpat_ shpca_ shppa_ shpss_", r"shp(?:at|ca|pa|ss)_[a-fA-F0-9]{32}"),
    ("pypi-Ag", r"pypi-Ag[A-Za-z0-9_-]{30,}"),
    ("dckr_", r"dckr_[po]at_[A-Za-z0-9_-]{20,}"),
    ("ATATT3x ATCTT3x", r"AT(?:A|C)TT3x[A-Za-z0-9_=-]{20,}"),
    ("hvs. hvb. hvr.", _starts(r"hv[sbr]\.") + r"[A-Za-z0-9_-]{20,}"),
    ("ntn_", _starts("ntn_") + r"[A-Za-z0-9]{30,}"),
    ("lin_", r"lin_(?:api|oauth)_[A-Za-z0-9]{30,}"),
    ("gsk_", _starts("gsk_") + r"[A-Za-z0-9]{30,}"),
    ("xai-", _starts("xai-") + r"[A-Za-z0-9]{40,}"),
    ("sb_secret_", r"sb_secret_[A-Za-z0-9_-]{20,}"),
    ("dapi", _starts("dapi") + r"[a-f0-9]{32}"),
    ("PMAK-", r"PMAK-[a-f0-9]{24}-[a-f0-9]{34}"),
    ("pplx-", _starts("pplx-") + r"[A-Za-z0-9]{40,}"),
    ("r8_", _starts("r8_") + r"[A-Za-z0-9]{30,}"),
    ("figd_", _starts("figd_") + r"[A-Za-z0-9_-]{30,}"),
    ("glsa_", _starts("glsa_") + r"[A-Za-z0-9]{30,}_[a-f0-9]{8}"),
    ("sntrys_ sntryu_", r"sntry[su]_[A-Za-z0-9+/=_-]{30,}"),
    ("tskey-", r"tskey-[a-z]{2,10}-[A-Za-z0-9-]{16,}"),
    ("dp.", _starts(r"dp\.(?:pt|st|ct|sa)\.") + r"[A-Za-z0-9_.-]{30,}"),
    ("discord", r"discord(?:app)?\.com\\{0,8}/api(?:\\{0,8}/v[0-9]{1,2})?\\{0,8}/webhooks\\{0,8}/[0-9]{5,25}\\{0,8}/[A-Za-z0-9_-]{20,}"),
)]
# The part in brackets can be missing, so that a long run of eyJeyJ... is read once and not again and again.
# An encrypted one has five parts, and the second can be empty.
JWT = re.compile(r"eyJ[A-Za-z0-9_-]{8,}(\.[A-Za-z0-9_-]*\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}|"
                 r"\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*)?")
JWT_CHARACTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-."
JWT_RUN = re.compile(r"[A-Za-z0-9_.-]*")
SK_KEY = re.compile(_starts("sk-") + r"([A-Za-z0-9_-]{16,})")
BEARER = re.compile(r"([Bb](?:earer|EARER)(?:\s+(?!\s)|(?=[\"'\x60\\+=:,\[%&\x1b]))(?:" + _QUOTE + "|" + _COLOUR + r"|[\s+=:,\[]|%20|" +
                    r"%3[aAdD]|\\{1,8}(?:[nrt]|u003[aAdD])){0,60})"
                    r"(?![+=]{0,60}[Bb](?:earer|EARER)(?:[\s\"'\x60:=+,\[\\]|%20))([A-Za-z0-9._~+/=-]+)")  # Bearer Bearer ...

# A name for a secret, then what stands between it and the value. pass and pwd are also plain words.
_LOOSE = r"passw(?:or)?ds?|passphrase|(?<![A-Za-z])pwd|(?<=_)pass"
_STRICT = r"tokens?|tickets?|secrets?|credentials?|(?:api|access|private|secret|encryption|signing|auth|master)[ _-]?keys?"
# OPENAI_KEY and the like, and GITHUB_TOKEN_READONLY: a name of any words, so the value must look random.
_KEYS = (r"(?P<key>(?<![a-z0-9])(?!(?:public|primary|foreign|cache|sort|partition|object|idempotency|routing|unique|group|"
         r"index|row)[_-])[a-z0-9]{2,20}[_-]key|(?:account|session|storage)key)")
_PLAIN_TAIL = (r"(?:pass|pwd|token|secret|ticket)|(?:key|names?|types?|counts?|files?|path|dir|ur[li]|arn|endpoint|header|field|"
               r"expiry|expires|expiration|ttl|limit|length|len|size|usage|version)(?![a-z0-9])")
_TAIL = (r"(?:[_-]?(?:key|value|base|prod|production|staging|stage|dev|test|live|old|new|v?[0-9]{1,3})){0,3}"
         r"(?P<wide>(?:[_-](?!" + _PLAIN_TAIL + r")[a-z0-9]{1,24}){1,4})?")
_NAMES = r"(?:(?P<name>" + _LOOSE + r"|(?<![A-Za-z])pass(?=\\{0,8}[\"'=])|" + _STRICT + ")|" + _KEYS + ")" + _TAIL
# After the name: its quote, the bracket of x["name"], Markdown stars. After the sign: Markdown stars, the end of an
# HTML tag, the | of a YAML block or a YAML tag.
_IS = ("(?:" + _QUOTE + r")?(?:\s?\])?(?:[*_]{1,3})?" + _GAP + r"(?::=|=>|" + _EQUALS + "|" + _COLON + r")(?:[*_]{1,3}(?=\s))?"
       r"(?:</(?:b|strong|em|i|code|label|span|dt|th|td)>)?" + _GAP +
       r"(?:(?:[|>][+-]?(?=\s|\\{1,8}[nr])|!{1,2}[a-z]{1,10}(?=\s))" + _GAP + ")?")
_TYPED_IS = _GAP + r":\s{0,4}[A-Za-z_][A-Za-z_.\[\]| ]{0,40}\s=\s{1,4}"  # token: str = "..."
_FIELD_IS = "(?:" + _QUOTE + r")?(?:[,\s]|\\{1,8}[nrt]){1,40}(?:" + _QUOTE + ")?value" + _IS  # name: TOKEN, value: ...
_VALUE_IS = r"(?:(?:\{" + _GAP + ")?(?:" + _QUOTE + ")?value" + _IS + ")?"  # token: {value: ...}
# <token>...</token>, also escaped; without the end tag <token> only stands for a value.
_END_TAG = r"(?:<\\{0,8}/|&lt;/|\\{1,8}u003c\\{0,8}/)"
_IN_TAG = ("(?:" + _QUOTE + r"|\s[^<>]{0,100})?(?:>|&gt;|\\{1,8}u003e)(?:<!\[CDATA\[)?" + _GAP +
           "(?=(?:(?!" + _END_TAG + r")[^<]){1,500}(?:" + _END_TAG + r"|\]\]>))")
_OPEN = "(?:(?P<quote>" + _QUOTE + ")|[" + _CJK_SIGNS + "]{1,3}(?=[!-~]))?"
NEXT_ITEM = re.compile(_QUOTE + r"\s{0,40},\s{0,40}(?P<quote>" + _QUOTE + ")")  # in a list of quoted values
_NEXT = r"(?:" + _QUOTE + r"\s{0,4},\s{0,4}|[\s=]{1,4})"  # from a flag to its value, also in a JSON list
# Names of a secret in Chinese, Japanese and Korean, and the English name that has the same rules.
CJK_NAMES = {"密码": "password", "密碼": "password", "口令": "password", "パスワード": "password", "暗証番号": "password", "비밀번호": "password",
             "令牌": "token", "トークン": "token", "토큰": "token", "密钥": "secret", "密鑰": "secret", "金鑰": "secret", "私钥": "secret", "凭证": "secret"}
# Between two words of a .netrc file: also escaped, and with the line numbers of a tool that shows a file.
_SPACE = r"(?:(?:\n|\\{1,8}n) {0,8}[0-9]{1,6}(?:\t|\\{1,8}t|" + chr(0x2192) + r")|\s|\\{1,8}[nrt]){1,8}"
_WORD_START = r"(?:(?<![a-z])|(?<=\\[nrt]))"
_HOST = "machine" + _SPACE + r"(?:localhost|[a-z0-9-]{1,60}\.[^\s\"'\\]{1,100})" + _SPACE
_FIELDS = "(?:(?:login|account)" + _SPACE + r"[^\s\"'\\]{1,100}" + _SPACE + "){1,2}"
_THEN_FIELD = "(?=passw(?:or)?d" + _SPACE + r"[^\s\"'\\]{1,200}" + _SPACE + "(?:login|account)" + _SPACE + ")"
_NETRC = (_WORD_START + "(?:(?P<netrc>(?:" + _HOST + "|default" + _SPACE + ")" + _FIELDS + "|" + _HOST + _THEN_FIELD + ")|" +
          _FIELDS + "|" + _HOST + "|default" + _SPACE + _THEN_FIELD + ")(?P<name>passw(?:or)?d)" + _SPACE)
_OPTION_START = r"(?:(?<![\w-])|(?<=\\[nrt]))"  # also at the start of a line in JSON
# (texts of which one must be there, the pattern)
PLACES = [(needed.split("|"), re.compile(p, re.I)) for needed, p in (
    ("", _NAMES + "(?:" + _TYPED_IS + "|" + _IS + _VALUE_IS + "|" + _FIELD_IS + "|" + _IN_TAG + r")(?P<list>\[" + _GAP + ")?" + _OPEN),
    ("--", r"(?P<option>--)(?:[a-z0-9]{1,20}-){0,4}" + _NAMES + _NEXT + _GAP + _OPEN),
    ("-u", _OPTION_START + "(?:(?:-u|--user|--proxy-user)" + _NEXT + "|(?P<joined>-u))" + _OPEN + r"[^\s:\"'\\/]{1,100}:"),  # curl -u name:...
    ("|".join(CJK_NAMES), "(?P<name>" + "|".join(CJK_NAMES) + ")" + _IS + _OPEN),
    # token: {type: ..., value: ...}: a pass of its own, because the first pass must also look at the fields before the value
    ("value", _NAMES + _IS + r"\{[^{}]{0,200}?(?<![a-z0-9_])(?:" + _QUOTE + ")?value" + _IS + _OPEN),
    (",", _QUOTE + "[a-z0-9_.-]{0,40}?" + _NAMES + "(?P<pair>" + _QUOTE + r"\s{0,4},\s{0,4})(?P<quote>" + _QUOTE + ")"),  # ("API_TOKEN", "...")
    ("auth", "(?<![a-z0-9])(?P<name>_?auth)" + _IS + _OPEN),  # .docker/config.json and .npmrc
    ("login|machine", _NETRC + _OPEN),
    # aws configure set aws_secret_access_key ..., npm config set _auth ..., setx API_TOKEN ...
    ("set |setx |config ", r"(?<![a-z])(?:setx?|config)[ \t]{1,4}(?:--?[a-z-]{1,20}[ \t]{1,4}){0,3}[^\s=\"']{0,100}?(?:" + _NAMES +
     r"|(?P<auth>_auth))[ \t]{1,4}(?:(?:-b|--body|--value)[ \t]{1,4})?" + _OPEN),
    # mysql -p..., docker login -p ..., sshpass -p ..., redis-cli -a ...
    ("mysql|mariadb|sshpass|redis-cli|login", _OPTION_START + "(?P<flag>-p|-a)(?P<gap>" + _NEXT + ")?" + _OPEN + r"(?!\s)"),
)]
PLACE_WORDS = ("token", "ticket", "secret", "pass", "pwd", "key", "-u", "credential", "auth", "mysql", "mariadb", "redis-cli", "login", "machine", *CJK_NAMES)
# A value without quotes that has Chinese, Japanese or Korean letters before it, or one or two of them inside it.
_ASCII = r"[^\s\"'\\,;&<>(){}\[\]|\x60\x1b" + _CJK + "]{1,40}"
CJK_BEFORE = re.compile("[" + _CJK + "]{1,12}(?=[!-~])")
CJK_INSIDE = re.compile("(" + _ASCII + ")[" + _CJK_LETTERS + "]{1,2}(" + _ASCII + ")(?![" + _CJK_LETTERS + "])")
CJK_LETTER = re.compile("[" + _CJK_LETTERS + "]")
# $NAME, a name in brackets, $(command), %NAME%, <your-token>: they stand for a value and are none.
_BRACKETS = r"\$\{[^{}\s]{1,100}\}|\$\([^()\s]{1,100}\)|\{\{\s?[^{}]{1,100}\}\}|\{[^{}\s]{1,100}\}"
_VARIABLE = (_BRACKETS + r"|\$(?:[A-Z_][A-Z0-9_]{0,100}|[a-z_][a-z0-9_]{0,100})(?![A-Za-z0-9])|"
             r"%[A-Za-z_][A-Za-z0-9_]{0,100}%")
_YOUR = r"<[^<>\s/]{1,100}>"
VARIABLE_IN_BRACKETS, VARIABLE = re.compile(r"\$?(?:" + _BRACKETS + ")"), re.compile(r"\$?(?:" + _VARIABLE + "|" + _YOUR + ")")
# Where a value without quotes ends. A password goes on after , ; and & unless a new pair starts there.
_PLAIN = (_MARK + r"|[^\s\"'\\,;&<>(){}\[\]|\x60\x1b" + _CJK + "]+"
          r"|\\{1,8}(?![\\nrtbfu\"'\x60]|(?:x1b|033|e)\[)|\\{1,8}u00(?!0|1|2[0267]|3[bce])[0-9a-f]{2}")
_PAIR = r"[a-z_][a-z_.-]{0,30}[0-9]?"
# It also goes on after a bracket or a quote inside it, but not into an HTML tag.
_INSIDE = (r"(?:(?!</?[a-z][a-z0-9]{0,15}[\s/>])[(){}\[\]<>|]){1,3}(?=[^\s\"'\\,;&<>(){}\[\]|\x60\x1b/" + _CJK + "])|"
           r"[\"'\x60](?=[a-z0-9])")
PLAIN_VALUE = {
    False: re.compile("(?:" + _PLAIN + ")*", re.I),
    True: re.compile("(?:" + _YOUR + ")?(?:" + _VARIABLE + "|" + _PLAIN + "|" + _INSIDE +
                     r"|(?:&|\\{1,8}u0026)(?!\Z|[\s&\"'\\#" + _CJK + r"]|(?:amp|quot|lt|gt|#[0-9]+);|" + _PAIR + r"=(?!=))|[,;](?!\Z|[\s\"'\\,;)\]}" + _CJK + "]|" + _PAIR + r"\s?[:=]))*", re.I)}
AUTHORIZATION = re.compile(r"(authorization(?:" + _IS + "|" + _FIELD_IS + "|" + _QUOTE + r"\s{0,4},\s{0,4}(?=" + _QUOTE + r"))(?:\[" +
                           _GAP + ")?(?:" + _QUOTE + ")?" + _GAP + r"(?:\+|%20)?(?:[a-z]{1,20}(?:-(?:[a-z]{1,20}|v[0-9])){0,3}(?:\s|\+|%20){1,4}){0,3})"
                           r"([A-Za-z0-9._~+/=-]+)", re.I)
_AUTHORITY = r"(:\\{0,8}/\\{0,8}/)([^\s/:@\"'\\]{0,200})"
_ADDRESS_AS_USER = r"(:\\{0,8}/\\{0,8}/)([^\s/:@\"'\\]{1,200}@[^\s/:@\"'\\]{1,200})"  # bob@x.com:password@host
URL_LOGIN = re.compile(_AUTHORITY + r"(?::([^\s/?#\"'\\]{1,200}))?(?=@)")
URL_EMAIL_LOGIN = re.compile(_ADDRESS_AS_USER + r":([^\s/?#\"'\\]{1,200})(?=@)")
URL_SLASH = re.compile(_AUTHORITY + r":((?![0-9]{1,5}\\{0,8}/)[^\s\"']{8,200})(?=@)")
# user:password@tcp(host:3306)/db, as Go programs write it. Without the protocol or the host it can also be something else.
DSN_HOST = re.compile(r"@(?:(?:tcp|udp|unix)[46]?\(|(?P<short>\([^()\s\"']{0,200}\)\\{0,8}/|\\{0,8}/(?=[a-z_])))", re.I)
# The values in a Cookie or Set-Cookie header, and the cookies of a session wherever they stand.
COOKIE = re.compile(r"((?:cookie(?:" + _IS + "|" + _FIELD_IS + "|" + _QUOTE + r"\s{0,4},\s{0,4}(?=" + _QUOTE + r"))|--cookie[\s=]{1,4}|"
                    r"(?P<short>(?<![\w-])-b\s{0,4}))(?:\[" + _GAP + ")?(?:" + _QUOTE + r")?)([^\s=;,\"'\\]{1,100}=[^\r\n\"'\\]{1,8000})", re.I)
COOKIE_PAIR = re.compile(r"([^\s=;,]{1,100}=)([^\s;," + _CJK + "]+)")
SESSION_COOKIE = re.compile(r"((?:JSESSIONID|PHPSESSID|ASP\.NET_SessionId|connect\.sid|laravel_session)=)([^\s;,\"'\\&" + _CJK + "]+)", re.I)
SECRET_NAME = re.compile("(?:" + _NAMES + r"|(?<![A-Za-z])pass|authorization|(?<![a-z0-9])_?auth|" + "|".join(CJK_NAMES) + r")\Z", re.I)
KEY_BEGIN = re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----")
KEY_END = re.compile(r"-----END [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----")
# Before a line of a key: line breaks, also escaped, quotes, line numbers, colours, the marks of a diff, a comment or a
# box, and the file name that grep prints. After BEGIN there can be some header lines.
_ARROW = chr(0x2192)
_BARS = chr(0x2502) + chr(0x2503)
_KEY_PREFIX = (r"(?:(?:\n|\\{1,8}n)[^\s:\"'\\]{1,200}[:-](?:[0-9]{1,7}[:-])?)?(?:\s|\\{1,8}(?:[nrt]|u2192|u250[23])|\\{0,8}[\"'\x60]|" +
               _COLOUR + "|[0-9]{1,7}(?=[\\s:|" + _ARROW + _BARS + r"\\-])|[+|:>#*,." + _ARROW + _BARS + "-]){0,80}")
KEY_LINE = re.compile(_KEY_PREFIX + "([A-Za-z0-9+/=]{20,})")
KEY_HEADER = re.compile(_KEY_PREFIX + r"(?P<name>(?P<known>Proc-Type|DEK-Info|Version|Comment):|[A-Za-z][A-Za-z-]{1,30}: )"
                        r"[^\n\\]{0,120}(?=[\n\\]|\Z)")
LINE_BREAK = re.compile(r"\n|\\n")
# Between two key markers: a line of a key, also a short last one, and what shows that somebody wrote words there: two
# words in a row or a letter that is not ASCII. Without a line of a key before it, one word is enough.
KEY_PART = re.compile(r"(\\{1,8}[nrt])?([A-Za-z0-9+/=]{20,}|(?<![A-Za-z0-9+/=])[A-Za-z0-9+/=]{4,19}"
                      r"(?=(?:(?:\s|\\{1,8}[nrt]){0,8}|[ \t]{0,8}(?:\n|\\{1,8}n)[^\n]{0,60})-----END ))")
WORD = r"(?<![A-Za-z0-9+/=\\])[A-Za-z][a-z]{1,18}(?![A-Za-z0-9+/=])"
ONE_WORD = re.compile(WORD + r"|(?![\x00-\x7f])[^\W\d_]")
TWO_WORDS = re.compile(WORD + r"[,.;:!?]?[ ]{1,4}(?=" + WORD + r")|(?![\x00-\x7f])[^\W\d_]")
UPLOAD_TICKET = re.compile(r"conversation_upload" + _IS + r"\{[\s\S]{0,600}?ticket" + _IS + _QUOTE + r"([^\s\"'\\]{8,})")
LONE_SURROGATE = re.compile("[%s-%s]" % (chr(0xD800), chr(0xDFFF)))
ADDRESS = re.compile(r"[a-z][a-z0-9+.-]{2,20}:\\{0,8}/\\{0,8}/", re.I)


# Letters as in words and names, with digits in one place at most: ed25519, project2, Login2Page, b64decode.
_LETTERS = r"[a-z]*(?:[A-Z]{1,8}[a-z]+)*[A-Z]{0,8}"
NAME_PIECE = re.compile(_LETTERS + "(?:[0-9]{1,8}" + _LETTERS + ")?")


def is_path_or_word(value, split="/"):
    """Is each piece of the value a name that a person would write? The pieces of a random value are not."""
    return len(value) <= 200 and all(NAME_PIECE.fullmatch(p) for p in re.split(split, value))


# An id in a file name: a1b2c3d4e5f6 in the key files of Google, 2X9R4HXF34 in those of Apple.
ID_PIECE = re.compile(r"[0-9a-f]{1,12}|[0-9A-Z]{1,10}")
KEY_FILE = re.compile(r"\.(?:json|pem|p8|p12|pfx|key|crt|cer|pub)\Z")
SSH_KEY = re.compile(r"id_(?:rsa|dsa|ecdsa|ed25519)(?:[-_.]|\Z)")
VERSION_PIECE = re.compile(r"v[0-9]{1,2}(?:alpha|beta|rc)[0-9]{1,2}")  # of a Kubernetes API
# What can stand around the path of a file: s3:// or deploy@host: before it, a line number after it.
REMOTE = re.compile(r"(?:s3|gs)://|[a-z]{1,30}[0-9]{0,2}(?:[-_][a-z]{1,30}[0-9]{0,2}){0,3}@[A-Za-z0-9.-]{1,100}:(?=[/~])")
LINE_NUMBER = re.compile(r"(?::[0-9]{1,5}(?:[:-][0-9]{1,5})?|#L[0-9]{1,5}(?:C[0-9]{1,4})?(?:-L?[0-9]{1,5}(?:C[0-9]{1,4})?)?)\Z")
# Only after a known ending: in word.word:2026 the number can be a part of a secret.
CODE_FILE = re.compile(r"(?:\.(?:[chmr]|cc|cpp|cxx|hh|hpp|mm|cs|go|rs|py|pyi|ipynb|js|jsx|mjs|cjs|ts|tsx|mts|cts|vue|svelte|astro|java|kt|kts|scala|"
                       r"groovy|gradle|swift|dart|rb|erb|php|pl|pm|lua|ex|exs|erl|clj|hs|ml|zig|sol|sh|bash|zsh|fish|ps1|bat|sql|graphql|proto|"
                       r"tf|tfvars|hcl|nix|html|htm|css|scss|sass|less|xml|json|jsonc|jsonl|yaml|yml|toml|ini|cfg|conf|config|env|properties|"
                       r"plist|md|mdx|rst|txt|csv|log|lock|pem|crt|pub|service|tmpl|tpl|j2|"
                       r"env\.(?:local|dev|development|test|testing|stage|staging|prod|production|example|sample|template|defaults?))|"
                       r"(?:\A|/)(?:(?:Docker|Make|Rake|Gem|Proc|Pip|Pod|Brew|Caddy|Jenkins|Vagrant|Just)file|\.ssh/config))\Z")
ESCAPED_LETTER = re.compile(r"\\{1,8}u(00[0-9a-f]{2})", re.I)


def _plain_path(value):
    """The value without the Markdown marks and the full stop around it, and with a or A for each letter that is not ASCII."""
    value = value.lstrip("*_\x60").rstrip("*_\x60.:!?")
    if len(value) > 200:
        return value
    value = ESCAPED_LETTER.sub(lambda m: chr(int(m.group(1), 16)), value)
    if value.isascii():
        return value
    kinds = [(c, "L" if c.isascii() else unicodedata.category(c)) for c in value]  # M: an accent on its own
    return "".join(c if c.isascii() or kind[0] not in "LM" else "A" if kind == "Lu" else "a" for c, kind in kinds if kind[0] != "M")


def _file_and_tests(value):
    """(the path, the names of the tests in it: a.py::test_b, whether it is a place in a file of code). Other values stay whole."""
    path, *tests = LINE_NUMBER.sub("", value).split("::")
    return (path, tests, True) if path != value and CODE_FILE.search(path) else (value, [], False)


def is_file_path(value, ids=False):
    """/run/secrets/db1, ~/.ssh/id_ed25519, keys/project2.json

    With ids also the usual names of key files alone, a file on a host, settings.py:12, and an id in a path: a short one, or
    two with the ending of a key file. Without ids a star or a letter that is not ASCII can be a part of a password.
    """
    given, value = value.rstrip(".:!?"), _plain_path(value)
    if ids and value != given and value.startswith("/") and re.search("[a-z][A-Z]", value):  # base64 between stars
        return False
    if not ids and not _file_and_tests(value)[2]:
        value = given
    if len(value) > 200:
        return False
    remote = REMOTE.match(value)
    if remote and not ids:  # me@host:/x can be a password
        return False
    value, tests, in_code = _file_and_tests(value[remote.end():] if remote else value)
    path = (remote or re.match(r"(?:~|\.{1,2})/|/[^/]+/|[^/]+/.*\.[a-z][a-z0-9]{1,4}\Z", value)
            or in_code and "/" in value)
    key_file = ids and KEY_FILE.search(value)
    named = path or key_file or ids and SSH_KEY.match(value)
    if not (named or ids and in_code):
        return False
    pieces = re.split(r"[-_./]", value.lstrip("~"))
    for more in tests + ([remote.group()] if remote else []):
        pieces = re.split(r"[-_./:@]", more) + pieces
    mixed = [p for p in pieces if not (NAME_PIECE.fullmatch(p) or VERSION_PIECE.fullmatch(p))]
    if not all(ids and ID_PIECE.fullmatch(p) for p in mixed):
        return False
    if not mixed:
        return True
    if not named:
        return False
    words = pieces[:-1] if key_file else pieces
    return (any(re.fullmatch("[A-Za-z]{2,}", p) for p in words)
            and (len(mixed) <= 2 if key_file else len(mixed) == 1 and len(mixed[0]) <= 8))


def _key_lines_end(text, at):
    """Where the lines of a private key end that begin at this place; the same place when there is none.

    One line at a time, and each header on a line of its own: one pattern for all lines can take forever.
    """
    end, headers, lines = at, 0, 0
    while True:
        match = KEY_LINE.match(text, at)
        if match and (lines or not is_path_or_word(match.group(1))):
            end = at = match.end()
            lines += 1
            continue
        match = KEY_HEADER.match(text, at)
        if not match or headers == 6 or not LINE_BREAK.search(text, at, match.start("name")):
            return end
        if not match.group("known") and lines:
            return end
        headers += 1
        at = match.end()
        if match.group("known"):
            end = at


def _is_variable(match):
    """A real variable has few digits; a password that only starts with $ or < stays."""
    return len(re.findall("[0-9]", match.group())) <= 3


def _bare(value):
    """The value without the variables in it. A $ in the middle is a part of a password."""
    value = value.replace(MARK, "")
    if not any(sign in value for sign in "${%<"):  # no variable starts without one of them
        return value.strip("=")
    value = VARIABLE_IN_BRACKETS.sub(lambda m: "" if _is_variable(m) else m.group(), value)
    at, match = 0, VARIABLE.match(value)
    while match and _is_variable(match):
        at = match.end()
        match = VARIABLE.match(value, at)
    return value[at:].strip("=")


def looks_secret(value, shortest=12):
    """A value in a place for secrets: long enough, and not a word, a variable or an address."""
    if ADDRESS.match(value):
        return False
    value = _bare(value)
    letters, digits = re.search(r"[A-Za-z]", value), re.search(r"[0-9]", value)
    return bool(len(value) >= shortest and letters and digits
                or len(value) >= 16 and value.isdigit()
                or len(value) >= 20 and value.isalnum() and value.lower() != value != value.upper())


# Words with a digit in them that are no part of a password: 8chars, sha256.
WORD_WITH_DIGIT = re.compile(r"[0-9]{1,4}(?:char(?:acter)?s?|bits?|bytes?|digits?|days?|hours?|minutes?|st|nd|rd|th)|"
                             r"sha[0-9]{1,3}|base(?:32|58|64)|(?:utf|oauth|ipv|http|argon)[0-9]{1,2}[a-z]{0,2}|pbkdf2|i18n", re.I)


def is_sentence(value):
    """Does a text with spaces read as words and short numbers, such as "Use 8 to 64 characters"?"""
    words = [w for w in re.findall(r"[A-Za-z0-9]+", _bare(value)) if re.search("[0-9]", w) and not WORD_WITH_DIGIT.fullmatch(w)]
    if any(re.search("[A-Za-z]", w) and (len(w) >= 6 or re.search("[A-Za-z][0-9]+[A-Za-z]", w)) for w in words):
        return False
    return bool(re.search("passw", value, re.I)) or not any(w.isdigit() and len(w) >= 4 for w in words)


def is_readable_name(value):
    """An issue key, a branch or the name of a resource: ABC-1234-fix-login, us-east-1-prod."""
    pieces = [p for p in re.split(r"[-_./:#]+", value.rstrip(".:!?")) if p]
    return (len(pieces) >= 2 and all(re.fullmatch(r"[a-z]+|[A-Z][a-z]+|[A-Z]+|[a-zA-Z]?[0-9]{1,3}|[0-9]{4,8}", p) for p in pieces)
            and sum(len(p) >= 4 and p.isdigit() for p in pieces) <= 1 and any(re.fullmatch("[A-Za-z]{2,}", p) for p in pieces))


def looks_password(value):
    """Also one without a digit, when it is no word, no name in code and no text such as "Your password"."""
    if re.search(r"\s", value.strip()) and is_sentence(value):
        return False
    if looks_secret(value, 8):
        return True
    value = _bare(value)
    if len(value) < 8 or re.search(r"\s|passw|pwd", value, re.I) or ADDRESS.match(value) or value.startswith(("*", "%(")):
        return False
    if re.fullmatch(r"[a-z_]+[!*]?|\w+(?:\.\w+)+!?", value):  # a word, or a.b.c! in code
        return len(value) >= 20 and value.isalpha()
    return bool(re.search("[A-Za-z]", value) and re.search("[!@#$%^*]", value)) or len(value) >= 20 and value.isalpha()


def looks_random(value):
    return looks_secret(value, 16) and any(
        re.search("[0-9]", run) and re.search("[A-Za-z]", run) for run in re.findall("[A-Za-z0-9]{12,}", _bare(value)))


TOKEN_IS = re.compile(r"token[*_]{0,3}(?::|\s{1,4}=)[*_]{0,3}\s{1,4}\x60?\Z", re.I)  # also in Markdown
TOKEN_COUNT = re.compile(r"[0-9.]{1,12}[kKmM]?/[0-9.]{1,12}[kKmM]?")  # 90.5k/200000


BASE64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"


def is_basic_login(value):
    """base64 of user:password, or the start of it."""
    value = value.rstrip("=").replace("-", "+").replace("_", "/")
    if len(value) < 6 or not all(c in BASE64 for c in value):
        return False
    number = 0
    for c in value:
        number = number * 64 + BASE64.index(c)
    text = (number >> len(value) * 6 % 8).to_bytes(len(value) * 6 // 8, "big")
    return b":" in text and all(32 <= b < 127 for b in text)


def _name_of(match):
    """The name of the secret in this match, in English; the whole match when no name stands apart in it."""
    found = match.groupdict()
    name = (found.get("name") or found.get("auth") or match.group()).lower()
    return CJK_NAMES.get(name, name)


# The programs that take a password after -p or -a. The name mysql counts as a whole word, and in a path only below bin.
_BETWEEN = r"[\s\"',\\]{1,20}"
_ARGUMENT = r"[^\s\"',\\-][^\s\"',\\]{0,200}"
PASSWORD_PROGRAM = re.compile(
    r"sshpass|redis-cli|"  # each one starts with its letters, and looks back after them: that is much faster
    r"(?:docker(?<![\w-]docker)|podman(?<![\w-]podman)|helm registry(?<![\w-]helm registry))(?:\.exe)?(?:" + _BETWEEN + r"-{1,2}" + _ARGUMENT + "(?:" + _BETWEEN + _ARGUMENT + ")?){0,6}" +
    _BETWEEN + r"login(?![\w-])|"
    r"(?:mysql(?:(?<![\w/.~-]mysql)|(?<=bin[/\\]mysql)|(?<=\./mysql))|mariadb(?:(?<![\w/.~-]mariadb)|(?<=bin[/\\]mariadb)|(?<=\./mariadb)))"
    r"(?:[a-z]{2,10}|[_-][a-z_-]{2,25})?(?:[_-]?[0-9.]{1,6})?(?:\.exe)?(?=[\s\"',}\\]|\Z)")
# A backslash and a line break, as they are or in JSON (three backslashes, twice as many for each level more): the command goes on.
GOES_ON = re.compile(r"(?<!\\)(?:\\\r?\n|(?:\\{3}|\\{6}|\\{12})(?:r\\{1,4})?n)")
ESCAPED_BREAK, ESCAPED_SPACE = re.compile(r"\\{1,8}n"), re.compile(r"\\{1,8}[rt]")
QUOTED_TEXT = re.compile(r"(\\{0,8}[\"'])[\s\S]*?\1")
COMMAND_END = re.compile(r"[\n;|&]")
# What follows -p in options of other programs: -print, -progress, -protocol=tcp.
OPTION_REST = re.compile(r"(?:rint[0f]?|rogress|rotocol|ort|erm|ath|rune|arents|arallel|attern|lugin|refix|reserve|rofile|roject)s?(?:=.*)?[.:!?]*")


def _takes_password(match):
    """Is this -p or -a the option for a password? For most programs it is not."""
    if match.group("flag") == "-P":  # a port
        return False
    before = match.string[max(0, match.start() - 300):match.start()].lower()
    if "\\" in before:
        before = ESCAPED_SPACE.sub(" ", ESCAPED_BREAK.sub("\n", GOES_ON.sub(" ", before)))
        if "u00" in before:
            before = ESCAPED_LETTER.sub(lambda m: chr(int(m.group(1), 16)), before)
    kinds = ("redis",) if match.group("flag").lower() == "-a" else ("sshpass", "docker", "podman", "helm")
    if kinds[0] != "redis" and not match.group("gap"):
        kinds += ("mysql", "mariadb")
    if any(m.group().startswith(kinds) for m in PASSWORD_PROGRAM.finditer(COMMAND_END.split(before)[-1])):
        return True
    if "'" not in before and '"' not in before:
        return False
    programs = [m.end() for m in PASSWORD_PROGRAM.finditer(before) if m.group().startswith(kinds)]
    for end in reversed(programs[-5:]):  # is it still the same command? A ; in quotes does not end it
        between = re.sub(r"\A\\{0,8}[\"']", "", before[end:])  # the name itself can stand in quotes
        if not COMMAND_END.search(QUOTED_TEXT.sub("", between)):
            return True
    return False


def fits_place(match, value):
    """Is the value a secret, after the name in this match of PLACES or SECRET_NAME?"""
    if len(value) < 4 or value.startswith("$(("):  # too short for each rule below, or a sum in a shell script
        return False
    found = match.groupdict()
    if found.get("flag") or found.get("netrc"):  # nothing but a password stands there, or the port of docker run -p
        if found.get("flag") and not found.get("gap") and OPTION_REST.fullmatch(value):
            return False
        value = _bare(value)
        return len(value) >= 4 and not (found.get("flag") and re.fullmatch("[0-9.:]+", value))
    name = _name_of(match)
    if name in ("auth", "_auth"):
        return is_basic_login(value) or looks_random(value) and not is_file_path(value, True)
    if found.get("pair"):  # the next item of a list can also be another name: "password", "address2"
        return (looks_password(value) and not re.fullmatch("[a-z_-]+[0-9]{0,2}", value) if name.startswith(("pass", "pwd"))
                else looks_random(value)) and not is_file_path(value, True)
    # token=... and "token": "..." are secrets, whatever they look like. After pass and pwd an id can be a password.
    if name == "token":
        place = "/" in value and TOKEN_IS.search(match.group())
        path = place and is_file_path(value) and (
            _file_and_tests(_plain_path(value))[2]  # only such a place in code can have Markdown marks
            or not re.search(r"[*_\x60]", place.group()) and value.startswith(("/", "./", "../", "~/"))
            and not re.search("[a-z][A-Z]", value))  # base64 can begin with a slash too
    else:
        login = name.startswith("-") and not found.get("key")  # curl -u name:password
        ids = not (login or name.startswith(("pass", "pwd")))  # most values are no path, and that is seen at once
        path = ("/" in value or ids and ("." in value or "id_" in value or value[-1:].isdigit() and ":" in value)) and is_file_path(_bare(value), ids)
    if path:
        return False
    if name == "tokens" and (TOKEN_COUNT.fullmatch(value) or is_readable_name(value) and match.string[:match.start()][-4:].lower() == "max_"):
        return False
    if found.get("key") or found.get("wide") and not name.startswith(("passw", "passp", "pwd")):
        return looks_random(value)
    if name.startswith("-"):  # -u name:... is also an argument of other programs than curl
        return (looks_password if "curl" in match.string[max(0, match.start() - 300):match.start()].lower() else looks_random)(value)
    if name.startswith(("pass", "pwd")):
        return looks_password(value)
    if re.search(r"\s", value.strip()) and is_sentence(value):
        return False
    # After ticket people also write the number of an issue, and after secret the name of a resource, which says what it is.
    named = name.startswith("ticket") or name.startswith(("secret", "credential")) and re.search("(?<![a-z])(?:secret|credential|token|key)s?(?![a-z])", value, re.I)
    return looks_secret(value) and not (named and is_readable_name(value))


def _sk(match):
    body = match.group(1)
    known = body.startswith(("ant-", "proj-", "svcacct-"))
    return MARK if known or re.search(r"[A-Za-z0-9]{16}", body) else match.group()


def _value(match):
    return match.group(1) + MARK if looks_secret(match.group(2)) else match.group()


def _bearer(match):
    """A + or = between Bearer and the value can also be the start of the value."""
    start, value = match.groups()
    signs = re.search(r"[+=]*\Z", start).group()
    return start + MARK if looks_secret(value) or looks_secret(signs + value) else match.group()


def _cookies(text):
    """The text of a Cookie or Set-Cookie header without the values that look random."""
    return COOKIE_PAIR.sub(lambda m: m.group(1) + MARK if looks_random(m.group(2)) else m.group(), text)


def _cookie(match):
    if match.group("short") is not None and "curl" not in match.string[max(0, match.start() - 300):match.start()].lower():
        return match.group()
    return match.group(1) + _cookies(match.group(3))


def _url_login(match):
    start, user, password = match.groups()
    if looks_secret(user, 16):
        user = MARK
    if password and MARK not in password and (len(password) >= 8 or looks_secret(password, 6)):
        password = MARK
    return start + user + (":" + password if password else "")


def _url_slash(match):
    """A password with a slash in it. In a web address that is more likely a port and a path."""
    start, user, password = match.groups()
    web = match.string[max(0, match.start() - 5):match.start()].lower().endswith(("http", "https"))
    if web or re.search(r"\\[^/\\]", password) or not looks_secret(password, 8):
        return match.group()
    return start + user + ":" + MARK


def _dsn(text):
    """Masks the password in user:password@tcp(host). What shows it stands behind it, so the search goes back from there."""
    out, done = [], 0
    for match in DSN_HOST.finditer(text):
        before = text[max(done, match.start() - 300):match.start()]
        user, sign, password = re.split(r"[\s\"'\x60]|\\{1,8}[nrt\"]", before)[-1].partition(":")
        if match.group("short") and (not user or "/" in user or password.startswith(("/", "\\")) or
                                     match.group("short")[0] != "(" and not looks_password(password)):
            continue
        if sign and len(_bare(password)) >= 4 and "%s" not in password:
            out += [text[done:match.start() - len(password)], MARK]
            done = match.start()
    return "".join(out) + text[done:]


_ENDS = {}


def _quoted_end(text, at, quote, spaces=False):
    """Where the value ends: its closing quote or a space. An escaped quote is a part of the value.

    With spaces only the closing quote ends it; 0 when there is none near on the same line.
    """
    plain = quote[-1] in "\"'\x60"
    ends = _ENDS.get((quote, spaces))
    if not ends:
        close = r"(\\{0,32})" + quote[-1] if plain else re.escape(quote) + "()"
        ends = _ENDS[quote, spaces] = re.compile(_MARK + "|" + close + ("|\n" if spaces else r"|\s"))
    depth = len(quote) - 1  # in JSON inside JSON the quotes themselves have backslashes
    for match in ends.finditer(text, at, min(len(text), at + 200) if spaces else len(text)):
        if match.group() == MARK:
            continue
        if match.group(1) is None or not plain:
            return 0 if spaces and match.group() == "\n" else match.start()
        slashes = len(match.group(1))
        if slashes <= depth or (slashes - depth) % (2 * (depth + 1)) == 0:
            return match.end() - 1 - min(slashes, depth)
    return 0 if spaces else len(text)


CODE = re.compile(r"[A-Za-z_.]+[(\[]")
CLOSED = re.compile(r"[^\n]{0,200}?\)")
CODE_CALL = re.compile(r"([A-Za-z_][A-Za-z0-9_]{0,60}(?:\.[A-Za-z0-9_]{1,60}){0,6})\(")


# The words in a name of code: get, API, Key, V2; b64, decode. What shows that it is a function: a verb at the start of a
# piece, or a term that people do not use in a password.
CODE_WORD = re.compile(r"[A-Z]+(?![a-z])[0-9]*|[A-Z]?[a-z]+[0-9]*|[0-9]+")
CODE_VERB = re.compile(r"get|load|read|fetch|find|parse|make|create|generate|build|sign|encode|decode|encrypt|decrypt|hash|compute|"
                       r"derive|validate|verify|refresh|retrieve|resolve|extract|request|issue|convert|use|to|from")
CODE_TERM = re.compile(r"sha[0-9]{1,3}|md[45]|b(?:ase)?(?:16|32|58|62|64|85)|[hre]s(?:256|384|512)|blake[23]|utf(?:8|16|32)|pbkdf2|argon2|"
                       r"scrypt|bcrypt|hmac|jwt|uuid[1-8]?|urandom|boto3|oauth2?|x509|x?ed?25519|aes(?:128|192|256)?|hashlib|urlsafe")
# (old key), (ask Tom), or a letter that is not ASCII: a remark and no argument. (await read(x)) is code.
REMARK = re.compile(r"\s*(?!(?:await|new|not|lambda|async|const|typeof)\s)[A-Za-z]+[ ]+(?!(?:if|for|or|and|else|in|is|as)\s)[A-Za-z]|"
                    r"[^\n\"'()]{0,200}(?![\x00-\x7f])[^\W\d_]")


def _is_call(text, at, loose):
    """Does a call such as hashlib.sha256(raw) stand here, and not a secret with a remark: Winter2026(ask Tom)?

    A password can also hold a bracket, so there the call must be closed, and nothing in it may look like a password.
    """
    call = CODE_CALL.match(text, at)
    if not call or loose and "." not in call.group(1):
        return False
    if not is_path_or_word(call.group(1), "[._]") or REMARK.match(text, call.end()):
        return False
    if re.search("token=+\\Z", text[max(0, at - 10):at], re.I):  # token=... is a secret, whatever it looks like
        return False
    pieces = [[w.lower() for w in CODE_WORD.findall(p)] for p in re.split("[._]", call.group(1))]
    words = [w for piece in pieces for w in piece]
    if any(re.search("[0-9]{3}", w) and not CODE_TERM.fullmatch(w) for w in words):
        return False
    known = any(CODE_TERM.fullmatch(w) for w in words) or any(p and CODE_VERB.fullmatch(p[0]) for p in pieces)
    if not loose:
        return known or "." in call.group(1)
    closed = CLOSED.match(text, call.end())
    if not (known and closed):
        return False
    goes_on = PLAIN_VALUE[True].match(text, call.end(), call.end() + 200).group()
    parts = set(re.findall(r"[^\s,;()\[\]{}\"'+]+", closed.group() + " " + goes_on))
    return len(goes_on) < 200 and not any(looks_secret(part, 6) or looks_password(part) for part in parts)


def _beside_cjk(text, at, loose, match):
    """(start, end) of a secret without quotes that has Chinese, Japanese or Korean letters before it or inside it, or None.

    There are no spaces between the words, so it can also be a sentence with a name in it, such as config2: that stays."""
    inside = CJK_INSIDE.match(text, at)
    if inside and fits_place(match, "".join(inside.groups())) and not all(is_path_or_word(p, "[-._/]") for p in inside.groups()):
        return at, inside.end()
    before = CJK_BEFORE.match(text, at)
    if not before:
        return None
    end = PLAIN_VALUE[loose].match(text, before.end(), before.end() + 200).end()
    value = text[before.end():end]
    if len(value) < 8 or not fits_place(match, value) or CJK_LETTER.match(text, end) and is_path_or_word(value, "[-._/]"):
        return None
    return before.end(), end


def _mask_places(text, pattern):
    """Masks the value after each place that pattern finds."""
    out, done, at, plain_end, beside_cjk = [], 0, 0, {True: 0, False: 0}, not text.isascii()
    while True:
        match = pattern.search(text, at)
        if not match:
            return "".join(out) + text[done:]
        at = match.end()
        found = match.groupdict()
        name = _name_of(match) if found.get("name") or found.get("auth") else (found.get("key") or "pwd").lower()
        quote = found["quote"]
        loose = name.startswith(("pass", "pwd"))
        if found.get("joined") and "curl" not in text[max(0, match.start() - 300):match.start()].lower():
            continue
        if found.get("flag") and not _takes_password(match):
            continue
        if not quote and _is_call(text, at, loose):
            continue
        if quote:
            ends = [_quoted_end(text, at, quote)]
            if loose and text[at:at + 1] not in ("", " ", "+", ",", ")", ";", "\"", "'"):  # else code between two strings
                ends.insert(0, _quoted_end(text, at, quote, True))
        else:
            if at >= plain_end[loose]:  # else the end of this run of characters is known
                plain_end[loose] = PLAIN_VALUE[loose].match(text, at).end()
            ends = [plain_end[loose]]
            if loose and CODE.match(text, at, at + 100) and text[ends[0]:ends[0] + 1] in (")", "]", ","):  # str(user_2)
                ends = [PLAIN_VALUE[False].match(text, at).end()]
        while ends:
            end = ends.pop(0)
            value = text[at:min(end, at + 200)]
            # After a space a value like --next is the next option.
            flag = (found.get("option") and value.startswith("-") and not quote
                    and "=" not in text[match.end("name" if found["name"] else "key"):at])
            path = value.startswith(("/", "~")) and name == "pwd"
            if not flag and not path and fits_place(match, value):
                out += [text[done:at], MARK]
                done = at = end
                following = NEXT_ITEM.match(text, end) if found.get("list") else None
                if not following:
                    break
                at = following.end()  # the other values of the same list
                ends = [_quoted_end(text, at, following.group("quote"))]
            elif not quote and not ends and beside_cjk:
                place = _beside_cjk(text, at, loose, match)
                if place:
                    out += [text[done:place[0]], MARK]
                    done = at = place[1]


def _key_part(match):
    return match.group() if is_path_or_word(match.group(2)) else (match.group(1) or "") + MARK


def _without_private_keys(text):
    begins = [(m.start(), m.end()) for m in KEY_BEGIN.finditer(text)]
    if not begins:
        return text
    ends = [(m.start(), m.end()) for m in KEY_END.finditer(text)]
    out, done, at = [], 0, 0
    for number, (start, after) in enumerate(begins):
        if start < done:
            continue
        while at < len(ends) and ends[at][1] < after:
            at += 1
        following = begins[number + 1][0] if number + 1 < len(begins) else len(text)
        stop = _key_lines_end(text, after)
        out += [text[done:start], MARK]
        if at < len(ends) and ends[at][1] <= following and ends[at][1] - after <= 20000:  # else the end is cut off
            end = ends[at][0]
            if (TWO_WORDS if stop > after else ONE_WORD).search(text, stop, end):  # somebody only writes about the markers
                # with the start of the END marker, which KEY_PART looks for
                out.append(KEY_PART.sub(_key_part, text[stop:end] + "-----END ")[:-9])
                stop = end
            else:
                stop = ends[at][1]
        done = stop
    return "".join(out) + text[done:]


class Masker:
    """Replaces secret-like values, and every upload ticket that it was given or has seen."""

    def __init__(self, tickets):
        self.tickets = []
        for ticket in tickets:
            self.learn(ticket)

    def learn(self, ticket):
        if len(ticket) >= 8 and ticket not in MARK:
            percent = re.sub(r"[^A-Za-z0-9._~-]", lambda m: "".join(
                "%%%02X" % b for b in m.group().encode("utf-8", "replace")), ticket)
            for form in (ticket, json.dumps(ticket)[1:-1], ticket.replace("/", "\\/"), percent,
                         re.sub("%..", lambda m: m.group().lower(), percent),
                         re.sub(r"[+/=&<>]", lambda m: "\\u%04x" % ord(m.group()), ticket)):
                if form not in self.tickets:
                    self.tickets.append(form)
            self.tickets.sort(key=len, reverse=True)

    def learn_from(self, text):
        if "conversation_upload" in text:
            task, tickets = find_save(text)
            for ticket in tickets + [m.group(1) for m in UPLOAD_TICKET.finditer(text)]:
                # In a whole save reply the value is a ticket. Anywhere else it can be an example or a word.
                if looks_secret(ticket) or task and ticket in tickets and re.fullmatch(r"[\w.~+/=:-]{16,}", ticket):
                    self.learn(ticket)

    def mask(self, text):
        self.learn_from(text)
        return self._masked(text)

    def mask_start(self, text, kept):
        """(masked text, characters left out) for a text of which only the first kept characters are written.

        The part that is masked ends well after them, so that no secret in them is seen only in part.
        """
        self.learn_from(text)
        size = 2 * kept
        while size < len(text) and not KEY_BEGIN.search(text, 0, size):
            size = self._after_jwt(text, size)
            masked = self._masked(text[:size])
            if len(masked) >= kept + kept // 2:
                return masked, len(text) - size
            size *= 4
        return self._masked(text), 0

    @staticmethod
    def _after_jwt(text, size):
        """size, or the end of the JWT that goes on there: without its end it would not be recognised."""
        start = len(text[:size].rstrip(JWT_CHARACTERS))
        if start < size:
            for match in JWT.finditer(text, start, JWT_RUN.match(text, size).end()):
                if match.group(1) and match.start() < size < match.end():
                    return match.end()
        return size

    def _masked(self, text):
        for ticket in self.tickets:
            text = text.replace(ticket, MARK)
        text = _without_private_keys(text)
        for words, pattern in KNOWN_KEYS:
            if any(word in text for word in words):
                text = pattern.sub(MARK, text)
        if "eyJ" in text:
            text = JWT.sub(lambda m: MARK if m.group(1) else m.group(), text)
        if "sk-" in text:
            text = SK_KEY.sub(_sk, text)
        if "earer" in text or "EARER" in text:
            text = BEARER.sub(_bearer, text)
        if "@" in text:
            text = _dsn(URL_SLASH.sub(_url_slash, URL_LOGIN.sub(_url_login, URL_EMAIL_LOGIN.sub(_url_login, text))))
        small = text.lower()
        if "sess" in small or "connect.sid" in small:
            text = SESSION_COOKIE.sub(lambda m: m.group(1) + MARK if looks_random(m.group(2)) else m.group(), text)
        if "cookie" in small or "curl" in small:
            text = COOKIE.sub(_cookie, text)
        if any(word in small for word in PLACE_WORDS):
            for needed, pattern in PLACES:
                if any(word in small for word in needed):
                    text = _mask_places(text, pattern)
        return AUTHORIZATION.sub(_value, text) if "authorization" in small else text

    def mask_values(self, value, key=""):
        """The same JSON value with every string masked; types and keys stay."""
        if isinstance(value, str):
            place = SECRET_NAME.search(key)
            if place and fits_place(place, value):
                return MARK
            return _cookies(self.mask(value)) if key.lower() in ("cookie", "set-cookie") else self.mask(value)
        if isinstance(value, list):
            return self._mask_list(value, key)
        if isinstance(value, dict):
            named = next((v for k, v in value.items() if k.lower() in ("name", "key") and isinstance(v, str)), "")
            above = named or key  # the name of a value that stands beside it or one level up
            return {self.mask(k): self.mask_values(v, above if above and k.lower() == "value" else k) for k, v in value.items()}
        return value

    def _mask_list(self, items, key):
        """Each item, and what only shows beside the one before: the value of a flag, the next line of a key."""
        out, before, in_key = [], "", False
        for item in items:
            masked = self.mask_values(item, key)
            text = item if isinstance(item, str) else ""
            end = _key_lines_end("\n" + text, 0) - 1 if in_key and text else 0
            if end > 0 and (end == len(text) or KEY_END.match(text, end)):
                masked = MARK + text[end:]
            elif text and MARK not in masked and (before.startswith("-") or SECRET_NAME.search(before)):
                if json.dumps(text) not in self.mask(json.dumps([before, text])):
                    masked = MARK
            if KEY_BEGIN.search(text) or KEY_END.search(text):
                in_key = not KEY_END.search(text)
            out.append(masked)
            before = text
        return out


def shorten(text, limit):
    """(the first limit characters, how many were cut). A replacement mark is never split."""
    if len(text) <= limit:
        return text, 0
    end = limit
    mark = text.find(MARK, max(0, limit - len(MARK) + 1), limit + len(MARK) - 1)
    if mark != -1:
        end = mark
    return text[:end], len(text) - end


# Characters that show nothing and are no format characters (Cf): fillers and variation selectors.
INVISIBLE = {0x34F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x180B, 0x180C, 0x180D, 0x180F, 0x3164, 0xFFA0,
             *range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0)}


def one_line(masker, text, limit):
    """Masked, on one line and short. Invisible characters go first: they could hide a key from the masking."""
    text = "".join(c for c in LONE_SURROGATE.sub(chr(0xFFFD), text) if unicodedata.category(c) != "Cf" and ord(c) not in INVISIBLE)
    return shorten(re.sub(r"[\s\x00-\x1f\x7f-\x9f]+", " ", masker.mask(text)).strip(), limit)[0]


# --- The reply of save_task ----------------------------------------------------------------------

def load(text):
    """json.loads, also for a whole number that is too long for Python: its digits stay as text."""
    try:
        return json.loads(text)
    except ValueError:
        return json.loads(text, parse_int=lambda digits: int(digits) if len(digits) < 4000 else digits)


WALL_TIME = re.compile(r"\s*Wall time: [^\n]{1,40}\nOutput:")  # Codex writes this before the reply
TEXT_BLOCK, REPLY = {"type", "text", "annotations", "_meta"}, {"content", "structuredContent", "isError", "_meta"}


def _walk(value, inner=False, depth=0):
    """The objects that can be the reply itself: only what the clients wrap a reply in is opened.

    inner: this comes from a field that the server filled. Then only the object itself counts: a save that
    is quoted in one of its fields, or that is one of several records, is not this save.
    """
    if depth > 12:
        return
    if isinstance(value, str):
        if not inner and WALL_TIME.match(value):
            value = WALL_TIME.sub("", value, count=1)
        if value.lstrip()[:1] in ("{", "[", '"'):
            try:
                value = load(value)
            except (ValueError, RecursionError):
                return
            yield from _walk(value, inner, depth + 1)
    elif isinstance(value, dict):
        yield value
        if inner:
            return
        if value.get("type") == "text" and TEXT_BLOCK.issuperset(value):
            yield from _walk(value.get("text"), True, depth + 1)
        elif REPLY.issuperset(value):
            content, structured = value.get("content"), value.get("structuredContent")
            yield from _walk(content, isinstance(content, str), depth + 1)
            if isinstance(structured, dict) and set(structured) == {"result"}:
                structured = structured["result"]
            yield from _walk(structured, True, depth + 1)
        elif set(value) in ({"result"}, {"Ok"}):
            for wrapped in value.values():
                yield from _walk(wrapped, isinstance(wrapped, str), depth + 1)
    elif isinstance(value, list) and not inner:
        for item in value:
            yield from _walk(item, isinstance(item, str), depth + 1)


def _is_save(item):
    number, task = item.get("save_number"), item.get("task")
    return (isinstance(number, int) and not isinstance(number, bool) and isinstance(task, dict)
            and isinstance(task.get("name"), str) and isinstance(task.get("slug"), str))


def find_save(response):
    """(the task of a Javis save reply or None, the upload tickets in the reply)."""
    task, tickets = None, []
    for item in _walk(response):
        upload = item.get("conversation_upload")
        if task is None and _is_save(item):
            task = item["task"]
        if isinstance(upload, dict) and isinstance(upload.get("ticket"), str):
            tickets.append(upload["ticket"])
    return task, tickets


def offered_upload(response):
    """The conversation_upload of the save reply itself, or None."""
    offers = [item["conversation_upload"] for item in _walk(response) if _is_save(item) and item.get("conversation_upload")]
    return offers[0] if offers and isinstance(offers[0], dict) else None


# --- The session file ----------------------------------------------------------------------------

def zstd_module():
    """A function that opens zstd data with this Python, or None."""
    try:
        from compression import zstd
        return lambda f: zstd.open(f, "rb")
    except ImportError:
        pass
    try:
        import zstandard
        return lambda f: zstandard.ZstdDecompressor().stream_reader(f, read_across_frames=True)
    except ImportError:
        return None


# Node reads only the first frame and says nothing about a cut-off one, so it gets the frames one by one.
NODE = ("const z=require('zlib'),fs=require('fs');if(!z.zstdDecompressSync)process.exit(3);"
        "const all=fs.readFileSync(0);for(const [from,to] of %s){"
        "const out=z.zstdDecompressSync(all.subarray(from,to),{maxOutputLength:%d});"
        "for(let at=0;at<out.length;)at+=fs.writeSync(1,out,at)}")


def zstd_frames(f):
    """[(start, end)] of the frames, read from the headers. None when the data is damaged or cut off."""
    size, frames, at = os.fstat(f.fileno()).st_size, [], 0

    def number(position, length):
        f.seek(position)
        data = f.read(length)
        return int.from_bytes(data, "little") if len(data) == length else None

    while at < size:
        start, magic = at, number(at, 4)
        if magic is not None and magic >> 4 == 0x184D2A5:  # a frame to skip
            length = number(at + 4, 4)
            if length is None or at + 8 + length > size:
                return None
            at += 8 + length
            continue
        flags = number(at + 4, 1)
        if magic != 0xFD2FB528 or flags is None:
            return None
        single = flags >> 5 & 1
        at += 5 + (1 - single) + (0, 1, 2, 4)[flags & 3] + (single, 2, 4, 8)[flags >> 6]
        last = 0
        while not last:
            block = number(at, 3)
            if block is None or block >> 1 & 3 == 3:
                return None
            last = block & 1
            at += 3 + (1 if block >> 1 & 3 == 1 else block >> 3)
        at += 4 * (flags >> 2 & 1)
        if at > size:
            return None
        frames.append((start, at))
    return frames or None


def _copy(source, target):
    total = 0
    while True:
        chunk = source.read(1 << 20)
        if not chunk:
            return
        total += len(chunk)
        if total > MAX_UNPACKED:
            raise Stop("the compressed session file is too large when decompressed")
        target.write(chunk)


def decompressed(path):
    """The plain bytes of a .zst file, in a temporary file without a name."""
    bad = Stop("the compressed session file could not be decompressed")
    with open(path, "rb") as f:
        frames = zstd_frames(f)
    if not frames:
        raise bad
    target = tempfile.TemporaryFile()
    opener = zstd_module()
    if opener:
        try:
            with open(path, "rb") as f, opener(f) as source:
                _copy(source, target)
        except (Stop, MemoryError):
            raise
        except Exception:
            raise bad from None
        return target
    for command in (["zstd", "-dcq"], ["node", "-e", NODE % (json.dumps(frames), MAX_UNPACKED)]):
        program = shutil.which(command[0])
        if not program:
            continue
        target.seek(0)
        target.truncate()
        env = {k: v for k, v in os.environ.items() if k != "NODE_OPTIONS"}
        with open(path, "rb") as f:
            process = subprocess.Popen([program] + command[1:], stdin=f, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, env=env)
        timer = threading.Timer(UNPACK_SECONDS, process.kill)
        timer.start()
        try:
            _copy(process.stdout, target)
            code = process.wait()
        finally:
            timer.cancel()
            process.kill()
            process.stdout.close()
            process.wait()
        if code == 0:
            return target
        if command[0] == "zstd" or code != 3:
            raise bad
    raise Stop("the session file is compressed and nothing here can read zstd: it needs Python 3.14, the Python "
               "module zstandard, the program zstd, or Node.js 22.15 or newer")


class Source:
    """A session file that can be read from its start more than once."""

    def __init__(self, path):
        with open(path, "rb") as f:
            packed = f.read(4) == b"\x28\xb5\x2f\xfd" or path.endswith(".zst")
        self.path = path
        self.unpacked = decompressed(path) if packed else None

    def open(self):
        if self.unpacked is None:
            return open(self.path, "rb")
        self.unpacked.seek(0)
        return contextlib.nullcontext(self.unpacked)


def parse(raw):
    """The JSON value of a line, or None when the line is not JSON or has too many parts."""
    if len(raw) > MAX_PARTS and raw.count(b"{") + raw.count(b"[") + raw.count(b",") > MAX_PARTS:
        return None
    try:
        return load(raw.decode("utf-8-sig", "replace"))
    except (ValueError, RecursionError):
        return None


def lines_of(f):
    """(line, its length). A line over the limit is passed over in pieces and given as empty.

    A line without an end is always the last one: the client may still be writing it, and reading on
    would give its rest as a line of its own.
    """
    while True:
        raw = f.readline(MAX_LINE)
        if not raw:
            return
        length = len(raw)
        if length < MAX_LINE or raw.endswith(b"\n"):
            yield raw, length
            if not raw.endswith(b"\n"):
                return
            continue
        while not raw.endswith(b"\n"):
            raw = f.readline(1 << 20)
            if not raw:
                return
            length += len(raw)
        yield b"", length


def records(source, unread=None, place=None):
    """(record, line) for each JSON object. A half-written last line is normal; other bad lines are counted.

    place, when given, is told about each record before the caller gets it."""
    with source.open() as f:
        for raw, _ in lines_of(f):
            if raw.isspace():
                continue
            if not raw:
                if unread is not None:
                    unread.append(1)
                continue
            value = parse(raw)
            if isinstance(value, dict):
                if place:
                    place.read(value, raw)
                yield value, raw
            elif value is None and raw.endswith(b"\n") and unread is not None and raw.strip() != b"null":
                unread.append(1)


def part(record, key):
    value = record.get(key)
    return value if isinstance(value, dict) else {}


def recognise(source):
    """What kind of session this is, by its content, or None."""
    info = {"client": "codex", "events_only": True, "session": None, "thread": None, "forked": False}
    meta = events = False
    for record, _ in records(source):
        kind, message, payload = record.get("type"), part(record, "message"), part(record, "payload")
        if (kind in ("user", "assistant") and message.get("role") == kind
                and isinstance(message.get("content"), (str, list))
                and (isinstance(record.get("uuid"), str) or isinstance(record.get("sessionId"), str))):
            return {"client": "claude-code", "session": record.get("sessionId")}
        if kind == "session_meta" and not meta:
            meta = True
            info["thread"] = payload.get("id")
            info["session"] = info["thread"] or payload.get("session_id")
            info["forked"] = isinstance(payload.get("history_base"), dict)
        elif (kind == "response_item" and payload.get("type") == "message"
                and payload.get("role") in ("user", "assistant") and isinstance(payload.get("content"), list)):
            return dict(info, events_only=False)
        elif kind == "event_msg" and not events:
            events = any(True for _ in event_words(payload))
    return info if events else None


PLAIN_ID = re.compile(r"[0-9A-Za-z-]{1,36}")  # a UUID; shorter than a ticket, so that no ticket can pass for one
FILE_START = "start#0"  # no record has this id


class Place:
    """Where a reader stands in the session file, and which records are new since the last upload.

    The id of a record is its uuid (Claude Code), or a hash of its line where it has none (Codex, and internal records).
    A record that comes again, as after a resume, and an internal record that is written many times, get #2, #3 and so on.
    So an id names one place in the file: the latest copy that the upload had seen. Without the number, the records
    between two copies would be lost or sent twice, because nobody could tell which copy was the last one uploaded.

    The clients add lines to a session file, but nobody promises that they never remove one. When the record of the last
    upload is gone, no later save can go on. So only a record with a uuid or with text is named as the end of an upload,
    and never an internal line: what is after the last such record gives no text, so nothing is lost.
    """

    def __init__(self, after=None):
        """after: the id of the last record that was uploaded; None to take all."""
        self.after = None if after == FILE_START else after
        self.new = self.after is None  # is the current record new?
        self.id = None  # of the current record
        self.last = self.before = None  # the last record that can be named as an end, and the same before the current record
        self.times, self.version = {}, ""

    def read(self, record, raw):
        self.new = self.new or self.id == self.after
        uuid = record.get("uuid")
        has_uuid = isinstance(uuid, str) and PLAIN_ID.fullmatch(uuid)
        name = uuid if has_uuid else "sha256-" + hashlib.sha256(raw.strip()).hexdigest()
        self.times[name] = self.times.get(name, 0) + 1
        self.id, self.before = name if self.times[name] == 1 else "%s#%d" % (name, self.times[name]), self.last
        if has_uuid:
            self.last = self.id
        version = part(record, "payload").get("cli_version") if record.get("type") == "session_meta" else record.get("version")
        if isinstance(version, str) and version:
            self.version = version

    def gave_text(self):
        self.last = self.id

    def found(self):
        """After the last record: was the record after in the file?"""
        return self.new or self.id == self.after

    def last_copy(self):
        """After the last record, when the copy #3 of a record was not found: the last copy that is there, or None.

        An earlier copy was removed, or this one. The words of a copy were uploaded in both cases."""
        name, sign, _ = (self.after or "").partition("#")
        copies = self.times.get(name, 0) if sign else 0
        return None if not copies else name if copies == 1 else "%s#%d" % (name, copies)


def is_call(record, call_id):
    """Is this the record of the call itself? Other records can hold the same id."""
    if record.get("type") == "assistant":
        content = part(record, "message").get("content")
        return isinstance(content, list) and any(
            isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id") == call_id for b in content)
    payload = part(record, "payload")
    if record.get("type") == "response_item":
        return payload.get("type") in ("function_call", "custom_tool_call") and payload.get("call_id") == call_id
    if record.get("type") == "event_msg":
        return (payload.get("type") == "mcp_tool_call_end" and payload.get("call_id") == call_id
                or payload.get("type") == "item_completed" and part(payload, "item").get("id") == call_id)
    return False


def wait_for_call(source, call_id, limit, steady=None):
    """Waits until the file holds the call; True when it does. Each poll reads only what is new.

    With steady, the wait also ends when the file has not grown for that many seconds.
    """
    wanted = call_id.encode("utf-8", "replace") if call_id else None
    begun = grown = time.monotonic()
    offset, size = 0, -1
    while True:
        with source.open() as f:
            now_size = f.seek(0, os.SEEK_END)
            if now_size < offset:
                offset = 0
            if now_size != size:
                size, grown = now_size, time.monotonic()
                f.seek(offset)
                for raw, length in lines_of(f):
                    if wanted and wanted in raw:
                        record = parse(raw)
                        if isinstance(record, dict) and is_call(record, call_id):
                            return True
                    if raw.endswith(b"\n") or not raw:
                        offset += length
        now = time.monotonic()
        if now - begun >= limit or steady is not None and now - grown >= steady:
            return False
        time.sleep(0.1)


# --- Records to sections -------------------------------------------------------------------------
# Both readers give (heading, text, detail): detail is the time of a user message, the name of a tool, or
# the single texts of a system section, which are cut one by one.

def as_text(value):
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def result_text(value):
    """The text of a tool result; images and other data are left out."""
    if isinstance(value, dict):
        if value.get("content"):
            return result_text(value["content"])
        if "structuredContent" in value or "content" in value:
            return as_text(value.get("structuredContent"))
        return as_text(value)
    if not isinstance(value, list):
        return as_text(value)
    texts = []
    for item in value:
        if isinstance(item, str):
            texts.append(item)
        elif isinstance(item, dict):
            text = item.get("text") or item.get("tool_name") or part(item, "resource").get("text")
            if isinstance(text, str):
                texts.append(text)
    return "\n".join(texts)


def joined(parts, when):
    """Neighbouring (heading, text) parts of one message become one section."""
    last, texts = None, []
    for heading, text in parts + [(None, "")]:
        if heading != last and texts:
            yield last, "\n".join(texts), texts if last == SYSTEM else when
            texts = []
        last = heading
        if text.strip():
            texts.append(text)


REMINDER, REMINDER_END = "<system-reminder>", "</system-reminder>"
CLAUDE_INJECTED = ("<local-command-", "<bash-input>", "<bash-stdout>", "<bash-stderr>", "<task-notification>",
                   "[Request interrupted by user", "This session is being continued from a previous conversation",
                   "Caveat: The messages below were generated by the user while running local commands")


def around_reminders(text):
    """(end of the reminders at the start, start of the reminders at the end)."""
    start = 0
    while True:
        begin = re.compile(r"\s*").match(text, start).end()
        end = text.find(REMINDER_END, begin) if text.startswith(REMINDER, begin) else -1
        if end == -1:
            break
        start = end + len(REMINDER_END)
    stop = len(text)
    while stop > start:
        end = stop
        while end > start and text[end - 1].isspace():
            end -= 1
        begin = text.rfind(REMINDER, start, end)
        if begin == -1 or not text.endswith(REMINDER_END, begin, end):
            break
        stop = begin
    return start, stop


def typed_command(text):
    """'/name words' for a slash command, which the file keeps as tags; None for other text."""
    name = re.search(r"<command-name>([^<]*)</command-name>", text)
    if not name or not text.lstrip().startswith("<command-"):
        return None
    begin, end = text.find("<command-args>"), text.rfind("</command-args>")
    words = text[begin + len("<command-args>"):end] if -1 < begin < end else ""
    rest = text[:begin] + text[end + len("</command-args>"):] if -1 < begin < end else text
    if re.sub(r"<command-(name|message)>[^<]*</command-\1>", "", rest).strip():
        return None
    return (name.group(1).strip() + " " + words).strip()


IDE_START, IDE_END = re.compile(r"\s*<ide_[a-z_]+>"), re.compile(r"</ide_[a-z_]+>")


def ide_context(text):
    """(what an IDE put in at the start of a text, the rest). It is the open file or the selected lines, which the user did
    not type. It ends at the last end tag, as a selected file can hold such a tag; without one, all of the text is the IDE's."""
    if not IDE_START.match(text):
        return "", text
    end = max((m.end() for m in IDE_END.finditer(text)), default=len(text))
    return text[:end].strip(), re.sub(r"\A(?:[ \t\r]*\n)+", "", text[end:])


def claude_user_parts(text, human):
    """User words and injected text of one text block."""
    context, rest = ide_context(text)
    if context:
        return [(SYSTEM, context)] + (claude_user_parts(rest, human) if rest.strip() else [])
    if not human and text.lstrip().startswith(CLAUDE_INJECTED):
        return [(SYSTEM, text)]
    command = typed_command(text)
    if command:
        return [(USER, command)]
    start, stop = around_reminders(text)
    if not text[start:stop].strip():
        return [(SYSTEM, text)]
    # The client marks typed words as human and keeps reminders apart from them: such words are not split.
    if human or (start == 0 and stop == len(text)):
        return [(USER, text)]
    words = text[start:stop].rstrip("\n")
    if start:  # the empty lines after the reminder go, the indentation of the first words stays
        words = re.sub(r"\A(?:[ \t\r]*\n)+", "", words)
    return [(SYSTEM, text[:start].strip()), (USER, words), (SYSTEM, text[stop:].strip())]


def texts_of(content):
    if isinstance(content, str):
        return [content]
    if not isinstance(content, list):
        return []
    return [b if isinstance(b, str) else b["text"] for b in content
            if isinstance(b, str) or isinstance(b, dict) and isinstance(b.get("text"), str)]


REFUSED = "The user doesn't want to proceed with this tool use"
REFUSAL_LEAD = "the user said:"
REFUSAL_WORDS = re.compile(REFUSAL_LEAD + r"((?:\s|\\{1,8}n)*)([\s\S]*?)"
                           r"(?=(?:\s|\\{1,8}n){1,4}Note: The user's next message|\Z)")


def typed_in_refusal(record, text, alone, upload):
    """(the tool result without them, the words the user typed when refusing the call or "").

    Javis takes what an upload has under "## User" as the words of the person. So in an upload a tool result is only searched
    for them when the record of the client says that the call was refused: a file or a web page can begin with the sentence of
    a refusal. The local file, which is only read, also takes that sentence alone."""
    typed = record.get("userFeedback")
    if isinstance(typed, str) and typed.strip() and (alone or typed in text):
        # The client puts the words at the end; a short one can also stand in its own sentence before.
        at = text.find(typed, text.find(REFUSAL_LEAD) + len(REFUSAL_LEAD) if REFUSAL_LEAD in text else 0)
        return text if at == -1 else text[:at] + text[at + len(typed):], typed
    refused = record.get("holdsPersonsWords") or record.get("toolDenialKind") == "user-rejected"
    if not (refused or not upload and text.startswith(REFUSED)) or REFUSED not in text:
        return text, ""
    match = REFUSAL_WORDS.search(text, text.find(REFUSED))
    if not match or not match.group(2).strip():
        return text, ""
    typed = match.group(2)
    if "\\" in match.group(1):  # the refusal is inside a JSON text
        with contextlib.suppress(ValueError):
            typed = str(json.loads('"' + typed + '"'))
    return text[:match.start(2)] + text[match.end(2):], typed


BLOCKS = ("text", "image", "audio", "document", "resource", "resource_link", "search_result", "tool_reference")


def without_data(value):
    return re.sub(r'"base64": "[^"\\]*"', '"base64": ""', as_text(value))


def nested_text(value):
    """The output of a call made inside another tool: the client leaves the content empty and keeps the output beside it."""
    if isinstance(value, dict) and isinstance(value.get("content"), list) and value["content"]:
        value = value["content"]
    if isinstance(value, list) and not all(isinstance(i, str) or isinstance(i, dict) and i.get("type") in BLOCKS for i in value):
        return without_data(value)  # records of the tool and no content blocks
    if not isinstance(value, dict) or isinstance(value.get("content"), list):
        return result_text(value)
    if value.get("isImage") or value.get("type") == "image":
        return ""
    if isinstance(value.get("stdout"), str):
        return "\n".join(t for t in (value["stdout"], value.get("stderr")) if isinstance(t, str) and t)
    if isinstance(part(value, "file").get("content"), str):
        return value["file"]["content"]
    return without_data(value)


def chosen_answers(record):
    """What the user picked or typed when the assistant asked a question, with the notes."""
    result = part(record, "toolUseResult")
    answers, notes, words = part(result, "answers"), part(result, "annotations"), []
    for question in list(answers) + [q for q in notes if q not in answers]:
        answer = answers.get(question)
        words += answer if isinstance(answer, list) else [answer]
        words.append(part(notes, question).get("notes"))
    return "\n".join(w for w in words if isinstance(w, str) and w.strip())


def claude_message(record, asked, upload):
    message, when = part(record, "message"), record.get("timestamp")
    content = message.get("content")
    if not isinstance(content, list):
        content = [content]
    origin = part(record, "origin").get("kind")
    if record["type"] == "assistant":
        injected = bool(record.get("isApiErrorMessage")) or message.get("model") == "<synthetic>"
    else:
        injected = any(record.get(k) for k in ("isMeta", "isCompactSummary", "invokedSkill", "sourceToolUseID")
                       ) or origin not in (None, "human")
    parts = []
    for block in content:
        kind = block.get("type") if isinstance(block, dict) else "text"
        if kind == "text":
            for text in texts_of([block]):
                if injected:
                    parts.append((SYSTEM, text))
                elif record["type"] == "assistant":
                    parts.append((ASSISTANT, text))
                else:
                    parts += claude_user_parts(text, origin == "human")
        elif kind in ("tool_use", "server_tool_use", "mcp_tool_use", "tool_result", "mcp_tool_result"):
            yield from joined(parts, when)
            parts = []
            if kind.endswith("_use"):
                if block.get("name") == "AskUserQuestion":
                    asked.add(as_text(block.get("id")))
                yield CALL, as_text(block.get("input")), as_text(block.get("name"))
            else:
                text = result_text(block.get("content"))
                if record.get("isVirtual") and not text.strip():
                    text = nested_text(record.get("toolUseResult"))
                text, typed = typed_in_refusal(record, text, len(content) == 1, upload)
                yield RESULT, text, None
                if not typed and as_text(block.get("tool_use_id")) in asked:
                    typed = chosen_answers(record)
                if typed:
                    yield USER, typed, when
    yield from joined(parts, when)


def claude_attachment(record):
    """Words typed while the assistant was working, and other text that the client put in."""
    data = part(record, "attachment")
    if data.get("type") == "queued_command":
        human = (data.get("commandMode", "prompt") == "prompt" and not data.get("isMeta")
                 and part(data, "origin").get("kind", "human") == "human")
        parts = []
        for text in texts_of(data.get("prompt")):
            context, rest = ide_context(text)
            parts += [(heading, t) for heading, t in ((SYSTEM, context), (USER if human else SYSTEM, rest)) if t.strip()]
        return joined(parts, data.get("timestamp") or record.get("timestamp"))
    rendered = record.get("rendered")
    texts = [r.get("content") for r in rendered if isinstance(r, dict)] if isinstance(rendered, list) else []
    return joined([(SYSTEM, t) for t in texts if isinstance(t, str)], None)


def claude_sections(source, info, unread, place=None):
    seen, asked = set(), set()
    for record, raw in records(source, unread, place):
        kind = record.get("type")
        if kind not in ("user", "assistant", "attachment", "system") or record.get("isSidechain") or \
                record.get("scriptErrorCopy"):
            continue
        ids = [i for i in (record.get("uuid"), part(record, "attachment").get("source_uuid")) if isinstance(i, str)]
        ids = ids or [hashlib.sha256(raw.strip()).digest()]
        if not seen.isdisjoint(ids):
            continue
        seen.update(ids)
        if kind == "attachment":
            yield from claude_attachment(record)
        elif kind == "system":
            if record.get("subtype") in ("local_command", "informational", "compact_boundary", "away_summary"):
                yield from joined([(SYSTEM, t) for t in texts_of(record.get("content"))], None)
        else:
            yield from claude_message(record, asked, info.get("upload"))


CODEX_TAGS = ("environment_context", "skill", "user_shell_command", "subagent_notification", "turn_aborted",
              "codex_internal_context", "goal_context", "recommended_plugins", "agent_message_board_notification",
              "hook_prompt", "user_instructions", "user_action", r"external_[\w-]+")
CODEX_INJECTED = re.compile(r"<(%s)(?:\s[^>]*)?>" % "|".join(CODEX_TAGS), re.I)
CODEX_SUMMARY = "Another language model started to solve this problem and produced a summary"
CODEX_WARNINGS = ("Warning: The maximum number of unified exec processes you can keep open is",
                  "Warning: apply_patch was requested via ",
                  "Warning: Your account was flagged for potentially high-risk cyber activity")
CODEX_MEDIA = re.compile(r"\s*</?(?:image|audio)\b[^>]*>\s*")
# Namespaces of Codex's own tools; every other one is an MCP server, which can lack the mcp__ prefix.
CODEX_OWN = ("agent", "codex_app", "codex_tui", "collaboration", "guardian", "guardian_board", "image_gen", "memories",
             "multi_agent_v1", "skills", "web")


def codex_injected(text):
    text = text.strip()
    if text.startswith((CODEX_SUMMARY,) + CODEX_WARNINGS):
        return True
    tail = text[-200:].lower()
    if text[:30].lower().startswith("# agents.md instructions"):
        return tail.endswith("</instructions>")
    tag = CODEX_INJECTED.match(text)
    return bool(tag) and tail.endswith("</%s>" % tag.group(1).lower())


CODEX_IDE_START = "# Context from my IDE setup:"
CODEX_IDE_REQUEST = re.compile(r"^## My request for Codex:", re.M)


def codex_user_parts(text):
    """User words and injected text of one text of the user. The Codex IDE extension puts the open file, the selected lines
    and the open tabs in front of the words, in the same text. The words follow the line "## My request for Codex:". The last
    such line counts, as a selected file can hold one; without one, all of the text is the IDE's."""
    if not text.lstrip().startswith(CODEX_IDE_START):
        return [(USER, text)]
    found = list(CODEX_IDE_REQUEST.finditer(text))
    if not found:
        return [(SYSTEM, text.strip())]
    return [(SYSTEM, text[:found[-1].start()].strip()), (USER, text[found[-1].end():].strip())]


def codex_message(payload, when):
    role, content = payload.get("role"), payload.get("content")
    if role not in ("user", "assistant", "developer", "system") or not isinstance(content, list):
        return
    kinds = part(payload, "internal_chat_message_metadata_passthrough").get("content_item_kinds")
    kinds = kinds if isinstance(kinds, list) and len(kinds) == len(content) else [None] * len(content)
    media = any(isinstance(i, dict) and i.get("type") in ("input_image", "input_audio") for i in content)
    parts = []
    for item, kind in zip(content, kinds):
        for text in texts_of([item]):
            if media and CODEX_MEDIA.fullmatch(text):
                continue
            if role == "assistant":
                heading = ASSISTANT
            elif role != "user":
                heading = SYSTEM
            elif isinstance(kind, str) and kind != "unknown":
                heading = USER if kind.startswith("user.") else SYSTEM
            else:
                heading = SYSTEM if codex_injected(text) else USER
            parts += codex_user_parts(text) if heading == USER else [(heading, text)]
    yield from joined(parts, when)


def tool_name(name, namespace):
    name = as_text(name)
    if not isinstance(namespace, str) or namespace in ("", "functions"):
        return name
    if not namespace.startswith("mcp__") and namespace not in CODEX_OWN:
        namespace = "mcp__" + namespace
    return namespace + "__" + name


def event_words(payload):
    """(heading, text) of the events that repeat the messages; used only when a file has nothing else."""
    kind, item = payload.get("type"), part(payload, "item")
    if kind in ("user_message", "agent_message") and isinstance(payload.get("message"), str):
        yield USER if kind == "user_message" else ASSISTANT, payload["message"]
    elif kind == "item_completed" and item.get("type") in ("UserMessage", "AgentMessage"):
        for text in texts_of(item.get("content")):
            yield USER if item["type"] == "UserMessage" else ASSISTANT, text


def codex_mcp_event(payload, calls):
    """A call made from inside another tool has only this event, no call record."""
    item = part(payload, "item")
    if payload.get("type") == "mcp_tool_call_end":
        call, made, result = payload.get("call_id"), part(payload, "invocation"), payload.get("result")
        if isinstance(result, dict) and ("Ok" in result or "Err" in result):
            result = result.get("Ok", result.get("Err"))
    elif payload.get("type") == "item_completed" and item.get("type") == "McpToolCall":
        call, made, result = item.get("id"), item, item.get("result") or item.get("error")
    else:
        return
    if isinstance(call, str) and call not in calls:
        calls.add(call)
        yield CALL, as_text(made.get("arguments")), tool_name(made.get("tool"), as_text(made.get("server")))
        yield RESULT, result_text(result), None


def codex_answers(output):
    """What the user picked or typed when the assistant asked with request_user_input."""
    answers = part({"output": parse(as_text(output).encode("utf-8", "replace"))}, "output")
    lists = [part(part(answers, "answers"), question).get("answers") for question in part(answers, "answers")]
    return "\n".join(w for words in lists if isinstance(words, list) for w in words if isinstance(w, str) and w.strip())


def codex_item(payload, when, calls, asked):
    kind = payload.get("type")
    if kind == "function_call" and payload.get("name") == "request_user_input":
        asked.add(as_text(payload.get("call_id")))
    if isinstance(payload.get("call_id"), str) and kind in ("function_call", "custom_tool_call", "local_shell_call"):
        calls.add(payload["call_id"])
    if kind == "message":
        yield from codex_message(payload, when)
    elif kind == "function_call":
        yield CALL, as_text(payload.get("arguments")), tool_name(payload.get("name"), payload.get("namespace"))
    elif kind == "custom_tool_call":
        yield CALL, as_text(payload.get("input")), tool_name(payload.get("name"), payload.get("namespace"))
    elif kind == "local_shell_call":
        yield CALL, as_text(payload.get("action")), "local_shell"
    elif kind == "web_search_call":
        yield CALL, as_text(payload.get("action")), "web_search"
    elif kind == "tool_search_call":
        yield CALL, as_text(payload.get("arguments")), "tool_search"
    elif kind in ("function_call_output", "custom_tool_call_output"):
        yield RESULT, result_text(payload.get("output")), None
        words = codex_answers(payload.get("output")) if as_text(payload.get("call_id")) in asked else ""
        if words:
            yield USER, words, when
    elif kind == "tool_search_output":
        yield RESULT, as_text(payload.get("tools")), None
    elif kind == "agent_message":
        yield from joined([(SYSTEM, t) for t in texts_of(payload.get("content"))], None)


def codex_sections(source, info, unread, place=None):
    seen, calls, asked = set(), set(), set()
    for record, raw in records(source, unread, place):
        kind, payload, when = record.get("type"), part(record, "payload"), record.get("timestamp")
        if kind not in ("response_item", "event_msg", "compacted"):
            continue
        digest = hashlib.sha256(raw.strip()).digest()
        if digest in seen:
            continue
        seen.add(digest)
        if kind == "response_item":
            yield from codex_item(payload, when, calls, asked)
        elif kind == "compacted":
            yield from joined([(SYSTEM, as_text(payload.get("message")))], None)
        else:
            yield from codex_mcp_event(payload, calls)
            if info["events_only"]:
                parts = []
                for heading, text in event_words(payload):
                    if heading == USER:
                        parts += [(SYSTEM, text)] if codex_injected(text) else codex_user_parts(text)
                    else:
                        parts.append((heading, text))
                yield from joined(parts, when)


# --- Writing -------------------------------------------------------------------------------------

class Folder:
    """The output folder. Files are private, replaced in one step, and never written through a symlink."""

    def __init__(self, path):
        self.path = os.path.abspath(os.path.expanduser(path))
        if os.path.islink(self.path):
            raise Stop("the output folder is a symlink")
        os.makedirs(self.path, mode=0o700, exist_ok=True)
        self.fd = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        for name in os.listdir(self.fd):  # left by a run that was killed
            if name.startswith(".javis-copy-"):
                with contextlib.suppress(OSError):
                    if time.time() - os.stat(name, dir_fd=self.fd, follow_symlinks=False).st_mtime > 3600:
                        os.unlink(name, dir_fd=self.fd)

    def write(self, name, fill):
        """fill writes the bytes; the file appears under its name only when it is complete."""
        temporary = ".javis-copy-%s.tmp" % secrets.token_hex(8)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.fd)
        try:
            with os.fdopen(fd, "wb") as f:
                fill(f)
            os.replace(temporary, name, src_dir_fd=self.fd, dst_dir_fd=self.fd)
        except BaseException:
            os.unlink(temporary, dir_fd=self.fd)
            raise

    def write_json(self, name, value):
        self.write(name, lambda f: f.write((json.dumps(value, indent=2) + "\n").encode()))


NO_MESSAGE = "the session file holds no message of the user or the assistant"
TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:?\d\d)?")


def new_counts():
    return {"masked": 0, "cut": 0, "characters": 0, "user": 0, "assistant": 0, "left_out": 0}


def readable(sections, masker, full, until, counts, escape=False):
    """The heading and the masked text of each section. Counts what it cuts, masks and leaves out.
    With escape, for an upload, a line of the text that begins with # gets a \\ in front: see FORMAT_LINE.

    Masking takes most of the time. After the moment until, tool texts and system texts are left out but for
    their marker, so that a very large session still gets a file with all words of the user and the assistant.
    """
    for heading, text, detail in sections:
        # Each system text has its own limit, or a long one would push out the next.
        texts = detail if heading == SYSTEM and isinstance(detail, list) else [text]
        texts = [LONE_SURROGATE.sub(chr(0xFFFD), t) for t in texts]
        if heading not in (USER, ASSISTANT) and until is not None and time.monotonic() > until:
            for number, whole in enumerate(texts):
                masker.learn_from(whole)
                if whole:
                    counts["cut"] += 1
                    counts["left_out"] += 1
                    texts[number] = "[cut: %s more characters]" % format(len(whole), ",")
        elif heading in (USER, ASSISTANT) or full:
            texts = [masker.mask(t) for t in texts]
        else:
            for number, whole in enumerate(texts):
                masked, left_out = masker.mask_start(whole, LIMIT)
                texts[number], cut = shorten(masked, LIMIT)
                cut += left_out
                if cut:
                    counts["cut"] += 1
                    texts[number] += " [cut: %s more characters]" % format(cut, ",")
        text = "\n".join(texts)
        if escape:  # after the masking and the cuts, so that no line that they leave can pass for a heading
            text = BODY_HASH.sub(r"\\#", text)
        if heading == USER:
            counts["user"] += 1
            when = detail if isinstance(detail, str) and TIME.fullmatch(detail) else ""
            heading = ("## User · " + when).rstrip()
        elif heading == ASSISTANT:
            counts["assistant"] += 1
        elif heading == CALL:
            heading += one_line(masker, detail, 200)
        section = "%s\n%s\n" % (heading, text)
        counts["masked"] += section.count(MARK)
        yield section


def write_sections(f, sections, masker, full, until=None):
    """Writes the readable text and returns the counts."""
    counts = new_counts()
    for section in readable(sections, masker, full, until, counts):
        section = "\n" * bool(counts["characters"]) + section  # an empty line between two sections
        counts["characters"] += len(section)
        f.write(section.encode("utf-8"))
    if not counts["user"] + counts["assistant"]:
        raise Stop(NO_MESSAGE)
    signal.alarm(0)  # from here on the file is complete
    return counts


def file_name(client, session, masker):
    """Plain characters only; an id that had others gets a short hash, so that two ids stay two files."""
    plain = re.sub(r"[^A-Za-z0-9]+", "-", masker.mask(session)).strip("-")[:80]
    if plain != session:
        plain = (plain + "-" + hashlib.sha256(session.encode("utf-8", "replace")).hexdigest()[:8]).strip("-")
    return "conversation-%s-%s.md" % (client, plain)


def save_copy(source, info, folder, masker, session, until=None):
    """Writes the conversation file. Returns (its name, the counts, notes for the line)."""
    counts, unread = {}, []
    name = file_name(info["client"], session, masker)
    folder.write(name, lambda f: counts.update(write_sections(f, reader(info)(source, info, unread), masker, tools_full(), until)))
    return name, counts, notes_on(info, counts, unread)


def reader(info):
    return claude_sections if info["client"] == "claude-code" else codex_sections


def tools_full():
    return setting("TOOLS").lower() == "full"


def notes_on(info, counts, unread):
    """What the line says about texts that are missing."""
    notes = []
    left_out = counts.pop("left_out")
    if left_out:
        notes.append("The session is very large and the time ran short, so %s tool or system text%s left out; the messages are complete."
                     % (format(left_out, ","), "s were" if left_out > 1 else " was"))
    if unread:
        notes.append("%d line%s of the session file could not be read and %s left out."
                     % (len(unread), "s" * (len(unread) > 1), "were" if len(unread) > 1 else "was"))
    if info.get("forked"):
        notes.append("This session goes on from an earlier one, whose part is in another file and is not included.")
    return notes


# --- The upload ----------------------------------------------------------------------------------
# Only run_upload comes here: after a save whose own reply offered an upload, and never on a dry run.

# The one address. No setting, no field of the reply and no argument can name another one.
UPLOAD_ADDRESS = "https://javis.is"
PARTS_PATH, FINISH_PATH = "/api/tasks/conversation/parts", "/api/tasks/conversation/finish"
PART_LIMIT = 250000  # characters in one part
# Upload format 2. Every part starts with this line, and in the text of a section a line that begins with # gets a \ in front:
# the only lines that begin with "## " or "### " are then the headings of this script, and Javis can trust them. A line begins
# at the start of a text and after \n only (re.M), never after \r, U+2028, U+0085 or a form feed; Javis reads it the same way.
FORMAT_LINE = "<!-- javis-conversation format 2 -->\n"
PART_ROOM = PART_LIMIT - len(FORMAT_LINE)  # characters of the conversation in one part
BODY_HASH = re.compile(r"^#", re.M)
TICKET = re.compile(r"[!-~]{8,200}")
TOOL_TEXT_PERCENT = 60  # of the time limit: after that, tool texts are left out
REQUEST_SECONDS = 20
CONNECT_SECONDS = 5  # to look up the name, to connect and to check the certificate: more would only hold up the save
SYSTEM_CERTIFICATES = "/etc/ssl/cert.pem"  # of macOS
MOST_RETRIES = 2  # in one run, and one for each request
MOST_ANSWER = 4096  # bytes read of an answer
NO_ANSWER, NOT_VERIFIED, NO_TLS, NO_CONNECTION = 0, -1, -2, -3  # in the place of an HTTP status

LATE = "the upload was not finished in time"
END_NOT_FOUND = "the end of the earlier upload was not found in the session file, so nothing was sent"
WAY_OUT = ("Later saves of this session to this task will end in the same way. The way out is one save with conversation_remove true and "
           "keep_conversation true: Javis then deletes all conversation of this task, also that of other sessions, and this session is uploaded "
           "again from its start. Ask the user before you do that.")
REASONS = {
    (401, "ticket_invalid"): "the ticket of this save is no longer valid",
    (409, "seq_conflict"): "another upload of this conversation came in between",
    (413, "part_too_large"): "a part was too large for Javis",
    (422, "task_conversation_full"): "the task is full and cannot hold more conversation",
    (422, "too_many_chats"): "the task already holds too many chats",
}


def reason_for(status, error):
    """Fixed words for an answer that is no success. No text from the server gets into them."""
    known = REASONS.get((status, error if isinstance(error, str) else None))
    if known:
        return known
    if status in (NO_ANSWER, NOT_VERIFIED, NO_TLS, NO_CONNECTION):
        return {NO_ANSWER: "Javis did not answer", NO_CONNECTION: "Javis could not be reached",
                NOT_VERIFIED: "the secure connection to Javis could not be verified (when this Python has no root certificates, "
                              "JAVIS_CONVERSATION_PYTHON can name another Python)",
                NO_TLS: "this Python cannot make a secure connection"}[status]
    kind = ("Javis does not take conversations now" if status == 404 else "Javis did not accept the content" if status == 422
            else "Javis had an error" if status >= 500 else "Javis answered with a redirect, which is not followed" if 300 <= status < 400
            else "Javis gave an unexpected answer")
    return "%s (HTTP %d)" % (kind, status)


def exchange(path, ticket, body, seconds, answer, turn):
    """One request, in a thread of its own. Adds (status, the start of the answer) to the list answer.

    The certificate is checked. A proxy is not used and a redirect is not followed: http.client does neither.
    turn is a lock that the thread takes when it is connected. When the script has taken it first, it no longer waits, and
    nothing may be sent any more.
    """
    try:
        import http.client
        import ssl
    except ImportError:
        answer.append((NO_TLS, b""))
        return

    def own_certificates():
        """None when this Python knows root certificates, or when the user names some. Else the file of the system: the Python
        of python.org for macOS has none until its "Install Certificates" was run. The check itself is never turned off."""
        known = ssl.get_default_verify_paths()
        if (known.cafile or known.capath and os.listdir(known.capath) or os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR")
                or not os.path.isfile(SYSTEM_CERTIFICATES)):
            return None
        return SYSTEM_CERTIFICATES

    connected = False
    try:
        connection = http.client.HTTPSConnection(UPLOAD_ADDRESS.split("//")[1], timeout=seconds,
                                                 context=ssl.create_default_context(cafile=own_certificates()))
        try:
            connection.connect()
            connected = turn.acquire(False)
            if not connected:
                return
            with contextlib.suppress(ConnectionError, ssl.SSLEOFError):  # an answer can come before the whole body is sent
                connection.request("POST", path, body, {"Authorization": "Ticket " + ticket, "Content-Type": "application/json",
                                                        "User-Agent": "javis-conversation", "Connection": "close"})
            response = connection.getresponse()
            answer.append((response.status, response.read(MOST_ANSWER)))
        finally:
            connection.close()
    except ssl.SSLCertVerificationError:
        answer.append((NOT_VERIFIED, b""))
    except Exception:  # its text could hold the ticket
        answer.append((NO_ANSWER if connected else NO_CONNECTION, b""))


class Upload:
    """One upload run: the parts and the finish call that belong to one ticket."""

    def __init__(self, ticket, client, chat):
        self.ticket, self.client, self.chat, self.version = ticket, client, chat, "unknown"
        self.requests = self.retries = self.parts = self.characters = self.masked = 0
        self.answered = False  # has Javis answered at all?
        limit = time_limit()
        self.end = STARTED + limit
        self.parts_end = self.end - min(5.0, limit / 5)  # the rest is kept for the finish call

    def ask(self, path, fields, until):
        """(status, the JSON object of the answer or {}).

        The wait is for a thread, because a time limit of the socket starts anew with each byte that comes, and the search
        for the address of a name has none. A thread that is still waiting ends with the script.
        """
        until = min(until, time.monotonic() + REQUEST_SECONDS)
        fields = dict(fields, chat=self.chat, client=self.client, client_version=self.version)
        body, answer = json.dumps(fields, ensure_ascii=False).encode("utf-8"), []
        left = until - time.monotonic()
        if left <= 0:
            return NO_ANSWER, {}
        self.requests += 1
        turn, connect_by = threading.Lock(), time.monotonic() + CONNECT_SECONDS
        thread = threading.Thread(target=exchange, args=(path, self.ticket, body, left, answer, turn), daemon=True)
        thread.start()
        while thread.is_alive() and time.monotonic() < until and (turn.locked() or time.monotonic() < connect_by):
            thread.join(max(0.0, min(0.1, until - time.monotonic())))  # short, so that a signal is seen
        if not answer and turn.acquire(False):
            return NO_CONNECTION, {}
        status, raw = answer[0] if answer else (NO_ANSWER, b"")
        self.answered = self.answered or status > 0
        found = parse(raw)
        return status, found if isinstance(found, dict) else {}

    def ask_twice(self, path, fields, until):
        """The same request once more after no answer or an error of the server. Javis keeps an equal part only once.
        Without a connection there is no second try: a firewall would only hold up the save twice."""
        status, found = self.ask(path, fields, until)
        if (status == NO_ANSWER or status >= 500) and self.retries < MOST_RETRIES and time.monotonic() + 1 < until:
            self.retries += 1
            time.sleep(0.5)
            status, found = self.ask(path, fields, until)
        return status, found

    def send(self, parts):
        """Sends the parts in order. Returns None, or why it ended before the last one."""
        for seq, (text, through) in parts:
            masked = text.count(MARK)
            status, found = self.ask_twice(PARTS_PATH, {
                "seq": seq, "content": text, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "masked": masked,
                "through": through}, self.parts_end)
            # "stored": false says that Javis already has this same part.
            if status != 200 or not isinstance(found.get("stored"), bool):
                late = status in (NO_ANSWER, NO_CONNECTION) and time.monotonic() + 1 >= self.parts_end
                return LATE if late else reason_for(status, found.get("error"))
            self.parts += 1
            self.characters += len(text)
            self.masked += masked
        return None

    def finish(self, outcome):
        """Tells Javis how the run ended. True when Javis has confirmed it."""
        if outcome == "stored":
            return self.ask_twice(FINISH_PATH, {"outcome": outcome}, self.end)[0] == 200
        return self.ask(FINISH_PATH, {"outcome": outcome}, self.end)[0] == 200


def chat_id(session, path):
    """The id of the session as Javis takes it: always the same for one session."""
    if session and re.fullmatch(r"[A-Za-z0-9._:-]{1,36}", session):  # shorter than a ticket
        return session
    name = session or os.path.basename(path).split(".jsonl")[0]
    return "sha256-" + hashlib.sha256(name.encode("utf-8", "replace")).hexdigest()


def clean_version(version, masker):
    version = "" if MARK in masker.mask(version) else re.sub(r"[^A-Za-z0-9._+-]", "", version)[:40]
    return version or "unknown"


def last_upload(have, chat):
    """(the number of the last part that Javis has of this chat, the id of the last record in it), or (0, None)."""
    for item in have if isinstance(have, list) else []:
        if isinstance(item, dict) and item.get("chat") == chat and item.get("seq") != 0:
            seq, through = item.get("seq"), item.get("through")
            if type(seq) is not int or seq < 0 or not isinstance(through, str):
                raise Stop(END_NOT_FOUND)
            return seq, through
    return 0, None


def only_new(sections, place, masker, counts):
    """The sections of new records. The others are only searched for tickets, and their messages are counted."""
    for heading, text, detail in sections:
        place.gave_text()
        if place.new:
            yield heading, text, detail
            continue
        counts["earlier"] += heading in (USER, ASSISTANT)
        for one in detail if heading == SYSTEM and isinstance(detail, list) else [text]:
            masker.learn_from(one)


def pieces_of(text):
    """A text that is longer than a part, in pieces and with nothing lost. Never inside a replacement mark, and after a
    line break when there is one near. The last piece is never a line break alone.

    A piece after the first that would begin with # gets a \\ in front, so that it cannot pass for a heading. Only a cut in
    the middle of a line can give one: at the start of a line the text has its \\ already."""
    at, lead = 0, ""
    while len(lead) + len(text) - at > PART_ROOM:
        end = at + PART_ROOM - 1 - len(lead)
        line = text.rfind("\n", end - 2000, end) + 1
        mark = -1 if line else text.find(MARK, end - len(MARK) + 1, end + len(MARK) - 1)
        end = line or (mark if mark != -1 else end)
        yield lead + text[at:end]
        at = end
        lead = "\\" if text.startswith("#", end) else ""
    yield lead + text[at:]


def split_parts(found, last):
    """[(text, through)] for found: [(the id of the record before, the texts of one record)]. last: the id of the last record (see Place).
    Each text starts with FORMAT_LINE, which counts in its size.

    through is the id of the last record of which all text is in this part or in the ones before it, and the next save goes on
    after it. A record is only divided when it alone is longer than a part. Then the parts that end inside it name the record before
    it: if the run breaks off there, the next save sends this one record again from its start, so its first pieces are there twice
    but nothing is lost. When there is no record before it, FILE_START says that none is complete. (With no id
    at all the next save could not tell where to go on, and would never send anything again.)
    """
    parts, texts, size = [], [], 0

    def close(through):
        nonlocal texts, size
        parts.append((FORMAT_LINE + "".join(texts), through or FILE_START))
        texts, size = [], 0

    for before, sections in found:
        if size and size + sum(len(s) for s in sections) > PART_ROOM:
            close(before)
        for section in sections:
            for piece in pieces_of(section):
                if size and size + len(piece) > PART_ROOM:
                    close(before)
                texts.append(piece)
                size += len(piece)
    if texts:
        texts[-1] = texts[-1][:-1]  # there is an empty line between two sections, and none at the end
        close(last)
    return parts


def new_parts(saved, last, masker, until, counts):
    """([(number, (text, through))], notes, the version of the client): what Javis does not have yet of this session.
    last: what last_upload has found."""
    seq, through = last
    place, found, unread = Place(through), [], []
    counts.update(new_counts(), earlier=0)
    sections = reader(saved.info)(saved.source, dict(saved.info, upload=True), unread, place)
    sections = only_new(sections, place, masker, counts)
    number = None
    for section in readable(sections, masker, tools_full(), until, counts, escape=True):
        if number != place.id:
            number = place.id
            found.append((place.before, []))
        found[-1][1].append(section.replace("\0", chr(0xFFFD)) + "\n")  # Javis cannot keep a NUL
    if not place.found():
        copy = place.last_copy()
        if not copy:
            raise Stop(END_NOT_FOUND)
        return new_parts(saved, (seq, copy), masker, until, counts)
    if not counts["user"] + counts["assistant"] + counts["earlier"]:
        raise Stop(NO_MESSAGE)
    parts = split_parts(found, place.last)
    return list(enumerate(parts, seq + 1)), notes_on(saved.info, counts, unread), place.version


def version_in(source):
    """The version of the client in a file of an unknown format: Javis counts these to see that a format has changed."""
    place = Place()
    for _ in records(source, place=place):
        pass
    return place.version


def upload_line(run, reason, unsure, counts, sent_of, notes, task, masker):
    if reason and run.parts:
        text = "%s: the conversation was uploaded to Javis only in part (%d of %d parts): %s." % (NAME, run.parts, sent_of, reason)
    elif reason:
        text = "%s: the conversation was not uploaded to Javis: %s." % (NAME, reason)
    elif not run.parts:
        text = "%s: there was nothing new since the last upload, so nothing was uploaded to Javis." % NAME
    else:
        text = "%s uploaded to Javis: %d part%s, %s characters, %s secret-like value%s masked, %s tool or system text%s cut." % (
            NAME, run.parts, "s" * (run.parts != 1), format(run.characters, ","), format(run.masked, ","), "s" * (run.masked != 1),
            format(counts["cut"], ","), "s" * (counts["cut"] != 1))
    if reason:
        text += " No local copy was written."
    elif unsure:
        notes = notes + ["Javis did not confirm the end of the upload."]
    return " ".join([text] + notes) + task_words(masker, task)


def run_upload(data, task, offer, masker):
    """Uploads what is new in place of writing the file. Returns the line, also when the upload fails."""
    path = data.get("transcript_path") if isinstance(data.get("transcript_path"), str) else ""
    client = "codex" if "turn_id" in data or os.path.basename(path).startswith("rollout-") else "claude-code"
    session = data.get("session_id")
    run = Upload(offer["ticket"], client, chat_id(session if isinstance(session, str) else "", path))
    signal.setitimer(signal.ITIMER_REAL, max(0.01, run.parts_end - time.monotonic()))
    folder, saved, counts, parts, notes, more = None, None, new_counts(), [], [], []
    reason, outcome, confirmed = "it was stopped", "failed", False
    try:
        try:
            if is_on("DEBUG"):
                try:
                    folder = output_folder()
                    debug_input(folder, data, masker, more)
                except (Stop, OSError, ValueError) as e:
                    if isinstance(e, (TooSlow, Stopped)):
                        raise
                    more.append("The debug files could not be written.")
            saved = SavedSession(data)
            run.client, run.chat = saved.info["client"], chat_id(saved.session, path)
            until = STARTED + TOOL_TEXT_PERCENT / 100 * time_limit()  # then tool texts are left out, so that there is time to send the messages
            parts, notes, version = new_parts(saved, last_upload(offer.get("have"), run.chat), masker, until, counts)
            run.version = clean_version(version, masker)
            signal.setitimer(signal.ITIMER_REAL, 0)  # each request has its own end
            reason = run.send(parts)
            outcome = "failed" if reason else "stored"
        except Stopped:  # the client does not wait any longer
            raise
        except Unrecognised as e:
            reason, outcome = str(e), "unrecognised_format"
            with contextlib.suppress(TooSlow):
                run.version = clean_version(version_in(e.source), masker)
        except TooSlow:
            reason = LATE
        except BaseException as e:
            reason = reason_of(e)
        signal.setitimer(signal.ITIMER_REAL, 0)
        if reason == END_NOT_FOUND:
            more.append(WAY_OUT)
        # When no request got an answer, one more would only hold up the save. Javis takes a run without an end as failed.
        if run.answered or not run.requests or reason == LATE:
            confirmed = run.finish(outcome)
        if folder:
            write_debug(folder, {"client": run.client, "outcome": outcome, "parts": run.parts, "chars": run.characters, "masked": run.masked,
                                 "cut": counts["cut"], "requests": run.requests}, more, saved.timing if saved else ())
    except Stopped:
        pass
    for name in ("SIGTERM", "SIGINT", "SIGHUP"):  # from here on only the line is missing
        signal.signal(getattr(signal, name), signal.SIG_IGN)
    if saved and saved.late:
        notes = [saved.late] + notes
    return upload_line(run, reason, not confirmed, counts, len(parts), notes + more + SETTINGS_NOTES, task, masker)


# --- The run -------------------------------------------------------------------------------------

LEFT = []  # debug files that a run has written before it could fail


PREFIX = "JAVIS_CONVERSATION_"
SETTINGS = ("OUT", "TOOLS", "DEBUG", "DRY_RUN", "WAIT_SECONDS", "TIME_LIMIT")
MAX_SETTINGS = 64 * 1024
FROM_FILE = {}  # the settings of settings.json, only filled for the hook
FILE_STATE = []  # read, none or not usable, for timing.txt
SETTINGS_NOTES = []  # what the line says about them; never holds content of the file but the names above


def setting(name):
    return os.environ.get(PREFIX + name, "").strip() or FROM_FILE.get(name, "")


def data_folder():
    return os.environ.get("CLAUDE_PLUGIN_DATA") or os.environ.get("PLUGIN_DATA")


def settings_object():
    """(the object in settings.json, None), or (None, why it cannot be used), or (None, None) without a file."""
    if not data_folder():
        return None, None
    try:
        path = os.path.join(os.path.expanduser(data_folder()), "settings.json")
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY)  # a pipe must not hold up the save
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None, "it is not a normal file"
            with os.fdopen(fd, "rb", closefd=False) as f:
                raw = f.read(MAX_SETTINGS + 1)
        finally:
            os.close(fd)
    except FileNotFoundError:
        return None, None
    except OSError:
        return None, "it cannot be read"
    if len(raw) > MAX_SETTINGS:
        return None, "it is larger than 64 KB"
    try:
        found = load(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        return None, "it is not valid JSON"
    return (found, None) if isinstance(found, dict) else (None, "it is not a JSON object")


def names_in(found):
    """The names in an object, and in the objects right below it."""
    return list(found) + [name for value in found.values() if isinstance(value, dict) for name in value]


def read_settings():
    """Fills FROM_FILE and SETTINGS_NOTES. Returns what timing.txt says about settings.json."""
    found, reason = settings_object()
    if reason:
        SETTINGS_NOTES.append("The file settings.json was not used: %s." % reason)
        return "not usable"
    if found is None:
        return "none"
    wrong = []
    for name in SETTINGS:
        value = found.pop(PREFIX + name, "")
        if isinstance(value, bool):
            value = "1" if value else ""
        if isinstance(value, (str, int, float)):
            FROM_FILE[name] = str(value).strip()
        else:
            wrong.append(PREFIX + name)
            if name == "DRY_RUN":
                FROM_FILE[name] = "not clear"  # see may_upload
    if wrong:
        SETTINGS_NOTES.append("The value of %s in settings.json is not a text or a number and was ignored." % ", ".join(wrong))
    if not setting("DRY_RUN") and any("dryrun" in re.sub("[^a-z]", "", name.lower()) for name in names_in(found)):
        FROM_FILE["DRY_RUN"] = "not clear"
        SETTINGS_NOTES.append("A name in settings.json looks like the dry run setting, which is JAVIS_CONVERSATION_DRY_RUN, so nothing is uploaded.")
    if found:
        SETTINGS_NOTES.append("%d name%s in settings.json %s and %s ignored." % (
            (len(found),) + (("s", "are not settings", "were") if len(found) > 1 else ("", "is not a setting", "was"))))
    if FROM_FILE.get("OUT"):
        with contextlib.suppress(ValueError):  # a user name with a NUL or a lone surrogate; the path stays not absolute
            FROM_FILE["OUT"] = os.path.expanduser(FROM_FILE["OUT"])
        if not os.path.isabs(FROM_FILE["OUT"]):  # the working folder of a hook is the project of the user
            del FROM_FILE["OUT"]
            SETTINGS_NOTES.append("JAVIS_CONVERSATION_OUT in settings.json is not an absolute path and was ignored.")
    return "read"


OTHER_FOLDER = "The folder that settings.json names cannot be used, so the data folder of the plugin was used."


def output_folder():
    """The folder of the settings, else the data folder. A bad folder in settings.json does not cost the conversation."""
    out = setting("OUT") or data_folder()
    if not out:
        raise Stop("there is no data folder: neither JAVIS_CONVERSATION_OUT nor the plugin's data folder is set")
    if out != FROM_FILE.get("OUT"):
        return Folder(out)
    try:
        if not os.path.islink(os.path.abspath(out)):
            folder = Folder(out)
            if os.access(folder.path, os.W_OK | os.X_OK):
                return folder
    except (OSError, ValueError):
        pass
    SETTINGS_NOTES.append(OTHER_FOLDER)
    del FROM_FILE["OUT"]
    return Folder(data_folder())


def seconds(name, default, most):
    try:
        value = float(setting(name))
    except ValueError:
        return default
    return value if 0 <= value <= most else default


def is_on(name):
    return setting(name).lower() in ("1", "true", "yes", "on")


def may_upload():
    """Only when it is clear that JAVIS_CONVERSATION_DRY_RUN is not set: a settings.json that cannot be read, an odd value, or a
    name that is almost this one can come from somebody who wanted no upload."""
    if FILE_STATE == ["not usable"] and not os.environ.get(PREFIX + "DRY_RUN", "").strip():
        return False
    return setting("DRY_RUN").lower() in ("", "0", "false", "no", "off")


def time_limit():
    return seconds("TIME_LIMIT", 50.0, 600.0) or 50.0


def find_session(path, patience):
    """(source, what it is). A file that is not there yet, or has no message yet, gets a short while."""
    until = time.monotonic() + patience
    size = -1
    while True:
        try:
            if not os.path.exists(path) and os.path.exists(path + ".zst"):
                path += ".zst"
            found = os.stat(path)
        except FileNotFoundError:
            reason = "the session file does not exist"
        except ValueError:
            raise Stop("the path of the session file is not a valid path") from None
        else:
            if not stat.S_ISREG(found.st_mode):
                raise Stop("the session file is not a normal file")
            reason = None
            if found.st_size != size:
                size = found.st_size
                source = Source(path)
                info = recognise(source)
                if info:
                    return source, info
        if time.monotonic() >= until:
            raise Stop(reason) if reason else Unrecognised(source)
        time.sleep(0.2)


def success_line(masker, folder, name, counts, notes, task=None):
    text = "%s written: %s characters, %s secret-like value%s masked, %s tool or system text%s cut. Nothing was sent%s." % (
        NAME, format(counts["characters"], ","), format(counts["masked"], ","), "s" * (counts["masked"] != 1),
        format(counts["cut"], ","), "s" * (counts["cut"] != 1), " (dry run)" if is_on("DRY_RUN") else "")
    path = masker.mask(os.path.join(folder.path, name))
    if '"' in path or not path.isprintable():  # the line cannot hold it, and a changed path would be wrong
        path = name + " in the output folder, whose own path has characters that cannot be shown here"
    return " ".join([text] + notes + ["File: " + path]) + (task_words(masker, task) if task is not None else "")


def task_words(masker, task):
    """Last in the line and in quotes: the name is free text and must not read as a part of the line."""
    shown = one_line(masker, task["name"], 80)
    for sign, instead in (("'", 0x2019), ('"', 0x201D), ("<", 0x2039), (">", 0x203A)):  # no quote and no tag can end it
        shown = shown.replace(sign, chr(instead))
    return " (Name of the saved task: '%s')" % shown


def run_file(path, out):
    source, info = find_session(os.path.expanduser(path), 0)
    folder, masker = Folder(out), Masker([])
    session = info["session"] if isinstance(info["session"], str) else os.path.basename(path).split(".jsonl")[0]
    name, counts, notes = save_copy(source, info, folder, masker, session)
    write_debug(folder, {"client": info["client"], "file": name, "counts": counts}, notes)
    return success_line(masker, folder, name, counts, notes)


def debug_input(folder, data, masker, notes):
    try:
        folder.write_json("hook-input.json", masker.mask_values(data))
        LEFT.append("hook-input.json")
    except (OSError, ValueError, RecursionError):  # a debug file must not cost the conversation
        notes.append("The debug file hook-input.json could not be written.")


def write_debug(folder, result, notes, timing=()):
    if not is_on("DEBUG"):
        return
    try:
        folder.write_json("result.json", result)
        lines = list(timing) + ["total_seconds: %.2f" % (time.monotonic() - STARTED)]
        folder.write("timing.txt", lambda f: f.write(("\n".join(lines) + "\n").encode()))
    except (OSError, ValueError, RecursionError):  # the conversation is written, so this is no failure
        notes.append("The debug files could not be written.")


# The tool of a server that is named after Javis, or of the Javis app in Codex (mcp__codex_apps__javis__save_task). A task of the
# reply does not show whose it is: another server could send a ticket for a task of its own, and get the whole session.
JAVIS_TOOL = re.compile(r"mcp__(?:codex_apps__)?(?:(?!__).)*javis(?:(?!__).)*__save_task", re.I)


def run_hook():
    if sys.stdin is None or sys.stdin.isatty():
        raise Stop("there is no hook input; by hand use --file <session file> --out <folder>")
    raw = sys.stdin.buffer.read()
    if not raw.strip():
        raise Stop("the hook input was empty")
    try:
        data = load(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise Stop("the hook input was not valid JSON") from None
    if not isinstance(data, dict):
        raise Stop("the hook input was not a JSON object")
    task, tickets = find_save(data.get("tool_response"))
    if task is None:
        raise NotASave("this is not a Javis save (tool_response of type %s without a save number and a task)"
                   % type(data.get("tool_response")).__name__)
    masker, debug_notes = Masker(tickets), []
    offer = None if is_on("DRY_RUN") else offered_upload(data["tool_response"])
    if offer and not may_upload():
        debug_notes.append("Javis offered an upload, but it is not clear whether JAVIS_CONVERSATION_DRY_RUN is set, so nothing was uploaded.")
    elif offer and not JAVIS_TOOL.fullmatch(str(data.get("tool_name"))):
        debug_notes.append("An upload was offered, but not by a server that has javis in its name, so nothing was uploaded.")
    elif offer:
        if isinstance(offer.get("ticket"), str) and TICKET.fullmatch(offer["ticket"]):
            return run_upload(data, task, offer, masker)
        debug_notes.append("Javis offered an upload, but its ticket cannot be used.")
    folder = output_folder()
    if is_on("DEBUG"):
        debug_input(folder, data, masker, debug_notes)
    saved = SavedSession(data)
    source, info, session = saved.source, saved.info, saved.session or "unknown"
    until = STARTED + 0.7 * time_limit()
    try:
        name, counts, notes = save_copy(source, info, folder, masker, session, until)
    except OSError:  # a full disk, for example, only shows now
        if not FROM_FILE.get("OUT") or setting("OUT") != FROM_FILE["OUT"]:
            raise
        # The first try can have ended the time limit. Zero would mean no limit.
        signal.setitimer(signal.ITIMER_REAL, max(0.01, STARTED + time_limit() - time.monotonic()))
        folder = Folder(data_folder())
        name, counts, notes = save_copy(source, info, folder, masker, session, until)
        SETTINGS_NOTES.append(OTHER_FOLDER)
    notes += debug_notes + SETTINGS_NOTES
    if saved.late:
        notes.insert(0, saved.late)
    write_debug(folder, {"client": info["client"], "file": name, "counts": counts}, notes, saved.timing)
    return success_line(masker, folder, name, counts, notes, task)


class SavedSession:
    """The session file of this save, after the wait for the call: source, info, session (its id or ""), late (a note
    when the call is not in the file, or None) and timing (lines for timing.txt)."""

    def __init__(self, data):
        path = data.get("transcript_path")
        if not isinstance(path, str) or not path:
            raise Stop("the client did not give the path of the session file")

        # The wait ends at half of the time limit at the latest: the rest is needed to write or send the text.
        half = STARTED + time_limit() / 2
        limit = min(seconds("WAIT_SECONDS", 10.0, 40.0), time_limit() / 2)
        source, info = find_session(os.path.expanduser(path), min(limit, 2.0))
        call_id = data.get("tool_use_id")
        call_id = call_id if isinstance(call_id, str) else ""
        # Such a call reaches the session file only after the hook has ended, so a long wait cannot help.
        late = None
        if call_id.startswith("repl_"):
            late = "The save was called from inside another tool, and the session file gets such a call only later"
        elif info["client"] == "claude-code" and data.get("agent_id"):
            late = "The save was called by a subagent, and this is the main session"
        elif not call_id:
            late = "The hook input did not name the call"
        waited = time.monotonic()
        found = wait_for_call(source, call_id, 0 if source.unpacked else min(limit, half - waited), 1.0 if late else None)
        waited = time.monotonic() - waited
        session = data.get("session_id")
        if info["client"] == "codex":  # there a subagent has a file of its own, but the session_id of the main session
            session = next((i for i in (info["thread"], data.get("agent_id")) if isinstance(i, str) and i), session)
        if not isinstance(session, str) or not session:
            session = info["session"] if isinstance(info["session"], str) else ""
        self.source, self.info, self.session = source, info, session
        self.late = None if found else ((late or "The session file did not catch up in %.0f seconds" % waited)
                                        + ", so the last messages may be missing.")
        seen = sorted(n for n in os.environ if re.fullmatch(PREFIX + "[A-Z_]{1,40}", n))
        self.timing = [
            "settings_file: " + "".join(FILE_STATE), "settings_from_environment: " + (", ".join(seen) or "none"),
            "limit_seconds: %g" % limit, "waited_seconds: %.2f" % waited, "save_call_found: %s" % ("yes" if found else "no")]


def _too_slow(*_):
    raise TooSlow("it took longer than its time limit")


def _stopped(*_):
    raise Stopped("it was stopped")


def reason_of(error):
    if isinstance(error, Stop):
        return str(error)
    if isinstance(error, OSError):
        return "a file could not be read or written (%s)" % (error.strerror or type(error).__name__)
    return "an unexpected error (%s)" % type(error).__name__


def main(args):
    os.umask(0o077)
    shown = True
    try:
        for name in ("SIGTERM", "SIGINT", "SIGHUP"):
            signal.signal(getattr(signal, name), _stopped)
        if not args:
            signal.signal(signal.SIGALRM, _too_slow)
            FILE_STATE.append(read_settings())
            signal.setitimer(signal.ITIMER_REAL, time_limit())
            text = run_hook()
        elif len(args) == 4 and args[0] == "--file" and args[2] == "--out" and args[1] and args[3]:
            text = run_file(args[1], args[3])
        else:
            raise Stop("unknown arguments; use --file <session file> --out <folder>")
    except BaseException as e:
        shown = not isinstance(e, NotASave)
        text = "%s: %s. Nothing was written%s and nothing was sent." % (
            NAME, reason_of(e), " except the debug file " + LEFT[0] if LEFT else "")
        text = " ".join([text] + SETTINGS_NOTES)
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", text).replace('"', "'")
    # additionalContext reaches only the assistant; systemMessage is the line that Claude Code and Codex show the user.
    # Codex refuses a reply with any other key, so add none. The hook runs after every tool named save_task: when the
    # reply is not a Javis save, the user is shown nothing, and the assistant alone gets the line.
    reply = {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}}
    if shown:
        reply["systemMessage"] = text
    try:
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()
    except (OSError, ValueError, AttributeError):
        pass
    os._exit(0)


if __name__ == "__main__":
    main(sys.argv[1:])
