"""Lexical helpers for the bounded PowerShell reader and shell command lists."""
from __future__ import annotations

import ntpath
import os
import re
from typing import NamedTuple


class Stage(NamedTuple):
    incoming: str
    command: str
    output: list[str]


_QUOTED = r"""'(?:[^']|'')*'|"(?:[^"]|"")*" """
_QUOTED = _QUOTED.strip()
_REDIRECT = re.compile(
    r"""(?:[0-9*])?(?:>>?|<)(?:&[0-9-]+)?|&>>?"""
)
_TARGET = re.compile(_QUOTED + r"""|[^\s'"<>;&|(){}]+""")
_SMART_SYNTAX = frozenset("‘’‚‛“”„‟–—―\u2212")
_GROUPS = {"(": ")", "{": "}"}


def split_commands(raw: str, dialect: str) -> list[Stage]:
    """Split only at documented top-level operators, keeping original stage text."""
    ps = dialect == "powershell"
    cmd = dialect == "cmd"
    posix = dialect == "posix"
    if any(c in _SMART_SYNTAX for c in raw):
        raise ValueError("ambiguous shell punctuation")
    if (any(ord(c) < 32 and c not in "\t\r\n" for c in raw)
            or any(c.isspace() and c not in " \t\r\n" for c in raw)
            or (cmd and any(c in raw for c in "^%!"))):
        raise ValueError("shell syntax")
    stages, groups, fragments, outputs = [], [], [], []
    incoming, quote = "", ""
    start = i = 0
    while i < len(raw):
        ch = raw[i]
        if ch == "\\" and posix and quote != "'":
            if i + 1 == len(raw) or raw[i + 1] in "\r\n":
                raise ValueError("shell continuation")
            i += 2
            continue
        if ch == chr(96) and (ps or not quote):
            raise ValueError("backtick syntax")
        if quote:
            if ch == quote:
                if ps and raw[i:i + 2] == ch * 2:
                    i += 2
                    continue
                quote = ""
            i += 1
            continue
        if ch == '"' or (ch == "'" and not cmd):
            quote = ch
            i += 1
            continue
        if ch == "#" and not cmd and (i == 0 or raw[i - 1].isspace() or raw[i - 1] in ";|&"):
            raise ValueError("shell comment")
        if ch in _GROUPS:
            groups.append(_GROUPS[ch])
        elif ch in ")}":
            if not groups or groups.pop() != ch:
                raise ValueError("unbalanced group")
        if not groups and ch in "<>&*0123456789":
            # An fd prefix must start a token. A bare > can follow a word.
            prefixed = i == 0 or raw[i - 1].isspace() or raw[i - 1] in ";|&"
            if ch in "<>" or prefixed:
                match = _REDIRECT.match(raw, i)
                if match:
                    operator = match[0]
                    if (operator.startswith("&") and (ps or cmd)) or "<" in operator:
                        raise ValueError("unsupported redirection")
                    if match.end() < len(raw) and raw[match.end()] in "><":
                        raise ValueError("unsupported redirection")
                    fragments.append(raw[start:i])
                    i = match.end()
                    if "&" in operator[1:]:
                        if operator != "2>&1" or (i < len(raw) and raw[i] not in " \t\r\n;|&"):
                            raise ValueError("unsupported file descriptor")
                    else:
                        while i < len(raw) and raw[i] in " \t":
                            i += 1
                        target = _TARGET.match(raw, i)
                        if target is None or (target.end() < len(raw) and raw[target.end()] not in " \t\r\n;|&>"):
                            raise ValueError("redirection target")
                        if cmd and target[0].startswith("'"):
                            raise ValueError("cmd quoting")
                        outputs.append(target[0])
                        i = target.end()
                    start = i
                    continue
        if not groups and ch in ";|&\r\n":
            if ch == ";" and cmd:
                raise ValueError("cmd separator")
            end = i + 1
            if ch in "|&\r" and raw[end:end + 1] == {"|": "|", "&": "&", "\r": "\n"}[ch]:
                end += 1
            separator = raw[i:end]
            if separator == "&" and not cmd:
                if not ps or raw[start:i].strip() or fragments or outputs:
                    raise ValueError("background command")
                i = end
                continue
            command = "".join([*fragments, raw[start:i]]).strip()
            if command:
                stages.append(Stage(incoming, command, outputs))
                incoming = separator
                fragments, outputs = [], []
            elif outputs or fragments or ch not in "\r\n":
                raise ValueError("empty shell stage")
            start = i = end
            continue
        i += 1
    if quote or groups:
        raise ValueError("unbalanced shell syntax")
    command = "".join([*fragments, raw[start:]]).strip()
    if command:
        stages.append(Stage(incoming, command, outputs))
    elif outputs or fragments or incoming in {"|", "&&", "||", "&"}:
        raise ValueError("incomplete shell command")
    if not stages:
        raise ValueError("empty command")
    return stages


def system_windows_shell(exe: str, name: str) -> bool:
    """Known installation directories for explicit wrappers."""
    if re.fullmatch(r"[A-Za-z0-9_.-]+", exe):
        return True
    if not re.match(r"[A-Za-z]:[\\/]", exe):
        return False
    parent = ntpath.dirname(ntpath.normcase(ntpath.normpath(exe)))
    root = os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or r"C:\Windows"
    if name == "cmd":
        dirs = [ntpath.join(root, sub) for sub in ("System32", "SysWOW64", "Sysnative")]
    elif name == "powershell":
        dirs = [ntpath.join(root, sub, "WindowsPowerShell", "v1.0")
                for sub in ("System32", "SysWOW64", "Sysnative")]
    elif name == "pwsh" and re.fullmatch(r"\d+(?:\.\d+)*", ntpath.basename(parent)):
        parent = ntpath.dirname(parent)
        dirs = [ntpath.join(os.environ.get(key) or r"C:\Program Files", "PowerShell")
                for key in ("ProgramFiles", "ProgramW6432")]
    else:
        return False
    return parent in {ntpath.normcase(ntpath.normpath(d)) for d in dirs}


_EXE = re.compile(r"""(?:"([^"]+)"|'([^']+)'|([^\s"']+))(?:[ \t]+|$)""")
_PS_OPTIONS = {"-noprofile", "-noninteractive", "-nologo"}
_WRAPPER_OPTION = re.compile(r"(\S+)(?:[ \t]+|$)")
_POSIX_QUOTE_PIECE = r"""'[^']*'|"(?:[^"\\$`]|\\[^\r\n])*"|\\['"]"""
_POSIX_QUOTED_ARGUMENT = re.compile(r"(?:" + _POSIX_QUOTE_PIECE + r")+")
_POSIX_DOUBLE_ESCAPE = re.compile(r'\\(["\\$`])')


def command_head(raw: str) -> tuple[str, str]:
    match = _EXE.match(raw)
    if not match:
        return "", raw
    return next(x for x in match.groups() if x is not None), raw[match.end():]


def wrapper_script(exe: str, name: str, tail: str, *, posix: bool = False) -> str:
    cmd = name == "cmd"
    # Codex renders argv with POSIX quoting, including doubled backslashes
    # inside the quoted Windows executable path.
    encoded = not cmd and "\\\\" in exe and bool(re.fullmatch(r"(?:[^\\]|\\\\)+", exe))
    if encoded:
        exe = exe.replace("\\\\", "\\")
    if not system_windows_shell(exe, name):
        raise ValueError("unknown shell executable")
    allowed = {"/d", "/s", "/q"} if cmd else _PS_OPTIONS
    entry = {"/c", "/k"} if cmd else {"-command", "-c"}
    while match := _WRAPPER_OPTION.match(tail):
        option = match[1].lower()
        tail = tail[match.end():]
        if option in entry:
            break
        if option not in allowed:
            raise ValueError("unsupported shell option")
    else:
        raise ValueError("missing command flag")
    tail = tail.strip()
    if not tail:
        raise ValueError("missing script")
    if not cmd and (encoded or (posix and tail[0] in "'\"" and tail[0] in tail[1:-1])):
        if not _POSIX_QUOTED_ARGUMENT.fullmatch(tail):
            raise ValueError("ambiguous wrapper quoting")
        pieces = []
        for match in re.finditer(_POSIX_QUOTE_PIECE, tail):
            piece = match[0]
            if piece.startswith('"'):
                pieces.append(_POSIX_DOUBLE_ESCAPE.sub(r"\1", piece[1:-1]))
            elif piece.startswith("'"):
                pieces.append(piece[1:-1])
            else:
                pieces.append(piece[1])
        return "".join(pieces)
    if tail[0] in ('"', "'") and (not cmd or tail[0] == '"'):
        if tail[-1] != tail[0] or tail[0] in tail[1:-1]:
            raise ValueError("ambiguous wrapper quoting")
        return tail[1:-1]
    return tail


class Word(NamedTuple):
    value: str
    literal: bool = False


_PS_TOKEN = re.compile(_QUOTED + r"""|,|[^\s'",$;&|(){}<>@#]+|\$[^\s'",;&|(){}<>@#]+""")
_VARIABLE = re.compile(r"\$(?:env:USERPROFILE|[A-Za-z_][A-Za-z_0-9]*)(?![\w:])", re.I)
_ASSIGN = re.compile(r"^\$([A-Za-z_][A-Za-z_0-9]*)\s*=(?!=)\s*(.+)$")
_PS_ALIAS = {
    "cat": "get-content", "gc": "get-content", "type": "get-content",
    "ls": "get-childitem", "dir": "get-childitem", "gci": "get-childitem",
    "gi": "get-item", "rvpa": "resolve-path", "sls": "select-string",
    "select": "select-object", "where": "where-object", "?": "where-object",
    "foreach": "foreach-object", "%": "foreach-object",
    "sort": "sort-object", "measure": "measure-object",
    "ft": "format-table", "fl": "format-list", "fw": "format-wide", "fhx": "format-hex",
    "echo": "write-output", "write": "write-output", "jp": "join-path",
    "gl": "get-location", "pwd": "get-location",
    "cd": "set-location", "chdir": "set-location", "sl": "set-location",
    "ni": "new-item", "mkdir": "new-directory", "md": "new-directory",
    "sc": "set-content", "ac": "add-content", "cp": "copy-item",
    "copy": "copy-item", "cpi": "copy-item", "iwr": "invoke-webrequest", "irm": "invoke-restmethod",
}
_WILDCARDS = frozenset("*?[")
_PATH_OPTIONS = {"path": "path", "literalpath": "path"}
_CONTENT_OPTIONS = {"encoding": "value", "value": "value", "nonewline": "switch",
                    "force": "switch", "erroraction": "value"}
_DEFAULT_READ = {"force": "switch", "erroraction": "value"}
_READS = {
    "get-content": {"raw": "switch", "totalcount": "value", "head": "value", "tail": "value",
                    "readcount": "value", "encoding": "value", "delimiter": "value",
                    "asbytestream": "switch"},
    "get-childitem": {"name": "switch", "file": "switch", "directory": "switch",
                      "hidden": "switch", "filter": "value", "include": "value", "exclude": "value",
                      "recurse": "switch", "r": "switch"},
    "get-item": {},
    "get-filehash": {"algorithm": "value"},
    "test-path": {"pathtype": "value", "isvalid": "switch"},
    "resolve-path": {"relative": "switch"},
    "select-string": {"pattern": "value", "inputobject": "value", "simplematch": "switch",
                      "casesensitive": "switch", "list": "switch", "quiet": "switch",
                      "allmatches": "switch", "context": "value", "encoding": "value",
                      "notmatch": "switch", "noemphasis": "switch", "raw": "switch"},
    "split-path": {"parent": "switch", "leaf": "switch", "leafbase": "switch",
                   "extension": "switch", "qualifier": "switch", "noqualifier": "switch",
                   "isabsolute": "switch"},
    "set-location": {},
}
_WRITES = {
    "new-item": {"name": "name", "itemtype": "type", "value": "value", "force": "switch"},
    "new-directory": {"name": "name", "force": "switch"},
    "set-content": _CONTENT_OPTIONS,
    "add-content": _CONTENT_OPTIONS,
    "out-file": {"filepath": "path", "encoding": "value", "inputobject": "value",
                 "append": "switch", "noclobber": "switch", "width": "value",
                 "nonewline": "switch", "force": "switch", "erroraction": "value"},
    "copy-item": {"destination": "destination", "force": "switch",
                  "container": "switch", "passthru": "switch", "erroraction": "value"},
}
_FILTERS = {
    "select-object": "property expandproperty excludeproperty first last skip index unique",
    "sort-object": "property descending ascending unique stable top bottom",
    "measure-object": "property average sum maximum minimum line word character allstats",
    "format-table": "property autosize wrap hidetableheaders",
    "format-list": "property",
    "format-wide": "property column autosize",
    "format-custom": "property depth",
    "out-string": "stream width",
    "convertfrom-json": "inputobject ashashtable depth noenumerate",
    "write-output": "inputobject noenumerate",
    "get-location": "",
    "get-date": "format uformat",
}
_SWITCHES = frozenset(
    "unique descending ascending stable average sum maximum minimum line word character allstats "
    "autosize wrap hidetableheaders stream ashashtable noenumerate".split()
)
_WEB_OPTIONS = {"uri": "uri", "method": "method", "outfile": "path", "timeoutsec": "value",
                "usebasicparsing": "switch", "useragent": "value", "maximumredirection": "value"}
_PROPERTY = r"\$_\.[A-Za-z_][A-Za-z_0-9]*"
_PROPERTY_BLOCK = re.compile(
    r"\{\s*" + _PROPERTY + r"(?:\s+-(?:eq|ne|gt|ge|lt|le|like|notlike|match|notmatch)\s+"
    r"(?:[-\w.]+|" + _QUOTED + r"))?\s*\}", re.I
)


def ps_words(raw: str, variables: dict[str, str], cwd: str) -> list[Word]:
    """Read literal arguments and the few variable forms whose values we track."""
    words = []
    pos = 0
    while pos < len(raw):
        while pos < len(raw) and raw[pos] in " \t":
            pos += 1
        if pos == len(raw):
            break
        match = _PS_TOKEN.match(raw, pos)
        if not match or (match[0] != "," and match.end() < len(raw)
                         and raw[match.end()] not in " ,\t"):
            raise ValueError("PowerShell argument")
        token = match[0]
        pos = match.end()
        if token == ",":
            if not words or words[-1] == Word(","):
                raise ValueError("PowerShell array")
            words.append(Word(","))
            continue
        if chr(96) in token or any(c in token for c in "\r\n"):
            raise ValueError("PowerShell escape")
        quoted = token[0] in "'\""
        if quoted and token[0] == "'":
            words.append(Word(token[1:-1].replace("''", "'"), True))
            continue
        value = token[1:-1] if quoted else token
        if "$" in value:
            if not quoted and not re.fullmatch(_VARIABLE.pattern + r"(?:[\\/][^\$]*)?", value, re.I):
                raise ValueError("PowerShell expansion")
            if re.search(r"\$(?![A-Za-z_])", value) or "$" in _VARIABLE.sub("", value):
                raise ValueError("PowerShell expansion")
            value = _VARIABLE.sub(lambda m: _ps_variable(m[0][1:], variables, cwd), value)
        if quoted:
            value = value.replace('""', '"')
        words.append(Word(value, quoted or token.startswith("$")))
    if words and words[-1] == Word(","):
        raise ValueError("PowerShell array")
    return words


def _ps_variable(name: str, variables: dict[str, str], cwd: str) -> str:
    name = name.lower()
    value = {"pwd": cwd, "env:userprofile": os.path.expanduser("~")}.get(name, variables.get(name))
    if not value:
        raise ValueError("unknown PowerShell variable")
    return value


def ps_arguments(words: list[Word], options: dict[str, str], *,
                 positional_arrays: bool = False) -> tuple[dict[str, list[str]], list[str]]:
    bound, positional = ps_argument_groups(words, options)
    if not positional_arrays and any(len(group) != 1 for group in positional):
        raise ValueError("positional PowerShell arrays")
    return bound, [value for group in positional for value in group]


def ps_argument_groups(words: list[Word], options: dict[str, str]
                       ) -> tuple[dict[str, list[str]], list[list[str]]]:
    """Bind exact option names and keep each positional comma list together."""
    bound, positional = {}, []
    i = 0
    while i < len(words):
        word = words[i]
        i += 1
        if word == Word(","):
            raise ValueError("PowerShell array")
        if word.literal or not word.value.startswith("-"):
            values = [word.value]
            while i < len(words) and words[i] == Word(","):
                i += 1
                if i == len(words) or (not words[i].literal and words[i].value.startswith("-")):
                    raise ValueError("PowerShell array value")
                values.append(words[i].value)
                i += 1
            positional.append(values)
            continue
        name, sep, attached = word.value[1:].lower().partition(":")
        if name not in options or name in bound:
            raise ValueError("PowerShell parameter")
        if options[name] == "switch":
            if sep:
                raise ValueError("PowerShell switch")
            bound[name] = []
            continue
        if sep and options[name] == "path":
            raise ValueError("attached PowerShell path")
        if sep and attached:
            values = [word.value.split(":", 1)[1]]
        else:
            values = []
        while not values or (i < len(words) and words[i] == Word(",")):
            if values:
                i += 1
            if i == len(words) or words[i] == Word(",") or (
                    not words[i].literal and words[i].value.startswith("-")):
                raise ValueError("PowerShell parameter value")
            values.append(words[i].value)
            i += 1
        bound[name] = values
    return bound, positional


def ps_join(words: list[Word], cwd: str) -> str:
    args, positional = ps_arguments(words, {"path": "path", "childpath": "path"})
    parents = args.get("path") or positional[:1]
    children = args.get("childpath") or positional[(0 if "path" in args else 1):]
    if (len(parents) != 1 or len(children) != 1
            or len(positional) != (2 - len(args))):
        raise ValueError("Join-Path arguments")
    path = ntpath if os.name == "nt" else os.path
    if path.isabs(children[0]) or path.splitdrive(children[0])[0]:
        raise ValueError("Join-Path child")
    return path.join(parents[0], children[0])


def ps_assignment(raw: str, variables: dict[str, str], cwd: str) -> tuple[str, str] | None:
    match = _ASSIGN.fullmatch(raw)
    if not match:
        return None
    name, expression = match.groups()
    if name.lower() in {"pwd", "home", "profile", "pshome", "psitem", "input", "matches",
                        "error", "host", "pid", "args", "foreach", "switch", "null", "true", "false",
                        "ofs", "erroractionpreference", "psmoduleautoloadingpreference"}:
        raise ValueError("PowerShell automatic variable or preference")
    expression = expression.strip()
    if expression.startswith("(") and expression.endswith(")"):
        expression = expression[1:-1].strip()
    words = ps_words(expression, variables, cwd)
    if words and words[0].value.lower() == "join-path" and not words[0].literal:
        return name.lower(), ps_join(words[1:], cwd)
    if len(words) != 1 or not (words[0].literal or re.fullmatch(r"[0-9]+", words[0].value)):
        raise ValueError("PowerShell assignment value")
    return name.lower(), words[0].value


def ps_filter(verb: str, tail: str, variables: dict[str, str], cwd: str) -> bool:
    if verb in {"where-object", "foreach-object"}:
        # Only property access and a comparison to a literal. No methods or
        # expressions, and no expansion in the literal inside the block.
        if tail.startswith("{"):
            return bool(_PROPERTY_BLOCK.fullmatch(tail)) and "$" not in tail[tail.index("_.") + 2:]
        if verb == "foreach-object":
            # `| % Delete` calls the method of that name on every item.
            return False
        options = {"property": "value", "value": "value", "eq": "switch", "ne": "switch",
                   "like": "switch", "match": "switch"}
        args, positional = ps_arguments(ps_words(tail, variables, cwd), options)
        properties = args.get("property") or positional[:1]
        return (bool(properties) and bool(re.fullmatch(r"\w+", properties[0]))
                and len(positional) <= 3)
    if verb in {"get-command", "get-process"}:
        args, positional = ps_arguments(ps_words(tail, variables, cwd), {"name": "value"})
        names = args.get("name", positional)
        return (not ("name" in args and positional)
                and (names or verb == "get-process")
                and all(re.fullmatch(r"[A-Za-z0-9_.-]+", name) for name in names))
    if verb not in _FILTERS:
        return False
    options = {name: "switch" if name in _SWITCHES else "value" for name in _FILTERS[verb].split()}
    properties = "property" in options
    _, positional = ps_arguments(ps_words(tail, variables, cwd), options, positional_arrays=properties)
    return verb != "get-location" or not positional
